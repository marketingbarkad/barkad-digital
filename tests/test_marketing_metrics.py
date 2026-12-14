from csv import DictReader
from datetime import datetime, timezone
from io import StringIO
from unittest.mock import patch

from django.core import mail
from django.core.management import call_command

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import TestCase, override_settings

from commerce.models import (
    BonusLedgerEntry, Order, PromoCode, PromoRedemption, ReferralInvitation, ReferralWallet, ReportPreset, StaffProfile,
)


class MarketingMetricsTests(TestCase):
    def test_marketing_report_counts_confirmed_activity_and_separates_cancelled_reservations(self):
        users = get_user_model().objects
        marketer = users.create_superuser("metrics-editor")
        inviter = users.create_user("customer:+996555019449")
        buyer = users.create_user("customer:+996555019450")
        clock = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)
        promo = PromoCode.objects.create(code="TEST", name="Витрина", active=True, fixed_minor=1000,
                                         starts_at=clock, ends_at=clock.replace(day=19))
        for status in ("fulfilled", "accepted", "cancelled"):
            order = Order.objects.create(user=buyer, address="Частный адрес", contact=buyer.username,
                                         payment_method="cash_on_delivery", total_minor=10_000,
                                         idempotency_key=status, request_hash="fixture", status=status)
            applied = PromoRedemption.objects.create(promo=promo, order=order, user=buyer, discount_minor=1000)
            PromoRedemption.objects.filter(pk=applied.pk).update(created_at=clock)
            if status == "fulfilled":
                delivered = order
        wallet = ReferralWallet.objects.create(user=inviter, balance_minor=1200)
        invitation = ReferralInvitation.objects.create(
            wallet=wallet, invitee=buyer, reward_minor=1200, minimum_minor=2000, program_version=1,
            awarded_order=delivered,
        )
        ReferralInvitation.objects.filter(pk=invitation.pk).update(created_at=clock)
        credit = BonusLedgerEntry.objects.create(wallet=wallet, order=delivered, kind="reward", delta_minor=1200)
        BonusLedgerEntry.objects.filter(pk=credit.pk).update(created_at=clock)
        url = "/api/v1/office/marketing/results"
        period = {"start": "2026-11-19", "end": "2026-11-19"}
        self.client.force_login(buyer)
        self.assertEqual(self.client.get(url, period).status_code, 403)
        self.client.force_login(marketer)
        response = self.client.get(url, period)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["promos"], [{
            "code": "TEST", "name": "Витрина", "uses": 2, "buyers": 1, "ordered_minor": 20_000,
            "discount_minor": 2000, "fulfilled": 1,
        }])
        self.assertEqual(response.json()["referrals"]["registered"], 1)
        self.assertEqual(response.json()["referrals"]["rewarded"], 1)
        self.assertEqual(response.json()["referrals"]["reward_minor"], 1200)
        self.assertNotContains(response, "Частный адрес")
        self.assertNotContains(response, inviter.username)
        self.assertContains(self.client.get("/office/marketing/results/", period), "Результаты маркетинга")
        early = {"start": "2026-11-18", "end": "2026-11-18"}
        self.assertEqual(self.client.get(url, early).json()["promos"], [])


    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_monthly_marketing_report_reuses_b2c_metrics_and_sends_one_snapshot(self):
        users = get_user_model().objects
        director = users.create_user("marketing-report-director", email="director@example.com")
        StaffProfile.objects.create(user=director, role="director")
        manager = users.create_user("marketing-report-manager")
        StaffProfile.objects.create(user=manager, role="manager")
        buyer = users.create_user("marketing-customer")
        payload = {"name": "Маркетинг за месяц", "dataset": "marketing", "start": "2026-11-01",
                   "end": "2026-11-30", "channel": "all"}
        self.client.force_login(manager)
        self.assertEqual(self.client.post("/office/reports/", payload).status_code, 403)
        start = datetime(2026, 10, 31, 18, tzinfo=timezone.utc)
        boundary = datetime(2026, 11, 30, 18, tzinfo=timezone.utc)
        with patch("django.utils.timezone.now", return_value=start):
            self.client.force_login(director)
            self.assertContains(self.client.get("/office/reports/"), 'value="marketing"')
            self.assertEqual(self.client.post("/office/reports/", payload | {"channel": "b2b"}).status_code, 400)
            self.assertRedirects(self.client.post("/office/reports/", payload), "/office/reports/")
            preset = ReportPreset.objects.get(user=director)
            url = f"/office/reports/{preset.pk}"
            self.assertRedirects(self.client.post(f"{url}/daily/", {"enabled": "1", "cadence": "monthly"}), "/office/reports/")
            self.assertRedirects(self.client.post(f"{url}/daily-email/", {"enabled": "1"}), "/office/reports/")
        promo = PromoCode.objects.create(code="MONTH", name="Месяц", active=True, fixed_minor=1000,
                                         starts_at=start, ends_at=boundary)
        for key, timestamp, status in (("start", start, "fulfilled"), ("cancel", start, "cancelled"),
                                       ("outside", boundary, "fulfilled")):
            order = Order.objects.create(user=buyer, address="Личный адрес", contact="+996555019450",
                                         total_minor=10000, idempotency_key=key, status=status)
            applied = PromoRedemption.objects.create(promo=promo, order=order, user=buyer, discount_minor=1000)
            PromoRedemption.objects.filter(pk=applied.pk).update(created_at=timestamp)
            if key == "start":
                wallet = ReferralWallet.objects.create(user=manager, balance_minor=1200)
                invitation = ReferralInvitation.objects.create(wallet=wallet, invitee=buyer, reward_minor=1200,
                                                                minimum_minor=2000, program_version=1,
                                                                awarded_order=order)
                credit = BonusLedgerEntry.objects.create(wallet=wallet, order=order, kind="reward", delta_minor=1200)
                ReferralInvitation.objects.filter(pk=invitation.pk).update(created_at=start)
                BonusLedgerEntry.objects.filter(pk=credit.pk).update(created_at=start)
        with patch("django.utils.timezone.now", return_value=boundary):
            self.client.force_login(director)
            for _ in range(2):
                call_command("generate_daily_order_reports", stdout=StringIO())
                call_command("deliver_daily_order_reports", stdout=StringIO())
            self.assertContains(self.client.get(f"/office/reports/?preset={preset.pk}"), "Результаты маркетинга")
            response = self.client.get(f"{url}/daily.csv")
            self.assertNotContains(response, "Личный адрес")
            self.assertNotContains(response, "+996555019450")
            content = response.content.decode("utf-8")
            row, = DictReader(StringIO(content.lstrip("\ufeff")))
            self.assertEqual({field: row[field] for field in (
                "period_start", "date", "channel", "promo_uses", "promo_buyers", "promo_discount_minor",
                "referral_registered", "referral_reward_minor", "word_letters", "currency", "timezone",
            )}, {"period_start": "2026-11-01", "date": "2026-11-30", "channel": "b2c", "promo_uses": "1",
                 "promo_buyers": "1", "promo_discount_minor": "1000", "referral_registered": "1",
                 "referral_reward_minor": "1200", "word_letters": "0", "currency": "KGS", "timezone": "Asia/Bishkek"})
            manual = self.client.get(f"/api/v1/office/saved-reports/{preset.pk}/export")
            self.assertEqual(manual.content, response.content)
        message, = mail.outbox
        self.assertIn("маркетинга", message.subject)
        self.assertEqual(message.attachments[0][1], content)


    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_marketing_permission_scopes_reports_and_revocation_blocks_delivery(self):
        users = get_user_model().objects
        marketer = users.create_user("report-marketer", email="marketing@example.com")
        colleague = users.create_user("other-marketer")
        group = Group.objects.create(name="Отчёты маркетинга")
        group.permissions.add(Permission.objects.get(content_type__app_label="commerce", codename="manage_marketing_plans"))
        group.user_set.add(marketer, colleague)
        start = datetime(2026, 10, 31, 18, tzinfo=timezone.utc)
        closed = datetime(2026, 11, 30, 18, tzinfo=timezone.utc)
        params = {"dataset": "marketing", "start": "2026-11-01", "end": "2026-11-30", "channel": "all"}
        restricted = ReportPreset.objects.create(user=marketer, name="Сводка KPI компании",
                                                 parameters=params | {"dataset": "company_kpi"})
        with patch("django.utils.timezone.now", return_value=start):
            self.client.force_login(marketer)
            self.assertContains(self.client.get("/office/marketing/results/"), 'href="/office/reports/"')
            page = self.client.get("/office/reports/")
            self.assertContains(page, 'value="marketing"')
            self.assertNotContains(page, 'value="delivery"')
            self.assertNotContains(page, 'value="orders"')
            self.assertNotContains(page, restricted.name)
            for dataset in ("orders", "assortment", "delivery", "company_kpi"):
                self.assertEqual(self.client.post("/office/reports/", params | {"dataset": dataset, "name": dataset}).status_code,
                                 403)
            self.assertEqual(self.client.post("/office/reports/", params | {"name": restricted.name}).status_code, 409)
            self.assertRedirects(self.client.post("/office/reports/", params | {"name": "Маркетинг за ноябрь"}), "/office/reports/")
            preset = ReportPreset.objects.get(user=marketer, parameters__dataset="marketing")
            url = f"/office/reports/{preset.pk}"
            self.assertEqual(self.client.post(f"/office/reports/{restricted.pk}/daily/", {"enabled": "1"}).status_code, 404)
            self.assertRedirects(self.client.post(f"{url}/daily/", {"enabled": "1"}), "/office/reports/")
            self.assertRedirects(self.client.post(f"{url}/daily-email/", {"enabled": "1"}), "/office/reports/")
            self.assertContains(self.client.get(f"/office/reports/?preset={preset.pk}"), "Результаты маркетинга")
        with patch("django.utils.timezone.now", return_value=closed):
            self.client.force_login(marketer)
            call_command("generate_daily_order_reports", stdout=StringIO())
            self.assertContains(self.client.get(f"{url}/daily.csv"), "2026-11-30")
            self.assertEqual(self.client.get(f"/api/v1/office/saved-reports/{preset.pk}/export").status_code, 200)
            self.client.force_login(colleague)
            self.assertEqual(self.client.get(f"{url}/daily.csv").status_code, 404)
            self.assertEqual(self.client.get(f"/api/v1/office/saved-reports/{preset.pk}/export").status_code, 404)
            self.assertEqual(self.client.post(f"{url}/daily-email/", {"enabled": "1"}).status_code, 404)
            group.user_set.remove(marketer)
            self.client.force_login(marketer)
            self.assertEqual(self.client.get(f"{url}/daily.csv").status_code, 403)
            call_command("deliver_daily_order_reports", stdout=StringIO())
            self.assertFalse(getattr(mail, "outbox", []))
            group.user_set.add(marketer)
            call_command("deliver_daily_order_reports", stdout=StringIO())
            message, = mail.outbox
            self.assertEqual(message.to, [marketer.email])
