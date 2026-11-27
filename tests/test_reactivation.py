from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from commerce.access import new_session, token_digest
from commerce.models import ApiSession, Audit, CampaignNotice, CampaignPush, Order, PromoCode, PushDevice


class ReactivationTests(TestCase):
    office_path = "/office/marketing/"

    def setUp(self):
        self.now = timezone.now()
        self.users = get_user_model()
        self.operator = self.users.objects.create_superuser("operator")
        self.staff = Client()
        self.staff.force_login(self.operator)

    def settings(self, **fields):
        data = {"action": "reactivation", "version": "1", "enabled": "on", "delay_days": "30",
                "channel": "in_app", "message_ru": "Будем рады вашему заказу", "message_ky": "Кайра кош келиңиз"}
        with patch("django.utils.timezone.now", return_value=self.now):
            return self.staff.post(self.office_path, data | fields)

    def customer(self, number, language="ru"):
        user = self.users.objects.create_user(f"customer:+9965550400{number:02}")
        web = Client()
        web.force_login(user)
        self.consent(web, True, 1, language)
        return user, web

    def consent(self, web, allowed, version, language="ru"):
        response = web.post("/api/v1/me/profile", {"version": version, "language": language,
                            "marketing_opt_in": allowed}, content_type="application/json")
        self.assertEqual(response.status_code, 200)

    def order(self, user, key, status, *, age, delivered_age=None):
        with patch("django.utils.timezone.now", return_value=self.now - timedelta(days=age)):
            order = Order.objects.create(user=user, address="Демо", total_minor=10000, payment_method="cash_on_delivery",
                                         idempotency_key=key, request_hash="demo", status=status)
        if delivered_age is not None:
            with patch("django.utils.timezone.now", return_value=self.now - timedelta(days=delivered_age)):
                Audit.objects.create(order=order, action="delivery_deliver", current="delivered")
        return order

    def run_worker(self, at=None):
        with patch("django.utils.timezone.now", return_value=at or self.now):
            call_command("run_reactivation", stdout=StringIO())

    def messages(self, client, **headers):
        result = client.get("/api/v1/notifications", **headers)
        self.assertEqual(result.status_code, 200)
        return [row["message"] for row in result.json()["items"] if row["event"] == "marketing"]

    def test_only_inactive_consenting_customer_receives_bilingual_offer_at_delivery_boundary(self):
        promo = PromoCode.objects.create(code="RETURN", name="Возвращайтесь", fixed_minor=5000, active=True,
                                        starts_at=self.now, ends_at=self.now + timedelta(days=60))
        self.assertEqual(self.settings(promo_code=promo.code).status_code, 302)
        self.assertContains(self.staff.get(self.office_path), "Возврат покупателей")
        dormant, web = self.customer(1, "ky")
        recent, recent_web = self.customer(2)
        opted_out, opted_out_web = self.customer(3)
        active, active_web = self.customer(4)
        _, never_bought = self.customer(5)
        self.order(dormant, "old", "fulfilled", age=45, delivered_age=30)
        self.order(recent, "recent", "fulfilled", age=45, delivered_age=2)
        self.order(opted_out, "old", "fulfilled", age=31, delivered_age=31)
        self.order(active, "old", "fulfilled", age=31, delivered_age=31)
        self.order(active, "pending", "accepted", age=1)
        self.consent(opted_out_web, False, 2)
        self.run_worker(self.now - timedelta(seconds=1))
        self.assertEqual(self.messages(web), [])
        self.run_worker()
        token = new_session(dormant)["token"]
        self.assertEqual(self.messages(Client(), HTTP_AUTHORIZATION=f"Bearer {token}"), ["Кайра кош келиңиз · Промокод RETURN"])
        self.assertContains(web.get("/account/"), "Кайра кош келиңиз")
        for excluded in (recent_web, opted_out_web, active_web, never_bought):
            self.assertEqual(self.messages(excluded), [])

    def test_period_resets_after_delivery_and_respects_shared_frequency_limit(self):
        self.assertEqual(self.settings().status_code, 302)
        user, web = self.customer(6)
        self.order(user, "old", "fulfilled", age=40, delivered_age=40)
        CampaignNotice.objects.create(user=user, sent_at=self.now, scenario_message="Другое предложение")
        self.run_worker(self.now + timedelta(hours=23))
        self.assertEqual(self.messages(web), ["Другое предложение"])
        self.run_worker(self.now + timedelta(days=1))
        self.run_worker(self.now + timedelta(days=2))
        self.assertEqual(self.messages(web).count("Будем рады вашему заказу"), 1)
        self.order(user, "new", "fulfilled", age=-3, delivered_age=-3)
        self.run_worker(self.now + timedelta(days=32))
        self.assertEqual(self.messages(web).count("Будем рады вашему заказу"), 1)
        self.run_worker(self.now + timedelta(days=33))
        self.run_worker(self.now + timedelta(days=34))
        self.assertEqual(self.messages(web).count("Будем рады вашему заказу"), 2)

    @override_settings(BARKAD_FIREBASE_PROJECT_ID="demo-reactivation")
    def test_late_order_stops_pending_firebase_but_other_recipient_gets_push(self):
        self.assertEqual(self.settings(channel="push").status_code, 302)
        for number in (7, 8):
            user, _ = self.customer(number)
            self.order(user, "old", "fulfilled", age=42, delivered_age=41)
            token = new_session(user)["token"]
            session = ApiSession.objects.get(pk=token_digest(token))
            PushDevice.objects.create(session=session, installation_id=f"device-{number}")
        self.run_worker()
        self.order(user, "recent-order", "accepted", age=0)
        with patch("django.utils.timezone.now", return_value=self.now + timedelta(minutes=1)):
            with patch("commerce.push.send_firebase") as send:
                call_command("deliver_campaign_push", stdout=StringIO())
        send.assert_called_once_with("device-7", "ru")
        self.assertEqual(sorted(CampaignPush.objects.values_list("status", flat=True)), ["sent", "skipped"])

    def test_configuration_permissions_and_pause(self):
        staff = self.users.objects.create_user("read-only-marketer")
        staff.user_permissions.add(Permission.objects.get(codename="manage_marketing_plans"))
        unauthorised = Client()
        unauthorised.force_login(staff)
        self.assertEqual(unauthorised.post(self.office_path, {"action": "reactivation"}).status_code, 403)
        self.assertEqual(self.settings(delay_days="0").status_code, 400)
        self.assertEqual(self.settings().status_code, 302)
        self.assertEqual(self.settings(enabled="", version="2").status_code, 302)
        user, web = self.customer(9)
        self.order(user, "old", "fulfilled", age=35, delivered_age=35)
        self.run_worker()
        self.assertEqual(self.messages(web), [])
