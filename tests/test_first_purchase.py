from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from commerce.access import token_digest
from commerce.models import ApiSession, AudienceSegment, CampaignDraft, CampaignNotice, CampaignPush, Order, PromoCode, PushDevice


class FirstPurchaseTests(TestCase):
    office = "/office/marketing/"

    def setUp(self):
        self.users = get_user_model()
        self.operator = self.users.objects.create_user("operator")
        self.operator.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="commerce", codename__in=("manage_marketing_plans", "launch_campaign")))
        self.started = timezone.now()

    def configure(self, at, **fields):
        self.client.force_login(self.operator)
        data = {"action": "first_purchase", "version": "1", "enabled": "on", "delay_hours": "24",
                "channel": "in_app", "message_ru": "Ваш первый заказ", "message_ky": "Биринчи буйрутмаңыз"}
        with patch("django.utils.timezone.now", return_value=at):
            return self.client.post(self.office, data | fields)

    def register(self, key, language="ru", *, consent=True, offset=1):
        user = self.users.objects.create_user(key, date_joined=self.started + timedelta(minutes=offset))
        self.client.force_login(user)
        self.assertEqual(self.client.post("/api/v1/me/profile", {"version": 1, "language": language,
                         "marketing_opt_in": consent}, content_type="application/json").status_code, 200)
        return user

    def order(self, user):
        return Order.objects.create(user=user, address="Демо", total_minor=100, payment_method="cash_on_delivery",
                                    idempotency_key="first", request_hash="hash")

    def run_flow(self, at):
        with patch("django.utils.timezone.now", return_value=at):
            call_command("run_first_purchase", stdout=StringIO())

    def notices(self, user):
        self.client.force_login(user)
        return [row for row in self.client.get("/api/v1/notifications").json()["items"] if row["event"] == "marketing"]

    def test_due_once_in_customer_language_and_promo_visible_on_website(self):
        promo = PromoCode.objects.create(code="FIRST100", name="Первая покупка", fixed_minor=10000, active=True,
                                        starts_at=self.started, ends_at=self.started + timedelta(days=10))
        response = self.configure(self.started, promo_code=promo.code)
        self.assertEqual(response.status_code, 302, response.content)
        self.assertContains(self.client.get(self.office), "Первая покупка")
        russian = self.register("customer:+996555015001")
        kyrgyz = self.register("customer:+996555015002", "ky")
        ordered = self.register("customer:+996555015003")
        opted_out = self.register("customer:+996555015004")
        earlier = self.register("customer:+996555015005", offset=-1)
        self.order(ordered)
        self.client.force_login(opted_out)
        self.assertEqual(self.client.post("/api/v1/me/profile", {"version": 2, "language": "ru",
                         "marketing_opt_in": False}, content_type="application/json").status_code, 200)
        due = self.started + timedelta(hours=24, minutes=1)
        self.run_flow(due - timedelta(seconds=1))
        self.assertEqual(self.notices(russian), [])
        self.run_flow(due)
        self.run_flow(due + timedelta(minutes=1))
        for user, expected in ((russian, "Ваш первый заказ"), (kyrgyz, "Биринчи буйрутмаңыз")):
            messages = self.notices(user)
            self.assertEqual(len(messages), 1)
            self.assertIn(expected, messages[0]["message"])
            self.assertIn(promo.code, messages[0]["message"])
            self.assertContains(self.client.get("/account/"), expected)
            token = f"mobile-notifications-{user.pk}"
            ApiSession.objects.create(user=user, digest=token_digest(token), expires_at=due + timedelta(days=1))
            with patch("django.utils.timezone.now", return_value=due):
                mobile = Client().get("/api/v1/notifications", HTTP_AUTHORIZATION=f"Bearer {token}")
            self.assertEqual(mobile.status_code, 200)
            self.assertEqual(mobile.json()["items"], messages)
        for user in (ordered, opted_out, earlier):
            self.assertEqual(self.notices(user), [])

    @override_settings(BARKAD_FIREBASE_PROJECT_ID="demo-first-purchase")
    def test_push_is_queued_once_and_late_order_stops_device_delivery(self):
        self.assertEqual(self.configure(self.started, channel="push", delay_hours="1").status_code, 302)
        customer = self.register("customer:+996555015011")
        session = ApiSession.objects.create(user=customer, digest="first-purchase-example",
                                            expires_at=self.started + timedelta(days=1))
        PushDevice.objects.create(session=session, installation_id="example-installation")
        due = self.started + timedelta(hours=1, minutes=1)
        self.run_flow(due)
        self.run_flow(due + timedelta(minutes=1))
        self.assertEqual(CampaignPush.objects.filter(notice__user=customer).count(), 1)
        self.order(customer)
        with patch("django.utils.timezone.now", return_value=due + timedelta(minutes=2)):
            with patch("commerce.push.send_firebase") as provider:
                call_command("deliver_campaign_push", stdout=StringIO())
        provider.assert_not_called()
        self.assertEqual(CampaignPush.objects.get(notice__user=customer).status, "skipped")

    def test_settings_require_launch_permission_and_stop_when_disabled_or_revoked(self):
        manager = self.users.objects.create_user("manager")
        manager.user_permissions.add(Permission.objects.get(codename="manage_marketing_plans"))
        self.client.force_login(manager)
        self.assertEqual(self.client.post(self.office, {"action": "first_purchase"}).status_code, 403)
        self.assertEqual(self.configure(self.started, channel="sms").status_code, 400)
        self.assertEqual(self.configure(self.started, delay_hours="1").status_code, 302)
        user = self.register("customer:+996555015021")
        due = self.started + timedelta(hours=1, minutes=1)
        launch = Permission.objects.get(codename="launch_campaign")
        self.operator.user_permissions.remove(launch)
        self.run_flow(due)
        self.assertEqual(self.notices(user), [])
        self.operator.user_permissions.add(launch)
        self.assertEqual(self.configure(due, enabled="", version="2").status_code, 302)
        self.run_flow(due)
        self.assertEqual(self.notices(user), [])

    def test_global_delivery_limit_defers_first_purchase_and_saved_text_is_stable(self):
        self.assertEqual(self.configure(self.started, delay_hours="1").status_code, 302)
        customer = self.register("customer:+996555015031")
        campaign = CampaignDraft.objects.create(actor=self.operator, segment=AudienceSegment.objects.create(name="Все"),
                                                name="Другая акция", channel="in_app", message="Каталог")
        sent_at = self.started + timedelta(hours=1)
        CampaignNotice.objects.create(campaign=campaign, user=customer, sent_at=sent_at)
        due = sent_at + timedelta(days=1)
        self.run_flow(due - timedelta(seconds=1))
        self.assertEqual([row["message"] for row in self.notices(customer)], ["Каталог"])
        self.run_flow(due)
        self.assertEqual(self.configure(due, message_ru="Другой текст", version="2").status_code, 302)
        self.run_flow(due + timedelta(days=1))
        self.assertEqual([row["message"] for row in self.notices(customer)], ["Ваш первый заказ", "Каталог"])

    def test_exhausted_promo_does_not_create_an_offer(self):
        promo = PromoCode.objects.create(code="NOFUNDS", name="Исчерпан", fixed_minor=100, active=True,
                                        max_uses=0, starts_at=self.started,
                                        ends_at=self.started + timedelta(days=2))
        self.assertEqual(self.configure(self.started, delay_hours="1", promo_code=promo.code).status_code, 302)
        customer = self.register("customer:+996555015041")
        self.run_flow(self.started + timedelta(hours=2))
        self.assertEqual(self.notices(customer), [])
