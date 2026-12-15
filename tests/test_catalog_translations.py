from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase

from commerce.access import new_session
from commerce.models import HomeBlock, Product


class CatalogTranslationTests(TestCase):
    office = "/office/content/catalog-translations/"
    catalog = "/api/v1/catalog/products"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.editor = users.create_user("translation-editor")
        cls.editor.user_permissions.add(Permission.objects.get(codename="change_contentpage"))
        cls.publisher = users.create_user("translation-publisher")
        cls.publisher.user_permissions.add(Permission.objects.get(codename="publish_contentpage"))
        cls.buyer = users.create_user("customer:+996555017195")
        cls.product = Product.objects.create(
            external_id="item-original", sku="MNT-007", name="Манты с тыквой", description="Описание исходного товара",
            category="Полуфабрикаты", unit="уп.", retail_price_minor=27100, available=12,
        )
        cls.other = Product.objects.create(
            external_id="other", sku="PLM-008", name="Пельмени", category="Полуфабрикаты",
            unit="уп.", retail_price_minor=31000, available=5,
        )

    def product_fields(self, version=0, **changes):
        return {"kind": "product", "product_id": self.product.pk, "language": "ky", "version": version,
                "action": "draft", "name": "Ашкабак мантысы", "description": "Бууга бышырыңыз."} | changes

    def publish(self, payload):
        self.client.force_login(self.editor)
        self.assertEqual(self.client.post(self.office, payload).status_code, 302)
        self.client.force_login(self.publisher)
        self.assertEqual(self.client.post(self.office, payload | {"action": "publish", "version": 1}).status_code, 302)

    def items(self, **query):
        response = Client().get(self.catalog, query)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["items"]

    def test_draft_publication_fallback_and_independent_languages(self):
        payload = self.product_fields()
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(self.office).status_code, 403)
        self.client.force_login(self.editor)
        self.assertContains(self.client.get(self.office), "Нет перевода")
        self.assertEqual(self.client.post(self.office, payload).status_code, 302)
        release = payload | {"action": "publish", "version": 1}
        self.assertEqual(self.client.post(self.office, release).status_code, 403)
        self.assertEqual(self.items(language="ky", q="ашкабак"), [])
        self.assertEqual(self.items(language="ky", q="mnt-007")[0]["name"], "Манты с тыквой")
        self.client.force_login(self.publisher)
        self.assertEqual(self.client.post(self.office, release).status_code, 302)
        self.assertEqual(self.client.post(self.office, release).status_code, 409)
        self.publish(self.product_fields(language="ru", name="Манты домашние", description=""))
        texts = self.items(language="ky", q="АШКАБАК")
        self.assertEqual([row["name"] for row in texts], ["Ашкабак мантысы"])
        self.assertEqual(texts[0]["description"], "Бууга бышырыңыз.")
        self.assertEqual(self.items(language="ru", q="домашние")[0]["description"], "Описание исходного товара")
        self.assertEqual(self.items(language="ky", q="пельмени")[0]["name"], "Пельмени")
        self.client.force_login(self.editor)
        draft = self.product_fields(version=2, name="Жаңы черновик")
        self.assertEqual(self.client.post(self.office, draft).status_code, 302)
        self.assertContains(self.client.get(self.office, {"product_id": self.product.pk}), "Черновик")
        self.assertEqual(self.items(language="ky", q="жаңы"), [])
        self.assertEqual(self.items(language="ky", q=self.product.sku)[0]["name"], "Ашкабак мантысы")
        self.client.force_login(self.publisher)
        self.assertEqual(self.client.post(self.office, draft | {"action": "withdraw", "version": 3}).status_code, 302)
        self.assertEqual(self.items(language="ky", q=self.product.sku)[0]["name"], "Манты с тыквой")

    def test_category_key_and_product_identity_are_shared_between_site_flutter_and_cart(self):
        self.publish(self.product_fields())
        self.publish({"kind": "category", "category": self.product.category, "language": "ky", "version": 0,
                      "action": "draft", "name": "Жарым фабрикаттар"})
        HomeBlock.objects.create(
            language="ky", kind="collection", title="Тандоо", website=True, mobile=True, enabled=True,
            product_ids=[str(self.product.pk)], updated_by=self.publisher,
        )
        mobile_home = Client().get("/api/v1/content/home", {"channel": "mobile", "language": "ky"}).json()
        self.assertIn({"key": self.product.category, "label": "Жарым фабрикаттар"}, mobile_home["category_items"])
        self.assertEqual(mobile_home["blocks"][0]["products"][0]["name"], "Ашкабак мантысы")
        browser = Client()
        home = browser.get("/", {"language": "ky"})
        self.assertContains(home, "Жарым фабрикаттар")
        page = browser.get("/", {"category": self.product.category, "q": "АШКАБАК"})
        self.assertContains(page, "Ашкабак мантысы")
        self.assertNotContains(page, "Пельмени")
        self.assertContains(browser.get(f"/products/{self.product.pk}/"), "Бууга бышырыңыз.")
        self.assertEqual(self.items(language="ky", sku=[self.product.sku])[0]["name"], "Ашкабак мантысы")
        self.assertEqual(len(self.items(language="ky", sku=[self.product.sku])), 1)
        browser.force_login(self.buyer)
        line = {"sku": self.product.sku, "quantity": 2}
        route = "/api/v1/cart"
        changed = browser.post(route + "?language=ky", {"version": 0, "action": "adjust", "sku": self.product.sku, "delta": 2},
                               content_type="application/json")
        self.assertEqual(changed.status_code, 200, changed.content)
        priced_line = line | {"unit_price_minor": 27100}
        self.assertEqual(changed.json(), {"version": 1, "lines": [priced_line | {"name": "Ашкабак мантысы"}]})
        headers = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.buyer)["token"]}
        mobile = Client().get(route, {"language": "ru"}, **headers).json()
        self.assertEqual(mobile, {"version": 1, "lines": [priced_line | {"name": "Манты с тыквой"}]})
        quote = browser.post(route + "/quote", {"cart_version": 1, "lines": [line]}, content_type="application/json")
        self.assertEqual(quote.status_code, 200, quote.content)
        self.assertEqual(quote.json()["total_minor"], 54200)
        self.product.refresh_from_db()
        self.assertEqual((self.product.external_id, self.product.name, self.product.available),
                         ("item-original", "Манты с тыквой", 12))
