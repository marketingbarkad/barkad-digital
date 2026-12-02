from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.utils import timezone as clock

from commerce.access import new_session
from commerce.models import AudienceSegment, ContentImage, CustomerProfile, MarketingConsent, Product, PromoCode


class HomepageTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.publisher = users.create_superuser("home-publisher")
        self.editor = users.create_user("home-editor")
        self.editor.user_permissions.add(Permission.objects.get(codename="change_contentpage"))
        self.url = "/office/content/home/"
        self.api = "/api/v1/content/home"
        self.client.force_login(self.publisher)
        self.first = self.product("FIRST", "Манты с тыквой")
        self.second = self.product("SECOND", "Пельмени классические")
        self.extra = self.product("EXTRA", "Домашнее тесто")
        self.image = ContentImage.objects.create(alt="Баннер коллекции", body=b"test", width=4, height=3,
                                                 uploaded_by=self.publisher)

    def product(self, sku, name):
        return Product.objects.create(external_id=sku, sku=sku, name=name, category="Полуфабрикаты",
                                      unit="уп.", retail_price_minor=23900, available=8)

    def banner(self, slug, language, title):
        response = self.client.post("/api/v1/content/drafts", {
            "slug": slug, "kind": "banner", "language": language, "title": title, "body": "К ужину на этой неделе",
            "image_id": str(self.image.pk),
        }, content_type="application/json")
        self.assertEqual(response.status_code, 201)
        return response.json()["id"]

    def publish(self, page, channels):
        url = f"/api/v1/content/{page}/publish"
        self.assertEqual(self.client.post(url, {"version": 1, "channels": channels},
                                          content_type="application/json").status_code, 200)

    def blocks(self, channel="web", language="ru"):
        response = self.client.get(self.api, {"channel": channel, "language": language})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["blocks"]

    def test_channels_schedule_published_banner_and_collection_order(self):
        self.assertContains(self.client.get(self.url), "Главные экраны")
        page = self.banner("weekly", "ru", "Неделя домашних обедов")
        banner = {"kind": "banner", "language": "ru", "rank": "3", "channels": ["web"],
                  "enabled": "on", "banner": page, "button_label": "Выбрать продукты", "target": "catalog"}
        collection = {"kind": "collection", "language": "ru", "rank": "8", "channels": ["web", "mobile"],
                      "title": "Семейный ужин", "skus": "SECOND\nFIRST", "enabled": "on"}
        self.client.force_login(self.editor)
        self.assertEqual(self.client.post(self.url, collection).status_code, 403)
        self.client.force_login(self.publisher)
        self.assertEqual(self.client.post(self.url, banner).status_code, 302)
        self.assertEqual(self.client.post(self.url, collection).status_code, 302)
        self.assertEqual([row["type"] for row in self.blocks()], ["collection"])
        self.publish(page, ["web", "mobile"])
        banners_and_collections = self.blocks()
        self.assertEqual([row["type"] for row in banners_and_collections], ["banner", "collection"])
        self.assertEqual(banners_and_collections[0]["image"]["alt"], "Баннер коллекции")
        self.assertEqual([row["sku"] for row in banners_and_collections[1]["products"]], ["SECOND", "FIRST"])
        self.assertEqual([row["type"] for row in self.blocks("mobile")], ["collection"])
        self.assertEqual(self.blocks("web", "ky"), [])
        self.assertContains(self.client.get("/"), "Неделя домашних обедов")
        self.assertContains(self.client.get("/"), "Семейный ужин")
        self.assertContains(self.client.get("/"), 'id="catalog"')
        self.first.active = False
        self.first.save(update_fields=("active",))
        self.assertEqual([row["sku"] for row in self.blocks()[1]["products"]], ["SECOND"])

    def test_placement_version_visibility_and_validation(self):
        data = {"kind": "collection", "language": "ru", "rank": "1", "channels": ["mobile"],
                "title": "Повседневный выбор", "skus": "FIRST\nSECOND", "enabled": "on",
                "starts_at": "2026-11-19T10:00", "ends_at": "2026-11-19T12:00"}
        self.assertEqual(self.client.post(self.url, data | {"skus": "FIRST FIRST"}).status_code, 400)
        self.assertEqual(self.client.post(self.url, data | {"skus": "MISSING"}).status_code, 400)
        self.assertEqual(self.client.post(self.url, data | {"ends_at": "2026-11-19T09:00"}).status_code, 400)
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        for hour, expected in ((3, []), (4, ["Повседневный выбор"]), (6, [])):
            with patch("commerce.homepage.timezone.now", return_value=datetime(2026, 11, 19, hour, tzinfo=timezone.utc)):
                planned = self.blocks("mobile")
                self.assertEqual([row["title"] for row in planned], expected)
        with patch("commerce.homepage.timezone.now", return_value=datetime(2026, 11, 19, 5, tzinfo=timezone.utc)):
            block_id = self.blocks("mobile")[0]["id"]
            self.assertEqual(self.client.post(self.url, data | {"block": block_id, "version": 1, "enabled": ""}).status_code, 302)
            self.assertEqual(self.blocks("mobile"), [])
            self.assertEqual(self.client.post(self.url, data | {"block": block_id, "version": 1}).status_code, 409)

    def test_storefront_pages_categories_and_search(self):
        self.assertContains(self.client.get("/"), "Категории")
        self.assertContains(self.client.get("/"), "Полуфабрикаты")
        filtered = self.client.get("/", {"q": "Манты"})
        self.assertContains(filtered, self.first.name)
        self.assertNotContains(filtered, self.second.name)
        self.assertEqual(self.client.get(self.api, {"channel": "invalid"}).status_code, 400)


    def test_website_language_uses_only_its_home_placements(self):
        page = self.banner("kyrgyz-home", "ky", "Манты жумалыгы")
        self.publish(page, ["web"])
        self.assertEqual(self.client.post(self.url, {
            "kind": "banner", "language": "ky", "rank": "1", "channels": ["web"],
            "enabled": "on", "banner": page, "button_label": "Каталогду көрүү", "target": "catalog",
        }).status_code, 302)
        self.assertNotContains(self.client.get("/"), "Манты жумалыгы")
        kyrgyz = self.client.get("/", {"language": "ky"})
        self.assertContains(kyrgyz, "Манты жумалыгы")
        self.assertContains(kyrgyz, 'name="language" value="ky"')


    def test_targeted_banner_respects_audience_language_channel_and_leaves_discounts_to_pricing(self):
        users = get_user_model().objects
        buyer = users.create_user("customer:+996555010029")
        other = users.create_user("customer:+996555010030")
        for user, language in [(buyer, "ky"), (other, "ru")]:
            profile = CustomerProfile.objects.create(user=user, language=language, marketing_opt_in=True)
            MarketingConsent.objects.create(profile=profile, allowed=True)
        segment = AudienceSegment.objects.create(name="Кыргызча сунуштар", language="ky")
        browser, guest, outsider = Client(), Client(), Client()
        browser.force_login(buyer)
        outsider.force_login(other)
        mobile = Client(HTTP_AUTHORIZATION=f"Bearer {new_session(buyer)['token']}")
        now = clock.now()
        PromoCode.objects.create(code="AT14", name="Скидка 10%", rate_bps=1000, active=True,
                                starts_at=now - timedelta(hours=1), ends_at=now + timedelta(hours=1))

        def quote(client, code=""):
            body = {"lines": [{"sku": "FIRST", "quantity": 1}]}
            if code:
                body["promo_code"] = code
            response = client.post("/api/v1/cart/quote", body, content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()["discount_minor"]

        self.assertEqual(quote(browser, "AT14"), 2390)
        self.assertEqual(quote(mobile), 0)
        title = "Кыргызча атайын сунуш"
        page = self.banner("kyrgyz-offer", "ky", title)
        self.assertEqual(self.client.post(self.url, {
            "kind": "banner", "language": "ky", "rank": "1", "channels": ["web", "mobile"],
            "enabled": "on", "banner": page, "button_label": "Каталог", "target": "catalog",
        }).status_code, 302)
        self.assertNotContains(browser.get("/"), title)
        office = f"/office/content/?page={page}"
        self.assertContains(self.client.get(office), segment.name)
        publication = {"id": page, "action": "publish", "channels": ["web", "mobile"],
                       "version": 1, "audience_segment_id": str(segment.pk)}
        self.assertEqual(self.client.post(office, publication).status_code, 302)
        self.assertContains(self.client.get(office), segment.name, count=2)

        def home(client, *, channel="mobile", language="ky"):
            response = client.get(self.api, {"channel": channel, "language": language})
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            return response.json()["blocks"]

        self.assertContains(browser.get("/"), title)
        self.assertNotContains(guest.get("/", {"language": "ky"}), title)
        self.assertNotContains(outsider.get("/"), title)
        self.assertEqual([block["title"] for block in home(mobile)], [title])
        self.assertEqual(home(mobile, language="ru"), [])
        self.assertEqual(home(guest), [])
        self.assertEqual(home(outsider), [])
        self.assertNotContains(guest.get("/api/v1/content/public", {"channel": "mobile", "language": "ky"}), title)
        self.assertNotContains(guest.get("/sitemap.xml"), "kyrgyz-offer")
        image = home(mobile)[0]["image"]
        self.assertTrue(image["requires_auth"])
        self.assertEqual(mobile.get(image["url"], {"channel": "mobile"}).status_code, 200)
        self.assertEqual(guest.get(image["url"], {"channel": "mobile"}).status_code, 404)
        self.assertEqual(browser.get(image["url"]).status_code, 200)
        self.assertEqual(outsider.get(image["url"]).status_code, 404)
        self.assertEqual(quote(browser), 0)
        self.assertEqual(quote(mobile, "AT14"), 2390)
        self.assertEqual(quote(outsider, "AT14"), 2390)

        self.assertEqual(self.client.post(office, publication | {"channels": ["web"], "version": 2}).status_code, 302)
        self.assertContains(browser.get("/"), title)
        self.assertEqual(home(mobile), [])
        self.assertEqual(mobile.get(image["url"], {"channel": "mobile"}).status_code, 404)
        MarketingConsent.objects.create(profile=buyer.customer_profile, allowed=False)
        self.assertNotContains(browser.get("/"), title)
        self.assertEqual(browser.get(image["url"]).status_code, 404)
        self.assertEqual(quote(browser, "AT14"), 2390)


        self.assertEqual(self.client.post(office, {"id": page, "action": "withdraw", "version": 3,
                                                   "reason": "Обновление материала"}).status_code, 302)
        self.assertContains(self.client.get(office), f'value="{segment.pk}" selected')
        response = self.client.post(f"/api/v1/content/{page}/publish", {"version": 4, "channels": ["web"]},
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["audience_segment_id"], str(segment.pk))
        self.assertNotContains(guest.get("/", {"language": "ky"}), title)

    def test_publishers_can_reach_home_placements_from_system_settings(self):
        editor = get_user_model().objects.create_user("publisher-settings")
        editor.user_permissions.add(Permission.objects.get(codename="publish_contentpage"))
        self.client.force_login(editor)
        settings = "/office/settings/"
        page = self.client.get(settings)
        self.assertContains(page, 'href="/office/content/home/"')
        self.assertNotContains(page, "Публичные реквизиты")
        self.assertEqual(self.client.post(settings, {"action": "change", "version": 1}).status_code, 403)
