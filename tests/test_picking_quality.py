from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.models import Delivery, Order, OrderLine, Picking, Product, StaffProfile


from .test_shipping import receive_full_handoff


class PickingQualityTests(TestCase):
    office = "/office/picking/"
    preparation = {"packaging_intact": True, "label_readable": True}
    inspection = {**preparation, "items_match": True, "quantity_verified": True}

    def setUp(self):
        users = get_user_model().objects
        self.picker = users.create_user("packer")
        self.controller = users.create_user("controller")
        self.courier = users.create_user("courier")
        for user, role in ((self.picker, "warehouse"), (self.controller, "quality"), (self.courier, "courier")):
            StaffProfile.objects.create(user=user, role=role)
        self.order = Order.objects.create(user=users.create_user("buyer"), idempotency_key="quality",
                                          request_hash="hash", total_minor=100, status="confirmed")
        product = Product.objects.create(external_id="quality", sku="Q", name="Манты", retail_price_minor=50)
        OrderLine.objects.create(order=self.order, product=product, sku="Q", name="Манты",
                                 quantity=2, unit="шт", unit_price_minor=50)
        self.task = Picking.objects.create(order=self.order, status="working", assignee=self.picker, quality_required=True)
        self.delivery = Delivery.objects.create(order=self.order, assignee=self.courier)
        self.api = f"/api/v1/picking-tasks/{self.order.pk}"
        self.client.force_login(self.picker)

    def submit(self, version, quantity=2, **fields):
        return self.client.post(self.api + "/actions", {
            "action": "submit", "version": version, "actual_lines": [{"sku": "Q", "quantity": quantity}], **fields,
        }, content_type="application/json")

    def collect(self):
        self.client.force_login(self.courier)
        return self.client.post(f"/api/v1/deliveries/{self.delivery.pk}/actions", {
            "version": 1, "action": "collect",
        }, content_type="application/json")

    def test_shortage_and_packaging_damage_block_handoff_and_survive_reassembly(self):
        self.assertEqual(self.submit(1).status_code, 400)
        self.assertEqual(self.submit(1, packaging={**self.preparation, "packaging_intact": False}).status_code, 400)
        result = self.submit(1, 1, packaging={**self.preparation, "packaging_intact": False},
                             reason="Не хватает одной упаковки, вторая повреждена")
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["status"], "discrepancy")
        self.assertEqual(self.collect().status_code, 409)

        self.client.force_login(self.picker)
        self.assertEqual(self.client.post(self.api + "/actions", {
            "action": "reopen", "version": 2, "reason": "Партия заменена на целую",
        }, content_type="application/json").status_code, 200)
        result = self.submit(3, packaging=self.preparation)
        self.assertEqual(result.json()["status"], "quality_pending")
        self.assertContains(self.client.get(self.office, {"task": self.order.pk}),
                            "Не хватает одной упаковки, вторая повреждена")
        self.assertEqual(self.collect().status_code, 409)

        self.client.force_login(self.controller)
        detail = self.client.get(self.office, {"task": self.order.pk})
        self.assertContains(detail, "Маркировка читаема")
        self.assertContains(detail, "Количество проверено")
        response = self.client.post(self.api + "/quality", {
            "version": 4, "decision": "accept", "reason": "Проверено",
            "inspection": {**self.inspection, "label_readable": False},
        }, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        response = self.client.post(self.office, {
            "id": self.order.pk, "version": 4, "action": "inspect", "decision": "accept", "reason": "Проверено",
            **dict.fromkeys(self.inspection, "on"),
        })
        self.assertEqual(response.status_code, 302, response.content)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "ready")
        self.client.force_login(self.courier)
        receive_full_handoff(self.client, self.picker, self.delivery)
        self.assertEqual(self.delivery.status, "collected")

    def test_back_office_can_report_damage_with_full_quantity_without_separate_check(self):
        self.task.quality_required = False
        self.task.save(update_fields=["quality_required"])
        response = self.client.get(self.office, {"task": self.order.pk})
        self.assertContains(response, 'name="packaging_intact"')
        result = self.client.post(self.office, {
            "id": self.order.pk, "version": 1, "action": "submit", "sku": "Q", "quantity": 2,
            "label_readable": "yes", "packaging_intact": "no", "reason": "Повреждена упаковка",
        })
        self.assertEqual(result.status_code, 302, result.content)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "discrepancy")
        self.assertEqual(self.task.actual_lines, {"Q": 2})
        self.assertEqual(self.collect().status_code, 409)
