from datetime import timedelta

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from commerce.models import Order, Outbox, Product


API = "/api/v1"


class ConfiguredPricingTests(TestCase):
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
