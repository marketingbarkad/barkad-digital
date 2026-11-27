from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from commerce.access import new_session, token_digest
from commerce.models import ApiSession, CampaignPush, FirstPurchaseScenario, Order, Product, PushDevice


class CartReminderTests(TestCase):
    def setUp(self):
        self.started = timezone.now()
        self.staff = Client()
        self.staff.force_login(get_user_model().objects.create_superuser("marketing"))
        Product.objects.create(sku="DEMO", name="Манты", external_id="demo", unit="уп.", category="Продукты",
                               available=20, retail_price_minor=10000)

    def configure(self, channel="in_app"):
        with patch("django.utils.timezone.now", return_value=self.started):
            response = self.staff.post("/office/marketing/", {"action": "cart_reminder", "version": "1",
                "enabled": "on", "delay_hours": "2", "channel": channel,
                "message_ru": "В корзине остались товары", "message_ky": "Себетте товарлар калды"})
        self.assertEqual(response.status_code, 302)
        self.assertContains(self.staff.get("/office/marketing/"), "Незавершённая корзина")

    def customer(self, number, language="ru"):
        user = get_user_model().objects.create_user(f"customer:+9965550300{number:02}")
        web = Client()
        web.force_login(user)
        self.set_consent(web, language, True, 1)
        token = new_session(user)["token"]
        return user, web, {"HTTP_AUTHORIZATION": f"Bearer {token}"}, token

    def set_consent(self, client, language, allowed, version):
        response = client.post("/api/v1/me/profile", {"version": version, "language": language,
                               "marketing_opt_in": allowed}, content_type="application/json")
        self.assertEqual(response.status_code, 200)

    def change(self, client, hours, version, delta, headers=None):
        with patch("django.utils.timezone.now", return_value=self.started + timedelta(hours=hours)):
            response = client.post("/api/v1/cart", {"version": version, "action": "adjust", "sku": "DEMO",
                                   "delta": delta}, content_type="application/json", **(headers or {}))
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def run_worker(self, hours):
        with patch("django.utils.timezone.now", return_value=self.started + timedelta(hours=hours)):
            call_command("run_cart_reminders", stdout=StringIO())

    def marketing(self, client, headers=None):
        items = client.get("/api/v1/notifications", **(headers or {})).json()["items"]
        return [row for row in items if row["event"] == "marketing"]

    def test_delay_uses_latest_shared_cart_and_notification_has_live_cart_link(self):
        self.configure()
        _, web, mobile, _ = self.customer(1, "ky")
        self.change(web, 1, 0, 1)
        self.change(self.client, 2, 1, 1, mobile)
        with patch("django.utils.timezone.now", return_value=self.started + timedelta(hours=3)):
            no_change = web.post("/api/v1/cart", {"version": 2, "action": "replace",
                                 "lines": [{"sku": "DEMO", "quantity": 2}]}, content_type="application/json")
        self.assertEqual(no_change.status_code, 200)
        self.assertEqual(no_change.json()["version"], 2)
        self.run_worker(3)
        self.assertEqual(self.marketing(web), [])
        self.run_worker(4)
        self.run_worker(5)
        notices = self.marketing(self.client, mobile)
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["message"], "Себетте товарлар калды")
        self.assertEqual(notices[0]["destination"], "cart")
        self.assertContains(web.get("/account/"), 'href="/#basket-title"')
        self.assertEqual(self.client.get("/api/v1/cart", **mobile).json()["lines"][0]["quantity"], 2)

    def test_cleared_ordered_and_unsubscribed_carts_are_ignored(self):
        self.configure()
        _, cleared, _, _ = self.customer(2)
        ordered_user, ordered, _, _ = self.customer(3)
        _, opted_out, _, _ = self.customer(4)
        for web in (cleared, ordered, opted_out):
            self.change(web, 1, 0, 1)
        self.change(cleared, 2, 1, -1)
        with patch("django.utils.timezone.now", return_value=self.started + timedelta(hours=2)):
            Order.objects.create(user=ordered_user, address="Демо", total_minor=10000,
                                 idempotency_key="ordered", request_hash="demo", payment_method="cash_on_delivery")
        self.set_consent(opted_out, "ru", False, 2)
        self.run_worker(4)
        for web in (cleared, ordered, opted_out):
            self.assertEqual(self.marketing(web), [])

    def test_first_purchase_and_cart_reminders_share_frequency_limit(self):
        self.configure()
        operator = get_user_model().objects.get(username="marketing")
        FirstPurchaseScenario.objects.create(authorized_by=operator, enabled_since=self.started - timedelta(days=1),
                                             delay_hours=1, message_ru="Первая покупка", message_ky="Биринчи сатып алуу")
        _, web, _, _ = self.customer(7)
        self.change(web, 1, 0, 1)
        with patch("django.utils.timezone.now", return_value=self.started + timedelta(hours=3)):
            call_command("run_first_purchase", stdout=StringIO())
        self.run_worker(3)
        self.assertEqual(len(self.marketing(web)), 1)
        self.run_worker(27)
        self.run_worker(52)
        self.assertEqual([row.get("destination") for row in self.marketing(web)], ["cart", None])

    @override_settings(BARKAD_FIREBASE_PROJECT_ID="demo-cart-reminder")
    def test_push_routes_to_cart_and_changed_cart_cancels_stale_push(self):
        self.configure("push")
        for number in (5, 6):
            user, web, _, token = self.customer(number)
            session = ApiSession.objects.get(pk=token_digest(token), user=user)
            PushDevice.objects.create(session=session, installation_id=f"device-{number}")
            self.change(web, 1, 0, 1)
        self.run_worker(3)
        self.change(web, 3.5, 1, 1)
        with patch("django.utils.timezone.now", return_value=self.started + timedelta(hours=4)):
            with patch("commerce.push.send_firebase") as send:
                call_command("deliver_campaign_push", stdout=StringIO())
        send.assert_called_once_with("device-5", "ru", screen="cart")
        self.assertEqual(sorted(CampaignPush.objects.values_list("status", flat=True)), ["sent", "skipped"])
