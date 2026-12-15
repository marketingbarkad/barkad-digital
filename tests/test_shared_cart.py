from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from commerce.access import new_session
from commerce.models import Order, Product


class SharedCartTests(TestCase):
    def setUp(self):
        accounts = get_user_model().objects
        self.buyer = accounts.create_user("customer:+996555000512")
        self.other = accounts.create_user("customer:+996555000513")
        self.staff = accounts.create_user("staff", is_staff=True)
        for sku in ("M", "P"):
            Product.objects.create(sku=sku, name=sku, external_id=sku, unit="уп.", category="Продукты",
                                   available=20, retail_price_minor=10000)
        self.web = Client(enforce_csrf_checks=True)
        self.web.force_login(self.buyer)
        self.web.get("/")
        self.csrf = {"HTTP_X_CSRFTOKEN": self.web.cookies["csrftoken"].value}
        self.mobile = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.buyer)["token"]}

    def send(self, client, path, data, headers):
        return client.post("/api/v1" + path, data, content_type="application/json", **headers)

    def update(self, version, **fields):
        response = self.send(self.client, "/cart", {"version": version, **fields}, self.mobile)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_cookie_and_bearer_share_cart_with_version_and_account_isolation(self):
        view = self.web.get("/api/v1/cart")
        self.assertEqual(view.status_code, 200)
        self.assertEqual(view.json(), {"version": 0, "lines": []})
        self.assertEqual(view["Cache-Control"], "no-store")
        add = {"version": 0, "action": "adjust", "sku": "M", "delta": 2}
        self.assertEqual(self.send(self.web, "/cart", add, {}).status_code, 403)
        web = self.send(self.web, "/cart", add, self.csrf)
        self.assertEqual(web.status_code, 200)
        self.assertEqual(self.client.get("/api/v1/cart", **self.mobile).json(), web.json())
        conflict = self.send(self.client, "/cart", add | {"sku": "P"}, self.mobile)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["code"], "version_conflict")
        self.assertEqual(conflict.json()["current_version"], 1)
        updated = self.update(1, action="adjust", sku="P", delta=1)
        self.assertEqual(self.web.get("/api/v1/cart").json(), updated)
        self.assertEqual([line["quantity"] for line in updated["lines"]], [2, 1])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get("/api/v1/cart").json()["lines"], [])
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get("/api/v1/cart").status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get("/api/v1/cart").status_code, 401)

    def test_cart_uses_current_retail_prices_without_changing_cart_version(self):
        self.update(0, action="replace", lines=[{"sku": "M", "quantity": 2}, {"sku": "P", "quantity": 1},
                                                 {"sku": "missing", "quantity": 1}])
        Product.objects.filter(sku="M").update(retail_price_minor=14550)
        Product.objects.filter(sku="P").update(active=False)

        snapshot = self.client.get("/api/v1/cart", **self.mobile).json()
        self.assertEqual(snapshot["version"], 1)
        self.assertEqual(snapshot["lines"], [
            {"sku": "M", "name": "M", "quantity": 2, "unit_price_minor": 14550},
            {"sku": "P", "name": "P", "quantity": 1},
            {"sku": "missing", "name": "missing", "quantity": 1},
        ])
        updated = self.update(1, action="adjust", sku="M", delta=1)
        self.assertEqual(updated["lines"][0]["unit_price_minor"], 14550)
        self.assertEqual(updated["lines"][0]["quantity"], 3)

    def test_guest_merge_and_one_time_legacy_import_preserve_quantities(self):
        self.update(0, action="import", lines=[{"sku": "M", "quantity": 2}])
        merged = self.update(1, action="merge", lines=[{"sku": "M", "quantity": 1}, {"sku": "P", "quantity": 3}])
        self.assertEqual(merged["lines"], [
            {"sku": "M", "name": "M", "quantity": 1, "unit_price_minor": 10000},
            {"sku": "P", "name": "P", "quantity": 3, "unit_price_minor": 10000},
        ])
        self.update(2, action="replace", lines=[])
        self.assertEqual(self.update(3, action="import", lines=[{"sku": "M", "quantity": 9}]),
                         {"version": 3, "lines": []})
        invalid = self.send(self.client, "/cart", {"version": 3, "action": "adjust", "sku": "M", "delta": True},
                            self.mobile)
        self.assertEqual(invalid.status_code, 400)

    def test_checkout_rejects_an_old_version_and_replay_does_not_clear_new_items(self):
        line = {"sku": "M", "quantity": 1}
        self.update(0, action="adjust", sku="M", delta=1)

        def quote(version, lines):
            return self.send(self.client, "/cart/quote", {"lines": lines, "cart_version": version}, self.mobile)

        self.assertEqual(quote(1, [line | {"quantity": 2}]).status_code, 409)
        original = quote(1, [line])
        self.assertEqual(original.status_code, 200, original.content)
        self.update(1, action="adjust", sku="P", delta=1)

        def checkout(estimate, key):
            return self.send(self.client, "/orders", {
                "quote": estimate.json()["quote"], "contact": "+996555000512",
                "address": "Бишкек", "payment_method": "cash_on_delivery",
            }, self.mobile | {"HTTP_IDEMPOTENCY_KEY": key})

        stale = checkout(original, "stale-cart")
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["code"], "cart_changed")
        self.assertFalse(Order.objects.exists())
        estimate = quote(2, [line, {"sku": "P", "quantity": 1}])
        accepted = checkout(estimate, "shared-cart")
        self.assertEqual(accepted.status_code, 201, accepted.content)
        self.assertEqual(self.web.get("/api/v1/cart").json(), {"version": 3, "lines": []})
        self.update(3, action="adjust", sku="P", delta=2)
        self.assertEqual(checkout(estimate, "shared-cart").status_code, 200)
        self.assertEqual(self.web.get("/api/v1/cart").json()["lines"], [{"sku": "P", "name": "P", "quantity": 2, "unit_price_minor": 10000}])


    def test_stale_browser_tab_cannot_read_or_modify_another_accounts_cart(self):
        self.update(0, action="adjust", sku="M", delta=1)
        wrong_tab = {"HTTP_X_CART_ACCOUNT": str(self.other.pk)}
        result = self.web.get("/api/v1/cart", **wrong_tab)
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.json()["code"], "cart_account_changed")
        payload = {"version": 1, "action": "adjust", "sku": "M", "delta": 1}
        changed = self.send(self.web, "/cart", payload, self.csrf | wrong_tab)
        self.assertEqual(changed.status_code, 409)
        quote = self.send(self.web, "/cart/quote", {
            "cart_version": 1, "lines": [{"sku": "M", "quantity": 1}],
        }, self.csrf | wrong_tab)
        self.assertEqual(quote.status_code, 409)
        self.assertEqual(self.web.get("/api/v1/cart").json()["lines"][0]["quantity"], 1)
