from decimal import Decimal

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

    def test_back_office_records_two_lots_and_keeps_the_handoff_snapshot(self):
        self.assertContains(self.client.get(self.office, {"task": self.order.pk}), "Партии товара")
        payload = {
            "id": self.order.pk, "version": 1, "action": "submit", "sku": "Q", "quantity": 2,
            "label_readable": "yes", "packaging_intact": "yes",
        }
        self.task.warehouse = "Холодильная зона"
        self.task.save(update_fields=["warehouse"])
        url = f"{self.office}?task={self.order.pk}&zone=Холодильная+зона&status=working"
        values = payload | {"lot_details": "LOT:A: 1 | 2027-02-29\nLOT-B: 1", "reason": "Сверено на складе"}
        invalid = self.client.post(url, values)
        self.assertContains(invalid, "срок годности", status_code=400)
        self.assertContains(invalid, 'id="picking-detail"', status_code=400)
        self.assertContains(invalid, 'name="quantity" min="0" max="2" value="2"', status_code=400)
        self.assertContains(invalid, "LOT:A: 1 | 2027-02-29\nLOT-B: 1", status_code=400)
        self.assertContains(invalid, '<option value="yes" selected>Да</option>', count=2, html=True, status_code=400)
        self.assertContains(invalid, 'value="Сверено на складе"', status_code=400)
        self.assertContains(invalid, '<option value="Холодильная зона" selected>Холодильная зона</option>',
                            status_code=400, html=True)
        stale = self.client.post(url, values | {"version": 99, "lot_details": "LOT:A: 2"})
        self.assertEqual(stale.status_code, 409)
        self.assertNotContains(stale, "Сверено на складе", status_code=409)
        self.assertFalse(self.task.checks.exists())
        result = self.client.post(self.office, payload | {"lot_details": "LOT:A: 1 | 2028-02-29\nLOT-B: 1"})
        self.assertEqual(result.status_code, 302, result.content)
        lots = {"Q": [{"code": "LOT:A", "quantity": 1, "expires_on": "2028-02-29"},
                      {"code": "LOT-B", "quantity": 1}]}
        self.task.refresh_from_db()
        self.assertEqual(self.task.lots, lots)
        self.assertEqual(self.task.actual_lines, {"Q": 2})
        self.assertEqual(self.task.checks.get().lots, lots)
        self.client.force_login(self.controller)
        quality_detail = self.client.get(self.office, {"task": self.order.pk})
        self.assertContains(quality_detail, "LOT-B")
        self.assertContains(quality_detail, "годен до 2028-02-29")
        accepted = self.client.post(self.api + "/quality", {
            "version": 2, "decision": "accept", "reason": "Проверено", "inspection": self.inspection,
        }, content_type="application/json")
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(self.task.checks.latest("pk").lots, lots)
        self.client.force_login(self.courier)
        receive_full_handoff(self.client, self.picker, self.delivery)
        self.assertEqual(self.delivery.handoffs.get(status="confirmed").lots, lots)
        self.client.force_login(self.picker)
        shipping = self.client.get("/office/shipping/", {"state": "handed_off"})
        self.assertContains(shipping, "LOT-B")
        self.assertContains(shipping, "годен до 2028-02-29")

    def test_quality_form_keeps_inspection_after_invalid_temperature(self):
        self.assertEqual(self.submit(1, packaging=self.preparation).status_code, 200)
        self.client.force_login(self.controller)
        values = {"id": self.order.pk, "version": 2, "action": "inspect", "decision": "reject",
                  "temperature_c": "-18.123", "reason": "Проверить упаковку", "items_match": "on"}
        response = self.client.post(self.office, values)
        self.assertContains(response, 'id="picking-detail"', status_code=400)
        self.assertContains(response, '<option value="reject" selected>Вернуть на пересборку</option>',
                            status_code=400, html=True)
        self.assertContains(response, 'name="items_match" checked', status_code=400)
        self.assertContains(response, 'value="-18.123"', status_code=400)
        self.assertContains(response, 'value="Проверить упаковку"', status_code=400)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "quality_pending")
        self.assertEqual(self.client.post(self.office, values | {"temperature_c": "-18"}).status_code, 302)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "discrepancy")

    def test_lot_validation_and_reassembly_replace_quantities_without_reusing_lots(self):
        def submit_lots(version, lots, quantity=2, **extra):
            return self.client.post(self.api + "/actions", {
                "action": "submit", "version": version, "packaging": self.preparation,
                "actual_lines": [{"sku": "Q", "quantity": quantity, "lots": lots}], **extra,
            }, content_type="application/json")

        invalid = (
            [{"code": "A", "quantity": 1}],
            [{"code": "A", "quantity": 3}],
            [{"code": "A", "quantity": 1}, {"code": " A ", "quantity": 1}],
            [{"code": "A", "quantity": 0}, {"code": "B", "quantity": 2}],
            [{"code": "", "quantity": 2}],
            [{"code": "A", "quantity": 2, "expires_on": "20280229"}],
            [{"code": "A", "quantity": 2, "expires_on": "2027-02-29"}],
            [{"code": "A", "quantity": 2, "expires_on": 20280229}],
        )
        for lots in invalid:
            with self.subTest(lots=lots):
                self.assertEqual(submit_lots(1, lots).status_code, 400)
        self.task.refresh_from_db()
        self.assertEqual((self.task.version, self.task.actual_lines, self.task.lots), (1, {}, {}))
        self.assertFalse(self.task.checks.exists())

        original = [{"code": "OLD", "quantity": 1, "expires_on": "2028-02-29"}]
        result = submit_lots(1, original, 1, reason="Недостача")
        self.assertEqual(result.json()["status"], "discrepancy")
        reopened = self.client.post(self.api + "/actions", {
            "action": "reopen", "version": 2, "reason": "Пересборка",
        }, content_type="application/json")
        self.assertEqual(reopened.json()["lots"], {})
        self.assertEqual(self.task.checks.get().lots, {"Q": original})
        result = self.submit(3, packaging=self.preparation)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["lots"], {})

    def test_quality_records_manual_temperature_in_attributed_history_without_thresholds(self):
        self.assertEqual(self.submit(1, packaging=self.preparation).json()["status"], "quality_pending")
        self.client.force_login(self.controller)
        self.assertContains(self.client.get(self.office, {"task": self.order.pk}), "Фактическая температура")
        result = self.client.post(self.office, {
            "id": self.order.pk, "version": 2, "action": "inspect", "decision": "reject",
            "reason": "Товар возвращён по решению ОТК", "temperature_c": "-17,25",
            **dict.fromkeys(self.inspection, "on"),
        })
        self.assertEqual(result.status_code, 302)
        self.task.refresh_from_db()
        check = self.task.checks.latest("pk")
        self.assertEqual(self.task.status, "discrepancy")
        self.assertEqual(check.temperature_c, Decimal("-17.25"))
        self.assertEqual(check.audit.actor, self.controller)
        self.assertEqual(check.audit.reason, "Товар возвращён по решению ОТК")
        self.assertEqual(self.collect().status_code, 409)
        self.client.force_login(self.picker)
        history = self.client.get(self.office, {"task": self.order.pk})
        self.assertContains(history, "Фактическая температура")
        self.assertContains(history, "-17,25")
        self.assertEqual(self.client.post(self.api + "/actions", {
            "action": "reopen", "version": 3, "reason": "Повторная сборка",
        }, content_type="application/json").status_code, 200)
        self.assertEqual(self.submit(4, packaging=self.preparation).json()["status"], "quality_pending")
        self.client.force_login(self.controller)
        accepted = self.client.post(self.api + "/quality", {
            "version": 5, "decision": "accept", "reason": "Проверено повторно", "inspection": self.inspection,
        }, content_type="application/json")
        self.assertEqual(accepted.json()["status"], "ready")
        self.assertIsNone(self.task.checks.latest("pk").temperature_c)
        check.refresh_from_db()
        self.assertEqual(check.temperature_c, Decimal("-17.25"))

    def test_unauthorized_or_malformed_temperature_cannot_change_quality_state(self):
        self.assertEqual(self.submit(1, packaging=self.preparation).json()["status"], "quality_pending")
        body = {"version": 2, "decision": "accept", "reason": "Контроль", "inspection": self.inspection}
        url = self.api + "/quality"
        self.assertEqual(self.client.post(url, body | {"temperature_c": "-17.25"},
                                          content_type="application/json").status_code, 403)
        self.client.force_login(self.controller)
        for value in ("NaN", "-17.255", "1000", True, "-17 °C"):
            with self.subTest(value=value):
                self.assertEqual(self.client.post(url, body | {"temperature_c": value},
                                                  content_type="application/json").status_code, 400)
        self.task.refresh_from_db()
        self.assertEqual((self.task.status, self.task.version), ("quality_pending", 2))
        self.assertEqual(self.task.checks.count(), 1)
        response = self.client.post(url, body | {"temperature_c": 0}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.task.checks.latest("pk").temperature_c, Decimal("0.00"))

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
