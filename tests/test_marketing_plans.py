from datetime import datetime, timedelta, timezone as utc_timezone
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from commerce.models import (
    Audit, AudienceSegment, CampaignNotice, Company, Membership, Order, OrderLine, Product, PromoCode,
    PromoRedemption, Site,
)


PREFIX = "/api/v1/office/marketing"


class MarketingPlansTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.marketer = users.objects.create_superuser("marketer")
        self.russian = users.objects.create_user("customer:+996555011720")
        self.kyrgyz = users.objects.create_user("customer:+996555011721")
        self.partner = users.objects.create_user("customer:+996555011722")
        for person, lang in ((self.russian, "ru"), (self.kyrgyz, "ky"), (self.partner, "ru")):
            result = self.profile(person, lang, True, 1)
            self.assertEqual(result.status_code, 200, result.content)
        site = Site.objects.create(name="Учебная точка", company=Company.objects.create(name="Партнёр"))
        Membership.objects.create(site=site, user=self.partner)
        order = Order.objects.create(user=self.russian, contact="", address="Демо", total_minor=100,
                                     payment_method="cash_on_delivery", idempotency_key="order", request_hash="hash")
        Audit.objects.create(order=order, action="accept", current="accepted")

    def profile(self, user, language, allowed, version):
        self.client.force_login(user)
        return self.client.post("/api/v1/me/profile", {"version": version, "language": language,
                                                       "marketing_opt_in": allowed}, content_type="application/json")

    def post(self, path, payload):
        return self.client.post(PREFIX + path, payload, content_type="application/json")

    def test_draft_preview_recalculates_consent_without_listing_contacts(self):
        self.assertEqual(self.post("/segments", {"name": "Русский", "language": "ru"}).status_code, 403)
        self.client.force_login(self.marketer)
        segment = self.post("/segments", {"name": "Русский", "language": "ru"})
        self.assertEqual(segment.status_code, 201, segment.content)
        segment_id = segment.json()["id"]
        created = self.post("/campaigns", {"name": "Анонс", "segment_id": segment_id,
                                           "channel": "in_app", "message": "Новый каталог", "budget_minor": 8000})
        self.assertEqual(created.status_code, 201, created.content)
        campaign_id = created.json()["id"]
        self.assertEqual(created.json()["status"], "draft")
        preview_path = f"/campaigns/{campaign_id}/preview"
        first = self.post(preview_path, {"version": 1})
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(first.json()["audience_count"], 1)
        self.assertEqual(first.json()["criteria"]["language"], "ru")
        self.assertNotIn(b"+996", first.content)
        self.assertNotIn(b"customer:", first.content)

        self.assertEqual(self.profile(self.russian, "ru", False, 2).status_code, 200)
        notifications = self.client.get("/api/v1/notifications").json()["items"]
        self.assertEqual([event["event"] for event in notifications], ["accept"])
        self.client.force_login(self.marketer)
        second = self.post(preview_path, {"version": 1})
        self.assertEqual(second.json()["audience_count"], 0)
        history = self.client.get(PREFIX + f"/campaigns/{campaign_id}/previews").json()["items"]
        self.assertEqual([row["audience_count"] for row in history], [0, 1])
        self.assertContains(self.client.get("/office/marketing/"), "Анонс")

        amendment = self.post(f"/segments/{segment_id}", {"version": 1, "name": "Кыргызский", "language": "ky"})
        self.assertEqual(amendment.status_code, 200, amendment.content)
        self.assertEqual(self.post(f"/segments/{segment_id}", {"version": 1, "name": "Старая версия",
                                                               "language": "all"}).status_code, 409)
        newest = self.post(preview_path, {"version": 1})
        self.assertEqual(newest.json()["audience_count"], 1)
        self.assertEqual(newest.json()["criteria"]["language"], "ky")
        self.assertEqual(self.client.get(PREFIX + "/campaigns").json()["items"][0]["status"], "draft")

    def test_segment_history_records_consent_changes_and_separates_versions(self):
        from django.apps import apps

        office = "/office/marketing/"
        self.client.force_login(self.marketer)
        segment = self.post("/segments", {"name": "Розница", "language": "all"}).json()
        target = segment["id"]
        data = {"action": "refresh_segment", "target": target, "version": 1}
        calculated = self.client.post(office, data)
        self.assertRedirects(calculated, f"{office}?segment={target}")
        snapshots = apps.get_model("commerce", "AudienceSnapshot").objects.filter(segment_id=target)
        self.assertEqual(list(snapshots.values_list("audience_count", flat=True)), [2])
        self.assertContains(self.client.get(office), "Покупателей: 2")
        self.assertEqual(self.profile(self.kyrgyz, "ky", False, 2).status_code, 200)
        self.assertEqual(self.client.post(office, data).status_code, 403)
        self.client.force_login(self.marketer)
        self.assertEqual(self.client.post(office, data).status_code, 302)
        self.assertEqual(list(snapshots.order_by("pk").values_list("audience_count", flat=True)), [2, 1])
        edited = self.post(f"/segments/{target}", {"name": "Розница", "language": "ky", "version": 1})
        self.assertEqual(edited.status_code, 200, edited.content)
        self.assertContains(self.client.get(office), "Текущая версия ещё не рассчитана")
        self.assertEqual(self.client.post(office, data).status_code, 409)
        self.assertEqual(self.client.post(office, {**data, "version": 2}).status_code, 302)
        self.assertEqual(list(snapshots.order_by("pk").values_list("segment_version", "audience_count")),
                         [(1, 2), (1, 1), (2, 0)])
        self.assertEqual(snapshots.get(segment_version=2).criteria["language"], "ky")
        history = self.client.get(f"{office}?segment={target}")
        self.assertContains(history, "Покупателей: 0")
        self.assertContains(history, "Версия 1")
        self.assertContains(history, "Версия 2")

    def test_daily_segment_snapshots_use_bishkek_date_and_are_repeatable(self):
        from django.apps import apps

        self.client.force_login(self.marketer)
        for lang in ("ru", "ky"):
            self.assertEqual(self.post("/segments", {"name": lang, "language": lang}).status_code, 201)
        before_midnight = datetime(2026, 11, 30, 17, 59, tzinfo=utc_timezone.utc)
        for now in (before_midnight, before_midnight, before_midnight + timedelta(minutes=1)):
            with patch("django.utils.timezone.now", return_value=now):
                call_command("snapshot_audiences", stdout=StringIO())
        snapshots = apps.get_model("commerce", "AudienceSnapshot").objects
        self.assertEqual(snapshots.count(), 4)
        self.assertEqual(set(snapshots.values_list("audience_count", flat=True)), {1})
        self.assertEqual({day.isoformat() for day in snapshots.values_list("day", flat=True)},
                         {"2026-11-30", "2026-12-01"})

    def test_purchase_frequency_counts_only_delivered_retail_orders_in_window(self):
        now = timezone.now()

        def purchase(user, key, days, status="fulfilled", site=None):
            order = Order.objects.create(user=user, site=site, total_minor=100, payment_method="cash_on_delivery",
                                         idempotency_key=key, request_hash="hash", status=status)
            Order.objects.filter(pk=order.pk).update(created_at=now - timedelta(days=days))

        purchase(self.russian, "boundary", 30, status="delivered")
        purchase(self.russian, "recent", 5)
        purchase(self.kyrgyz, "recent", 3)
        purchase(self.kyrgyz, "outside", 31)
        purchase(self.kyrgyz, "cancelled", 2, status="cancelled")
        purchase(self.kyrgyz, "active", 2, status="accepted")
        purchase(self.kyrgyz, "wholesale", 2, site=self.partner.membership_set.get().site)
        purchase(self.kyrgyz, "future", -2)
        self.client.force_login(self.marketer)
        rule = {"frequency_min_orders": 2, "frequency_period_days": 30}
        segment = self.post("/segments", {"name": "Частые покупки", "language": "all", **rule})
        self.assertEqual(segment.status_code, 201, segment.content)
        for field, value in rule.items():
            self.assertEqual(segment.json().get(field), value)
        campaign = self.post("/campaigns", {"name": "Подборка", "segment_id": segment.json()["id"],
                                            "channel": "in_app", "message": "Посмотрите каталог"})
        self.assertEqual(campaign.status_code, 201, campaign.content)
        path = f"/campaigns/{campaign.json()['id']}"
        with patch("commerce.marketing.timezone.now", return_value=now):
            preview = self.post(path + "/preview", {"version": 1})
            self.assertEqual(preview.status_code, 200, preview.content)
            self.assertEqual(preview.json()["audience_count"], 1)
            launch = self.post(path + "/launch", {"version": 1, "segment_version": 1})
        self.assertEqual(launch.status_code, 200, launch.content)
        for field, value in rule.items():
            self.assertEqual(preview.json()["criteria"][field], value)
            self.assertEqual(launch.json()["report"]["criteria"][field], value)
        self.assertEqual(list(CampaignNotice.objects.values_list("user_id", flat=True)), [self.russian.pk])

    def test_office_can_save_and_clear_purchase_frequency(self):
        self.client.force_login(self.marketer)
        office = "/office/marketing/"
        self.assertContains(self.client.get(office), 'name="frequency_min_orders"')
        base = {"action": "segment", "name": "Частые покупки", "language": "all"}
        rule = {"frequency_min_orders": "2", "frequency_period_days": "30"}
        for invalid in ({"frequency_min_orders": "0"}, {"frequency_min_orders": "101"},
                        {"frequency_period_days": "366"}, {"frequency_period_days": ""}):
            self.assertEqual(self.client.post(office, {**base, **rule, **invalid}).status_code, 400)
        self.assertEqual(self.client.post(office, {**base, **rule}).status_code, 302)
        segment = AudienceSegment.objects.get()
        updated = self.post(f"/segments/{segment.pk}", {"name": "Частые покупки", "language": "ru",
                                                        "version": 1, "registration_period_days": 90})
        self.assertEqual(updated.status_code, 200, updated.content)
        self.assertEqual((updated.json()["frequency_min_orders"], updated.json()["frequency_period_days"]), (2, 30))
        result = self.client.post(office, {**base, **dict.fromkeys(rule, ""), "target": segment.pk, "version": 2})
        self.assertEqual(result.status_code, 302)
        segment.refresh_from_db()
        self.assertEqual((segment.frequency_min_orders, segment.frequency_period_days), (None, None))
        self.assertEqual(segment.registration_period_days, 90)

    def test_inactivity_segment_recalculates_using_latest_non_cancelled_retail_order(self):
        now = timezone.now()
        no_orders = get_user_model().objects.create_user("customer:+996555011727")
        self.assertEqual(self.profile(no_orders, "ru", True, 1).status_code, 200)
        Order.objects.filter(user=self.russian, idempotency_key="order").update(
            created_at=now - timedelta(days=20), status="fulfilled",
        )

        def order(user, key, age, status, site=None):
            entry = Order.objects.create(user=user, site=site, total_minor=100, payment_method="cash_on_delivery",
                                         idempotency_key=key, request_hash="hash", status=status)
            Order.objects.filter(pk=entry.pk).update(created_at=now - timedelta(days=age))

        order(self.kyrgyz, "previous", 25, "delivered")
        order(self.kyrgyz, "cancelled", 1, "cancelled")
        order(self.kyrgyz, "wholesale", 1, "fulfilled", self.partner.membership_set.get().site)
        self.client.force_login(self.marketer)
        segment = self.post("/segments", {"name": "Давно не заказывали", "language": "all",
                                          "inactivity_period_days": 20})
        self.assertEqual(segment.status_code, 201, segment.content)
        self.assertEqual(segment.json().get("inactivity_period_days"), 20)
        campaign = self.post("/campaigns", {"name": "Возвращайтесь", "segment_id": segment.json()["id"],
                                            "channel": "in_app", "message": "Посмотрите каталог"})
        self.assertEqual(campaign.status_code, 201, campaign.content)
        path = f"/campaigns/{campaign.json()['id']}"
        with patch("commerce.marketing.timezone.now", return_value=now):
            preview = self.post(path + "/preview", {"version": 1})
            self.assertEqual(preview.status_code, 200, preview.content)
            self.assertEqual(preview.json()["audience_count"], 2)
            self.assertEqual(preview.json()["criteria"]["inactivity_period_days"], 20)
            order(self.russian, "new-order", 0, "accepted")
            launch = self.post(path + "/launch", {"version": 1, "segment_version": 1})
        self.assertEqual(launch.status_code, 200, launch.content)
        self.assertEqual(launch.json()["report"]["audience_count"], 1)
        self.assertEqual(list(CampaignNotice.objects.values_list("user_id", flat=True)), [self.kyrgyz.pk])

    def test_office_inactivity_filter_can_be_saved_and_cleared_independently(self):
        self.client.force_login(self.marketer)
        office = "/office/marketing/"
        self.assertContains(self.client.get(office), 'name="inactivity_period_days"')
        base = {"action": "segment", "name": "Давно не заказывали", "language": "all"}
        for invalid in ("0", "366", "1.5"):
            self.assertEqual(self.client.post(office, {**base, "inactivity_period_days": invalid}).status_code, 400)
        self.assertEqual(self.client.post(office, {**base, "inactivity_period_days": "20"}).status_code, 302)
        segment = AudienceSegment.objects.get()
        self.assertEqual(segment.inactivity_period_days, 20)
        updated = self.post(f"/segments/{segment.pk}", {"name": "Давно не заказывали", "language": "ru",
                                                        "version": 1, "registration_period_days": 90})
        self.assertEqual(updated.status_code, 200, updated.content)
        self.assertEqual(updated.json()["inactivity_period_days"], 20)
        result = self.client.post(office, {**base, "target": segment.pk, "version": 2, "inactivity_period_days": ""})
        self.assertEqual(result.status_code, 302)
        segment.refresh_from_db()
        self.assertIsNone(segment.inactivity_period_days)
        self.assertEqual(segment.registration_period_days, 90)

    def test_registration_segment_uses_account_age_and_recalculates_at_launch(self):
        now = timezone.now()
        users = get_user_model().objects
        recent = users.create_user("customer:+996555011724", date_joined=now - timedelta(days=1))
        delivered_buyer = users.create_user("customer:+996555011725", date_joined=now - timedelta(days=1))
        future_account = users.create_user("customer:+996555011726", date_joined=now + timedelta(days=2))
        for person in (recent, delivered_buyer, future_account):
            self.assertEqual(self.profile(person, "ru", True, 1).status_code, 200)
        users.filter(pk=self.russian.pk).update(date_joined=now - timedelta(days=7))
        users.filter(pk=self.kyrgyz.pk).update(date_joined=now - timedelta(days=8))
        Order.objects.create(user=delivered_buyer, total_minor=100, payment_method="cash_on_delivery",
                             idempotency_key="delivered", request_hash="hash", status="fulfilled")
        self.client.force_login(self.marketer)
        segment = self.post("/segments", {"name": "Новые", "language": "all", "purchase_history": "none",
                                          "registration_period_days": 7})
        self.assertEqual(segment.status_code, 201, segment.content)
        self.assertEqual(segment.json().get("registration_period_days"), 7)
        campaign = self.post("/campaigns", {"name": "Добро пожаловать", "segment_id": segment.json()["id"],
                                            "channel": "in_app", "message": "Посмотрите наш каталог"})
        self.assertEqual(campaign.status_code, 201, campaign.content)
        path = f"/campaigns/{campaign.json()['id']}"
        with patch("commerce.marketing.timezone.now", return_value=now):
            preview = self.post(path + "/preview", {"version": 1})
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertEqual(preview.json()["audience_count"], 2)
        self.assertEqual(preview.json()["criteria"]["registration_period_days"], 7)
        with patch("commerce.marketing.timezone.now", return_value=now + timedelta(days=1)):
            launch = self.post(path + "/launch", {"version": 1, "segment_version": 1})
        self.assertEqual(launch.status_code, 200, launch.content)
        self.assertEqual(launch.json()["report"]["audience_count"], 1)
        self.assertEqual(list(CampaignNotice.objects.values_list("user_id", flat=True)), [recent.pk])

    def test_office_can_set_and_clear_registration_period(self):
        self.client.force_login(self.marketer)
        office = "/office/marketing/"
        self.assertContains(self.client.get(office), 'name="registration_period_days"')
        base = {"action": "segment", "name": "Новые", "language": "all"}
        for invalid in ("0", "366", "1.5"):
            result = self.client.post(office, {**base, "registration_period_days": invalid})
            self.assertEqual(result.status_code, 400)
        result = self.client.post(office, {**base, "registration_period_days": "7"})
        self.assertEqual(result.status_code, 302)
        segment = AudienceSegment.objects.get()
        self.assertEqual(segment.registration_period_days, 7)
        legacy = self.post(f"/segments/{segment.pk}", {"name": "Новое имя", "language": "ru", "version": 1})
        self.assertEqual(legacy.status_code, 200, legacy.content)
        self.assertEqual(legacy.json()["registration_period_days"], 7)
        result = self.client.post(office, {**base, "target": segment.pk, "version": 2, "registration_period_days": ""})
        self.assertEqual(result.status_code, 302)
        segment.refresh_from_db()
        self.assertIsNone(segment.registration_period_days)

    def test_promo_segment_uses_delivered_discounted_orders_for_preview_and_launch(self):
        now = timezone.now()
        promo = PromoCode.objects.create(code="OFFER", name="Учебный промокод", fixed_minor=500, active=False,
                                         starts_at=now - timedelta(days=90), ends_at=now - timedelta(hours=1))

        def purchase(user, key, age, *, status="fulfilled", discount=500, site=None):
            order = Order.objects.create(user=user, site=site, total_minor=10000, payment_method="cash_on_delivery",
                                         idempotency_key=key, request_hash="hash", status=status)
            Order.objects.filter(pk=order.pk).update(created_at=now - timedelta(days=age))
            if discount is not None:
                PromoRedemption.objects.create(order=order, promo=promo, user=user, discount_minor=discount)

        purchase(self.russian, "recent", 1)
        purchase(self.russian, "boundary", 60, status="delivered")
        purchase(self.kyrgyz, "single", 1)
        purchase(self.kyrgyz, "outside", 61)
        purchase(self.kyrgyz, "cancelled", 1, status="cancelled")
        purchase(self.kyrgyz, "accepted", 1, status="accepted")
        purchase(self.kyrgyz, "full-price", 1, discount=None)
        purchase(self.kyrgyz, "no-discount", 1, discount=0)
        purchase(self.kyrgyz, "wholesale", 1, site=self.partner.membership_set.get().site)
        self.client.force_login(self.marketer)
        rule = {"promo_min_orders": 2, "promo_period_days": 60}
        segment = self.post("/segments", {"name": "С промокодом", "language": "all", **rule})
        self.assertEqual(segment.status_code, 201, segment.content)
        for field, value in rule.items():
            self.assertEqual(segment.json().get(field), value)
        campaign = self.post("/campaigns", {"name": "Предложение", "segment_id": segment.json()["id"],
                                            "channel": "in_app", "message": "Новая акция"})
        self.assertEqual(campaign.status_code, 201, campaign.content)
        path = f"/campaigns/{campaign.json()['id']}"
        with patch("commerce.marketing.timezone.now", return_value=now):
            preview = self.post(path + "/preview", {"version": 1})
            self.assertEqual(preview.status_code, 200, preview.content)
            self.assertEqual(preview.json()["audience_count"], 1)
            launch = self.post(path + "/launch", {"version": 1, "segment_version": 1})
        self.assertEqual(launch.status_code, 200, launch.content)
        for field, value in rule.items():
            self.assertEqual(preview.json()["criteria"][field], value)
            self.assertEqual(launch.json()["report"]["criteria"][field], value)
        self.assertEqual(list(CampaignNotice.objects.values_list("user_id", flat=True)), [self.russian.pk])

    def test_office_promo_rule_validates_and_preserves_other_segment_criteria(self):
        self.client.force_login(self.marketer)
        office = "/office/marketing/"
        self.assertContains(self.client.get(office), 'name="promo_min_orders"', html=False)
        base = {"action": "segment", "name": "Покупатели с промокодом", "language": "all"}
        rule = {"promo_min_orders": "2", "promo_period_days": "60"}
        for invalid in ({"promo_min_orders": "0"}, {"promo_period_days": "366"}, {"promo_period_days": ""}):
            self.assertEqual(self.client.post(office, {**base, **rule, **invalid}).status_code, 400)
        self.assertEqual(self.client.post(office, {**base, **rule}).status_code, 302)
        segment = AudienceSegment.objects.get()
        legacy = self.post(f"/segments/{segment.pk}", {"name": "Новое имя", "language": "ru", "version": 1,
                                                       "avg_order_min_minor": 10000, "avg_order_period_days": 30})
        self.assertEqual(legacy.status_code, 200, legacy.content)
        self.assertEqual((legacy.json()["promo_min_orders"], legacy.json()["promo_period_days"]), (2, 60))
        cleared = self.client.post(office, {**base, **dict.fromkeys(rule, ""), "target": segment.pk, "version": 2})
        self.assertEqual(cleared.status_code, 302, cleared.content)
        segment.refresh_from_db()
        self.assertEqual((segment.promo_min_orders, segment.promo_period_days), (None, None))
        self.assertEqual((segment.avg_order_min_minor, segment.avg_order_period_days), (10000, 30))

    def test_average_order_segment_compares_exact_amount_and_uses_delivered_retail_orders(self):
        now = timezone.now()

        def order(user, key, total, age, status="fulfilled", site=None):
            entry = Order.objects.create(user=user, site=site, total_minor=total, payment_method="cash_on_delivery",
                                         idempotency_key=key, request_hash="hash", status=status)
            Order.objects.filter(pk=entry.pk).update(created_at=now - timedelta(days=age))

        order(self.russian, "boundary-low", 100000, 60)
        order(self.russian, "boundary-high", 200100, 1, status="delivered")
        order(self.russian, "older", 100, 61)
        order(self.kyrgyz, "below-low", 100000, 1)
        order(self.kyrgyz, "below-high", 200099, 1)
        order(self.kyrgyz, "wholesale", 1000000, 1, site=self.partner.membership_set.get().site)
        order(self.kyrgyz, "cancelled", 1000000, 1, status="cancelled")
        order(self.kyrgyz, "active", 1000000, 1, status="accepted")
        self.client.force_login(self.marketer)
        rule = {"avg_order_min_minor": 150050, "avg_order_period_days": 60}
        segment = self.post("/segments", {"name": "Средний чек", "language": "all", **rule})
        self.assertEqual(segment.status_code, 201, segment.content)
        for field, value in rule.items():
            self.assertEqual(segment.json().get(field), value)
        campaign = self.post("/campaigns", {"name": "Предложение", "segment_id": segment.json()["id"],
                                            "channel": "in_app", "message": "Подборка для вас"})
        self.assertEqual(campaign.status_code, 201, campaign.content)
        path = f"/campaigns/{campaign.json()['id']}/preview"
        with patch("commerce.marketing.timezone.now", return_value=now):
            result = self.post(path, {"version": 1})
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["audience_count"], 1)
        for field, value in rule.items():
            self.assertEqual(result.json()["criteria"][field], value)
        self.assertEqual(self.profile(self.russian, "ru", False, 2).status_code, 200)
        self.client.force_login(self.marketer)
        with patch("commerce.marketing.timezone.now", return_value=now):
            self.assertEqual(self.post(path, {"version": 1}).json()["audience_count"], 0)

    def test_average_order_rule_is_editable_in_som_and_preserved_by_legacy_updates(self):
        self.client.force_login(self.marketer)
        office = "/office/marketing/"
        self.assertContains(self.client.get(office), 'name="avg_order_min_som"')
        base = {"action": "segment", "name": "Средний чек", "language": "all"}
        rule = {"avg_order_min_som": "1500,50", "avg_order_period_days": "45"}
        for patch_fields in ({"avg_order_min_som": "0"}, {"avg_order_min_som": "1500,505"},
                             {"avg_order_period_days": "366"}, {"avg_order_period_days": ""}):
            result = self.client.post(office, {**base, **rule, **patch_fields})
            self.assertEqual(result.status_code, 400)
        result = self.client.post(office, {**base, **rule})
        self.assertEqual(result.status_code, 302)
        segment = AudienceSegment.objects.get()
        self.assertEqual((segment.avg_order_min_minor, segment.avg_order_period_days), (150050, 45))
        self.assertContains(self.client.get(office), 'value="1500.50"')
        legacy = self.post(f"/segments/{segment.pk}", {"name": "Новое имя", "language": "ru", "version": 1})
        self.assertEqual(legacy.status_code, 200, legacy.content)
        self.assertEqual(legacy.json()["avg_order_min_minor"], 150050)
        cleared = self.client.post(office, {**base, **dict.fromkeys(rule, ""), "target": segment.pk, "version": 2})
        self.assertEqual(cleared.status_code, 302, cleared.content)
        segment.refresh_from_db()
        self.assertIsNone(segment.avg_order_min_minor)
        self.assertIsNone(segment.avg_order_period_days)

    def test_category_segment_counts_distinct_completed_retail_orders_in_period(self):
        dumplings = Product.objects.create(external_id="dumplings", sku="DUM", name="Домашние",
                                          category="Пельмени", unit="шт", retail_price_minor=100)
        other_dumplings = Product.objects.create(external_id="dumplings-2", sku="DUM2", name="Сибирские",
                                                category="Пельмени", unit="шт", retail_price_minor=100)
        manti = Product.objects.create(external_id="manti", sku="MAN", name="Манты",
                                      category="Манты", unit="шт", retail_price_minor=100)
        now = timezone.now()

        def purchase(user, key, days, products, status="fulfilled", site=None):
            order = Order.objects.create(user=user, site=site, total_minor=100, payment_method="cash_on_delivery",
                                         idempotency_key=key, request_hash="hash", status=status)
            Order.objects.filter(pk=order.pk).update(created_at=now - timedelta(days=days))
            for product in products:
                OrderLine.objects.create(order=order, product=product, sku=product.sku, name=product.name,
                                         unit=product.unit, unit_price_minor=100, quantity=5)

        purchase(self.russian, "recent", 1, [dumplings, other_dumplings])
        purchase(self.russian, "edge", 60, [dumplings], status="delivered")
        purchase(self.kyrgyz, "two-lines", 2, [dumplings, other_dumplings])
        purchase(self.kyrgyz, "outside", 61, [dumplings])
        purchase(self.kyrgyz, "other", 3, [manti])
        purchase(self.kyrgyz, "cancelled", 3, [dumplings], status="cancelled")
        purchase(self.kyrgyz, "wholesale", 3, [dumplings], site=self.partner.membership_set.get().site)
        self.client.force_login(self.marketer)
        rule = {"purchase_category": "Пельмени", "category_min_orders": 2, "category_period_days": 60}
        segment = self.post("/segments", {"name": "Любители пельменей", "language": "all",
                                          "purchase_history": "repeat", **rule})
        self.assertEqual(segment.status_code, 201, segment.content)
        for field, value in rule.items():
            self.assertEqual(segment.json().get(field), value)
        created = self.post("/campaigns", {"name": "Подборка", "segment_id": segment.json()["id"],
                                           "channel": "in_app", "message": "Попробуйте новые пельмени"})
        self.assertEqual(created.status_code, 201, created.content)
        path = f"/campaigns/{created.json()['id']}/preview"
        with patch("commerce.marketing.timezone.now", return_value=now):
            result = self.post(path, {"version": 1})
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["audience_count"], 1)
        for field, value in rule.items():
            self.assertEqual(result.json()["criteria"][field], value)
        self.assertEqual(self.profile(self.russian, "ru", False, 2).status_code, 200)
        self.client.force_login(self.marketer)
        with patch("commerce.marketing.timezone.now", return_value=now):
            result = self.post(path, {"version": 1})
        self.assertEqual(result.json()["audience_count"], 0)

    def test_office_category_rule_can_be_saved_cleared_and_validated(self):
        Product.objects.create(external_id="office-dumplings", sku="OD", name="Домашние",
                               category="Пельмени", unit="шт", retail_price_minor=100)
        self.client.force_login(self.marketer)
        office = "/office/marketing/"
        self.assertContains(self.client.get(office), 'name="purchase_category"')
        base = {"action": "segment", "name": "Покупатели пельменей", "language": "all", "purchase_history": "all"}
        rule = {"purchase_category": "Пельмени", "category_min_orders": "2", "category_period_days": "60"}
        for invalid in ({"purchase_category": "Неизвестная"}, {"category_min_orders": "0"},
                        {"category_period_days": ""}, {"purchase_category": ""}):
            response = self.client.post(office, {**base, **rule, **invalid})
            self.assertEqual(response.status_code, 400, response.content)
        response = self.client.post(office, {**base, **rule})
        self.assertEqual(response.status_code, 302, response.content)
        segment = AudienceSegment.objects.get()
        self.assertEqual((segment.purchase_category, segment.category_min_orders, segment.category_period_days),
                         ("Пельмени", 2, 60))
        legacy = self.post(f"/segments/{segment.pk}", {"name": "Новое имя", "language": "ru", "version": 1})
        self.assertEqual(legacy.status_code, 200, legacy.content)
        self.assertEqual(legacy.json()["purchase_category"], "Пельмени")
        cleared = self.client.post(office, {**base, **dict.fromkeys(rule, ""), "target": segment.pk, "version": 2})
        self.assertEqual(cleared.status_code, 302, cleared.content)
        segment.refresh_from_db()
        self.assertEqual((segment.purchase_category, segment.category_min_orders, segment.category_period_days),
                         ("", None, None))

    def test_purchase_segments_use_completed_retail_orders_and_current_consent(self):
        single = get_user_model().objects.create_user("customer:+996555011723")
        self.assertEqual(self.profile(single, "ru", True, 1).status_code, 200)
        for user, site, status, key in (
            (self.russian, None, "cancelled", "cancelled"),
            (self.russian, self.partner.membership_set.get().site, "delivered", "wholesale"),
            (self.kyrgyz, None, "delivered", "first"),
            (self.kyrgyz, None, "delivered", "second"),
            (self.partner, None, "delivered", "partner"),
            (single, None, "delivered", "single"),
        ):
            Order.objects.create(user=user, site=site, contact="", address="Демо", total_minor=100,
                                 payment_method="cash_on_delivery", idempotency_key=key,
                                 request_hash="hash", status=status)
        self.client.force_login(self.marketer)
        for rule, language, expected in (
            ("none", "all", 1), ("purchased", "all", 2), ("repeat", "all", 1),
            ("purchased", "ru", 1), ("repeat", "ky", 1),
        ):
            segment = self.post("/segments", {"name": rule, "language": language, "purchase_history": rule})
            self.assertEqual(segment.status_code, 201, segment.content)
            self.assertEqual(segment.json()["purchase_history"], rule)
            campaign = self.post("/campaigns", {"name": rule, "segment_id": segment.json()["id"],
                                                 "channel": "in_app", "message": "Новый каталог"})
            preview_path = f"/campaigns/{campaign.json()['id']}/preview"
            result = self.post(preview_path, {"version": 1})
            self.assertEqual(result.status_code, 200, result.content)
            self.assertEqual(result.json()["audience_count"], expected)
            self.assertEqual(result.json()["criteria"]["purchase_history"], rule)
        Order.objects.filter(user=self.kyrgyz, idempotency_key="second").update(status="accepted")
        self.assertEqual(self.post(preview_path, {"version": 1}).json()["audience_count"], 0)
        Order.objects.filter(user=self.kyrgyz, idempotency_key="second").update(status="delivered")
        self.assertEqual(self.profile(self.kyrgyz, "ky", False, 2).status_code, 200)
        self.client.force_login(self.marketer)
        self.assertEqual(self.post(preview_path, {"version": 1}).json()["audience_count"], 0)

    def test_office_purchase_rule_persists_and_previews_keep_original_criteria(self):
        self.client.force_login(self.marketer)
        office = "/office/marketing/"
        self.assertIn(b'name="purchase_history"', self.client.get(office).content)
        created = self.client.post(office, {"action": "segment", "name": "Первые покупки",
                                            "language": "ru", "purchase_history": "none"})
        self.assertEqual(created.status_code, 302)
        segment = self.client.get(PREFIX + "/segments").json()["items"][0]
        segment_path = f"/segments/{segment['id']}"
        self.assertEqual(segment["purchase_history"], "none")
        campaign = self.post("/campaigns", {"name": "Анонс", "segment_id": segment["id"],
                                             "channel": "in_app", "message": "Новый каталог"}).json()
        campaign_path = f"/campaigns/{campaign['id']}"
        self.assertEqual(self.post(campaign_path + "/preview", {"version": 1}).status_code, 200)
        legacy_update = self.post(segment_path, {"version": 1, "name": "Обновлённый", "language": "ru"})
        self.assertEqual(legacy_update.json()["purchase_history"], "none")
        invalid = self.post(segment_path, {"version": 2, "name": "Обновлённый", "language": "ru",
                                           "purchase_history": "invalid"})
        self.assertEqual(invalid.status_code, 400, invalid.content)
        updated = self.client.post(office, {"action": "segment", "target": segment["id"], "version": 2,
                                            "name": "Обновлённый", "language": "ru", "purchase_history": "all"})
        self.assertEqual(updated.status_code, 302)
        self.assertEqual(self.post(campaign_path + "/preview", {"version": 1}).status_code, 200)
        history = self.client.get(PREFIX + campaign_path + "/previews").json()["items"]
        self.assertEqual([(row["segment_version"], row["criteria"]["purchase_history"]) for row in history],
                         [(3, "all"), (1, "none")])
        self.assertContains(self.client.get(office + f"?campaign={campaign['id']}"), "Без доставленных заказов")

    def campaign_for_inbox(self, name="Новинки", channel="in_app", planned_at=None):
        self.client.force_login(self.marketer)
        segment = self.post("/segments", {"name": "Розница", "language": "all"}).json()
        campaign = self.post("/campaigns", {"name": name, "channel": channel, "segment_id": segment["id"],
                                             "message": "Откройте новый каталог", "planned_at": planned_at or ""})
        self.assertEqual(campaign.status_code, 201, campaign.content)
        return f"/campaigns/{campaign.json()['id']}"

    def test_launch_rechecks_consent_and_shared_inbox_only_allows_owner_to_read(self):
        campaign = self.campaign_for_inbox()
        self.assertEqual(self.post(campaign + "/preview", {"version": 1}).json()["audience_count"], 2)
        self.assertEqual(self.profile(self.kyrgyz, "ky", False, 2).status_code, 200)
        self.client.force_login(self.marketer)
        launch = self.post(campaign + "/launch", {"version": 1, "segment_version": 1})
        self.assertEqual(launch.status_code, 200, launch.content)
        self.assertEqual(launch.json()["status"], "launched")
        self.assertEqual(launch.json()["report"]["delivered_count"], 1)
        self.assertEqual(self.post(campaign + "/launch", {"version": 1, "segment_version": 1}).json(), launch.json())
        self.assertEqual(self.post(campaign, {"version": 1}).status_code, 409)

        self.client.force_login(self.russian)
        inbox = "/api/v1/notifications"
        result = self.client.get(inbox, {"limit": 1}).json()
        message, = result["items"]
        self.assertEqual((message["event"], message["message"], message["order_id"], message["read"]),
                         ("marketing", "Откройте новый каталог", None, False))
        self.assertEqual(self.client.get(inbox, {"offset": result["next_offset"], "limit": 1})
                         .json()["items"][0]["event"], "accept")
        self.assertContains(self.client.get("/account/"), "Откройте новый каталог")
        self.client.force_login(self.kyrgyz)
        self.assertNotContains(self.client.get("/account/"), "Откройте новый каталог")
        read_url = f"{inbox}/{message['id']}/read"
        self.assertEqual(self.client.post(read_url, {}, content_type="application/json").status_code, 404)
        self.client.force_login(self.russian)
        marked = self.client.post("/account/", {"flow": "notification_read", "event_id": message["id"]})
        target = f"notification-{message['id']}"
        self.assertRedirects(marked, f"/account/#{target}")
        self.assertContains(self.client.get("/account/"), f'<li id="{target}" tabindex="-1"')
        self.assertTrue(self.client.get(inbox).json()["items"][0]["read"])
        self.assertEqual(self.client.post(read_url, {}, content_type="application/json").status_code, 200)

    def test_frequency_is_global_for_in_app_campaigns_and_resets_after_24_hours(self):
        campaign = self.campaign_for_inbox()
        campaign_id = campaign.split("/")[-1]
        first = self.client.post(f"/office/marketing/?campaign={campaign_id}",
                                 {"action": "launch", "target": campaign_id, "version": 1, "segment_version": 1})
        self.assertEqual(first.status_code, 302, first.content)
        self.assertContains(self.client.get(first.url), "Доставлено: 2")
        second = self.campaign_for_inbox("Скидки")
        limited = self.post(second + "/launch", {"version": 1, "segment_version": 1}).json()["report"]
        self.assertEqual((limited["delivered_count"], limited["frequency_skipped_count"]), (0, 2))
        later = self.campaign_for_inbox("Новая подборка")
        with patch("commerce.marketing.timezone.now", return_value=timezone.now() + timedelta(hours=24)):
            result = self.post(later + "/launch", {"version": 1, "segment_version": 1})
        self.assertEqual(result.json()["report"]["delivered_count"], 2)

    def test_launch_checks_permission_versions_channel_and_future_time(self):
        campaign = self.campaign_for_inbox()
        plan_editor = get_user_model().objects.create_user("editor", is_staff=True)
        plan_editor.user_permissions.add(Permission.objects.get(codename="manage_marketing_plans"))
        self.client.force_login(plan_editor)
        self.assertEqual(self.post(campaign + "/launch", {"version": 1, "segment_version": 1}).status_code, 403)
        self.client.force_login(self.marketer)
        for payload in ({"version": 2, "segment_version": 1}, {"version": 1, "segment_version": 2}):
            self.assertEqual(self.post(campaign + "/launch", payload).status_code, 409)
        sms = self.campaign_for_inbox(channel="sms")
        future = self.campaign_for_inbox(planned_at=(timezone.now() + timedelta(days=1)).isoformat())
        for draft in (sms, future):
            self.assertEqual(self.post(draft + "/launch", {"version": 1, "segment_version": 1}).status_code, 409)


    def push_device(self, user, installation_id):
        from commerce.access import new_session

        authorization = "Bearer " + new_session(user)["token"]
        response = self.client.post("/api/v1/me/push-device", {"fid": installation_id},
                                    content_type="application/json", HTTP_AUTHORIZATION=authorization)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {"registered": True})
        return authorization

    def test_push_campaign_queues_once_and_checks_consent_again_before_firebase(self):
        from commerce import push

        self.push_device(self.russian, "ru-demo-device-token")
        self.push_device(self.kyrgyz, "ky-demo-device-token")
        campaign = self.campaign_for_inbox(channel="push")
        data = {"version": 1, "segment_version": 1}
        with patch("commerce.push.send_firebase") as send:
            launched = self.post(campaign + "/launch", data)
            self.assertEqual(launched.status_code, 200, launched.content)
            self.assertEqual(launched.json()["report"]["push_queued_count"], 2)
            self.assertEqual(self.post(campaign + "/launch", data).json(), launched.json())
            send.assert_not_called()
            self.assertEqual(self.profile(self.kyrgyz, "ky", False, 2).status_code, 200)
            self.assertEqual(push.deliver_pending(), {"sent": 1, "skipped": 1, "retry": 0, "failed": 0})
            self.assertEqual(push.deliver_pending(), {"sent": 0, "skipped": 0, "retry": 0, "failed": 0})
            send.assert_called_once_with("ru-demo-device-token", "ru")
        self.client.force_login(self.russian)
        self.assertContains(self.client.get("/account/"), "Откройте новый каталог")

    def test_push_device_requires_retail_bearer_and_logout_revokes_pending_delivery(self):
        from commerce import push
        from commerce.access import new_session

        url = "/api/v1/me/push-device"
        self.client.force_login(self.russian)
        self.assertEqual(self.client.post(url, {"fid": "demo-device-token"},
                                          content_type="application/json").status_code, 401)
        partner_bearer = "Bearer " + new_session(self.partner)["token"]
        self.assertEqual(self.client.post(url, {"fid": "demo-device-token"}, content_type="application/json",
                                          HTTP_AUTHORIZATION=partner_bearer).status_code, 403)
        bearer = self.push_device(self.russian, "demo-device-token")
        self.assertEqual(self.client.post(url, {"fid": "rotated-device-token"}, content_type="application/json",
                                          HTTP_AUTHORIZATION=bearer).json(), {"registered": True})
        campaign = self.campaign_for_inbox(channel="push")
        report = self.post(campaign + "/launch", {"version": 1, "segment_version": 1}).json()["report"]
        self.assertEqual(report["push_queued_count"], 1)
        self.assertEqual(self.client.post("/api/v1/auth/logout", {}, content_type="application/json",
                                          HTTP_AUTHORIZATION=bearer).status_code, 200)
        with patch("commerce.push.send_firebase") as send:
            self.assertEqual(push.deliver_pending()["skipped"], 1)
            send.assert_not_called()

    def test_push_worker_retries_transient_failure_and_drops_invalid_installation(self):
        from commerce import push

        self.push_device(self.russian, "demo-device-token")
        campaign = self.campaign_for_inbox(channel="push")
        report = self.post(campaign + "/launch", {"version": 1, "segment_version": 1}).json()["report"]
        self.assertEqual(report["push_queued_count"], 1)
        with patch("commerce.push.send_firebase", side_effect=push.RetryablePush):
            self.assertEqual(push.deliver_pending()["retry"], 1)
            self.assertEqual(push.deliver_pending()["retry"], 0)
        with patch("commerce.push.timezone.now", return_value=timezone.now() + timedelta(minutes=16)):
            with patch("commerce.push.send_firebase", side_effect=push.UnregisteredPush):
                self.assertEqual(push.deliver_pending()["failed"], 1)
        self.assertEqual(self.client.get(PREFIX + campaign + "/push-report").json(),
                         {"queued": 0, "sent": 0, "skipped": 0, "failed": 1})


    def test_firebase_message_targets_installation_and_opens_inbox(self):
        from commerce import push
        from firebase_admin import messaging

        with patch("firebase_admin.get_app", return_value=object()), patch.object(messaging, "send") as send:
            push.send_firebase("demo-installation-id", "ky")
        message = send.call_args.args[0]
        self.assertEqual(message.fid, "demo-installation-id")
        self.assertIsNone(message.token)
        self.assertEqual(message.data, {"screen": "inbox"})
        self.assertIn("жаңы сунуш", message.notification.body)


    def run_schedule(self, now):
        from io import StringIO

        from django.core.management import call_command

        output = StringIO()
        with patch("commerce.marketing.timezone.now", return_value=now):
            call_command("launch_due_campaigns", stdout=output)
        return output.getvalue().strip()

    def test_scheduled_push_uses_current_consent_and_runs_only_once(self):
        now = timezone.now()
        self.push_device(self.russian, "ru-schedule-device")
        self.push_device(self.kyrgyz, "ky-schedule-device")
        planned = self.campaign_for_inbox(channel="push", planned_at=(now + timedelta(minutes=5)).isoformat())
        self.campaign_for_inbox(name="Без подтверждения", planned_at=(now + timedelta(minutes=1)).isoformat())
        data = {"version": 1, "segment_version": 1}
        response = self.post(planned + "/schedule", data)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()["status"], response.json()["version"]), ("scheduled", 2))
        self.assertIn("launched=0", self.run_schedule(now))
        self.assertEqual(self.profile(self.kyrgyz, "ky", False, 2).status_code, 200)
        self.assertIn("launched=1", self.run_schedule(now + timedelta(minutes=5)))
        self.assertIn("launched=0", self.run_schedule(now + timedelta(minutes=6)))
        self.client.force_login(self.marketer)
        campaigns = self.client.get(PREFIX + "/campaigns").json()["items"]
        campaign = next(row for row in campaigns if row["id"] == planned.split("/")[-1])
        self.assertEqual(campaign["report"]["launch_mode"], "scheduled")
        self.assertEqual(campaign["report"]["push_queued_count"], 1)
        self.assertEqual(campaign["report"]["delivered_count"], 1)
        self.assertEqual(next(row for row in campaigns if row["name"] == "Без подтверждения")["status"], "draft")

    def test_schedule_can_be_cancelled_and_blocks_when_audience_changes(self):
        now = timezone.now()
        future = (now + timedelta(minutes=6)).isoformat()
        path = self.campaign_for_inbox(planned_at=future)
        campaign_id = path.split("/")[-1]
        office = f"/office/marketing/?campaign={campaign_id}"
        response = self.client.post(office, {"action": "schedule", "target": campaign_id,
                                             "version": 1, "segment_version": 1})
        self.assertEqual(response.status_code, 302, response.content)
        self.assertContains(self.client.get(office), "Запланирована")
        self.assertEqual(self.post(path, {"version": 2}).status_code, 409)
        restored = self.post(path + "/cancel-schedule", {"version": 2})
        self.assertEqual((restored.json()["status"], restored.json()["version"]), ("draft", 3))
        self.assertIn("launched=0", self.run_schedule(now + timedelta(minutes=7)))
        self.assertEqual(self.post(path + "/schedule", {"version": 3, "segment_version": 1}).status_code, 200)
        segment = self.client.get(PREFIX + "/segments").json()["items"][0]["id"]
        self.assertEqual(self.post(f"/segments/{segment}", {"name": "Изменён", "language": "ky", "version": 1}).status_code, 200)
        self.assertIn("blocked=1", self.run_schedule(now + timedelta(minutes=7)))
        campaign = self.client.get(PREFIX + "/campaigns").json()["items"][0]
        self.assertEqual(campaign["status"], "schedule_blocked")
        self.assertEqual(campaign["schedule_error"], "segment_changed")
        self.assertIn("blocked=0", self.run_schedule(now + timedelta(minutes=8)))

    def test_schedule_requires_launch_permission_and_checks_it_at_execution(self):
        now = timezone.now()
        path = self.campaign_for_inbox(planned_at=(now + timedelta(minutes=5)).isoformat())
        operator = get_user_model().objects.create_user("scheduler", is_staff=True)
        operator.user_permissions.add(Permission.objects.get(codename="manage_marketing_plans"))
        self.client.force_login(operator)
        data = {"version": 1, "segment_version": 1}
        self.assertEqual(self.post(path + "/schedule", data).status_code, 403)
        permission = Permission.objects.get(codename="launch_campaign")
        operator.user_permissions.add(permission)
        self.assertEqual(self.post(path + "/schedule", data).status_code, 200)
        operator.user_permissions.remove(permission)
        self.assertIn("blocked=1", self.run_schedule(now + timedelta(minutes=6)))
        campaign = self.client.get(PREFIX + "/campaigns").json()["items"][0]
        self.assertEqual(campaign["schedule_error"], "permission_revoked")
