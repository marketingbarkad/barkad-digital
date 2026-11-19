from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.models import Product, StaffProfile


API = "/api/v1"


class AccountTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.buyer = get_user_model().objects.create_user("customer:+996555010105")
        cls.other = get_user_model().objects.create_user("other")
        cls.warehouse = get_user_model().objects.create_user("warehouse")
        cls.quality = get_user_model().objects.create_user("quality")
        cls.manager = get_user_model().objects.create_user("manager")
        for user, role in [(cls.warehouse, "warehouse"), (cls.quality, "quality"), (cls.manager, "manager")]:
            StaffProfile.objects.create(user=user, role=role)
        cls.product = Product.objects.create(external_id="test", sku="TEST", name="Манты", category="Учебное",
                                            unit="уп", retail_price_minor=10200, available=4)

    def post(self, path, data):
        return self.client.post(API + path, data, content_type="application/json")

    def test_customer_updates_own_profile_and_consent_history(self):
        self.client.force_login(self.buyer)
        profile = API + "/me/profile"
        response = self.client.get(profile)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()["marketing_opt_in"])
        self.assertEqual(response.json()["phone"], "+996555010105")
        result = self.post("/me/profile", {"name":"Покупатель","language":"ky","version":1,"marketing_opt_in":True})
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["version"], 2)
        self.assertEqual(self.post("/me/profile", {"name":"Покупатель","language":"ky","version":1,
                                                    "marketing_opt_in":False}).status_code, 409)
        result = self.post("/me/profile", {"name":"Покупатель","language":"ky","version":2,"marketing_opt_in":False})
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual([item["allowed"] for item in result.json()["consent_history"]], [False, True])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(profile).json()["name"], "")

    def test_addresses_hide_cross_account_and_only_one_default(self):
        self.client.force_login(self.buyer)
        def address(label):
            return self.post("/me/addresses", {"label":label, "address":"Бишкек, учебный адрес", "is_default":True})
        home = address("Дом")
        self.assertEqual(home.status_code, 201, home.content)
        office = address("Офис").json()
        listing = self.client.get(API + "/me/addresses").json()["items"]
        self.assertEqual([row["id"] for row in listing if row["is_default"]], [office["id"]])
        url = "/me/addresses/" + office["id"] + "/archive"
        self.client.force_login(self.other)
        self.assertEqual(self.post(url, {"version":office["version"]}).status_code, 404)
        self.client.force_login(self.buyer)
        self.assertEqual(self.post(url, {"version":office["version"]}).status_code, 200)
        self.assertEqual(len(self.client.get(API + "/me/addresses").json()["items"]), 1)

    def test_favorite_is_idempotent_and_reprices(self):
        self.client.force_login(self.buyer)
        path = "/me/favorites"
        for _ in range(2):
            response = self.post(path, {"sku":"TEST","selected":True})
            self.assertEqual(response.status_code, 200, response.content)
        Product.objects.filter(pk=self.product.pk).update(retail_price_minor=12500)
        data = self.client.get(API + path).json()["items"]
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["unit_price_minor"], 12500)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(API + path).json()["items"], [])

    def test_workspaces_respect_staff_roles(self):
        self.client.force_login(self.manager)
        self.assertContains(self.client.get("/office/support/"), "Претензии")
        self.assertEqual(self.client.get("/office/returns/").status_code, 403)
        for user in [self.warehouse, self.quality]:
            self.client.force_login(user)
            self.assertContains(self.client.get("/office/returns/"), "Возвраты на склад")
            self.assertEqual(self.client.get("/office/support/").status_code, 403)
