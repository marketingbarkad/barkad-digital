from datetime import timedelta

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from commerce.models import DeliveryWindow, Order, Product


ZONES = "/office/settings/delivery-zones/"


class DeliveryZoneTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.operator = users.objects.create_superuser("zone-operator")
        self.buyer = users.objects.create_user("buyer")
        now = timezone.now()
        self.window = DeliveryWindow.objects.create(name="Утро", channel="b2c", capacity=3, active=True,
                                                     starts_at=now + timedelta(days=1), ends_at=now + timedelta(days=2),
                                                     fee_minor=200)
        Product.objects.create(sku="P", name="Хлеб", external_id="item", category="Еда", available=10,
                               unit="шт.", retail_price_minor=800)

    def quote(self, include_window=True, **fields):
        payload = {"lines": [{"sku": "P", "quantity": 1}]} | fields
        if include_window:
            payload["delivery_window_id"] = str(self.window.pk)
        return self.client.post("/api/v1/cart/quote", payload, content_type="application/json")

    def test_zone_validates_the_address_and_preserves_previous_order(self):
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(ZONES).status_code, 403)
        self.client.force_login(self.operator)
        self.assertContains(self.client.get("/office/settings/"), ZONES)
        created = self.client.post(ZONES, {"name": "Центр Бишкека", "addresses": "Бишкек, Чуй 10\nБишкек, Чуй 12",
                                            "active": "on", "reason": "Добавлена тестовая зона"})
        self.assertEqual(created.status_code, 302, created.content)
        zone = apps.get_model("commerce", "DeliveryZone").objects.get()
        self.window.zone_id = zone.pk
        self.window.save(update_fields=("zone",))
        self.client.force_login(self.buyer)
        options = self.client.get("/api/v1/delivery/windows").json()["items"]
        self.assertEqual(options[0]["zone"]["name"], "Центр Бишкека")
        self.assertNotIn("Чуй 12", str(options))
        self.assertEqual(self.quote(address="Бишкек, Чуй 100").status_code, 409)
        quote = self.quote(address="БИШКЕК,  Чуй 10")
        self.assertEqual(quote.status_code, 200, quote.content)
        order = {"quote": quote.json()["quote"], "address": "Бишкек, Чуй 100", "contact": "+996555011777",
                 "payment_method": "cash_on_delivery"}
        path = "/api/v1/orders"
        outside = self.client.post(path, order, content_type="application/json", HTTP_IDEMPOTENCY_KEY="outside")
        self.assertEqual(outside.status_code, 409)
        accepted = self.client.post(path, order | {"address": "Бишкек,Чуй 10"}, content_type="application/json",
                                    HTTP_IDEMPOTENCY_KEY="inside")
        self.assertEqual(accepted.status_code, 201, accepted.content)

        self.client.force_login(self.operator)
        disabled = self.client.post(ZONES, {"id": str(zone.pk), "version": 1, "name": "Прежняя зона",
                                              "addresses": "Бишкек, Чуй 10", "reason": "Закрываем новые заявки"})
        self.assertEqual(disabled.status_code, 302, disabled.content)
        saved = Order.objects.get(pk=accepted.json()["id"])
        self.assertEqual(saved.pricing["delivery_window"]["zone"]["name"], "Центр Бишкека")
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get("/api/v1/delivery/windows").json()["items"], [])

    def test_optional_rollout_can_require_a_zoned_interval(self):
        self.client.force_login(self.buyer)
        self.assertEqual(self.quote(include_window=False).status_code, 200)
        with self.settings(BARKAD_REQUIRE_DELIVERY_ZONE=True):
            self.assertEqual(self.quote(include_window=False).status_code, 409)
            self.assertEqual(self.client.get("/api/v1/delivery/windows").json()["items"], [])
