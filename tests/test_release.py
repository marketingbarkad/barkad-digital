import hashlib
import hmac
import json
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from commerce.access import new_session
from commerce.models import (
    Audit, Company, Delivery, GoPayPayment, Membership, Order, Outbox, Product, Site, SitePrice, StaffProfile, WarehouseReturn,
)


from .test_shipping import receive_full_handoff


API = "/api/v1"


@override_settings(BARKAD_1C_TOKEN="test-exchange-token", BARKAD_DEMO=True)
class ReleaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.customer = users.objects.create_user("buyer", password="Barkad-test-only-1")
        cls.other = users.objects.create_user("other", password="Barkad-test-only-2")
        cls.partner = users.objects.create_user("partner", password="Barkad-test-only-3")
        cls.manager = users.objects.create_user("manager", password="Barkad-test-only-4")
        cls.warehouse = users.objects.create_user("warehouse")
        cls.logist = users.objects.create_user("logist")
        cls.courier = users.objects.create_user("courier")
        cls.expediter = users.objects.create_user("expeditor")
        for user, role in [
            (cls.manager, "manager"), (cls.warehouse, "warehouse"), (cls.logist, "logist"),
            (cls.courier, "courier"), (cls.expediter, "expediter"),
        ]:
            StaffProfile.objects.create(user=user, role=role)
        cls.company = Company.objects.create(name="Test Company A")
        cls.site = Site.objects.create(company=cls.company, name="Branch A")
        cls.other_site = Site.objects.create(company=cls.company, name="Branch B")
        cls.foreign_site = Site.objects.create(company=Company.objects.create(name="Company B"), name="Branch C")
        Membership.objects.create(user=cls.partner, site=cls.site)
        cls.product = Product.objects.create(
            external_id="1c-test-1", sku="SKU-1", name="Манты", category="Заморозка",
            unit="уп.", retail_price_minor=12990, available=5, stock_version=10,
        )

    def post(self, path, data, **headers):
        return self.client.post(API + path, data, content_type="application/json", **headers)

    def quote(self, quantity=2, site=None):
        body = {"lines": [{"sku": self.product.sku, "quantity": quantity}]}
        if site is not None:
            body["site_id"] = str(site.pk)
        return self.post("/cart/quote", body)

    def order(self, key="first", quantity=2):
        self.client.force_login(self.customer)
        quote = self.quote(quantity).json()
        response = self.post("/orders", {
            "quote": quote["quote"], "contact": "+996555001001",
            "address": "Бишкек, тестовый адрес", "payment_method": "cash_on_delivery",
        }, HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def exchange(self, path, body):
        return self.post("/integration/1c" + path, body, HTTP_AUTHORIZATION="Bearer test-exchange-token")

    def accept_exchange(self, order):
        event = Outbox.objects.get(order_id=order["id"])
        result = self.exchange(f"/orders/{event.pk}/ack", {"external_id": "1c-order-1"})
        self.assertEqual(result.status_code, 200, result.content)

    def test_catalog_and_storefront_share_prices(self):
        found = self.client.get(API + "/catalog/products", {"q": "манты"}).json()["items"]
        self.assertEqual(found[0]["unit_price_minor"], 12990)
        self.assertEqual(found[0]["unit"], "уп.")
        self.assertContains(self.client.get("/"), "Манты")
        self.assertEqual(self.client.get(API + "/catalog/products", {"q": "other"}).json()["items"], [])

    def test_staff_role_comes_from_server_and_token_stops_when_blocked(self):
        result = self.post("/auth/login", {
            "username": "manager", "password": "Barkad-test-only-4", "role": "courier",
        })
        self.assertEqual(result.status_code, 200, result.content)
        token = result.json()["token"]
        headers = {"HTTP_AUTHORIZATION": "Bearer " + token}
        self.assertEqual(self.client.get(API + "/me/contexts", **headers).json()["role"], "manager")
        get_user_model().objects.filter(pk=self.manager.pk).update(is_active=False)
        self.assertEqual(self.client.get(API + "/me/contexts", **headers).status_code, 401)

    def test_phone_code_wrong_then_single_use(self):
        challenge = self.post("/auth/challenges", {"phone": "+996555001013"}).json()
        code = challenge["demo_code"]
        wrong = "012345" if code != "012345" else "123456"
        self.assertEqual(self.post("/auth/verify", {"id": challenge["id"], "code": wrong}).status_code, 400)
        result = self.post("/auth/verify", {"id": challenge["id"], "code": code})
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["role"], "customer")
        self.assertEqual(self.post("/auth/verify", {"id": challenge["id"], "code": code}).status_code, 409)

    def test_order_idempotency_outbox_and_scope(self):
        self.client.force_login(self.customer)
        quote = self.quote().json()
        headers = {"HTTP_IDEMPOTENCY_KEY": "checkout-1"}
        data = {"quote": quote["quote"], "contact": "+996555001001",
                "address": "Demo street 1", "payment_method": "cash_on_delivery"}
        first = self.post("/orders", data, **headers)
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(self.post("/orders", data, **headers).json(), first.json())
        conflict = self.post("/orders", {**data, "address": "Demo street 2"}, **headers)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(Outbox.objects.count(), 1)
        self.assertEqual(first.json()["total_minor"], 25980)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(API + "/orders/" + first.json()["id"]).status_code, 404)

    def test_shared_order_queue_preserves_the_originating_checkout_channel(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.customer)
        browser.get("/")
        csrf = {"HTTP_X_CSRFTOKEN": browser.cookies["csrftoken"].value}
        mobile = Client()
        bearer = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.customer)["token"]}
        self.client.force_login(self.customer)
        quote = self.quote(quantity=1).json()["quote"]
        payload = {
            "quote": quote, "contact": "+996555001001", "address": "Бишкек, учебный адрес",
            "payment_method": "cash_on_delivery",
        }

        def submit(client, key, headers, expected):
            response = client.post(API + "/orders", payload, content_type="application/json",
                                   HTTP_IDEMPOTENCY_KEY=key, **headers)
            self.assertEqual(response.status_code, expected, response.content)
            return response.json()

        web_order = submit(browser, "web-order", csrf, 201)
        app_order = submit(mobile, "mobile-order", bearer, 201)
        self.assertEqual(submit(mobile, "web-order", bearer, 200), web_order)
        self.assertEqual(submit(browser, "mobile-order", csrf, 200), app_order)
        self.assertEqual((web_order.get("source_channel"), app_order.get("source_channel")), ("web", "mobile"))
        self.assertEqual(Order.objects.count(), 2)
        self.assertEqual(Outbox.objects.count(), 2)

        legacy = Order.objects.create(user=self.customer, idempotency_key="legacy-order", request_hash="legacy",
                                      contact=payload["contact"], address=payload["address"], total_minor=12990,
                                      payment_method="cash_on_delivery")
        self.client.force_login(self.manager)
        response = self.client.get(API + "/orders")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual({row["id"]: row["source_channel"] for row in response.json()["items"]}, {
            web_order["id"]: "web", app_order["id"]: "mobile", str(legacy.pk): "unknown",
        })
        for order_id, label in ((web_order["id"], "Сайт"), (app_order["id"], "Приложение"),
                                (legacy.pk, "Не указан")):
            response = self.client.get(reverse("sales_order", args=(order_id,)))
            self.assertContains(response, f"<dt>Канал оформления</dt><dd>{label}</dd>", html=True)

    def test_old_quote_requires_new_confirmation(self):
        self.client.force_login(self.customer)
        quote = self.quote().json()
        Product.objects.filter(pk=self.product.pk).update(retail_price_minor=13500)
        result = self.post("/orders", {"quote": quote["quote"], "contact": "+996555001001",
                                       "address": "Demo street", "payment_method": "cash_on_delivery"},
                           HTTP_IDEMPOTENCY_KEY="price-check")
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.json()["code"], "quote_changed")
        self.assertFalse(Order.objects.exists())

    def test_retail_holds_prevent_oversubscription_without_changing_projection(self):
        self.order(quantity=4)
        self.client.force_login(self.other)
        self.assertEqual(self.quote(quantity=2).json()["code"], "insufficient_stock")
        self.product.refresh_from_db()
        self.assertEqual(self.product.available, 5)

    def test_catalog_and_quote_enforce_b2b_site_and_dedicated_price(self):
        self.client.force_login(self.partner)
        self.assertEqual(self.quote(site=self.site).json()["code"], "price_unavailable")
        for site in (self.other_site, self.foreign_site):
            self.assertEqual(self.quote(site=site).status_code, 404)
        self.client.force_login(self.other)
        self.assertEqual(self.quote(site=self.site).status_code, 404)

    def test_stale_1c_projection_does_not_overwrite_newer_stock(self):
        path = "/stock"
        body = {"external_id": self.product.external_id, "available": 9, "version": 11}
        self.assertEqual(self.post("/integration/1c" + path, body).status_code, 401)
        self.assertEqual(self.exchange(path, body).status_code, 200)
        stale = self.exchange(path, {**body, "available": 77, "version": 10})
        self.assertEqual(stale.json()["applied"], False)
        self.product.refresh_from_db()
        self.assertEqual(self.product.available, 9)

    def test_exchange_ack_is_repeatable_and_rejects_other_external_id(self):
        order = self.order()
        self.accept_exchange(order)
        self.accept_exchange(order)
        event = Outbox.objects.get(order_id=order["id"])
        change = self.exchange(f"/orders/{event.pk}/ack", {"external_id": "another-document"})
        self.assertEqual(change.status_code, 409)
        self.assertEqual(Order.objects.get(pk=order["id"]).payment_status, "unpaid")

    def test_operational_chain_and_independent_payment(self):
        order = self.order()
        self.client.force_login(self.manager)
        order_url = f"/orders/{order['id']}/actions"
        self.assertEqual(self.post(order_url, {"version": 1, "action": "confirm"}).status_code, 409)
        self.accept_exchange(order)
        self.client.force_login(self.manager)
        result = self.post(order_url, {"version": 1, "action": "confirm"})
        self.assertEqual(result.status_code, 200, result.content)
        order = result.json()
        self.assertEqual(self.post(order_url, {"version": 1, "action": "confirm"}).json()["code"], "version_conflict")
        self.client.force_login(self.warehouse)
        picking_url = f"/picking-tasks/{order['id']}/actions"
        started = self.post(picking_url, {"version": 1, "action": "start"})
        self.assertEqual(started.status_code, 200, started.content)
        ready = self.post(picking_url, {
            "version": 2, "action": "submit",
            "actual_lines": [{"sku": row["sku"], "quantity": row["quantity"]} for row in started.json()["lines"]],
            "packaging": {"packaging_intact": True, "label_readable": True},
        })
        self.assertEqual(ready.status_code, 200, ready.content)
        self.assertEqual(ready.json()["status"], "ready")
        self.client.force_login(self.logist)
        result = self.post("/routes", {"order_id": order["id"], "assignee_id": self.courier.pk})
        self.assertEqual(result.status_code, 201, result.content)
        delivery = result.json()
        self.client.force_login(self.expediter)
        self.assertEqual(self.client.get(API + "/my/deliveries").json()["items"], [])
        self.assertEqual(self.post(f"/deliveries/{delivery['id']}/actions", {"action": "collect", "version": 1}).status_code, 404)
        self.client.force_login(self.courier)
        receipt = Delivery.objects.get(pk=delivery["id"])
        receive_full_handoff(self.client, self.warehouse, receipt)
        for version, action in enumerate(("depart", "deliver"), start=receipt.version):
            result = self.post(f"/deliveries/{delivery['id']}/actions", {
                "version": version, "action": action, "reason": "Получил покупатель",
            })
            self.assertEqual(result.status_code, 200, result.content)
        order = Order.objects.get(pk=order["id"])
        self.assertEqual(Delivery.objects.get(order=order).status, "delivered")
        self.assertEqual(order.payment_status, "unpaid")
        self.assertGreaterEqual(Audit.objects.filter(order=order).count(), 7)

    def test_b2b_delivery_keeps_payment_and_accounting_balance_separate(self):
        Membership.objects.filter(user=self.partner, site=self.site).update(finance_access=True)
        order = Order.objects.create(
            user=self.partner, site=self.site, address="Учебная торговая точка", contact="",
            total_minor=21000, payment_method="cash_on_delivery", status="confirmed",
            exchange_status="acknowledged", idempotency_key="at-10", request_hash="test",
        )
        delivery = Delivery.objects.create(order=order, assignee=self.expediter, status="in_transit")
        balance = self.exchange(f"/finance/{self.site.pk}/balance", {
            "version": 1, "as_of": timezone.now().isoformat(), "debt_minor": 21000, "overdue_minor": 0,
        })
        self.assertEqual(balance.status_code, 200, balance.content)
        self.client.force_login(self.expediter)
        delivered = self.post(f"/deliveries/{delivery.pk}/actions", {
            "version": delivery.version, "action": "deliver", "reason": "Партнёр принял заказ",
        })
        self.assertEqual(delivered.status_code, 200, delivered.content)
        self.client.force_login(self.partner)
        finance = self.client.get(f"{API}/partner/sites/{self.site.pk}/finance")
        self.assertEqual(finance.json()["balance"]["debt_minor"], 21000)
        details = self.client.get(f"{API}/orders/{order.pk}").json()
        self.assertEqual((details["status"], details["payment_status"]), ("fulfilled", "unpaid"))
        self.assertEqual(details["tracking"]["stage"], "delivered")
        self.assertEqual(details["tracking"].get("payment_status_label"), "Ожидает оплаты")
        url = reverse("partner_order", args=(order.pk,))
        page = self.client.get(url)
        self.assertContains(page, "Заказ доставлен")
        self.assertContains(page, "Статус оплаты")
        self.assertContains(page, "Ожидает оплаты")
        Order.objects.filter(pk=order.pk).update(payment_status="paid")
        paid_page = self.client.get(url)
        self.assertContains(paid_page, "Заказ доставлен")
        self.assertContains(paid_page, "Оплачен")
        self.assertNotContains(paid_page, "Ожидает оплаты")

    def test_b2b_pilot_retries_exchange_before_partial_delivery_and_preserves_accounting(self):
        def checked(response, status=200):
            self.assertEqual(response.status_code, status, response.content)
            return response.json()

        Membership.objects.create(user=self.other, site=self.foreign_site, finance_access=True)
        Membership.objects.create(user=self.other, site=self.other_site, finance_access=True)
        SitePrice.objects.create(site=self.site, product=self.product, amount_minor=10500, multiple=2)
        self.client.force_login(self.partner)
        quote = checked(self.quote(quantity=2, site=self.site))
        checkout = {"quote": quote["quote"], "contact": "+996555001001",
                    "address": "Бишкек, учебная торговая точка", "payment_method": "cash_on_delivery"}
        order = checked(self.post("/orders", checkout, HTTP_IDEMPOTENCY_KEY="pilot-b2b"), 201)
        self.assertEqual((order["site_id"], order["total_minor"]), (str(self.site.pk), 21000))
        self.assertEqual((order["lines"][0]["unit_price_minor"], order["lines"][0]["quantity"]), (10500, 2))
        order_id = order["id"]
        self.assertEqual(checked(self.post("/orders", checkout, HTTP_IDEMPOTENCY_KEY="pilot-b2b"))["id"], order_id)

        exchange_headers = {"HTTP_AUTHORIZATION": "Bearer test-exchange-token"}
        feed = API + "/integration/1c/orders"
        first = checked(self.client.get(feed, {"cursor": "", "limit": 1}, **exchange_headers))["items"][0]
        self.assertEqual(first["payload"]["order_id"], order_id)
        event_id = first["id"]
        failed = checked(self.exchange(f"/orders/{event_id}/failure", {
            "version": first["version"], "kind": "transport", "error_code": "TIMEOUT",
        }))
        self.assertEqual(failed["state"], "transport_error")
        self.assertEqual(checked(self.client.get(feed, {"cursor": ""}, **exchange_headers))["items"], [])
        self.client.force_login(self.manager)
        order_path = f"/orders/{order_id}"
        confirm = {"version": order["version"], "action": "confirm"}
        self.assertEqual(self.post(order_path + "/actions", confirm).status_code, 409)
        operator = get_user_model().objects.create_superuser("pilot-operator")
        self.client.force_login(operator)
        checked(self.post(f"/office/integration/orders/{event_id}/retry", {
            "version": failed["version"], "reason": "Связь восстановлена",
        }))
        second = checked(self.client.get(feed, {"cursor": ""}, **exchange_headers))["items"][0]
        self.assertEqual((second["id"], second["payload"]), (event_id, first["payload"]))
        self.assertGreater(second["version"], first["version"])
        for _ in range(2):
            checked(self.exchange(f"/orders/{event_id}/ack", {"external_id": "PILOT-1C-B2B"}))
        self.assertEqual(Order.objects.filter(site=self.site).count(), 1)
        self.assertEqual(Outbox.objects.filter(order_id=order_id, state="acknowledged").count(), 1)
        history = self.client.get(f"/office/integrations/orders/{event_id}/")
        for label in ("Ошибка передачи", "Повтор запущен", "Подтверждён в 1С", "PILOT-1C-B2B"):
            self.assertContains(history, label)

        finance_feed = f"/finance/{self.site.pk}"
        now = timezone.now()
        checked(self.exchange(finance_feed + "/balance", {
            "version": 1, "as_of": now.isoformat(), "debt_minor": 21000, "overdue_minor": 0,
        }))
        pdf = b"%PDF-1.4\n% B2B pilot waybill\n%%EOF\n"
        document = checked(self.client.post(API + "/integration/1c" + finance_feed + "/documents", {
            "external_id": "PILOT-WAYBILL", "order_id": order_id, "version": 1, "kind": "waybill",
            "status": "available", "number": "НК-ПИЛОТ-1", "issued_on": timezone.localdate(now).isoformat(),
            "file": SimpleUploadedFile("pilot.pdf", pdf, content_type="application/pdf"),
        }, **exchange_headers))

        self.client.force_login(self.manager)
        registry_card = reverse("sales_order", args=(order_id,))
        self.assertContains(self.client.get(registry_card), "Подтвердить и передать на сборку")
        self.assertRedirects(self.client.post(registry_card, {"version": confirm["version"], "flow": "confirm"}),
                             registry_card)
        self.client.force_login(self.warehouse)
        picking = f"/picking-tasks/{order_id}/actions"
        lines = [{"sku": self.product.sku, "quantity": 2}]
        lots = [{"code": "PILOT-LOT-A", "quantity": 1}, {"code": "PILOT-LOT-B", "quantity": 1}]
        assigned = checked(self.post(f"/picking-tasks/{order_id}/assign", {
            "version": 1, "assignee_id": self.warehouse.pk, "quality_required": True,
        }))
        started = checked(self.post(picking, {"version": assigned["version"], "action": "start"}))
        packaging = {"packaging_intact": True, "label_readable": True}
        submitted = checked(self.post(picking, {
            "version": started["version"], "action": "submit", "actual_lines": [lines[0] | {"lots": lots}],
            "packaging": packaging,
        }))
        self.assertEqual(submitted["status"], "quality_pending")
        quality = get_user_model().objects.create_user("pilot-quality")
        StaffProfile.objects.create(user=quality, role="quality")
        self.client.force_login(quality)
        ready = checked(self.post(f"/picking-tasks/{order_id}/quality", {
            "version": submitted["version"], "decision": "accept", "reason": "Pilot inspection",
            "inspection": packaging | {"items_match": True, "quantity_verified": True}, "temperature_c": "-20.25",
        }))
        self.assertEqual(ready["status"], "ready")
        self.client.force_login(self.logist)
        plan = checked(self.post("/delivery-plans", {
            "name": "Пилот B2B", "day": timezone.localdate(now).isoformat(), "shift": "Утро", "vehicle": "Тест-01",
            "channel": "b2b", "capacity": 1, "assignee_id": self.expediter.pk, "order_ids": [order_id],
        }), 201)
        delivery = Delivery.objects.get(pk=plan["stops"][0]["id"])
        delivery_path = f"/deliveries/{delivery.pk}"
        self.client.force_login(self.expediter)
        receive_full_handoff(self.client, self.warehouse, delivery)
        departed = checked(self.post(delivery_path + "/actions", {"version": delivery.version, "action": "depart"}))
        point_path = f"/delivery-plans/{plan['id']}/sites/{self.site.pk}"
        stop = checked(self.client.get(API + point_path))["stops"][0]
        checked(self.post(delivery_path + "/review", {"fingerprint": stop["review"]["fingerprint"]}))
        mobile = Client()
        bearer = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.expediter)["token"]}
        partial_request = {
            "version": departed["version"], "action": "partial", "reason": "Частичная приёмка",
            "actual_lines": [{"sku": self.product.sku, "quantity": 1}], "temperature_c": "-18,75",
            "acceptance": {"recipient": "Айгуль Т.", "line_reasons": {self.product.sku: "Повреждена упаковка"}},
        }
        partial_url = API + delivery_path + "/actions"
        partial_headers = bearer | {"HTTP_IDEMPOTENCY_KEY": "pilot-partial"}
        partial = checked(mobile.post(partial_url, partial_request, content_type="application/json", **partial_headers))
        replay = checked(mobile.post(partial_url, partial_request, content_type="application/json", **partial_headers))
        self.assertEqual(replay, partial)
        self.assertEqual(Audit.objects.filter(delivery=delivery, action="delivery_partial").count(), 1)
        self.assertEqual(delivery.handoffs.get(status="confirmed").lots, {self.product.sku: lots})
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["acceptance"]["recipient"], "Айгуль Т.")
        self.assertEqual(partial["acceptance"]["lines"], [
            {"sku": self.product.sku, "shipped": 2, "accepted": 1, "return_due": 1, "reason": "Повреждена упаковка"},
        ])
        returned = WarehouseReturn.objects.get(delivery=delivery)
        self.assertEqual(returned.expected_lines, {self.product.sku: 1})
        self.client.force_login(self.warehouse)
        return_office = reverse("return_office")
        receipt_form = self.client.get(return_office)
        self.assertContains(receipt_form, "К возврату")
        self.assertContains(receipt_form, "Повреждена упаковка")
        self.assertRedirects(self.client.post(return_office, {
            "id": returned.pk, "version": returned.version, "quantity": 1, "condition": "damaged",
            "transport_notes": "Внутренняя отметка склада", "temperature_c": "-17.50",
        }), return_office)
        returned.refresh_from_db()
        self.assertEqual((returned.status, returned.actual_lines), ("received", {self.product.sku: 1}))

        self.client.force_login(quality)
        assessed = checked(self.post(f"/warehouse-returns/{returned.pk}/quality", {
            "version": returned.version, "decision": "accounting_review", "reason": "Pilot return inspection",
            "temperature_c": "-17.25",
        }))
        self.assertEqual(assessed["actual_lines"], {self.product.sku: 1})

        director = get_user_model().objects.create_user("pilot-b2b-director")
        StaffProfile.objects.create(user=director, role="director")
        self.client.force_login(director)
        director_card = self.client.get(registry_card)
        self.assertContains(director_card, "Передать на учётную проверку")
        self.assertContains(director_card, f"{self.product.sku} · ожидается 1 · принято 1")
        dashboard = self.client.get(reverse("office"), {"channel": "b2b"})
        partial_metric = next(row for row in dashboard.context["delivery_today"]["cards"] if row["code"] == "partial")
        self.assertEqual(partial_metric["count"], 1)
        self.assertContains(self.client.get(reverse("delivery_control") + "?" + partial_metric["query"]), order_id)

        route = self.client.get(reverse("delivery_plan_office"), {"plan": delivery.plan_id})
        stop_path = f'{reverse("delivery_control")}?plan_id={delivery.plan_id}&delivery_id={delivery.pk}'
        self.assertContains(route, stop_path.replace("&", "&amp;"))
        cold_path = reverse("order_cold_chain", args=(order_id,)) + f"?delivery_id={delivery.pk}"
        self.assertContains(self.client.get(stop_path), cold_path)
        history = self.client.get(cold_path)
        for temperature in ("-20,25", "-18,75", "-17,50", "-17,25"):
            self.assertContains(history, temperature)

        self.client.force_login(self.partner)
        visible_order = checked(self.client.get(API + order_path))
        self.assertEqual((visible_order["status"], visible_order["payment_status"], visible_order["total_minor"]),
                         ("exception", "unpaid", 21000))
        self.assertEqual(visible_order["lines"], order["lines"])
        tracking = visible_order["tracking"]
        self.assertEqual((tracking["stage"], tracking["label"]), ("partial", "Заказ принят частично"))
        self.assertEqual(tracking["events"][-1]["event"], "delivery_partial")
        self.assertIn("Заказ передан экспедитору", [row["label"] for row in tracking["events"]])
        customer_page = reverse("partner_order", args=(order_id,))
        page = self.client.get(customer_page)
        self.assertContains(page, "Заказ принят частично")
        self.assertIn('aria-labelledby="partner-partial-delivery"', page.content.decode())
        summary = page.content.decode().split('aria-labelledby="partner-partial-delivery"', 1)[1].split('</section>', 1)[0]
        for label in ("Отгружено", "Принято", "К возврату"):
            self.assertIn(label, summary)
        self.assertInHTML(f"<tr><th scope='row'>{self.product.sku}</th><td>2</td><td>1</td><td>1</td></tr>", summary.split('>', 1)[1])
        self.assertEqual(visible_order["partial_delivery_lines"], [
            {"sku": self.product.sku, "shipped": 2, "accepted": 1, "return_due": 1},
        ])
        for private in ("Айгуль Т.", "Повреждена упаковка", "Внутренняя отметка склада"):
            self.assertNotContains(page, private)
            self.assertNotIn(private, str(visible_order))
        self.assertEqual(visible_order["claim_eligible_lines"], {self.product.sku: 1})
        self.assertContains(page, f'value="{self.product.sku}" data-claim-limit="1"')
        self.assertContains(page, 'name="quantity" type="number" min="1" max="1"')
        claim = {"order_id": order_id, "sku": self.product.sku, "reason": "Accepted item was damaged"}
        oversized = self.post("/claims", claim | {"quantity": 2}, HTTP_IDEMPOTENCY_KEY="pilot-over-limit")
        self.assertEqual(oversized.json()["code"], "claim_quantity")
        registered = checked(self.post("/claims", claim | {"quantity": 1}, HTTP_IDEMPOTENCY_KEY="pilot-claim"), 201)
        self.assertEqual(registered["claim_eligible_lines"], {})
        finance_url = f"{API}/partner/sites/{self.site.pk}/finance"
        download = finance_url + f"/documents/{document['id']}/file"
        self.assertEqual(self.client.get(download).status_code, 404)
        Membership.objects.filter(user=self.partner, site=self.site).update(finance_access=True)
        financials = checked(self.client.get(finance_url))
        self.assertEqual(financials["balance"]["debt_minor"], 21000)
        self.assertEqual(financials["documents"], [document | {"order_path": customer_page}])
        self.assertEqual(self.client.get(download).content, pdf)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(customer_page).status_code, 404)
        self.assertEqual(self.client.get(API + order_path).status_code, 404)
        self.assertEqual(self.client.get(finance_url).status_code, 404)
        self.assertEqual(self.client.get(download).status_code, 404)

    @override_settings(BARKAD_GOPAY_TEST_ENABLED=True, BARKAD_GOPAY_TEST_API_KEY="pilot-key",
                       BARKAD_GOPAY_TEST_SECRET="pilot-request", BARKAD_GOPAY_WEBHOOK_SECRET="pilot-webhook")
    def test_b2c_pilot_from_shared_cart_through_gopay_and_delivery(self):
        browser = Client(enforce_csrf_checks=True)
        buyer = get_user_model().objects.create_user("customer:+996555001001")
        browser.force_login(buyer)
        browser.get("/")
        csrf = {"HTTP_X_CSRFTOKEN": browser.cookies["csrftoken"].value}
        mobile = Client()
        bearer = {"HTTP_AUTHORIZATION": "Bearer " + new_session(buyer)["token"]}

        def checked(response, expected=200):
            self.assertEqual(response.status_code, expected, response.content)
            return response.json()

        def post(client, path, data, **headers):
            return client.post(API + path, data, content_type="application/json", **headers)

        line = {"sku": self.product.sku, "quantity": 2}
        checked(post(browser, "/cart", {"version": 0, "action": "adjust", "sku": line["sku"], "delta": 1}, **csrf))
        cart = checked(post(mobile, "/cart", {"version": 1, "action": "adjust", "sku": line["sku"], "delta": 1}, **bearer))
        self.assertEqual(checked(browser.get(API + "/cart")), cart)
        self.assertEqual(cart["lines"], [line | {
            "name": self.product.name, "unit_price_minor": self.product.retail_price_minor,
        }])
        quote = checked(post(browser, "/cart/quote", {"lines": [line], "cart_version": cart["version"]}, **csrf))
        order = checked(post(browser, "/orders", {
            "quote": quote["quote"], "address": "Бишкек, учебный адрес", "contact": "+996555001001",
            "payment_method": "gopay",
        }, HTTP_IDEMPOTENCY_KEY="pilot-b2c-gopay", **csrf), 201)
        order_id = order["id"]
        path = f"/orders/{order_id}"
        payment_path = path + "/payment"
        buyer_page = reverse("buyer_order", args=(order_id,))
        self.assertEqual(order["total_minor"], 25980)
        self.assertContains(browser.get("/account/"), buyer_page)
        self.assertEqual([row["id"] for row in checked(mobile.get(API + "/orders", **bearer))["items"]], [order_id])
        self.assertEqual(checked(browser.get(API + "/cart"))["lines"], [])
        self.assertEqual(checked(mobile.get(API + "/cart", **bearer))["lines"], [])
        self.assertEqual(post(mobile, payment_path, {}, **bearer).status_code, 409)
        self.accept_exchange(order)

        provider_id = "ab" * 16
        payment_data = {"order_id": Order.objects.get(pk=order_id).pk.hex, "amount": "259.80",
                        "payment_id": provider_id, "testing_mode": True,
                        "checkout_url": f"https://pay.gopay.kg/p/{provider_id}/"}
        reply = {"status": "OK", "code": "0000", "data": payment_data | {"status": "CREATED"}}
        with patch("commerce.provider_http.post", return_value=json.dumps(reply).encode()) as gateway:
            payment = checked(post(mobile, payment_path, {}, **bearer), 201)
            self.assertEqual(checked(post(mobile, payment_path, {}, **bearer))["id"], payment["id"])
            self.assertEqual(gateway.call_count, 1)
            self.assertEqual(json.loads(gateway.call_args.args[2])["amount"], "259.80")
        self.assertEqual((payment["amount_minor"], payment["currency"]), (order["total_minor"], "KGS"))
        self.assertContains(browser.get(buyer_page, {"status": "COMMITTED"}), payment_data["checkout_url"])
        self.assertEqual(checked(mobile.get(API + path, **bearer))["payment_status"], "unpaid")
        self.client.force_login(self.manager)
        confirm = {"version": 1, "action": "confirm"}
        self.assertEqual(self.post(path + "/actions", confirm).status_code, 409)

        notification = {"event": "payment.committed", "data": payment_data | {"status": "COMMITTED"}}
        raw = json.dumps(notification).encode()
        digest = hmac.new(b"pilot-webhook", b"pilot-b2c\n" + raw + b"\n", hashlib.sha512).hexdigest().upper()
        gateway_client = Client()
        for signature, status in (("bad", 401), (digest, 200), (digest, 200)):
            response = post(gateway_client, "/payments/gopay/events", raw,
                            HTTP_GOPAY_NONCE="pilot-b2c", HTTP_GOPAY_SIGNATURE=signature)
            self.assertEqual(response.status_code, status, response.content)
        self.assertEqual(Audit.objects.filter(order_id=order_id, action="gopay_test_paid").count(), 1)
        self.assertEqual(GoPayPayment.objects.filter(order_id=order_id).count(), 1)
        checked(self.post(path + "/actions", confirm))
        self.client.force_login(self.warehouse)
        picking = f"/picking-tasks/{order_id}/actions"
        started = checked(self.post(picking, {"action": "start", "version": 1}))
        checked(self.post(picking, {"action": "submit", "version": started["version"], "actual_lines": [line],
                                    "packaging": {"packaging_intact": True, "label_readable": True}}))
        self.client.force_login(self.logist)
        route = checked(self.post("/routes", {"order_id": order_id, "assignee_id": self.courier.pk}), 201)
        self.client.force_login(self.courier)
        delivery = Delivery.objects.get(pk=route["id"])
        receive_full_handoff(self.client, self.warehouse, delivery)
        actions = f"/deliveries/{delivery.pk}/actions"
        departed = checked(self.post(actions, {"action": "depart", "version": delivery.version}))
        checked(self.post(actions, {"action": "deliver", "version": departed["version"], "reason": "Получил покупатель"}))

        detail = checked(mobile.get(API + path, **bearer))
        self.assertEqual((detail["tracking"]["stage"], detail["payment_status"], detail["total_minor"]),
                         ("delivered", "test_paid", order["total_minor"]))
        page = browser.get(buyer_page)
        for text in ("Заказ доставлен", "Тестовая оплата подтверждена.", "259,80 сом"):
            self.assertContains(page, text)
        self.client.force_login(self.manager)
        registry = checked(self.client.get(API + "/orders"))["items"][0]
        self.assertEqual((registry["id"], registry["status"], registry["payment_status"], registry["exchange_status"]),
                         (order_id, "fulfilled", "test_paid", "acknowledged"))
        office = self.client.get(reverse("sales_order", args=(order_id,)))
        self.assertContains(office, "Выполнен")
        self.assertContains(office, "Тестовая оплата подтверждена")
        self.assertContains(office, "В 1С")

    def test_checkout_rejects_unauthenticated_and_bad_json(self):
        self.assertEqual(self.post("/orders", {}).status_code, 401)
        self.client.force_login(self.customer)
        response = self.client.post(API + "/cart/quote", "{", content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.quote(quantity=True).json()["code"], "invalid_input")
