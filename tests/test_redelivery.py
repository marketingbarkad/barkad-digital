from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from commerce.models import Delivery, Order, OrderLine, Picking, Product, StaffProfile, WarehouseReturn


class RedeliveryTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.users = {}
        for key, role in (("logist", "logist"), ("courier", "courier"), ("next", "courier"),
                          ("warehouse", "warehouse"), ("quality", "quality")):
            user = users.objects.create_user(key)
            StaffProfile.objects.create(user=user, role=role)
            self.users[key] = user
        self.buyer = users.objects.create_user("buyer")
        product = Product.objects.create(external_id="p", sku="P", name="Демо", category="Хлеб",
                                         unit="уп.", retail_price_minor=300, available=10)
        self.order = Order.objects.create(user=self.buyer, address="Бишкек", contact="+996555010101",
                                          total_minor=600, payment_method="cash_on_delivery",
                                          status="in_progress", exchange_status="acknowledged",
                                          idempotency_key="order", request_hash="hash")
        OrderLine.objects.create(order=self.order, product=product, sku="P", name=product.name,
                                 unit=product.unit, unit_price_minor=300, quantity=2)
        Picking.objects.create(order=self.order, status="handed_off")
        self.first = Delivery.objects.create(order=self.order, assignee=self.users["courier"], status="in_transit")
        failed = self.post("courier", f"/deliveries/{self.first.pk}/actions",
                           {"version": 1, "action": "fail", "reason": "Покупателя не было"})
        self.assertEqual(failed.status_code, 200)
        self.returned = WarehouseReturn.objects.get(delivery=self.first)
        self.path = f"/deliveries/{self.first.pk}/retry"
        now = timezone.now()
        self.retry = {"version": 2, "assignee_id": self.users["next"].pk, "reason": "Согласован новый интервал",
                      "starts_at": (now + timedelta(hours=2)).isoformat(),
                      "ends_at": (now + timedelta(hours=3)).isoformat()}

    def post(self, user, path, data):
        self.client.force_login(self.users[user])
        return self.client.post("/api/v1" + path, data, content_type="application/json")

    def receive(self, quantity):
        base = f"/warehouse-returns/{self.returned.pk}"
        received = self.post("warehouse", base + "/receive", {
            "version": 1, "actual_lines": [{"sku": "P", "quantity": quantity, "condition": "intact"}], "reason": "Проверено на складе",
        })
        self.assertEqual(received.status_code, 200, received.content)
        return self.post("quality", base + "/quality", {
            "version": 2, "decision": "redelivery", "reason": "Упаковка цела",
        })

    def test_retry_creates_separate_attempt_after_return_and_keeps_old_history(self):
        Picking.objects.filter(order=self.order).update(lots={"P": [{"code": "OLD", "quantity": 2}]})
        self.assertEqual(self.post("logist", self.path, self.retry).status_code, 409)
        approved = self.receive(2)
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertEqual(self.post("courier", self.path, self.retry).status_code, 403)
        self.client.force_login(self.users["logist"])
        self.assertContains(self.client.get("/office/deliveries/"), "Назначить повторную доставку")
        with override_settings(BARKAD_DEMO=False, SECURE_SSL_REDIRECT=False):
            self.assertEqual(self.post("logist", self.path, self.retry).status_code, 409)
        created = self.post("logist", self.path, self.retry)
        self.assertEqual(created.status_code, 201, created.content)
        second = created.json()
        self.assertEqual(second["attempt"], 2)
        self.assertNotEqual(second["id"], str(self.first.pk))
        self.assertEqual(self.post("logist", self.path, self.retry).status_code, 409)
        self.assertEqual(WarehouseReturn.objects.get(pk=self.returned.pk).decision, "redelivery")
        self.assertEqual(Delivery.objects.get(pk=self.first.pk).status, "failed")
        picking = Picking.objects.get(order=self.order)
        self.assertEqual((picking.status, picking.lots), ("pending", {}))
        self.assertEqual(self.post("next", f"/deliveries/{second['id']}/actions", {"version": 1, "action": "collect"}).status_code, 409)
        self.client.force_login(self.users["courier"])
        self.assertEqual(self.client.get("/api/v1/my/deliveries").json()["items"], [])
        self.client.force_login(self.users["logist"])
        rows = {row["attempt"]: row for row in self.client.get("/api/v1/office/deliveries").json()["items"]}
        self.assertIsNotNone(rows[1]["finished_at"])
        self.assertIsNone(rows[2]["finished_at"])
        self.assertEqual(rows[2]["timing"], "pending")
        self.order.refresh_from_db()
        self.assertEqual([self.order.status, self.order.payment_status, self.order.total_minor],
                         ["confirmed", "unpaid", 600])

    def test_short_return_cannot_be_reused_for_the_full_order(self):
        rejected = self.receive(1)
        self.assertEqual(rejected.status_code, 409, rejected.content)
        self.assertEqual(self.post("logist", self.path, self.retry).status_code, 409)
        self.assertEqual(Delivery.objects.filter(order=self.order).count(), 1)
