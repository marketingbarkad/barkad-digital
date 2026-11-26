from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.models import Order, OrderLine, Picking, Product, StaffProfile


class DispatchWebTests(TestCase):
    def test_routes_and_supervised_picking_have_role_scoped_workspaces(self):
        for role, open_url, label in [("logist", "/office/delivery-plans/", "Маршруты"),
                                      ("warehouse", "/office/picking/", "Комплектация"),
                                      ("quality", "/office/picking/", "Проверка качества")]:
            user = get_user_model().objects.create_user(role)
            StaffProfile.objects.create(user=user, role=role)
            self.client.force_login(user)
            self.assertContains(self.client.get(open_url), label)
            other_url = "/office/picking/" if role == "logist" else "/office/delivery-plans/"
            self.assertEqual(self.client.get(other_url).status_code, 403)

    def test_picking_filters_counts_and_details_follow_warehouse_access(self):
        users = get_user_model().objects
        picker, other, controller, buyer = [users.create_user(name) for name in
                                            ("picker", "other", "controller", "buyer")]
        for user, role in ((picker, "warehouse"), (other, "warehouse"), (controller, "quality")):
            StaffProfile.objects.create(user=user, role=role)

        def task(key, status, assignee, quantity=1):
            order = Order.objects.create(user=buyer, idempotency_key=key, request_hash="hash",
                                         total_minor=100, status="confirmed")
            product = Product.objects.create(external_id=key, sku=key, name=key, retail_price_minor=100)
            OrderLine.objects.create(order=order, product=product, sku=key, name=key,
                                     quantity=quantity, unit="шт", unit_price_minor=100)
            return Picking.objects.create(order=order, status=status, assignee=assignee)

        own = task("VISIBLE-WORK", "working", picker, quantity=2)
        queued = task("VISIBLE-QUEUE", "pending", None)
        hidden = task("PRIVATE-WORK", "working", other)
        inspected = task("QUALITY-ONLY", "quality_pending", other)
        path = "/office/picking/"
        self.client.force_login(picker)
        result = self.client.get(path, {"status": "working", "task": own.order_id})
        self.assertContains(result, 'aria-label="Очередь комплектации"')
        self.assertContains(result, "VISIBLE-WORK")
        self.assertNotContains(result, queued.order_id)
        self.assertNotContains(result, hidden.order_id)
        self.assertEqual({card["code"]: card["count"] for card in result.context["metrics"]},
                         {"pending": 1, "working": 1, "quality_pending": 0,
                          "discrepancy": 0, "ready": 0, "handed_off": 0})
        self.assertEqual(self.client.get(path, {"task": hidden.order_id}).status_code, 404)
        self.assertEqual(self.client.get(path, {"status": "unknown"}).status_code, 400)
        page = self.client.get(path, {"channel": "b2c", "limit": 1})
        self.assertContains(page, 'channel=b2c&amp;limit=1&amp;offset=1')
        result = self.client.post(path + "?status=working", {
            "id": own.order_id, "version": own.version, "action": "submit",
            "sku": "VISIBLE-WORK", "quantity": 2,
        })
        self.assertRedirects(result, path + "?status=working")
        own.refresh_from_db()
        self.assertEqual(own.status, "ready")
        self.client.force_login(controller)
        result = self.client.get(path)
        self.assertContains(result, inspected.order_id)
        self.assertNotContains(result, own.order_id)
        self.assertNotContains(result, 'value="working"')
