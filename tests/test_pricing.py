from datetime import timedelta

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from commerce.access import new_session
from commerce.admin import PromoForm
from commerce.models import AudienceSegment, Order, Outbox, Product


API = "/api/v1"


class PricingFixture:
    def setUp(self):
        users = get_user_model()
        self.first = users.objects.create_user("first")
        self.second = users.objects.create_user("second")
        self.product = Product.objects.create(external_id="sample", sku="FOOD", name="Манты",
                                              category="Продукты", unit="уп.", retail_price_minor=12345, available=40)
        self.client.force_login(self.first)
        self.now = timezone.now()

    def post(self, path, data, **headers):
        return self.client.post(API + path, data, content_type="application/json", **headers)

    def promo(self, **overrides):
        model = apps.get_model("commerce", "PromoCode")
        return model.objects.create(**({
            "code": "DEMO10", "name": "Учебная акция", "fixed_minor": None, "rate_bps": 1000,
            "active": True, "starts_at": self.now - timedelta(hours=1), "ends_at": self.now + timedelta(hours=2),
            "max_uses": 3, "per_user_limit": 1, "budget_minor": 10000,
        } | overrides))

    def window(self, **overrides):
        model = apps.get_model("commerce", "DeliveryWindow")
        return model.objects.create(**({
            "name": "Бишкек", "channel": "b2c", "starts_at": self.now + timedelta(hours=4),
            "ends_at": self.now + timedelta(hours=6), "capacity":1, "fee_minor": 700, "active": True,
        } | overrides))

    def quote(self, **options):
        return self.post("/cart/quote", {"lines":[{"sku":"FOOD","quantity":1}]} | options)

    def checkout(self, quote, key):
        return self.post("/orders", {"quote":quote, "contact":"+996555010003", "address":"Бишкек, учебный адрес",
                                     "payment_method":"cash_on_delivery"}, HTTP_IDEMPOTENCY_KEY=key)


class ConfiguredPricingTests(PricingFixture, TestCase):
    def test_promotion_snapshot_and_limit_are_shared_by_all_checkouts(self):
        promo = self.promo()
        estimate = self.quote(promo_code="demo10").json()
        self.assertEqual(estimate["subtotal_minor"], 12345)
        self.assertEqual(estimate["discount_minor"], 1234)
        self.assertEqual(estimate["total_minor"], 11111)
        result = self.checkout(estimate["quote"], "promo")
        self.assertEqual(result.status_code, 201, result.content)
        order = Order.objects.get(pk=result.json()["id"])
        self.assertEqual(order.pricing["promo_code"], "DEMO10")
        self.assertEqual(Outbox.objects.get(order=order).payload["pricing"]["discount_minor"], 1234)
        self.assertEqual(self.checkout(estimate["quote"], "promo").status_code, 200)
        self.assertEqual(self.quote(promo_code="DEMO10").json()["code"], "promo_limit")
        promo.rate_bps = 2000
        promo.save(update_fields=("rate_bps",))
        self.assertEqual(Order.objects.get(pk=order.pk).total_minor, 11111)

    def test_slot_capacity_rechecked_after_other_customer_places_order(self):
        self.assertEqual(self.client.get(API + "/delivery/windows").status_code, 200)
        slot = self.window()
        self.assertEqual(self.client.get(API + "/delivery/windows").json()["items"][0]["remaining"], 1)
        first = self.quote(delivery_window_id=str(slot.pk)).json()
        self.assertEqual(first["delivery_fee_minor"], 700)
        self.assertEqual(first["subtotal_minor"], 12345)
        self.client.force_login(self.second)
        competitor = self.quote(delivery_window_id=str(slot.pk)).json()
        confirmed = self.checkout(competitor["quote"], "competitor")
        self.assertEqual(confirmed.status_code, 201, confirmed.content)
        self.client.force_login(self.first)
        missed = self.checkout(first["quote"], "first")
        self.assertEqual(missed.status_code, 409)
        self.assertEqual(missed.json()["code"], "delivery_full")
        self.assertEqual(self.client.get(API + "/delivery/windows").json()["items"][0]["remaining"], 0)

    def test_tariff_and_discount_changes_require_reconfirmation(self):
        slot = self.window()
        self.promo(max_uses=1)
        old = self.quote(promo_code="DEMO10", delivery_window_id=str(slot.pk)).json()
        slot.fee_minor = 800
        slot.save(update_fields=("fee_minor",))
        result = self.checkout(old["quote"], "changed")
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.json()["code"], "quote_changed")
        self.assertFalse(Order.objects.exists())


class PersonalOfferTests(PricingFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.first.username = "customer:+996555010003"
        self.first.save(update_fields=("username",))
        self.second.username = "customer:+996555010004"
        self.second.save(update_fields=("username",))
        for user in (self.first, self.second):
            self.client.force_login(user)
            self.assertEqual(self.post("/me/profile", {"version": 1, "language": "ky",
                                                        "marketing_opt_in": True}).status_code, 200)
        self.client.force_login(self.second)
        estimate = self.quote().json()
        self.assertEqual(self.checkout(estimate["quote"], "previous").status_code, 201)
        Order.objects.filter(user=self.second).update(status="delivered")
        self.client.force_login(self.first)
        self.segment = AudienceSegment.objects.create(name="До первой покупки", language="ky", purchase_history="none")

    def personal_promo(self, **overrides):
        return self.promo(code="FIRST10", name="Первая покупка", name_ky="Алгачкы сатып алуу",
                          audience_segment=self.segment, **overrides)

    def test_only_matching_buyer_sees_the_code_on_web_and_mobile(self):
        self.personal_promo()
        self.promo(code="EXPIRED10", audience_segment=self.segment, starts_at=self.now - timedelta(days=2),
                   ends_at=self.now - timedelta(days=1))
        self.promo(code="OTHER10", target_user=self.second, audience_segment=self.segment)
        self.promo(code="GENERAL10")
        self.assertContains(self.client.get("/"), "FIRST10")
        self.assertContains(self.client.get("/"), "Алгачкы сатып алуу")
        mobile = Client()
        home = API + "/content/home?channel=mobile&language=ky"
        response = mobile.get(home, HTTP_AUTHORIZATION="Bearer " + new_session(self.first)["token"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response.json()["personal_offers"], [{"code": "FIRST10", "name": "Алгачкы сатып алуу"}])
        self.assertEqual(mobile.get(home).json()["personal_offers"], [])
        self.client.force_login(self.second)
        self.assertNotContains(self.client.get("/"), "FIRST10")
        self.assertEqual(mobile.get(home, HTTP_AUTHORIZATION="Bearer " + new_session(self.second)["token"])
                         .json()["personal_offers"], [])
        self.assertEqual(self.quote(promo_code="FIRST10").json()["code"], "promo_unavailable")

    def test_checkout_rechecks_eligibility_and_preserves_accepted_order_discount(self):
        self.personal_promo()
        estimate = self.quote(promo_code="FIRST10").json()
        self.assertEqual(estimate["discount_minor"], 1234)
        self.assertEqual(self.post("/me/profile", {"version": 2, "language": "ky",
                                                    "marketing_opt_in": False}).status_code, 200)
        self.assertEqual(self.checkout(estimate["quote"], "withdrawn").json()["code"], "promo_unavailable")
        self.assertNotContains(self.client.get("/"), "FIRST10")
        self.assertEqual(self.post("/me/profile", {"version": 3, "language": "ky",
                                                    "marketing_opt_in": True}).status_code, 200)
        estimate = self.quote(promo_code="FIRST10").json()
        ordered = self.checkout(estimate["quote"], "eligible")
        self.assertEqual(ordered.status_code, 201, ordered.content)
        self.assertNotContains(self.client.get("/"), "FIRST10")
        self.segment.purchase_history = "repeat"
        self.segment.save(update_fields=("purchase_history",))
        self.assertEqual(Order.objects.get(pk=ordered.json()["id"]).pricing["discount_minor"], 1234)

    def test_back_office_promo_form_assigns_a_segment(self):
        form = PromoForm(data={"code": "FIRST10", "name": "Первая покупка", "name_ky": "Алгачкы сатып алуу",
                               "audience_segment": self.segment.pk, "rate_bps": 1000, "minimum_minor": 0,
                               "per_user_limit": 1, "active": True, "starts_at": self.now - timedelta(hours=1),
                               "ends_at": self.now + timedelta(hours=1)})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().audience_segment_id, self.segment.pk)
