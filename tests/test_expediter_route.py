from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.utils import timezone

from commerce.models import (AccountingDocument, Company, Delivery, Order, OrderLine, Product, Site, StaffProfile, WarehouseReturn)


API = "/api/v1"
PDF = b"%PDF-1.4\n% training copy\n%%EOF\n"


class ExpediterRouteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.staff = {}
        for name, role in (("logist", "logist"), ("driver", "expediter"),
                           ("other", "expediter"), ("courier", "courier"),
                           ("warehouse", "warehouse"), ("quality", "quality")):
            actor = users.create_user(name)
            StaffProfile.objects.create(user=actor, role=role)
            cls.staff[name] = actor
        cls.buyer = users.create_user("buyer")
        company = Company.objects.create(name="Учебный партнёр")
        cls.south = Site.objects.create(company=company, name="Южная точка")
        cls.north = Site.objects.create(company=company, name="Северная точка")
        cls.product = Product.objects.create(sku="M", name="Манты", unit="уп", available=20, retail_price_minor=5000)
        cls.first = cls.order("south-1", cls.south)
        cls.second = cls.order("south-2", cls.south)
        cls.third = cls.order("north-1", cls.north)
        cls.unassigned = cls.order("outside-route", cls.south)
        cls.waybill = cls.document(cls.first, cls.south, "НК-101", "waybill")
        cls.invoice = cls.document(cls.first, cls.south, "ЭСФ-101", "e_invoice")
        cls.at_north = cls.document(cls.third, cls.north, "НК-301", "waybill")
        cls.outside = cls.document(cls.unassigned, cls.south, "ЧУЖАЯ-100", "waybill")
        cls.statement = cls.document(cls.first, cls.south, "СВЕРКА", "statement")
        cls.unlinked = cls.document(None, cls.south, "ОБЩАЯ-НК", "waybill")

    @classmethod
    def order(cls, key, site):
        order = Order.objects.create(user=cls.buyer, site=site, address=f"Бишкек, {key}", contact="+996555010101",
                                     total_minor=10000, payment_method="cash_on_delivery", status="confirmed",
                                     exchange_status="acknowledged", idempotency_key=key, pricing={
                                         "delivery_window": {"name": "Утро", "starts_at": "2026-11-26T04:00:00Z",
                                                             "ends_at": "2026-11-26T06:00:00Z", "fee_minor": 0}})
        OrderLine.objects.create(order=order, product=cls.product, sku="M", name="Манты", unit="уп",
                                 quantity=2, unit_price_minor=5000)
        return order

    @classmethod
    def document(cls, order, site, number, kind):
        doc = AccountingDocument.objects.create(site=site, order=order, external_id=number)
        doc.revisions.create(version=1, kind=kind, number=number, status="available",
                             issued_on=date(2026, 11, 26), payload=PDF)
        return doc

    def setUp(self):
        self.login("logist")
        response = self.post(API + "/delivery-plans", {
            "name": "Оптовый рейс", "day": timezone.localdate().isoformat(), "shift": "Утро", "vehicle": "Тест-01",
            "channel": "b2b", "capacity": 4, "assignee_id": self.staff["driver"].pk,
            "order_ids": [str(order.pk) for order in (self.first, self.third, self.second)],
        })
        self.assertEqual(response.status_code, 201, response.content)
        route = response.json()
        self.path = f"{API}/delivery-plans/{route['id']}"
        self.stop = route["stops"][0]["id"]
        self.point = self.path + f"/sites/{self.south.pk}"

    def login(self, name):
        self.client.force_login(self.staff[name])

    def post(self, path, data):
        return self.client.post(path, data, content_type="application/json")

    def file(self, doc, version=1):
        return f"{API}/deliveries/{self.stop}/documents/{doc.pk}/versions/{version}/file"

    def test_site_groups_only_assigned_orders_and_lists_documents_under_each_order(self):
        self.login("driver")
        rows = self.client.get(API + "/my/deliveries").json()["items"]
        self.assertEqual([row.get("site_id") for row in rows], [str(self.south.pk), str(self.north.pk), str(self.south.pk)])
        detail = self.client.get(self.point)
        self.assertEqual(detail.status_code, 200, detail.content)
        self.assertEqual(detail.json()["site_name"], "Южная точка")
        first, second = detail.json()["stops"]
        self.assertEqual([row["order_id"] for row in (first, second)], [str(self.first.pk), str(self.second.pk)])
        self.assertEqual([row["position"] for row in (first, second)], [1, 3])
        self.assertEqual(first["contact"], self.first.contact)
        self.assertEqual(first["address"], self.first.address)
        self.assertEqual(first["delivery_window"]["name"], "Утро")
        self.assertEqual(first["lines"][0]["quantity"], 2)
        self.assertCountEqual([doc["number"] for doc in first["documents"]], ["НК-101", "ЭСФ-101"])
        self.assertEqual(second["documents"], [])
        north = self.client.get(self.path + f"/sites/{self.north.pk}").json()["stops"]
        self.assertEqual([doc["number"] for doc in north[0]["documents"]], ["НК-301"])
        Delivery.objects.filter(pk=self.stop).update(status="cancelled")
        self.assertEqual([row["order_id"] for row in self.client.get(self.point).json()["stops"]], [str(self.second.pk)])
        self.assertEqual(self.client.get(self.file(self.waybill)).status_code, 404)

    def test_document_access_checks_current_assignment_order_kind_and_revision(self):
        self.login("driver")
        response = self.client.get(self.file(self.waybill))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.content, PDF)
        self.assertEqual(response.headers["Content-Type"], "application/pdf")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        for stranger in (self.at_north, self.outside, self.statement, self.unlinked):
            with self.subTest(document=stranger.external_id):
                self.assertEqual(self.client.get(self.file(stranger)).status_code, 404)
        self.login("other")
        self.assertEqual(self.client.get(self.point).status_code, 404)
        self.assertEqual(self.client.get(self.file(self.waybill)).status_code, 404)
        self.login("courier")
        self.assertEqual(self.client.get(self.point).status_code, 403)
        self.assertEqual(self.client.get(self.file(self.waybill)).status_code, 403)
        self.login("logist")
        moved = self.post(self.path + "/reassign", {"version": 1, "assignee_id": self.staff["other"].pk, "reason": "Смена"})
        self.assertEqual(moved.status_code, 200, moved.content)
        self.login("driver")
        self.assertEqual(self.client.get(self.point).status_code, 404)
        self.assertEqual(self.client.get(self.file(self.waybill)).status_code, 404)
        self.login("other")
        self.waybill.revisions.create(version=2, kind="waybill", number="НК-102", status="available", payload=PDF)
        self.assertEqual(self.client.get(self.file(self.waybill)).status_code, 409)
        self.assertEqual(self.client.get(self.file(self.waybill, 2)).status_code, 200)
        self.waybill.revisions.create(version=3, kind="waybill", number="НК-102", status="withdrawn")
        docs = self.client.get(self.point).json()["stops"][0]["documents"]
        current = next(doc for doc in docs if doc["id"] == str(self.waybill.pk))
        self.assertEqual((current["status"], current["version"]), ("withdrawn", 3))
        self.assertEqual(self.client.get(self.file(self.waybill, 2)).status_code, 404)


    def test_transfer_requires_review_of_the_current_order_and_documents(self):
        Delivery.objects.filter(pk=self.stop).update(status="in_transit")
        path = f"{API}/deliveries/{self.stop}"
        handover = {"version": 1, "action": "deliver", "reason": "Принято"}
        self.login("driver")

        def review_state():
            return self.client.get(self.point).json()["stops"][0]["review"]

        initial = review_state()
        self.assertTrue(initial["required"])
        self.assertEqual(self.post(path + "/actions", handover).json()["code"], "delivery_review_required")
        self.assertEqual(self.post(path + "/review", {"fingerprint": initial["fingerprint"]}).status_code, 200)
        self.assertFalse(review_state()["required"])

        self.waybill.revisions.create(version=2, kind="waybill", number="НК-102", status="available", payload=PDF)
        changed = review_state()
        self.assertTrue(changed["required"])
        self.assertEqual(self.post(path + "/review", {"fingerprint": initial["fingerprint"]}).json()["code"],
                         "delivery_review_changed")
        partial = handover | {"action": "partial", "actual_lines": [{"sku": "M", "quantity": 1}]}
        self.assertEqual(self.post(path + "/actions", partial).json()["code"], "delivery_review_required")
        self.assertEqual(self.post(path + "/review", {"fingerprint": changed["fingerprint"]}).status_code, 200)

        self.first.lines.update(quantity=3)
        current = review_state()
        self.assertTrue(current["required"])
        self.assertNotEqual(current["fingerprint"], changed["fingerprint"])
        self.login("other")
        self.assertEqual(self.post(path + "/review", {"fingerprint": current["fingerprint"]}).status_code, 404)
        self.login("driver")
        self.assertEqual(self.post(path + "/actions", handover).json()["code"], "delivery_review_required")
        payload = {"fingerprint": current["fingerprint"]}
        for _ in range(2):
            self.assertEqual(self.post(path + "/review", payload).json(), current | {"required": False})
        events = self.first.audit.filter(action="delivery_review_confirmed").order_by("pk")
        self.assertEqual(events.count(), 3)
        event = events.last()
        self.assertEqual((event.previous, event.current, event.reason), ("required", "confirmed", current["fingerprint"]))
        self.assertTrue(self.client.get(self.point).json()["stops"][1]["review"]["required"])
        self.assertEqual(self.post(path + "/actions", handover).json()["status"], "delivered")


    def test_partial_acceptance_preserves_recipient_and_discrepancies_through_warehouse_review(self):
        Delivery.objects.filter(pk=self.stop).update(status="in_transit")
        self.login("driver")
        base = f"{API}/deliveries/{self.stop}"
        review = self.client.get(self.point).json()["stops"][0]["review"]
        self.assertEqual(self.post(base + "/review", {"fingerprint": review["fingerprint"]}).status_code, 200)
        request = {"action": "partial", "version": 1, "reason": "Частичная приёмка",
                   "actual_lines": [{"sku": "M", "quantity": 1}]}
        self.assertEqual(self.post(base + "/actions", request).status_code, 400)
        request["acceptance"] = {"recipient": "Айгуль Т.", "line_reasons": {"M": "Повреждена упаковка"}}
        invalid = request | {"actual_lines": [{"sku": "M", "quantity": 3}]}
        self.assertEqual(self.post(base + "/actions", invalid).status_code, 400)
        action = self.client.post(base + "/actions", request, content_type="application/json",
                                  headers={"Idempotency-Key": "training-acceptance"})
        self.assertEqual(action.status_code, 200, action.content)
        snapshot = action.json()["acceptance"]
        self.assertEqual(snapshot["recipient"], "Айгуль Т.")
        self.assertEqual(snapshot["lines"], [{"sku": "M", "shipped": 2, "accepted": 1, "return_due": 1,
                                               "reason": "Повреждена упаковка"}])
        replay = self.client.post(base + "/actions", request, content_type="application/json",
                                  headers={"Idempotency-Key": "training-acceptance"})
        self.assertEqual(replay.json()["acceptance"], snapshot)
        self.assertEqual(self.first.lines.get().quantity, 2)
        self.assertEqual(self.client.get(self.point).json()["stops"][0]["acceptance"], snapshot)
        task = WarehouseReturn.objects.get(delivery_id=self.stop)
        self.login("warehouse")
        office = self.client.get("/office/returns/")
        self.assertContains(office, "Айгуль Т.")
        self.assertContains(office, "Повреждена упаковка")
        self.assertContains(office, "<dd>Учебный партнёр · Южная точка</dd>", html=True)
        self.assertContains(office, "<dt>Исполнитель доставки</dt><dd>driver</dd>", html=True)
        self.assertContains(office, "<dt>Возврат зафиксировал</dt><dd>driver</dd>", html=True)
        self.assertContains(office, "<dt>Причина возврата</dt><dd>Частичная приёмка</dd>", html=True)
        path = f"{API}/warehouse-returns/{task.pk}"
        received = self.post(path + "/receive", {"version": 1, "actual_lines": [{"sku": "M", "quantity": 1}]})
        self.assertEqual(received.status_code, 200, received.content)
        self.assertEqual(received.json()["acceptance"], snapshot)
        self.login("quality")
        assessed = self.post(path + "/quality", {"version": 2, "decision": "accounting_review", "reason": "Сверить"})
        self.assertEqual(assessed.status_code, 200, assessed.content)
        self.assertEqual(assessed.json()["acceptance"], snapshot)
        self.first.refresh_from_db()
        self.assertEqual(self.first.total_minor, 10000)


    def test_return_card_shows_current_delivery_documents_with_existing_access_rules(self):
        WarehouseReturn.objects.create(delivery_id=self.stop, expected_lines={"M": 1})
        self.waybill.revisions.create(version=2, kind="waybill", number="НК-102", status="withdrawn")
        self.document(self.first, self.north, "ДРУГАЯ-ТОЧКА", "waybill")
        page_url = f"/office/returns/?return_q={self.stop}"
        waybill_url = f"/office/finance/documents/{self.waybill.pk}/"
        invoice_url = f"/office/finance/documents/{self.invoice.pk}/"

        self.login("warehouse")
        page = self.client.get(page_url)
        for text in ("Документы исходного заказа из 1С", "НК-102", "Отозван"):
            self.assertContains(page, text)
        for text in ("НК-101", "ЭСФ-101", "ОБЩАЯ-НК", "ЧУЖАЯ-100", "ДРУГАЯ-ТОЧКА", waybill_url):
            self.assertNotContains(page, text)
        self.assertEqual(self.client.get(waybill_url).status_code, 403)

        director = get_user_model().objects.create_user("director")
        StaffProfile.objects.create(user=director, role="director")
        self.client.force_login(director)
        page = self.client.get(page_url)
        self.assertContains(page, f'href="{waybill_url}"')
        self.assertContains(page, f'href="{invoice_url}"')
        self.assertNotContains(page, f'href="{waybill_url}file/"')
        self.assertNotContains(page, "ДРУГАЯ-ТОЧКА")
        self.assertEqual(self.client.get(waybill_url).status_code, 200)
        self.assertEqual(self.client.get(f"{waybill_url}file/").status_code, 404)

    def test_finance_register_shows_only_returns_referred_by_quality(self):
        first = WarehouseReturn.objects.create(delivery_id=self.stop, status="received", version=2,
                                               expected_lines={"M": 2}, actual_lines={"M": 1})
        WarehouseReturn.objects.create(delivery=Delivery.objects.get(order=self.second), status="assessed",
                                       decision="quarantine", expected_lines={"M": 1})
        other = WarehouseReturn.objects.create(delivery=Delivery.objects.get(order=self.third), status="assessed",
                                               decision="accounting_review", assessed_at=timezone.now(),
                                               expected_lines={"M": 2}, actual_lines={"M": 2})
        self.login("quality")
        response = self.post(f"{API}/warehouse-returns/{first.pk}/quality", {
            "version": 2, "decision": "accounting_review", "reason": "Сверить количество по заказу",
        })
        self.assertEqual(response.status_code, 200, response.content)

        finance = get_user_model().objects.create_user("finance")
        finance.user_permissions.add(Permission.objects.get(codename="view_accountingdocument"))
        self.client.force_login(finance)
        path = "/office/finance/warehouse-returns/"
        page = self.client.get(path)
        self.assertContains(page, "Возвраты на учётной проверке")
        self.assertContains(page, str(self.first.pk))
        self.assertContains(page, str(self.third.pk))
        self.assertContains(page, "M · ожидалось 2 · принято на склад 2")
        self.assertNotContains(page, "осталось к сдаче 0")
        self.assertNotContains(page, str(self.second.pk))
        self.assertContains(page, "Сверить количество по заказу")
        self.assertContains(page, "Южная точка")
        self.assertContains(page, "Учебный партнёр")
        self.assertNotContains(page, "Принять на склад")
        filtered = self.client.get(path, {"q": str(self.stop)})
        self.assertContains(filtered, str(self.first.pk))
        self.assertContains(filtered, "M · ожидалось 2 · принято на склад 1 · осталось к сдаче 1")
        self.assertContains(filtered, "Решение зафиксировал: quality")
        self.assertNotContains(filtered, str(self.third.pk))
        self.assertContains(self.client.get(path, {"q": "invalid"}), "По заданным условиям возвратов нет")
        limited = self.client.get(path, {"limit": 1})
        self.assertContains(limited, str(self.first.pk))
        self.assertNotContains(limited, str(self.third.pk))
        self.assertContains(limited, "offset=1")
        start = self.client.get("/office/finance/documents/")
        self.assertContains(start, f'href="{path}"')
        self.assertEqual(self.client.post(path, {"id": first.pk}).status_code, 405)
        first.refresh_from_db()
        self.assertEqual((first.status, first.decision, first.version), ("assessed", "accounting_review", 3))
        self.assertEqual(other.decision, "accounting_review")

    def test_finance_register_rejects_staff_without_documents_permission(self):
        self.login("warehouse")
        path = "/office/finance/warehouse-returns/"
        self.assertEqual(self.client.get(path).status_code, 403)
        self.assertNotContains(self.client.get("/office/returns/"), f'href="{path}"')

    def test_expediter_closes_finished_route_without_clearing_return_or_payment_exceptions(self):
        report_path = self.path + "/expediter-report"
        close_path = self.path + "/close"
        Delivery.objects.filter(pk=self.stop).update(status="partial", actual_lines={"M": 1})
        Delivery.objects.filter(plan_id=self.path.split("/")[-1], order=self.third).update(status="delivered")
        self.third.payment_status = "paid"
        self.third.save(update_fields=["payment_status"])
        returned = WarehouseReturn.objects.create(delivery_id=self.stop, expected_lines={"M": 1, "P": 2})
        self.login("other")
        self.assertEqual(self.client.get(report_path).status_code, 404)
        self.assertEqual(self.post(close_path, {"version": 1}).status_code, 404)
        self.login("courier")
        self.assertEqual(self.client.get(report_path).status_code, 403)
        self.login("logist")
        self.assertEqual(self.post(close_path, {"version": 1}).status_code, 403)
        self.login("driver")
        report = self.client.get(report_path)
        self.assertEqual(report.status_code, 200, report.content)
        self.assertEqual(report.json()["counts"], {"active": 1, "delivered": 1, "partial": 1, "failed": 0})
        self.assertFalse(report.json()["can_close"])
        self.assertEqual(self.post(close_path, {"version": 1}).status_code, 409)

        Delivery.objects.filter(plan_id=self.path.split("/")[-1], order=self.second).update(status="cancelled")
        self.assertEqual(self.post(close_path, {"version": 9}).status_code, 409)
        closed = self.post(close_path, {"version": 1})
        self.assertEqual(closed.status_code, 200, closed.content)
        data = closed.json()
        self.assertTrue(data["closed_at"])
        self.assertFalse(data["can_close"])
        self.assertEqual(data["counts"], {"active": 0, "delivered": 1, "partial": 1, "failed": 0})
        self.assertEqual(data["stops"][0]["outstanding_return"], {"M": 1, "P": 2})
        self.assertTrue(data["stops"][0]["payment_unconfirmed"])
        self.assertFalse(data["stops"][1]["payment_unconfirmed"])
        self.assertEqual(self.post(close_path, {"version": 1}).json()["closed_at"], data["closed_at"])
        self.first.refresh_from_db()
        self.assertEqual((self.first.total_minor, self.first.payment_status), (10000, "unpaid"))

        self.login("warehouse")
        warehouse = self.post(f"{API}/warehouse-returns/{returned.pk}/receive", {"version": 1,
            "actual_lines": [{"sku": "M", "quantity": 1}, {"sku": "P", "quantity": 0}], "reason": "Не довезли"})
        self.assertEqual(warehouse.status_code, 200, warehouse.content)
        self.login("logist")
        latest = self.client.get(report_path).json()
        self.assertEqual(latest["closed_at"], data["closed_at"])
        self.assertEqual(latest["stops"][0]["outstanding_return"], {"P": 2})
        self.assertTrue(latest["stops"][0]["payment_unconfirmed"])
        office = self.client.get(f"/office/delivery-plans/?plan={data['id']}")
        self.assertContains(office, "Рейс закрыт")
        self.assertContains(office, "Остаток к сдаче")
        self.assertContains(office, "Оплата заказа не подтверждена")
