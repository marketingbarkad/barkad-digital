from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from commerce.models import ContentPage


class WebsiteNavigationTests(TestCase):
    def test_publisher_can_order_localized_nested_links_and_unpublishing_hides_them(self):
        users = get_user_model().objects
        publisher = users.create_superuser("navigation-publisher")
        editor = users.create_user("navigation-editor")
        editor.user_permissions.add(Permission.objects.get(codename="change_contentpage"))
        self.client.force_login(publisher)
        draft = self.client.post("/api/v1/content/drafts", {
            "slug": "company-navigation", "language": "ky", "kind": "page",
            "title": "Компания жөнүндө", "body": "Текст",
        }, content_type="application/json").json()
        content_path = "/api/v1/content/" + draft["id"]
        self.assertEqual(self.client.post(content_path + "/publish", {
            "version": 1, "channels": ["web"],
        }, content_type="application/json").status_code, 200)

        office = "/office/content/navigation/"
        self.assertContains(self.client.get(office), "Предпросмотр меню")
        params = {"language": "ky", "area": "main", "title": "Каталог Баркад", "rank": 30,
                  "target": "catalog", "enabled": "on"}
        self.client.force_login(editor)
        self.assertEqual(self.client.post(office, params).status_code, 403)
        self.client.force_login(publisher)
        self.assertEqual(self.client.post(office, params).status_code, 302)
        menu = ContentPage._meta.apps.get_model("commerce", "WebsiteMenuItem")
        parent = menu.objects.get(title=params["title"])
        child = params | {"title": "Биз тууралуу", "target": "page:" + draft["id"], "parent": str(parent.pk), "rank": 1}
        self.assertEqual(self.client.post(office, child | {"language": "ru"}).status_code, 400)
        self.assertEqual(self.client.post(office, child).status_code, 302)
        footer = params | {"area": "footer", "title": "Нижняя ссылка", "target": "business", "language": "ru"}
        self.assertEqual(self.client.post(office, footer).status_code, 302)
        observer = self.client
        page = observer.get("/pages/ky/company-navigation/")
        self.assertContains(page, "Каталог Баркад")
        self.assertContains(page, "Биз тууралуу")
        self.assertNotContains(page, "Нижняя ссылка")
        self.assertContains(observer.get("/"), "Нижняя ссылка")
        self.assertNotContains(observer.get("/"), "Биз тууралуу")
        menu_child = menu.objects.get(title="Биз тууралуу")
        self.assertEqual(self.client.post(office, child | {
            "item_id": str(menu_child.pk), "version": 1, "parent": str(menu_child.pk),
        }).status_code, 400)
        self.assertEqual(self.client.post(content_path + "/withdraw", {
            "version": 2, "reason": "Снятие",
        }, content_type="application/json").status_code, 200)
        russian_version = observer.get("/")
        self.assertContains(russian_version, 'href="/#catalog"')
        self.assertNotContains(russian_version, "Биз тууралуу")
        editing = observer.get(office, {"language": "ky"})
        self.assertContains(editing, "Биз тууралуу")
        self.assertEqual(editing.context["preview"]["main"][0]["children"], [])
        self.assertEqual(observer.get("/pages/ky/company-navigation/").status_code, 404)

    def test_external_links_follow_language_area_order_and_visibility(self):
        publisher = get_user_model().objects.create_superuser("link-publisher")
        self.client.force_login(publisher)
        office = "/office/content/navigation/"
        base = {"language": "ru", "area": "footer", "rank": 10,
                "target": "external", "enabled": "on"}
        self.assertContains(self.client.get(office), 'name="external_url"')
        russian = base | {"title": "Приложение Barkad", "external_url": "https://example.com/app?channel=web&lang=ru"}
        kyrgyz = base | {"language": "ky", "area": "mobile", "title": "Barkad тиркемеси",
                         "external_url": "https://example.com/app?lang=ky"}
        for fields in (kyrgyz, russian, base | {"rank": 2, "title": "Поддержка Barkad",
                                               "external_url": "https://example.org/support"}):
            self.assertEqual(self.client.post(office, fields).status_code, 302)
        visitor = self.client_class()
        ru = visitor.get("/")
        self.assertContains(ru, 'href="https://example.com/app?channel=web&amp;lang=ru"')
        self.assertLess(ru.content.index(b"https://example.org/support"), ru.content.index(b"https://example.com/app"))
        self.assertNotContains(ru, kyrgyz["title"])
        session = visitor.session
        session["retail_language"] = "ky"
        session.save()
        ky = visitor.get("/")
        self.assertContains(ky, 'class="managed-nav managed-nav-mobile"')
        self.assertContains(ky, kyrgyz["title"])
        self.assertNotContains(ky, russian["title"])
        settings = self.client.get(office)
        self.assertContains(settings, 'href="https://example.com/app?channel=web&amp;lang=ru"')
        item = settings.context["items"][1]
        fields = russian | {"item_id": str(item.pk), "version": item.version, "enabled": ""}
        self.assertEqual(self.client.post(office, fields).status_code, 302)
        session["retail_language"] = "ru"
        session.save()
        self.assertNotContains(visitor.get("/"), russian["title"])
        settings = self.client.get(office)
        self.assertNotContains(settings, 'href="https://example.com/app?channel=web&amp;lang=ru"')
        self.assertContains(settings, 'value="https://example.com/app?channel=web&amp;lang=ru"')
        updated = fields | {"version": item.version + 1, "enabled": "on", "target": "catalog"}
        self.assertEqual(self.client.post(office, updated).status_code, 302)
        self.assertContains(visitor.get("/"), 'href="/#catalog">Приложение Barkad</a>')
        self.assertNotContains(self.client.get(office), 'value="https://example.com/app?channel=web&amp;lang=ru"')

    def test_external_links_require_absolute_https_addresses(self):
        publisher = get_user_model().objects.create_superuser("address-publisher")
        office = "/office/content/navigation/"
        base = {"language": "ru", "area": "footer", "rank": 10, "title": "Тестовая ссылка",
                "target": "external", "enabled": "on"}
        editor = get_user_model().objects.create_user("address-editor")
        editor.user_permissions.add(Permission.objects.get(codename="change_contentpage"))
        self.client.force_login(editor)
        self.assertEqual(self.client.post(office, base | {"external_url": "https://example.com"}).status_code, 403)
        self.client.force_login(publisher)
        for url in ("", "http://example.com/", "//example.com/", "/internal/",
                    "mailto:test@example.org", "javascript:;", "https://example.org@elsewhere.test/",
                    "https://example.org\\path", "https://example.org/\npath", "https://"):
            with self.subTest(url=url):
                response = self.client.post(office, base | {"external_url": url})
                self.assertEqual(response.status_code, 400)
                self.assertContains(response, "Введите полный адрес ссылки", status_code=400)
                self.assertEqual(response.context["items"], [])


class RetailHeaderTests(TestCase):
    def test_storefront_groups_search_language_account_and_basket_in_header(self):
        for code, account, search in (
            ("ru", "Кабинет покупателя", "Поиск товаров"),
            ("ky", "Сатып алуучунун кабинети", "Товар издөө"),
        ):
            with self.subTest(language=code):
                response = self.client.get("/", {"language": code})
                self.assertEqual(response.status_code, 200)
                header = response.content.decode().split("</header>", 1)[0]
                self.assertIn(f'aria-label="{search}"', header)
                self.assertIn('action="/#catalog"', header)
                self.assertIn(f'name="language" value="{code}"', header)
                self.assertIn('class="store-languages"', header)
                self.assertIn(f'aria-label="{account}" href="/#buyer-sign-in"', header)
                self.assertIn('href="/#basket-title"', header)
                self.assertIn('id="header-cart-count"', header)
                self.assertNotIn('href="/office/"', response.content.decode())

    def test_confirmed_buyers_have_a_direct_link_to_their_account(self):
        self.client.force_login(get_user_model().objects.create_user("customer:+996700000014"))
        response = self.client.get("/")
        header = response.content.decode().split("</header>", 1)[0]
        self.assertIn('aria-label="Кабинет покупателя" href="/account/"', header)
        self.assertIn('name="flow" value="language"', header)

    def test_back_office_does_not_render_the_retail_header(self):
        self.client.force_login(get_user_model().objects.create_superuser("header-admin"))
        response = self.client.get("/office/content/navigation/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="header-cart-count"')
