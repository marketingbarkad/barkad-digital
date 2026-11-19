from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from commerce.models import Order, OrderLine, Product, StaffProfile


class StockMonitorTests(TestCase):
    def test_readonly_projection_reports_freshness_and_local_holds(self):
        user_model = get_user_model()
        buyer = user_model.objects.create_user("buyer")
        worker = user_model.objects.create_user("warehouse")
        StaffProfile.objects.create(user=worker, role="warehouse")
        fresh = Product.objects.create(external_id="fresh", sku="FRESH", name="Свежая партия", category="Хлеб",
                                       unit="шт", retail_price_minor=120, available=12, stock_version=2,
                                       stock_at=timezone.now())
        Product.objects.create(external_id="old", sku="OLD", name="Прошлая партия", category="Хлеб",
                               unit="шт", retail_price_minor=120, available=10, stock_version=1,
                               stock_at=timezone.now() - timedelta(days=1))
        Product.objects.create(external_id="missing", sku="NEW", name="Новый товар", category="Хлеб",
                               unit="шт", retail_price_minor=120)
        order = Order.objects.create(user=buyer, address="Демо", contact="", total_minor=600,
                                     payment_method="cash_on_delivery", idempotency_key="one", request_hash="hash")
        line = {"order": order, "product": fresh, "sku": fresh.sku, "name": fresh.name, "unit": fresh.unit,
                "unit_price_minor": 120}
        OrderLine.objects.create(**line, quantity=3, held=True)
        OrderLine.objects.create(**line, quantity=2, held=False)

        path = "/api/v1/office/warehouse/stock"
        self.client.force_login(buyer)
        self.assertEqual(self.client.get(path).status_code, 403)
        self.client.force_login(worker)
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.content)
        rows = {row["sku"]: row for row in response.json()["items"]}
        self.assertEqual([rows[sku]["freshness"] for sku in ("FRESH", "OLD", "NEW")],
                         ["fresh", "stale", "unknown"])
        self.assertEqual({key: rows["FRESH"][key] for key in ("source_available", "local_holds", "estimated_free")},
                         {"source_available": 12, "local_holds": 3, "estimated_free": 9})
        self.assertIsNone(rows["NEW"]["estimated_free"])
        filtered = self.client.get(path, {"freshness": "stale", "q": "прошлая"}).json()["items"]
        self.assertEqual([row["sku"] for row in filtered], ["OLD"])
        self.assertEqual(self.client.get(path, {"freshness": "invalid"}).status_code, 400)
        self.assertEqual(self.client.post(path, {"available": 100}).status_code, 405)
        self.assertContains(self.client.get("/office/stock/"), "Просрочено")
        self.assertContains(self.client.get("/office/"), "/office/stock/")
