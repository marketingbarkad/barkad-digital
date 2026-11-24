import json
import re
from xml.etree import ElementTree

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase

from commerce.models import CustomerProfile, Product


class WebSeoTests(TestCase):
    office = "/office/content/catalog-translations/"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.editor = users.create_user("seo-editor")
        cls.editor.user_permissions.add(Permission.objects.get(codename="change_contentpage"))
        cls.publisher = users.create_user("seo-publisher")
        cls.publisher.user_permissions.add(Permission.objects.get(codename="publish_contentpage"))
        cls.buyer = users.create_user("customer:+996555017230")
        CustomerProfile.objects.create(user=cls.buyer, language="ky")
        cls.product = Product.objects.create(
            external_id="seo-product", sku="SEO-MANTI", name="Манты", description="Описание с упаковки",
            category="Заморозка", unit="уп.", retail_price_minor=32900, available=10,
        )
        cls.other = Product.objects.create(
            external_id="seo-other", sku="SEO-OTHER", name="Тесто из другой категории",
            category="Тесто", unit="уп.", retail_price_minor=11200, available=2,
        )

    def draft(self, language, *, category=False, version=0, **fields):
        target = {"kind": "category", "category": self.product.category} if category else {
            "kind": "product", "product_id": self.product.pk,
        }
        data = target | {"action": "draft", "language": language, "version": version} | fields
        self.client.force_login(self.editor)
        self.assertEqual(self.client.post(self.office, data).status_code, 302)
        return target | {"action": "publish", "language": language, "version": version + 1}

    def publish(self, payload, expected=302):
        self.client.force_login(self.publisher)
        result = self.client.post(self.office, payload)
        self.assertEqual(result.status_code, expected)
        return result

    def sitemap_paths(self):
        locations = ElementTree.fromstring(Client().get("/sitemap.xml").content)
        return {node.text.removeprefix("http://testserver") for node in locations.findall(".//{*}loc")}

    def assert_head(self, page, path, alternate_language, alternate_path):
        self.assertContains(page, f'<link rel="canonical" href="http://testserver{path}">')
        self.assertContains(page, f'<link rel="alternate" hreflang="{alternate_language}" href="http://testserver{alternate_path}">')

    def structured(self, page):
        html = page.content.decode()
        match = re.search(r'<script type="application/ld[+]json">(.*?)</script>', html, re.S)
        self.assertIsNotNone(match)
        return json.loads(match[1])

    def test_product_seo_is_published_per_language_and_legacy_and_old_paths_redirect(self):
        ru_path, ky_path = "/products/ru/barkad-manty/", "/products/ky/buu-manty/"
        ru = self.draft("ru", name="Манты Баркад", seo_slug="barkad-manty",
                        seo_title="Манты Баркад в Бишкеке", seo_description="Состав и цена манты.",
                        og_title="Манты к ужину")
        self.assertContains(self.client.get(self.office, {"product_id": self.product.pk, "language": "ru"}),
                            'name="seo_title"')
        self.assertEqual(Client().get(ru_path).status_code, 404)
        self.publish(ru)
        self.publish(self.draft("ky", name="Буу мантысы", seo_slug="buu-manty", seo_title="Бишкектеги манты"))
        ru_page = Client().get(ru_path)
        ky_page = Client().get(ky_path)
        self.assert_head(ru_page, ru_path, "ky", ky_path)
        self.assert_head(ky_page, ky_path, "ru", ru_path)
        self.assertContains(ru_page, "<title>Манты Баркад в Бишкеке</title>")
        self.assertContains(ru_page, '<meta name="description" content="Состав и цена манты.">')
        self.assertContains(ru_page, '<meta property="og:title" content="Манты к ужину">')
        self.assertEqual(self.structured(ru_page)["offers"]["price"], "329.00")
        self.assertEqual(self.structured(ru_page)["sku"], self.product.sku)
        self.assertContains(ky_page, 'lang="ky"')
        self.assertContains(ky_page, "<h1>Буу мантысы</h1>")
        legacy = f"/products/{self.product.pk}/"
        self.assertRedirects(Client().get(legacy + "?language=ky"), ky_path, status_code=301)
        self.assertRedirects(Client().get(legacy), ru_path, status_code=301)
        updated = self.draft("ru", version=2, name="Манты Баркад", seo_slug="manty-barkad")
        self.assertContains(Client().get(ru_path), "Манты Баркад в Бишкеке")
        self.publish(updated)
        new = "/products/ru/manty-barkad/"
        self.assertRedirects(Client().get(ru_path), new, status_code=301)
        self.assertRedirects(Client().get(legacy), new, status_code=301)
        self.assertNotIn(ru_path, self.sitemap_paths())
        self.assertNotIn(legacy, self.sitemap_paths())
        self.assertTrue({new, ky_path} <= self.sitemap_paths())

    def test_categories_use_permanent_language_urls_and_noindex_excludes_only_selected_locale(self):
        ru_path, ky_path = "/catalog/ru/zamorozka/", "/catalog/ky/tongdurulgan/"
        self.publish(self.draft("ru", category=True, name="Замороженные продукты", seo_slug="zamorozka",
                                seo_title="Замороженные продукты в Бишкеке"))
        self.publish(self.draft("ky", category=True, name="Тоңдурулган азыктар", seo_slug="tongdurulgan"))
        page = Client().get(ru_path)
        self.assert_head(page, ru_path, "ky", ky_path)
        self.assertContains(page, '<h1 class="store-browse-title">Замороженные продукты</h1>')
        self.assertContains(page, self.product.sku)
        self.assertNotContains(page, self.other.sku)
        self.assertContains(Client().get("/"), ru_path)
        filtered = Client().get(ru_path, {"sort": "price_desc"})
        self.assertContains(filtered, '<meta name="robots" content="noindex,follow">')
        self.assertContains(filtered, f'<link rel="canonical" href="http://testserver{ru_path}">')
        self.assertTrue({ru_path, ky_path} <= self.sitemap_paths())
        self.publish(self.draft("ky", category=True, version=2, name="Тоңдурулган азыктар",
                                seo_slug="muzdak-azyk", seo_noindex="on"))
        new = "/catalog/ky/muzdak-azyk/"
        self.assertRedirects(Client().get(ky_path), new, status_code=301)
        noindex = Client().get(new)
        self.assertContains(noindex, '<meta name="robots" content="noindex,follow">')
        self.assertNotContains(Client().get(ru_path), 'hreflang="ky"')
        self.assertIn(ru_path, self.sitemap_paths())
        self.assertTrue({ky_path, new}.isdisjoint(self.sitemap_paths()))
        previous = self.draft("ky", category=True, version=4, name="Тоңдурулган азыктар", seo_slug="tongdurulgan")
        self.publish(previous, expected=409)
        self.assertRedirects(Client().get(ky_path), new, status_code=301)

    def content_post(self, path, user, data):
        self.client.force_login(user)
        return self.client.post("/api/v1/content/" + path, data, content_type="application/json")

    def test_reciprocal_recipe_versions_renames_and_private_cabinets(self):
        ru = self.content_post("drafts", self.editor, {
            "slug": "manti-steam", "language": "ru", "kind": "recipe",
            "title": "Манты на пару", "body": "Готовьте 35 минут.", "seo_title": "Рецепт мантов на пару",
        }).json()
        ky = self.content_post("drafts", self.editor, {
            "slug": "buga-manti", "language": "ky", "kind": "recipe",
            "title": "Бууга манты", "body": "Бууга 35 мүнөт бышырыңыз.", "translation_of": ru["id"],
        }).json()
        for page in (ru, ky):
            response = self.content_post(page["id"] + "/publish", self.publisher,
                                         {"version": page["version"], "channels": ["web"]})
            self.assertEqual(response.status_code, 200, response.content)
        ru_path, ky_path = "/pages/ru/manti-steam/", "/pages/ky/buga-manti/"
        self.assert_head(Client().get(ru_path), ru_path, "ky", ky_path)
        self.assert_head(Client().get(ky_path), ky_path, "ru", ru_path)
        self.assertContains(Client().get(ru_path), "<title>Рецепт мантов на пару</title>")
        self.assertEqual(self.structured(Client().get(ru_path))["@type"], "Recipe")
        renamed = self.content_post(ru["id"] + "/rename", self.publisher,
                                    {"version": 2, "slug": "manti-na-paru", "reason": "Новый адрес"})
        self.assertEqual(renamed.status_code, 200)
        new = "/pages/ru/manti-na-paru/"
        self.assertRedirects(Client().get(ru_path), new, status_code=301)
        self.assert_head(Client().get(ky_path), ky_path, "ru", new)
        urls = self.sitemap_paths()
        self.assertTrue({new, ky_path, "/recipes/?language=ru", "/recipes/?language=ky"} <= urls)
        self.assertNotIn(ru_path, urls)
        self.assertFalse(any(url.startswith(("/account/", "/business/account/", "/office/", "/api/")) for url in urls))
        self.assertEqual(Client().get("/account/")["X-Robots-Tag"], "noindex")
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get("/account/")["X-Robots-Tag"], "noindex")
