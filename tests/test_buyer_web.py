from django.contrib.auth import get_user_model
from django.test import Client, TestCase


from commerce.models import Favorite, Product, SavedAddress


class BuyerBrowserSessionTests(TestCase):
    def test_otp_grants_a_private_browser_session_only_with_csrf(self):
        browser = Client(enforce_csrf_checks=True)
        self.assertEqual(browser.get("/account/").status_code, 302)
        browser.get("/")
        csrf = browser.cookies["csrftoken"].value
        start = browser.post("/api/v1/auth/challenges", {"phone":"+996555001112"}, content_type="application/json")
        fields = {"id":start.json()["id"],"code":start.json()["demo_code"]}
        no_csrf = browser.post("/api/v1/auth/web-verify", fields, content_type="application/json")
        self.assertEqual(no_csrf.status_code, 403)
        accepted = browser.post("/api/v1/auth/web-verify", fields, content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(accepted.status_code, 200, accepted.content)
        self.assertNotIn("token", accepted.json())
        key = accepted.json()["account_id"]
        self.assertIsInstance(key, int)
        self.assertContains(browser.get("/"), f'data-cart-account="{key}"')
        self.assertContains(browser.get("/account/"), "+996555001112")
        self.assertNotContains(browser.get("/sitemap.xml"), "/account/")
        self.assertEqual(browser.get("/account/logout/").status_code, 405)
        csrf = browser.cookies["csrftoken"].value
        self.assertRedirects(browser.post("/account/logout/", HTTP_X_CSRFTOKEN=csrf), "/")
        self.assertEqual(browser.get("/account/").status_code, 302)


    def test_web_preferences_reuse_versioned_consent_history_and_csrf(self):
        buyer = get_user_model().objects.create_user("customer:+996555010188")
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(buyer)
        cabinet = browser.get("/account/")
        self.assertContains(cabinet, "Получать предложения")
        csrf = browser.cookies["csrftoken"].value
        data = {"flow": "profile", "version": 1, "name": "Айжан", "language": "ky", "marketing_opt_in": "on"}
        self.assertEqual(browser.post("/account/", data).status_code, 403)
        self.assertRedirects(browser.post("/account/", data, HTTP_X_CSRFTOKEN=csrf), "/account/")
        preferences = browser.get("/api/v1/me/profile").json()
        self.assertEqual(preferences["name"], "Айжан")
        self.assertTrue(preferences["marketing_opt_in"])
        data.pop("marketing_opt_in")
        stale = browser.post("/account/", data, HTTP_X_CSRFTOKEN=csrf)
        self.assertContains(stale, "Карточканы жаңыртып", status_code=409)
        self.assertRedirects(browser.post("/account/", data | {"version": 2}, HTTP_X_CSRFTOKEN=csrf), "/account/")
        history = browser.get("/api/v1/me/profile").json()["consent_history"]
        self.assertEqual([event["allowed"] for event in history], [False, True])

    def test_web_addresses_are_private_editable_and_available_at_checkout(self):
        users = get_user_model().objects
        buyer = users.create_user("customer:+996555010189")
        other = users.create_user("customer:+996555010190")
        self.client.force_login(buyer)
        data = {"flow": "address_create", "label": "Дом", "address": "Бишкек, личный адрес", "is_default": "on"}
        self.assertRedirects(self.client.post("/account/", data), "/account/")
        address = SavedAddress.objects.get(user=buyer)
        updated = data | {"flow": "address_edit", "address_id": str(address.pk), "version": 1, "label": "Офис"}
        self.assertRedirects(self.client.post("/account/", updated), "/account/")
        address.refresh_from_db()
        self.assertEqual(address.label, "Офис")
        self.assertContains(self.client.get("/"), "Бишкек, личный адрес")
        self.client.force_login(other)
        self.assertNotContains(self.client.get("/"), "Бишкек, личный адрес")
        self.assertEqual(self.client.post("/account/", updated | {"version": 2}).status_code, 404)
        self.client.force_login(buyer)
        self.assertRedirects(self.client.post("/account/", {"flow": "address_archive", "address_id": address.pk,
                                                          "version": 2}), "/account/")
        self.assertNotContains(self.client.get("/"), "Бишкек, личный адрес")

    def test_web_favorites_use_the_shared_profile_and_stay_private(self):
        users = get_user_model().objects
        buyer = users.create_user("customer:+996555010191")
        other = users.create_user("customer:+996555010192")
        product = Product.objects.create(external_id="liked", sku="LKD", name="Вареники с вишней",
                                         category="Вареники", unit="уп.", retail_price_minor=32000)
        path = f"/products/{product.pk}/"
        self.client.force_login(buyer)
        self.assertContains(self.client.get(path), "В избранное")
        self.assertRedirects(self.client.post(path, {"favorite": "add"}), path)
        self.assertContains(self.client.get("/account/"), product.name)
        self.assertEqual(self.client.get("/api/v1/me/favorites").json()["items"][0]["sku"], product.sku)
        self.client.force_login(other)
        self.assertNotContains(self.client.get("/account/"), product.name)
        self.client.force_login(buyer)
        self.assertRedirects(self.client.post(path, {"favorite": "remove"}), path)
        self.assertFalse(Favorite.objects.filter(user=buyer).exists())
