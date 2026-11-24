from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.urls import reverse

from commerce.models import CatalogTranslation, ContentPage, Product


class RecipeProductsTests(TestCase):
    office = "/office/content/"
    public = "/api/v1/content/public"
    recipe = "/pages/ky/buu-recipe/"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.editor = users.create_user("recipe-editor")
        cls.editor.user_permissions.add(Permission.objects.get(codename="change_contentpage"))
        cls.publisher = users.create_user("recipe-publisher")
        cls.publisher.user_permissions.add(Permission.objects.get(codename="publish_contentpage"))
        cls.buyer = users.create_user("customer:+996555017228")
        cls.manti = cls.make_product("RCP-MANTI", "Манты", 32900, available=8)
        cls.dough = cls.make_product("RCP-DOUGH", "Тесто для рецепта", 12000, available=0)
        CatalogTranslation.objects.create(product=cls.manti, language="ky", published={"name": "Буу мантысы"})

    @classmethod
    def make_product(cls, sku, name, price, *, available):
        return Product.objects.create(
            external_id=sku, sku=sku, name=name, category="Для рецепта",
            unit="уп.", retail_price_minor=price, available=available,
        )

    @staticmethod
    def draft(**fields):
        return {
            "action": "draft", "kind": "recipe", "language": "ky", "slug": "buu-recipe",
            "title": "Мантыны даярдоо", "body": "Бууга бышырыңыз.", "indexable": "on",
            "product_skus": "RCP-DOUGH RCP-MANTI",
        } | fields

    def office_draft(self, **fields):
        self.client.force_login(self.editor)
        result = self.client.post(self.office, self.draft(**fields))
        self.assertEqual(result.status_code, 302, result.content)
        return ContentPage.objects.get(slug="buu-recipe", language="ky")

    def publish(self, page, *, channels=("web", "mobile"), action="publish"):
        self.client.force_login(self.publisher)
        result = self.client.post(self.office, {
            "action": action, "id": page.pk, "version": page.version,
            "channels": list(channels), "reason": "Настройка рецепта",
        })
        self.assertEqual(result.status_code, 302, result.content)
        page.refresh_from_db()

    def mobile_items(self, **query):
        result = Client().get(self.public, {"channel": "mobile", "language": "ky", "kind": "recipe"} | query)
        self.assertEqual(result.status_code, 200, result.content)
        return result.json()["items"]

    def test_published_recipe_links_use_current_catalog_and_preserve_snapshot(self):
        page = self.office_draft()
        self.assertContains(self.client.get(self.office, {"page": page.pk}), "RCP-DOUGH RCP-MANTI")
        self.assertEqual(self.mobile_items(), [])
        self.publish(page)
        browser = Client()
        index = browser.get("/recipes/", {"language": "ky"})
        self.assertContains(index, self.recipe)
        self.assertContains(index, "Мантыны даярдоо")
        self.assertNotContains(browser.get("/recipes/", {"language": "ru"}), "Мантыны даярдоо")
        products = self.mobile_items()[0]["products"]
        self.assertEqual([row["sku"] for row in products], ["RCP-DOUGH", "RCP-MANTI"])
        self.assertEqual((products[1]["name"], products[1]["unit_price_minor"]), ("Буу мантысы", 32900))

        self.office_draft(id=page.pk, version=page.version, product_skus="RCP-DOUGH")
        Product.objects.filter(pk=self.manti.pk).update(retail_price_minor=35900)
        Product.objects.filter(pk=self.dough.pk).update(active=False)
        card_url = reverse("product_page", args=(self.manti.pk,))
        article = browser.get(self.recipe)
        self.assertContains(article, "Буу мантысы")
        self.assertContains(article, "359,00 сом")
        self.assertContains(article, card_url + "?language=ky")
        self.assertNotContains(article, "Тесто для рецепта")
        self.assertContains(browser.get(card_url, {"language": "ky"}), "Буу мантысы")
        current = self.mobile_items()[0]["products"]
        self.assertEqual([(row["sku"], row["unit_price_minor"]) for row in current], [("RCP-MANTI", 35900)])

        browser.force_login(self.buyer)
        added = browser.post(card_url, {
            "action": "add_to_cart", "cart_version": 0, "cart_account": self.buyer.pk, "quantity": 1,
        })
        self.assertEqual(added.status_code, 302)
        self.assertEqual(browser.get("/api/v1/cart").json()["lines"][0]["sku"], self.manti.sku)
        page.refresh_from_db()
        self.publish(page, action="withdraw")
        self.assertEqual(self.mobile_items(), [])
        self.assertEqual(browser.get(self.recipe).status_code, 404)
        self.assertNotContains(browser.get("/recipes/", {"language": "ky"}), "Мантыны даярдоо")

    def test_recipe_editor_validates_skus_and_channel_publication(self):
        self.client.force_login(self.editor)
        for skus in ("UNKNOWN", "RCP-MANTI RCP-MANTI"):
            with self.subTest(skus=skus):
                self.assertEqual(self.client.post(self.office, self.draft(product_skus=skus)).status_code, 400)
        self.assertEqual(ContentPage.objects.filter(slug="buu-recipe").count(), 0)
        page = self.office_draft(product_skus="RCP-MANTI")
        self.publish(page, channels=("web",))
        self.assertContains(Client().get(self.recipe), "Буу мантысы")
        self.assertEqual(self.mobile_items(), [])
