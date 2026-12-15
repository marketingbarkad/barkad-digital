from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.urls import reverse

from commerce.access import new_session
from commerce.models import Company, Membership, Product, Site, SitePrice


class ProductDetailsTests(TestCase):
    office = "/office/content/catalog-translations/"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.editor = users.create_user("details-editor")
        cls.editor.user_permissions.add(Permission.objects.get(codename="change_contentpage"))
        cls.publisher = users.create_user("details-publisher")
        cls.publisher.user_permissions.add(Permission.objects.get(codename="publish_contentpage"))
        cls.buyer = users.create_user("customer:+996555017197")
        cls.product = Product.objects.create(
            external_id="details-original", sku="DETAIL-1", name="Манты", category="Заморозка",
            description="Описание с упаковки", unit="уп.", retail_price_minor=32900, available=2,
        )

    @property
    def card(self):
        return reverse("product_page", args=(self.product.pk,))

    @property
    def api_card(self):
        return f"/api/v1/catalog/products/{self.product.pk}"

    def publish(self, language, **fields):
        payload = {"kind": "product", "product_id": self.product.pk,
                   "language": language, "version": 0, "action": "draft"} | fields
        self.client.force_login(self.editor)
        edit = self.client.get(self.office, {"product_id": self.product.pk, "language": language})
        self.assertContains(edit, 'name="ingredients"')
        self.assertEqual(self.client.post(self.office, payload).status_code, 302)
        release = payload | {"action": "publish", "version": 1}
        self.assertEqual(self.client.post(self.office, release).status_code, 403)
        self.client.force_login(self.publisher)
        self.assertEqual(self.client.post(self.office, release).status_code, 302)

    def test_cards_use_only_published_characteristics_with_field_fallback(self):
        self.publish("source", package="450 г", ingredients="Тыква и тесто",
                     storage="При −18 °C", shelf_life="180 дней")
        self.publish("ru", ingredients="Тыква, мука и соль")
        self.publish("ky", name="Ашкабак мантысы", ingredients="Ашкабак жана камыр")
        self.client.force_login(self.editor)
        response = self.client.post(self.office, {
            "kind": "product", "product_id": self.product.pk, "language": "ky", "version": 2,
            "action": "draft", "ingredients": "Жаңы черновик",
        })
        self.assertEqual(response.status_code, 302)
        storefront = Client()
        storefront.get("/", {"language": "ky"})
        page = storefront.get(self.card)
        self.assertContains(page, "Ашкабак мантысы")
        self.assertContains(page, "Курамы")
        self.assertContains(page, "Ашкабак жана камыр")
        self.assertContains(page, "При −18 °C")
        self.assertNotContains(page, "Жаңы черновик")
        self.assertNotContains(page, "Азыктык баалуулугу")
        ru = storefront.get(self.api_card, {"language": "ru"})
        ky = storefront.get(self.api_card, {"language": "ky"})
        self.assertEqual(ru.status_code, 200)
        self.assertEqual(ky.status_code, 200)
        self.assertEqual(ru.json()["characteristics"]["ingredients"], "Тыква, мука и соль")
        self.assertEqual(ky.json()["characteristics"], {
            "package": "450 г", "ingredients": "Ашкабак жана камыр",
            "storage": "При −18 °C", "shelf_life": "180 дней",
        })
        self.assertEqual((ky.json()["sku"], ky.json()["unit_price_minor"], ky.json()["unit"]),
                         (self.product.sku, 32900, "уп."))
        self.product.active = False
        self.product.save(update_fields=["active"])
        self.assertEqual(storefront.get(self.api_card).status_code, 404)
        self.assertEqual(storefront.get(self.card).status_code, 404)

    def test_catalog_card_keeps_price_stock_and_action_together(self):
        page = self.client.get("/", {"q": self.product.sku})
        self.assertContains(page, 'class="product-purchase"')
        self.assertContains(page, 'data-minor="32900"')
        self.assertContains(page, 'data-sku="DETAIL-1"')
        self.product.available = 0
        self.product.save(update_fields=["available"])
        sold_out = self.client.get("/", {"q": self.product.sku})
        self.assertContains(sold_out, 'data-sku="DETAIL-1" data-name="Манты" disabled')

    def test_card_links_to_visible_information_sections_in_kyrgyz(self):
        self.publish("source", package="450 г")
        browser = Client()
        browser.get("/", {"language": "ky"})
        page = browser.get(self.card, {"from_catalog": "1", "in_stock": "1", "sort": "price_asc"})
        self.assertContains(page, 'href="#product-characteristics"')
        self.assertContains(page, 'href="#product-reviews"')
        self.assertContains(page, 'id="product-overview"')
        self.assertContains(page, 'id="product-cart-form"')
        self.assertIn("in_stock=1", page.context["catalog_url"])
        self.assertIn("sort=price_asc", page.context["catalog_url"])

    def test_web_card_and_mobile_update_the_same_cart_and_respect_current_stock(self):
        browser = Client()
        browser.force_login(self.buyer)
        self.assertContains(browser.get(self.card), 'name="cart_version"')
        form = {"action": "add_to_cart", "cart_version": 0, "cart_account": self.buyer.pk, "quantity": 1}
        self.assertEqual(browser.post(self.card, form).status_code, 302)
        auth = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.buyer)["token"]}
        mobile = Client()
        snapshot = mobile.get("/api/v1/cart", **auth).json()
        self.assertEqual(snapshot["version"], 1)
        self.assertEqual(snapshot["lines"][0]["quantity"], 1)
        self.assertEqual(browser.post(self.card, form).status_code, 409)
        change = {"version": 1, "action": "add_product", "sku": self.product.sku, "delta": 1}
        response = mobile.post("/api/v1/cart", change, content_type="application/json", **auth)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertContains(browser.get(self.card), "В корзине: 2")
        self.assertEqual(browser.post(self.card, form | {"cart_version": 2}).status_code, 409)
        self.assertEqual(mobile.post("/api/v1/cart", change | {"version": 2},
                                     content_type="application/json", **auth).json()["code"], "out_of_stock")
        self.assertEqual(mobile.get("/api/v1/cart", **auth).json()["lines"],
                         [{"sku": self.product.sku, "name": "Манты", "quantity": 2,
                           "unit_price_minor": self.product.retail_price_minor}])

    def test_wholesale_card_uses_only_prices_and_related_products_of_selected_site(self):
        self.publish("source", package="450 г")
        user = get_user_model().objects.create_user("wholesale-card")
        company = Company.objects.create(name="Оптовый покупатель")
        north = Site.objects.create(company=company, name="Север")
        south = Site.objects.create(company=company, name="Юг")
        foreign = Site.objects.create(company=company, name="Чужая точка")
        for site in (north, south):
            Membership.objects.create(site=site, user=user)
        SitePrice.objects.create(site=north, product=self.product, amount_minor=18000, multiple=2)
        SitePrice.objects.create(site=south, product=self.product, amount_minor=21000, multiple=3)
        related = Product.objects.create(
            external_id="details-related-wholesale", sku="DETAIL-2", name="Пельмени",
            category=self.product.category, unit="уп.", retail_price_minor=50000, available=12,
        )
        SitePrice.objects.create(site=north, product=related, amount_minor=25000, multiple=4)
        headers = {"Authorization": f"Bearer {new_session(user)['token']}"}
        client = Client()

        def read(site, path=self.api_card):
            return client.get(path, {"site_id": site.pk}, headers=headers)

        self.assertEqual(client.get(self.api_card, {"site_id": north.pk}).status_code, 401)
        self.assertEqual(read(foreign).status_code, 404)
        north_card = read(north)
        self.assertEqual(north_card.status_code, 200)
        self.assertIn("no-store", north_card["Cache-Control"])
        card = north_card.json()
        self.assertEqual((card["unit_price_minor"], card["multiple"], card["available"]), (18000, 2, 2))
        self.assertEqual(card["characteristics"]["package"], "450 г")
        self.assertEqual([(item["id"], item["unit_price_minor"], item["multiple"])
                          for item in card["related_products"]], [(str(related.pk), 25000, 4)])
        south_card = read(south).json()
        self.assertEqual((south_card["unit_price_minor"], south_card["multiple"]), (21000, 3))
        self.assertEqual(south_card["related_products"], [])
        self.assertEqual(read(south, f"/api/v1/catalog/products/{related.pk}").status_code, 404)
        self.assertEqual(client.get(self.api_card).json()["unit_price_minor"], 32900)
