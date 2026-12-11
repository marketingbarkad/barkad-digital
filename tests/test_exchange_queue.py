from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from commerce.models import Order, OrderLine, Outbox, Product, StaffProfile


API = "/api/v1"


@override_settings(BARKAD_1C_TOKEN="test-exchange-key")
class ExchangeQueueTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.admin = users.objects.create_superuser("root", password="Test-root-password")
        cls.warehouse = users.objects.create_user("warehouse")
        StaffProfile.objects.create(user=cls.warehouse, role="warehouse")
        buyer = users.objects.create_user("buyer")
        cls.order = Order.objects.create(user=buyer, total_minor=1200, contact="+996555010101",
                                         address="Конфиденциальный адрес", payment_method="cash_on_delivery",
                                         idempotency_key="test", request_hash="hash")
        cls.event = Outbox.objects.create(order=cls.order, payload={"address":"Конфиденциальный адрес"})

    def integration(self, path, method="get", data=None):
        call = getattr(self.client, method)
        return call(API + "/integration/1c" + path, data=data, content_type="application/json",
                    HTTP_AUTHORIZATION="Bearer test-exchange-key")

    def retry(self, version):
        return self.client.post(API + f"/office/integration/orders/{self.event.pk}/retry",
                                {"version":version,"reason":"Восстановили связь"}, content_type="application/json")

    def test_cursor_keeps_next_order_after_previous_orders_leave_queue(self):
        other_events = []
        for key in ("second", "third"):
            order = Order.objects.create(user=self.order.user, total_minor=1200, payment_method="cash_on_delivery",
                                         idempotency_key=key, request_hash=key)
            other_events.append(Outbox.objects.create(order=order, payload={}))
        second, third = other_events
        Outbox.objects.filter(pk=second.pk).update(created_at=self.event.created_at)
        Outbox.objects.filter(pk=third.pk).update(created_at=self.event.created_at + timedelta(seconds=1))
        expected = sorted((str(self.event.pk), str(second.pk))) + [str(third.pk)]
        cursor = ""
        for index, event_id in enumerate(expected):
            response = self.integration("/orders", data={"limit": 1, "cursor": cursor})
            self.assertEqual(response.status_code, 200, response.content)
            page = response.json()
            self.assertEqual([item["id"] for item in page["items"]], [event_id])
            cursor = page["next_cursor"]
            if index < len(expected) - 1:
                self.assertTrue(cursor)
                self.assertEqual(Outbox.objects.filter(first_exposed_at__isnull=False).count(), index + 1)
            result = self.integration(f"/orders/{event_id}/ack", "post", {"external_id": f"doc-{index}"})
            self.assertEqual(result.status_code, 200, result.content)
        self.assertIsNone(cursor)
        self.assertEqual(self.integration("/orders", data={"cursor": ""}).json(), {"items": [], "next_cursor": None})

    def test_cursor_rejects_invalid_token_or_offset_and_keeps_legacy_paging(self):
        legacy = self.integration("/orders", data={"offset": 0, "limit": 1})
        self.assertEqual(set(legacy.json()), {"items", "next_offset"})
        for query in ({"cursor": "damaged"}, {"cursor": "", "offset": 0}):
            response = self.integration("/orders", data=query)
            self.assertEqual(response.status_code, 400, response.content)
            self.assertIn("cursor", response.json()["field_errors"])

    def test_web_exchange_queue_searches_within_state_and_protects_payload(self):
        Outbox.objects.filter(pk=self.event.pk).update(state="transport_error", error_code="TIMEOUT")
        order = Order.objects.create(user=self.order.user, total_minor=1200, idempotency_key="different-error")
        other = Outbox.objects.create(order=order, payload={}, state="transport_error", error_code="NETWORK")
        url = "/office/integrations/"
        self.client.force_login(self.warehouse)
        self.assertEqual(self.client.get(url, {"q": "TIMEOUT"}).status_code, 403)
        self.client.force_login(self.admin)
        filtered = self.client.get(url, {"q": "timeout", "state": "transport_error"})
        self.assertContains(filtered, str(self.event.pk))
        self.assertNotIn(str(other.pk), filtered.content.decode())
        self.assertNotIn(self.order.address, filtered.content.decode())
        for reference in (str(self.event.pk), str(self.order.pk)):
            exact = self.client.get(url, {"q": reference})
            self.assertContains(exact, str(self.event.pk))
            self.assertNotIn(str(other.pk), exact.content.decode())
        self.assertNotIn(str(self.event.pk), self.client.get(url, {"q": "TIMEOUT", "state": "pending"}).content.decode())

    def test_exchange_journal_finds_order_by_accounting_document_id(self):
        document_id = "BISH-2026-00421"
        result = self.integration(f"/orders/{self.event.pk}/ack", "post", {"external_id": document_id})
        self.assertEqual(result.status_code, 200, result.content)
        self.event.refresh_from_db()
        url = "/office/integrations/"
        query = {"q": "bish-2026", "state": "acknowledged"}
        self.client.force_login(self.warehouse)
        self.assertEqual(self.client.get(url, query).status_code, 403)

        self.client.force_login(self.admin)
        response = self.client.get(url, query)
        self.assertContains(response, document_id)
        self.assertContains(response, str(self.order.pk))
        self.assertContains(response, "Подтверждён в 1С")
        self.assertContains(response, self.event.acknowledged_at.isoformat())
        self.assertContains(response, timezone.localtime(self.event.acknowledged_at).strftime("%d.%m.%Y %H:%M:%S"))
        self.assertNotContains(response, self.order.address)
        self.assertNotContains(self.client.get(url, query | {"state": "pending"}), document_id)
        self.assertNotContains(self.client.get(url, {"q": "no-such-accounting-id"}), str(self.order.pk))

    def test_web_exchange_queue_retries_older_event_and_retains_filters(self):
        Outbox.objects.filter(pk=self.event.pk).update(state="transport_error", error_code="TIMEOUT")
        orders = Order.objects.bulk_create([
            Order(user=self.order.user, total_minor=1200, idempotency_key=f"queue-{index}")
            for index in range(100)
        ])
        Outbox.objects.bulk_create([
            Outbox(order=order, payload={}, state="transport_error", error_code="TIMEOUT") for order in orders
        ])
        self.client.force_login(self.admin)
        url = "/office/integrations/"
        filters = "state=transport_error&q=TIMEOUT"
        first = self.client.get(f"{url}?{filters}")
        self.assertNotIn(str(self.event.pk), first.content.decode())
        params = f"{filters}&page=2"
        self.assertIn(f'?{params.replace("&", "&amp;")}', first.content.decode())
        older = f"{url}?{params}"
        self.assertContains(self.client.get(older), str(self.event.pk))
        decision = {"id": self.event.pk, "version": 1, "reason": "Проверили соединение"}
        self.assertRedirects(self.client.post(older, decision), older)
        self.event.refresh_from_db()
        self.assertEqual(self.event.state, "pending")
        self.assertNotIn(str(self.event.pk), self.client.get(older).content.decode())

    def test_transport_error_has_versioned_retry_and_no_personal_payload(self):
        response = self.integration(f"/orders/{self.event.pk}/failure", "post",
                                    {"version":1,"kind":"transport","error_code":"TIMEOUT"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.integration("/orders").json()["items"], [])
        self.client.force_login(self.warehouse)
        self.assertEqual(self.client.get(API + "/office/integration/orders").status_code, 403)
        self.client.force_login(self.admin)
        status = self.client.get(API + "/office/integration/orders")
        self.assertContains(status, "transport_error")
        self.assertNotContains(status, "Конфиденциальный адрес")
        self.assertEqual(self.retry(1).status_code, 409)
        self.assertEqual(self.retry(2).status_code, 200)
        pending = self.integration("/orders").json()["items"]
        self.assertEqual(pending[0]["id"], str(self.event.pk))
        self.assertEqual(pending[0]["version"], 3)

    def test_unknown_result_waits_for_ack_and_rejects_late_failure(self):
        path = f"/orders/{self.event.pk}"
        failed = self.integration(path + "/failure", "post", {"version":1,"kind":"unknown","error_code":"LOST_ANSWER"})
        self.assertEqual(failed.status_code, 200, failed.content)
        self.client.force_login(self.admin)
        self.assertEqual(self.retry(2).json()["code"], "exchange_unknown")
        self.assertEqual(self.integration(path + "/ack", "post", {"external_id":"booked-doc"}).status_code, 200)
        late = self.integration(path + "/failure", "post", {"version":2,"kind":"transport","error_code":"LATE"})
        self.assertEqual(late.status_code, 409)
        self.order.refresh_from_db()
        self.assertEqual(self.order.exchange_status, "acknowledged")


    def test_back_office_shows_order_exchange_history_after_successful_retry(self):
        path = f"/orders/{self.event.pk}"
        history_url = f"/office/integrations/orders/{self.event.pk}/"
        self.assertEqual(self.integration("/orders").status_code, 200)
        failure = {"version": 1, "kind": "transport", "error_code": "TIMEOUT"}
        self.assertEqual(self.integration(path + "/failure", "post", failure).status_code, 200)
        self.client.force_login(self.admin)
        self.assertEqual(self.retry(2).status_code, 200)
        self.assertEqual(self.integration("/orders").status_code, 200)
        for _ in range(2):
            self.assertEqual(self.integration(path + "/ack", "post", {"external_id": "1C-000587"}).status_code, 200)
        self.order.audit.create(action="unrelated", reason="Внутренняя заметка заказа")

        queue = self.client.get("/office/integrations/", {"state": "acknowledged"})
        self.assertContains(queue, f'href="{history_url}"')
        history = self.client.get(history_url)
        expected = ["Поставлен в очередь", "Впервые выдан адаптеру", "Ошибка передачи", "Повтор запущен", "Подтверждён в 1С"]
        for label in expected:
            self.assertContains(history, label, count=1)
        body = history.content.decode()
        positions = [body.index(label) for label in expected]
        self.assertEqual(positions, sorted(positions))
        for value in (self.order.pk, self.event.pk, "1C-000587", "TIMEOUT", "Восстановили связь", self.admin.username,
                      "От первой выдачи до подтверждения"):
            self.assertContains(history, str(value))
        for value in (self.order.address, self.order.contact, "Внутренняя заметка заказа"):
            self.assertNotContains(history, value)

    def test_exchange_history_requires_operator_permission_and_valid_event(self):
        history_url = f"/office/integrations/orders/{self.event.pk}/"
        self.assertEqual(self.client.get(history_url).status_code, 302)
        self.client.force_login(self.warehouse)
        self.assertEqual(self.client.get(history_url).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get("/office/integrations/orders/00000000-0000-0000-0000-000000000000/").status_code, 404)
        history = self.client.get(history_url)
        self.assertContains(history, "Поставлен в очередь")
        self.assertNotContains(history, "Впервые выдан адаптеру")
        self.assertNotContains(history, "От первой выдачи до подтверждения")


    def test_stock_history_keeps_applied_versions_and_released_reservations(self):
        url = "/office/integrations/stock/"
        product = Product.objects.create(
            external_id="1C-MANTI", sku="MANTI", name="Манты", category="Заморозка",
            unit="уп.", retail_price_minor=1200, available=10, stock_version=5,
        )
        other = Product.objects.create(
            external_id="1C-LAGMAN", sku="LAGMAN", name="Лагман", category="Заморозка",
            unit="уп.", retail_price_minor=1500,
        )
        Order.objects.filter(pk=self.order.pk).update(exchange_status="acknowledged")
        line = OrderLine.objects.create(order=self.order, product=product, sku=product.sku,
                                        name=product.name, unit=product.unit, unit_price_minor=1200, quantity=2)
        snapshot = {"external_id": product.external_id, "available": 8, "version": 6,
                    "reflected_order_ids": [str(self.order.pk)]}
        first = self.integration("/stock", "post", snapshot)
        self.assertEqual(first.json(), {"applied": True, "version": 6})
        repeat = self.integration("/stock", "post", snapshot)
        self.assertEqual(repeat.json(), {"applied": False, "version": 6})
        for data, expected in (({"version": 5}, 200), ({"available": 7}, 409),
                               ({"version": 7, "reflected_order_ids": ["invalid"]}, 404)):
            response = self.integration("/stock", "post", {**snapshot, **data})
            self.assertEqual(response.status_code, expected, response.content)
        latest = {**snapshot, "available": 12, "version": 8}
        self.assertEqual(self.integration("/stock", "post", latest).status_code, 200)
        self.assertEqual(self.integration("/stock", "post", {
            "external_id": other.external_id, "available": 3, "version": 1,
        }).status_code, 200)
        line.refresh_from_db()
        self.assertFalse(line.held)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/office/integrations/"), f'href="{url}"')
        history = self.client.get(url, {"q": "manti"})
        self.assertContains(history, "1C-MANTI", count=2)
        self.assertContains(history, str(product.pk), count=2)
        self.assertNotContains(history, other.external_id)
        rows = list(history.context["page"])
        self.assertEqual([(row.version, row.previous_version, row.available, row.previous_available,
                           row.released_lines) for row in rows], [(8, 6, 12, 8, 0), (6, 5, 8, 10, 1)])
        self.assertContains(history, timezone.localtime(rows[0].applied_at).isoformat(timespec="seconds")[:19])
        self.assertNotContains(history, self.order.address)

    def test_stock_history_requires_exchange_operator_permission(self):
        url = "/office/integrations/stock/"
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.warehouse)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(url), "Обновлений остатков пока нет")


    def test_stock_rejections_keep_diagnostic_history_without_changing_stock(self):
        url = "/office/integrations/stock/rejections/"
        product = Product.objects.create(
            external_id="1C-REJECT", sku="SKU-REJECT", name="Манты", category="Заморозка",
            unit="уп.", retail_price_minor=1200, available=10, stock_version=5,
        )
        initial = {"external_id": product.external_id, "available": 10, "version": 5}
        rejected = (
            ({"available": 9}, 409, "Конфликт версии остатка"),
            ({"external_id": "1C-MISSING", "version": 6}, 404, "Товар не найден"),
            ({"available": -1, "version": 6}, 400, "Некорректное количество"),
            ({"version": 6, "reflected_order_ids": [str(self.order.pk), "private-invalid-ref"]}, 404,
             "Некорректная ссылка на заказ"),
            ({"version": 6, "reflected_order_ids": "private-list"}, 400, "Некорректный список заказов"),
        )
        for changes, status, _ in rejected:
            with self.subTest(changes=changes):
                response = self.integration("/stock", "post", {**initial, **changes, "extra": "private-payload"})
                self.assertEqual(response.status_code, status, response.content)
        for data in (initial, {**initial, "version": 4}):
            self.assertEqual(self.integration("/stock", "post", data).json(), {"applied": False, "version": 5})
        product.refresh_from_db()
        self.assertEqual((product.stock_version, product.available), (5, 10))
        applied = self.integration("/stock", "post", {**initial, "version": 6, "available": 8})
        self.assertEqual(applied.json(), {"applied": True, "version": 6})
        denied = self.client.post(API + "/integration/1c/stock", {**initial, "external_id": "unauthorized-test"},
                                  content_type="application/json")
        self.assertEqual(denied.status_code, 401)

        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/office/integrations/stock/"), f'href="{url}"')
        history = self.client.get(url)
        self.assertEqual(history.status_code, 200)
        rows = list(history.context["page"])
        self.assertEqual(len(rows), len(rejected))
        self.assertEqual(rows[-1].version, 5)
        self.assertEqual(rows[-1].available, 9)
        for _, _, label in rejected:
            self.assertContains(history, label, count=1)
        for value in (str(self.order.pk), self.order.address, "private-list", "private-invalid-ref", "private-payload",
                      "test-exchange-key", "unauthorized-test"):
            self.assertNotContains(history, value)
        filtered = self.client.get(url, {"q": "sku-reject"})
        self.assertContains(filtered, product.external_id, count=4)
        self.assertNotContains(filtered, "1C-MISSING")

    def test_stock_rejections_require_exchange_operator_permission(self):
        url = "/office/integrations/stock/rejections/"
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.warehouse)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(url), "Отклонённых обновлений пока нет")
