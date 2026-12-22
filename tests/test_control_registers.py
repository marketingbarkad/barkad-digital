from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from commerce.models import Order, OrderLine, Picking, Product, StaffProfile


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

    @override_settings(BARKAD_1C_TOKEN="test-stock-monitor")
    def test_interrupted_exchange_and_conflicts_are_visible_without_manual_stock_updates(self):
        users = get_user_model()
        buyer = users.objects.create_user("stock-buyer")
        worker = users.objects.create_user("stock-worker")
        StaffProfile.objects.create(user=worker, role="warehouse")
        product = Product.objects.create(external_id="item", sku="ITEM", name="Товар", category="Хлеб",
                                         unit="шт", retail_price_minor=120)
        order = Order.objects.create(user=buyer, address="Демо", total_minor=600, exchange_status="acknowledged",
                                     payment_method="cash_on_delivery", idempotency_key="stock", request_hash="hash")
        held = OrderLine.objects.create(order=order, product=product, sku=product.sku, name=product.name,
                                        unit=product.unit, unit_price_minor=120, quantity=5, held=True)
        api, office = "/api/v1/office/warehouse/stock", "/office/stock/"
        integration = "/api/v1/integration/1c/stock"
        snapshot = {"external_id": "item", "version": 1, "available": 3}
        headers = {"content_type": "application/json", "HTTP_AUTHORIZATION": "Bearer test-stock-monitor"}
        self.assertEqual(self.client.post(integration, snapshot, **headers).status_code, 200)
        product.refresh_from_db()
        self.client.force_login(worker)
        self.assertEqual(self.client.post(office, {"available": 500}).status_code, 405)
        self.assertEqual(self.client.post(integration, snapshot | {"available": 500},
                                          content_type="application/json").status_code, 401)
        self.assertEqual(self.client.post(integration, snapshot | {"available": 10}, **headers).status_code, 409)
        with patch("commerce.stock_monitor.timezone.now", return_value=product.stock_at + timedelta(minutes=60)):
            self.assertEqual(self.client.get(api).json()["items"][0]["freshness"], "fresh")
        with patch("commerce.stock_monitor.timezone.now", return_value=product.stock_at + timedelta(minutes=61)):
            result = self.client.get(api, {"freshness": "stale", "problem": "exchange_conflict"}).json()
            self.assertEqual(result["last_applied_at"], product.stock_at.isoformat())
            row, = result["items"]
            self.assertEqual((row["freshness"], row["estimated_free"], row["reserve_shortfall"]), ("stale", 0, 2))
            self.assertTrue(row["exchange_conflict"])
            page = self.client.get(office, {"problem": "reserve_shortfall"})
            self.assertContains(page, "Резерв превышает снимок на 2")
            self.assertContains(page, "Конфликт версии снимка")
            self.assertContains(page, "Последнее принятое обновление из 1С")
            self.assertContains(page, "Просрочено")
        product.refresh_from_db()
        self.assertEqual((product.available, product.stock_version), (3, 1))
        self.assertEqual(self.client.get(api, {"problem": "unrecognized"}).status_code, 400)
        next_snapshot = snapshot | {"version": 2, "available": 8, "reflected_order_ids": [str(order.pk)]}
        self.assertEqual(self.client.post(integration, next_snapshot, **headers).status_code, 200)
        row, = self.client.get(api).json()["items"]
        self.assertFalse(row["exchange_conflict"])
        self.assertEqual((row["reserve_shortfall"], row["estimated_free"]), (0, 8))
        self.assertEqual(self.client.get(api, {"problem": "reserve_shortfall"}).json()["items"], [])
        held.refresh_from_db()
        self.assertFalse(held.held)

    def test_stock_office_counts_only_picking_tasks_visible_to_the_worker(self):
        users = get_user_model()
        buyer = users.objects.create_user("buyer-tasks")
        worker = users.objects.create_user("worker-tasks")
        coworker = users.objects.create_user("coworker-tasks")
        director = users.objects.create_user("director-tasks")
        for user, role in ((worker, "warehouse"), (coworker, "warehouse"), (director, "director")):
            StaffProfile.objects.create(user=user, role=role)
        for index, (status, assignee) in enumerate((("pending", None), ("quality_pending", worker),
                                                    ("discrepancy", coworker), ("discrepancy", worker),
                                                    ("ready", worker), ("handed_off", worker), ("cancelled", worker))):
            order = Order.objects.create(user=buyer, total_minor=100, payment_method="cash_on_delivery",
                                         idempotency_key=str(index), request_hash="hash")
            Picking.objects.create(order=order, status=status, assignee=assignee)
        self.client.force_login(worker)
        page = self.client.get("/office/stock/", {"q": "Несуществующий товар"})
        self.assertEqual(page.context["picking_counts"], {"pending": 1, "working": 0, "quality_pending": 1,
                                                          "discrepancy": 1, "ready": 1})
        self.assertContains(page, "Расхождение")
        self.assertContains(page, 'href="/office/picking/?status=discrepancy"')
        queue = self.client.get("/office/picking/", {"status": "discrepancy"})
        self.assertEqual([row.assignee for row in queue.context["items"]], [worker])

        self.client.force_login(director)
        page = self.client.get("/office/stock/")
        self.assertEqual(page.context["picking_counts"]["discrepancy"], 2)
        self.assertContains(page, 'href="/office/picking/?status=discrepancy"')
        self.assertContains(page, '<a href="/office/shipping/">Готовые к отгрузке</a>', html=True)
        self.assertContains(page, '<a href="/office/returns/">Возвраты на склад</a>', html=True)
        queue = self.client.get("/office/picking/", {"status": "discrepancy"})
        self.assertEqual({row.assignee for row in queue.context["items"]}, {worker, coworker})
        self.assertFalse(queue.context["can_work"])
        task = queue.context["items"][0]
        self.assertEqual(self.client.post("/office/picking/", {
            "id": task.order_id, "version": task.version, "action": "start",
        }).status_code, 403)
        self.assertEqual(self.client.get("/office/shipping/").status_code, 200)
        self.assertEqual(self.client.get("/office/returns/").status_code, 200)
