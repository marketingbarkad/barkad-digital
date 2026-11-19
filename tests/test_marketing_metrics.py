from datetime import datetime, timezone

from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.models import BonusLedgerEntry, Order, PromoCode, PromoRedemption, ReferralInvitation, ReferralWallet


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
