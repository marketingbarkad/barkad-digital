from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.urls import reverse

from commerce.models import CustomerProfile, DemoRefundReceipt, Delivery, GoPayPayment, Order, OrderLine, Product, StaffProfile, UnidentifiedReturn, WarehouseReturn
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

    def test_return_office_combines_delivery_search_and_status(self):
        first = Delivery.objects.create(order=self.order, assignee=self.courier, status="failed", is_current=False)
        latest = Delivery.objects.create(order=self.order, assignee=self.courier, status="failed", attempt=2)
        WarehouseReturn.objects.create(delivery=first, expected_lines={"MANTI": 4}, status="received")
        WarehouseReturn.objects.create(delivery=latest, expected_lines={"MANTI": 4})
        url = "/office/returns/"
        self.client.force_login(self.quality)
        filtered = self.client.get(url, {"return_q": str(self.order.pk), "return_status": "received"})
        self.assertContains(filtered, str(first.pk))
        self.assertNotIn(str(latest.pk), filtered.content.decode())
        exact = self.client.get(url, {"return_q": str(latest.pk)})
        self.assertContains(exact, str(latest.pk))
        self.assertNotIn(str(first.pk), exact.content.decode())
        self.assertContains(filtered, "Зафиксировать оценку качества")
        self.assertNotIn("Принять на склад</button>", exact.content.decode())

    def test_return_receipt_shows_shortage_and_actual_condition_after_quality_review(self):
        delivery = Delivery.objects.create(order=self.order, assignee=self.courier, status="failed")
        row = WarehouseReturn.objects.create(delivery=delivery, expected_lines={"MANTI": 4, "TEST": 2})
        url = reverse("return_office")
        self.client.force_login(self.warehouse)
        self.assertNotContains(self.client.get(url), "Возврат принят частично")
        receipt = {"id": row.pk, "version": 1, "quantity": [1, 0],
                   "condition": ["damaged", "unknown"], "reason": "Часть груза не доставлена на склад"}
        self.assertRedirects(self.client.post(url, receipt), url)
        self.assertContains(self.client.get(url), "Возврат принят частично")

        self.client.force_login(self.quality)
        decision = {"id": row.pk, "version": 2, "decision": "quarantine", "reason": "Повреждена упаковка"}
        self.assertRedirects(self.client.post(url, decision), url)
        page = self.client.get(url)
        self.assertContains(page, "Оценка качества проведена")
        self.assertContains(page, "Возврат принят частично")
        self.assertContains(page, "<caption>Фактическая приёмка возврата</caption>", html=True)
        self.assertContains(page, '<tr><th scope="row">MANTI</th><td>4</td><td>1</td><td>3</td>'
                                   "<td>Повреждён</td></tr>", html=True)
        self.assertContains(page, '<tr><th scope="row">TEST</th><td>2</td><td>0</td><td>2</td>'
                                   "<td>—</td></tr>", html=True)

    def test_zero_quantity_return_does_not_look_like_goods_were_received(self):
        delivery = Delivery.objects.create(order=self.order, assignee=self.courier, status="failed")
        row = WarehouseReturn.objects.create(delivery=delivery, expected_lines={"MANTI": 4})
        url = reverse("return_office")
        self.client.force_login(self.warehouse)
        receipt = {"id": row.pk, "version": 1, "quantity": 0, "condition": "unknown", "reason": "Груз не вернулся"}
        self.assertRedirects(self.client.post(url, receipt), url)
        page = self.client.get(url)
        self.assertContains(page, "Товар на склад не поступил")
        self.assertContains(page, '<tr><th scope="row">MANTI</th><td>4</td><td>0</td><td>4</td>'
                                   "<td>—</td></tr>", html=True)
        self.assertNotContains(page, "<p>Принят на склад</p>", html=True)

    def test_retail_return_card_uses_its_delivery_attempt_and_saved_customer_name(self):
        CustomerProfile.objects.create(user=self.buyer, name="Аида")
        first = Delivery.objects.create(order=self.order, assignee=self.courier, status="failed", is_current=False)
        latest = Delivery.objects.create(order=self.order, assignee=self.other, status="failed", attempt=2)
        WarehouseReturn.objects.create(delivery=first, expected_lines={"MANTI": 4})
        WarehouseReturn.objects.create(delivery=latest, expected_lines={"MANTI": 4})
        audit(self.order, self.courier, "delivery_fail", "in_transit", "failed", "Причина первой попытки", delivery=first)
        audit(self.order, self.other, "delivery_fail", "in_transit", "failed", "Покупатель отказался", delivery=latest)
        self.client.force_login(self.quality)
        page = self.client.get(reverse("return_office"), {"return_q": str(latest.pk)})
        self.assertContains(page, "<dt>Покупатель</dt><dd>Аида</dd>", html=True)
        self.assertContains(page, "<dt>Исполнитель доставки</dt><dd>o</dd>", html=True)
        self.assertContains(page, "<dt>Причина возврата</dt><dd>Покупатель отказался</dd>", html=True)
        self.assertNotContains(page, "Причина первой попытки")

    def test_return_office_pages_older_returns_and_preserves_context_after_receipt(self):
        deliveries = Delivery.objects.bulk_create([
            Delivery(order=self.order, assignee=self.courier, status="failed", attempt=attempt, is_current=False)
            for attempt in range(1, 62)
        ])
        older = WarehouseReturn.objects.create(delivery=deliveries[0], expected_lines={"MANTI": 4})
        WarehouseReturn.objects.bulk_create([
            WarehouseReturn(delivery=delivery, expected_lines={"MANTI": 4}) for delivery in deliveries[1:]
        ])
        WarehouseReturn.objects.filter(pk=older.pk).update(created_at=older.created_at - timedelta(days=1))
        self.client.force_login(self.warehouse)
        url = "/office/returns/"
        filters = f"return_q={self.order.pk}&return_status=expected"
        page = self.client.get(f"{url}?{filters}")
        self.assertNotIn(str(older.delivery_id), page.content.decode())
        params = f"{filters}&returns_page=2"
        self.assertIn(f'?{params.replace("&", "&amp;")}#warehouse-returns', page.content.decode())
        older_page = f"{url}?{params}"
        self.assertContains(self.client.get(older_page), str(older.delivery_id))
        receipt = {"id": older.pk, "version": 1, "quantity": 4, "condition": "damaged"}
        self.assertRedirects(self.client.post(older_page, receipt), f"{older_page}#warehouse-returns")
        older.refresh_from_db()
        self.assertEqual(older.status, "received")
        self.assertNotIn(str(older.delivery_id), self.client.get(older_page).content.decode())

    def test_return_history_keeps_receipt_temperature_and_each_quality_measurement(self):
        delivery = Delivery.objects.create(order=self.order, assignee=self.courier, status="failed")
        row = WarehouseReturn.objects.create(delivery=delivery, expected_lines={"MANTI": 4})
        url = reverse("return_office")
        self.client.force_login(self.warehouse)
        self.assertContains(self.client.get(url), 'name="minutes_outside_storage"')
        receipt = {"id": row.pk, "version": 1, "quantity": 4, "condition": "intact",
                   "temperature_c": "-12,40", "minutes_outside_storage": "0"}
        self.assertRedirects(self.client.post(url, receipt), url)

        self.client.force_login(self.quality)
        self.assertContains(self.client.get(url), 'name="temperature_c"')
        for version, decision, temperature in [(2, "recheck", "-10.25"), (3, "quarantine", "-9")]:
            self.assertRedirects(self.client.post(url, {"id": row.pk, "version": version,
                "decision": decision, "reason": "Контроль упаковки", "temperature_c": temperature}), url)
        row.refresh_from_db()
        self.assertEqual((row.status, row.version), ("assessed", 4))
        events = delivery.audit_set.order_by("happened_at", "pk")
        self.assertEqual([(e.action, e.actor, e.return_measurement.temperature_c,
                           e.return_measurement.minutes_outside_storage) for e in events], [
            ("warehouse_receive", self.warehouse, Decimal("-12.40"), 0),
            ("warehouse_quality", self.quality, Decimal("-10.25"), None),
            ("warehouse_quality", self.quality, Decimal("-9"), None),
        ])
        history = self.client.get(url)
        for temperature in ("-12,40", "-10,25", "-9"):
            self.assertContains(history, f"Температура {temperature} °C")
        self.assertContains(history, "Вне условий хранения 0 мин", count=1)
        self.client.force_login(self.buyer)
        self.assertNotContains(self.client.get(url), "-12,40", status_code=403)

    def test_return_measurements_reject_invalid_values_and_remain_optional(self):
        delivery = Delivery.objects.create(order=self.order, assignee=self.courier, status="failed")
        row = WarehouseReturn.objects.create(delivery=delivery, expected_lines={"MANTI": 4})
        url = f"/warehouse-returns/{row.pk}"
        self.client.force_login(self.warehouse)
        receipt = {"version": 1, "actual_lines": [{"sku": "MANTI", "quantity": 4, "condition": "intact"}]}
        for field, value in [("minutes_outside_storage", -1), ("minutes_outside_storage", 1.5),
                             ("minutes_outside_storage", True), ("temperature_c", "NaN")]:
            with self.subTest(field=field, value=value):
                response = self.post(url + "/receive", receipt | {field: value})
                self.assertEqual(response.status_code, 400)
        row.refresh_from_db()
        self.assertEqual((row.status, row.version), ("expected", 1))
        self.assertFalse(delivery.audit_set.exists())
        self.assertEqual(self.post(url + "/receive", receipt).status_code, 200)

        self.client.force_login(self.quality)
        inspection = {"version": 2, "decision": "quarantine", "reason": "Повреждение упаковки"}
        self.assertEqual(self.post(url + "/quality", inspection | {"temperature_c": "1.234"}).status_code, 400)
        row.refresh_from_db()
        self.assertEqual((row.status, row.version), ("received", 2))
        self.assertEqual(delivery.audit_set.count(), 1)
        self.assertEqual(self.post(url + "/quality", inspection).status_code, 200)
        self.assertEqual(delivery.audit_set.filter(return_measurement__isnull=True).count(), 2)

    def test_failed_delivery_warehouse_receipt_and_quality_are_distinct(self):
        delivery = Delivery.objects.create(order=self.order, assignee=self.courier, status="in_transit")
        self.client.force_login(self.courier)
        result = self.post(f"/deliveries/{delivery.pk}/actions", {
            "action": "fail", "version": 1, "reason": "Клиент отсутствует", "temperature_c": "-9,50",
        })
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["completion_temperature_c"], "-9.50")
        self.client.force_login(self.warehouse)
        self.assertContains(self.client.get(reverse("return_office")), "Температура при завершении доставки -9,50 °C")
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

    @override_settings(BARKAD_DEMO=True)
    def test_back_office_shows_independent_return_results_and_one_financial_execution(self):
        self.order.payment_method = "gopay"
        self.order.payment_status = "test_paid"
        self.order.save(update_fields=("payment_method", "payment_status"))
        payment = GoPayPayment.objects.create(order=self.order, amount_minor=60000, status="committed",
                                             provider_id="ab" * 16)
        delivery = Delivery.objects.create(order=self.order, assignee=self.courier, status="in_transit")
        self.client.force_login(self.courier)
        failure = self.post(f"/deliveries/{delivery.pk}/actions", {
            "action": "fail", "version": 1, "reason": "Повреждение части поставки в пути",
        })
        self.assertEqual(failure.status_code, 200, failure.content)
        warehouse_return = WarehouseReturn.objects.get(delivery=delivery)
        warehouse_path = f"/warehouse-returns/{warehouse_return.pk}"
        self.client.force_login(self.warehouse)
        received = self.post(warehouse_path + "/receive", {
            "version": 1, "actual_lines": [{"sku": "MANTI", "quantity": 4, "condition": "damaged"}],
            "transport_notes": "Упаковка повреждена",
        })
        self.assertEqual(received.status_code, 200, received.content)
        self.assertEqual(received.json()["status"], "received")
        self.client.force_login(self.quality)
        inspected = self.post(warehouse_path + "/quality", {
            "version": received.json()["version"], "decision": "quarantine", "reason": "Нарушена герметичность",
        })
        self.assertEqual(inspected.status_code, 200, inspected.content)
        self.assertEqual(inspected.json()["decision"], "quarantine")

        Delivery.objects.filter(pk=delivery.pk).update(is_current=False)
        replacement = Delivery.objects.create(order=self.order, assignee=self.courier, status="in_transit", attempt=2)
        self.client.force_login(self.courier)
        delivered = self.post(f"/deliveries/{replacement.pk}/actions", {
            "action": "deliver", "version": 1, "reason": "Повторная поставка получена",
        })
        self.assertEqual(delivered.status_code, 200, delivered.content)
        self.client.force_login(self.buyer)
        opened = self.post("/claims", {"order_id": str(self.order.pk), "sku": "MANTI", "quantity": 4,
                                       "reason": "Претензия к повторной поставке"},
                           HTTP_IDEMPOTENCY_KEY="at-11-claim")
        self.assertEqual(opened.status_code, 201, opened.content)
        claim_path = f"/claims/{opened.json()['id']}/decision"
        self.client.force_login(self.manager)
        for version, action in ((1, "review"), (2, "accept")):
            decision = self.post(claim_path, {"version": version, "action": action, "reason": "Документы проверены"})
            self.assertEqual(decision.status_code, 200, decision.content)
        self.assertEqual(decision.json()["status"], "accepted")

        self.manager.user_permissions.add(Permission.objects.get(content_type__app_label="commerce",
                                                                 codename="view_refundcase"))
        proposer = get_user_model().objects.create_superuser("return-proposer")
        reviewer = get_user_model().objects.create_superuser("return-reviewer")
        finance = "/office/finance/refunds"
        proposal = {"payment_id": str(payment.pk), "amount_minor": 60000, "reason": "Учебный финансовый возврат"}
        self.client.force_login(proposer)
        asked = self.post(finance, proposal, HTTP_IDEMPOTENCY_KEY="at-11-refund")
        self.assertEqual(asked.status_code, 201, asked.content)
        refund_path = f"{finance}/{asked.json()['id']}"
        self.client.force_login(reviewer)
        approval = self.post(refund_path + "/decision", {"version": 1, "decision": "approve", "reason": "Сверено"})
        self.assertEqual(approval.status_code, 200, approval.content)
        self.assertEqual(approval.json()["execution_status"], "not_submitted")
        self.client.force_login(proposer)
        first = self.post(refund_path + "/execution", {"action": "submit"})
        repeated = self.post(refund_path + "/execution", {"action": "submit"})
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(first.json()["execution_status"], "succeeded")
        self.assertEqual(repeated.json()["execution_id"], first.json()["execution_id"])
        self.assertEqual(DemoRefundReceipt.objects.filter(case__payment=payment).count(), 1)
        self.assertEqual(self.post(finance, proposal, HTTP_IDEMPOTENCY_KEY="at-11-new-key").status_code, 409)

        url = reverse("sales_order", args=(self.order.pk,))
        self.client.force_login(self.manager)
        page = self.client.get(url)
        for label in ("Решение по претензии", "Одобрена", "Приёмка на складе", "Принят на склад",
                      "Контроль качества", "Карантин", "Финансовый возврат", "Выполнен на учебном стенде",
                      first.json()["execution_id"]):
            self.assertContains(page, label)
        self.manager.user_permissions.clear()
        self.assertNotContains(self.client.get(url), first.json()["execution_id"])
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, "test_paid")

    def test_damaged_complete_return_is_documented_and_requires_quality_disposition(self):
        delivery = Delivery.objects.create(order=self.order, assignee=self.courier, status="failed")
        row = WarehouseReturn.objects.create(delivery=delivery, expected_lines={"MANTI": 4})
        endpoint = f"/warehouse-returns/{row.pk}"
        self.client.force_login(self.warehouse)
        data = {"version": 1, "actual_lines": [{"sku": "MANTI", "quantity": 4, "condition": "damaged"}],
                "transport_notes": "Упаковка порвана; время вне холода неизвестно"}
        invalid = data | {"actual_lines": [data["actual_lines"][0] | {"condition": "invalid"}]}
        self.assertEqual(self.post(endpoint + "/receive", invalid).status_code, 400)
        receipt = self.post(endpoint + "/receive", data)
        self.assertEqual(receipt.status_code, 200, receipt.content)
        self.assertEqual(receipt.json()["conditions"], {"MANTI": "damaged"})
        self.assertEqual(receipt.json()["transport_notes"], data["transport_notes"])
        self.client.force_login(self.quality)
        office = self.client.get("/office/returns/")
        self.assertContains(office, "Упаковка порвана")
        self.assertContains(office, "Повреждён")
        self.assertNotContains(office, 'value="redelivery"')
        with self.settings(BARKAD_DEMO=True):
            denied = self.post(endpoint + "/quality", {"version": 2, "decision": "redelivery", "reason": "Повтор"})
        self.assertEqual(denied.status_code, 409)
        result = self.post(endpoint + "/quality", {"version": 2, "decision": "recheck", "reason": "Сверить условия"})
        self.assertEqual(result.json()["status"], "received")
        result = self.post(endpoint + "/quality", {"version": 3, "decision": "quarantine", "reason": "Повреждение"})
        self.assertEqual(result.json()["decision"], "quarantine")
        self.assertContains(self.client.get("/office/returns/"), "Сверить условия")
        self.assertEqual(list(self.order.audit.filter(delivery=delivery).values_list("actor_id", flat=True)),
                         [self.warehouse.pk, self.quality.pk, self.quality.pk])
        self.product.refresh_from_db()
        self.assertEqual((self.product.available, self.product.stock_version), (15, 4))

    def test_unidentified_return_replay_does_not_register_a_duplicate(self):
        url = reverse("return_office")
        reference = str(uuid4())
        data = {"flow": "register_unidentified", "registration_id": reference,
                "reported_product": "Пакет без накладной", "quantity": "1",
                "condition": "intact", "notes": "Маркировка М-42"}
        self.client.force_login(self.warehouse)
        self.assertRedirects(self.client.post(url, data), url)
        self.assertRedirects(self.client.post(url, data), url)
        self.assertEqual(UnidentifiedReturn.objects.count(), 1)
        self.assertEqual(self.client.post(url, data | {"quantity": "2"}).status_code, 409)
        self.assertEqual(UnidentifiedReturn.objects.get().quantity, 1)
        page = self.client.get(url)
        next_reference = page.context["registration_id"]
        self.assertContains(page, f'name="registration_id" value="{next_reference}"')
        self.assertNotEqual(str(next_reference), reference)
        self.assertRedirects(self.client.post(url, data | {"registration_id": next_reference}), url)
        self.assertEqual(UnidentifiedReturn.objects.count(), 2)

    def test_unidentified_return_stays_in_queue_until_warehouse_links_real_delivery(self):
        url = "/office/returns/"
        delivered = {"flow": "register_unidentified", "reported_product": "Пакет с биркой М-42",
                     "quantity": "2", "condition": "unknown", "notes": "Документ отсутствует"}
        self.client.force_login(self.quality)
        self.assertEqual(self.client.post(url, delivered).status_code, 403)
        self.client.force_login(self.warehouse)
        self.assertRedirects(self.client.post(url, delivered), url)
        page = self.client.get(url)
        self.assertContains(page, "Пакет с биркой М-42")
        entry = page.context["unidentified"][0]
        self.assertIsNone(entry.warehouse_return_id)
        self.assertEqual(entry.registered_by, self.warehouse)
        self.assertEqual(Delivery.objects.count(), 0)
        delivery = Delivery.objects.create(order=self.order, assignee=self.courier, status="failed")
        row = WarehouseReturn.objects.create(delivery=delivery, expected_lines={"MANTI": 4})
        link = {"flow": "identify_return", "entry_id": entry.pk, "delivery_id": delivery.pk,
                "resolution": "Поставку подтвердил курьер"}
        self.client.force_login(self.buyer)
        self.assertNotContains(self.client.get(url), "М-42", status_code=403)
        self.client.force_login(self.quality)
        self.assertContains(self.client.get(url), "М-42")
        self.assertEqual(self.client.post(url, link).status_code, 403)
        self.client.force_login(self.warehouse)
        self.assertEqual(self.client.post(url, link | {"delivery_id": entry.pk}).status_code, 404)
        self.assertRedirects(self.client.post(url, link), url)
        self.assertEqual(self.client.post(url, link).status_code, 409)
        self.assertEqual(list(self.client.get(url).context["unidentified"]), [])
        entry.refresh_from_db()
        row.refresh_from_db()
        self.assertEqual((entry.warehouse_return, entry.identified_by), (row, self.warehouse))
        self.assertEqual((row.status, row.actual_lines), ("expected", {}))
        self.assertContains(self.client.get(url), "Поставку подтвердил курьер")
        receipt = {"id": row.pk, "version": 1, "quantity": "2", "condition": "unknown",
                   "reason": "Возвращена часть партии", "transport_notes": "Температура не подтверждена"}
        self.assertRedirects(self.client.post(url, receipt), url)
        row.refresh_from_db()
        self.assertEqual((row.actual_lines, row.conditions), ({"MANTI": 2}, {"MANTI": "unknown"}))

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
