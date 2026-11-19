from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.models import Delivery, Order, OrderLine, Product, StaffProfile
from commerce.sales import audit


API = "/api/v1"


class OperationsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.buyer = users.objects.create_user("b")
        cls.other = users.objects.create_user("o")
        cls.manager = users.objects.create_user("m")
        cls.courier = users.objects.create_user("c")
        cls.warehouse = users.objects.create_user("w")
        cls.quality = users.objects.create_user("q")
        for user, role in [(cls.manager, "manager"), (cls.courier, "courier"),
                           (cls.warehouse, "warehouse"), (cls.quality, "quality")]:
            StaffProfile.objects.create(user=user, role=role)
        cls.product = Product.objects.create(external_id="stock", sku="MANTI", name="Манты", category="Готовое",
                                            unit="уп", retail_price_minor=15000, available=15, stock_version=4)
        cls.order = Order.objects.create(user=cls.buyer, status="in_progress", total_minor=60000,
                                         contact="+996555010000", address="Тестовый адрес", payment_status="paid",
                                         payment_method="cash_on_delivery", idempotency_key="test-order",
                                         request_hash="hash", exchange_status="acknowledged")
        OrderLine.objects.create(order=cls.order, product=cls.product, sku="MANTI", name="Манты",
                                 unit="уп", unit_price_minor=15000, quantity=4)

    def post(self, path, data, **headers):
        return self.client.post(API + path, data, content_type="application/json", **headers)

    def test_failed_delivery_warehouse_receipt_and_quality_are_distinct(self):
        delivery = Delivery.objects.create(order=self.order, assignee=self.courier, status="in_transit")
        self.client.force_login(self.courier)
        result = self.post(f"/deliveries/{delivery.pk}/actions", {"action":"fail","version":1,"reason":"Клиент отсутствует"})
        self.assertEqual(result.status_code, 200, result.content)
        self.client.force_login(self.warehouse)
        listing = self.client.get(API + "/warehouse-returns")
        self.assertEqual(listing.status_code, 200, listing.content)
        task = listing.json()["items"][0]
        self.assertEqual(task["expected_lines"], {"MANTI":4})
        url = "/warehouse-returns/" + task["id"]
        body = {"version":1,"actual_lines":[{"sku":"MANTI","quantity":3}],"reason":"Одна упаковка повреждена"}
        response = self.post(url + "/receive", body)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["status"], "received")
        self.assertEqual(self.post(url + "/receive", body).status_code, 409)
        inspection = {"version":2,"decision":"quarantine","reason":"Повреждение упаковки"}
        self.assertEqual(self.post(url + "/quality", inspection).status_code, 403)
        self.client.force_login(self.quality)
        assessed = self.post(url + "/quality", inspection)
        self.assertEqual(assessed.status_code, 200, assessed.content)
        self.assertEqual(assessed.json()["status"], "assessed")
        self.product.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.product.available, 15)
        self.assertEqual(self.order.status, "exception")
        self.assertEqual(self.order.payment_status, "paid")

    def test_claim_resolution_records_reason_and_releases_rejected_quantity(self):
        Delivery.objects.create(order=self.order, assignee=self.courier, status="delivered")
        self.client.force_login(self.buyer)
        fields = {"order_id":str(self.order.pk), "sku":"MANTI", "quantity":4, "reason":"Нарушена упаковка"}
        opened = self.post("/claims", fields, HTTP_IDEMPOTENCY_KEY="first-claim")
        self.assertEqual(opened.status_code, 201, opened.content)
        url = "/claims/" + opened.json()["id"]
        decision = {"version":1,"action":"reject","reason":"Факты проверены"}
        self.assertEqual(self.post(url + "/decision", decision).status_code, 403)
        self.client.force_login(self.manager)
        result = self.post(url + "/decision", decision)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["status"], "rejected")
        self.assertEqual(result.json()["history"][0]["reason"], "Факты проверены")
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(API + url).status_code, 404)
        self.client.force_login(self.buyer)
        self.assertEqual(self.post("/claims", fields, HTTP_IDEMPOTENCY_KEY="new-claim").status_code, 201)

    def test_paid_cancellation_is_a_request_not_a_refund(self):
        self.client.force_login(self.buyer)
        route = f"/orders/{self.order.pk}/cancel"
        data = {"version":1,"reason":"Изменился адрес"}
        result = self.post(route, data, HTTP_IDEMPOTENCY_KEY="first")
        self.assertEqual(result.status_code, 202, result.content)
        self.assertEqual(result.json()["status"], "pending_review")
        self.assertEqual(self.post(route, data, HTTP_IDEMPOTENCY_KEY="first").json()["id"], result.json()["id"])
        self.order.refresh_from_db()
        self.assertEqual((self.order.status, self.order.payment_status, self.order.exchange_status),
                         ("in_progress","paid","acknowledged"))
        self.assertTrue(self.order.lines.get().held)

    def test_notifications_hide_other_orders_and_mark_read_per_customer(self):
        audit(self.order, self.manager, "confirm", "accepted", "confirmed", "Внутренняя заметка")
        audit(self.order, self.manager, "delivery_assign", "", "assigned", "Не показывать")
        self.client.force_login(self.buyer)
        response = self.client.get(API + "/notifications")
        self.assertEqual(response.status_code, 200, response.content)
        items = response.json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["event"], "confirm")
        self.assertFalse(items[0]["read"])
        self.assertNotIn("reason", items[0])
        endpoint = f"/notifications/{items[0]['id']}/read"
        for _ in range(2):
            self.assertEqual(self.post(endpoint, {}).status_code, 200)
        self.assertTrue(self.client.get(API + "/notifications").json()["items"][0]["read"])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(API + "/notifications").json()["items"], [])
        self.assertEqual(self.post(endpoint, {}).status_code, 404)
