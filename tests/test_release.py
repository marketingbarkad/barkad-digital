from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from commerce.models import (
    Audit, Company, Delivery, Membership, Order, Outbox, Product, Site, StaffProfile,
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

    def test_checkout_rejects_unauthenticated_and_bad_json(self):
        self.assertEqual(self.post("/orders", {}).status_code, 401)
        self.client.force_login(self.customer)
        response = self.client.post(API + "/cart/quote", "{", content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.quote(quantity=True).json()["code"], "invalid_input")
