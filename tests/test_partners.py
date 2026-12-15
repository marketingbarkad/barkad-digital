from datetime import datetime, timedelta, timezone as utc_timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from commerce.models import Company, Membership, Order, OrderLine, PartnerApplication, Product, Site, SitePrice, StaffProfile


API = "/api/v1"


class PartnersTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.manager = users.objects.create_user("manager")
        StaffProfile.objects.create(user=cls.manager, role="manager")
        cls.client_a = users.objects.create_user("company-a", password="test-company-secret")
        cls.client_b = users.objects.create_user("company-b", password="test-company-secret")
        cls.new_partner = users.objects.create_user("approved-shop")
        cls.site_a = Site.objects.create(company=Company.objects.create(name="Оптовик А"), name="Точка А")
        cls.site_b = Site.objects.create(company=Company.objects.create(name="Оптовик Б"), name="Точка Б")
        Membership.objects.create(user=cls.client_a, site=cls.site_a)
        Membership.objects.create(user=cls.client_b, site=cls.site_b)
        cls.product = Product.objects.create(external_id="1c-1", sku="S-1", name="Манты", category="Заморозка",
                                            unit="уп.", retail_price_minor=25000, available=9, stock_version=1)
        cls.gone = Product.objects.create(external_id="1c-2", sku="S-2", name="Пельмени", category="Заморозка",
                                         unit="уп.", retail_price_minor=10000, active=False)
        SitePrice.objects.create(site=cls.site_a, product=cls.product, amount_minor=18000, multiple=2)
        cls.order = Order.objects.create(user=cls.client_a, site=cls.site_a, status="fulfilled",
                                         total_minor=50000, contact="+996555010000", address="Учебный адрес",
                                         payment_method="cash_on_delivery", idempotency_key="earlier",
                                         request_hash="hash")
        for product in [cls.product, cls.gone]:
            OrderLine.objects.create(order=cls.order, product=product, sku=product.sku, name=product.name,
                                     unit=product.unit, unit_price_minor=12500, quantity=2, held=False)

    def post(self, path, data, **headers):
        return self.client.post(API + path, data, content_type="application/json", **headers)

    def test_application_review_never_creates_an_automatic_login(self):
        fields = {"company_name": "Учебный магазин", "tax_id": "12345678901234",
                  "contact_name": "Тестовый контакт", "phone": "+996555111222", "kind": "store",
                  "site_name": "Первая точка", "delivery_address": "Бишкек, учебная улица", "comment": "Оптовый прайс"}
        response = self.post("/partner-applications", fields, HTTP_IDEMPOTENCY_KEY="app-test-1")
        self.assertEqual(response.status_code, 201, response.content)
        row_id = response.json()["id"]
        self.assertEqual(response.json()["status"], "new")
        self.assertEqual(self.post("/partner-applications", fields, HTTP_IDEMPOTENCY_KEY="app-test-1").json()["id"], row_id)
        self.assertFalse(Membership.objects.filter(user=self.new_partner).exists())
        self.client.force_login(self.client_b)
        self.assertEqual(self.client.get(API + "/partner-applications").status_code, 403)
        self.client.force_login(self.manager)
        review = "/partner-applications/" + row_id + "/review"
        for action, version, state in [("reject", 1, "rejected"), ("reopen", 2, "reviewing"),
                                       ("approve", 3, "approved")]:
            result = self.post(review, {"action": action, "version": version, "reason": "Решение проверено",
                                        "username": "approved-shop"})
            self.assertEqual(result.status_code, 200, result.content)
            self.assertEqual(result.json()["status"], state)
        self.assertEqual(self.post(review, {"action": "approve", "version": 3}).status_code, 409)
        link = Membership.objects.get(user=self.new_partner)
        self.assertEqual(link.site.name, "Первая точка")
        self.assertFalse(SitePrice.objects.filter(site=link.site).exists())
        history = self.client.get(API + "/partner-applications/" + row_id).json()["history"]
        self.assertEqual([event["action"] for event in history], ["reject", "reopen", "approve"])
        self.assertEqual(history[0]["actor"], "manager")

    def test_cabinet_uses_session_and_hides_other_tenant(self):
        self.assertEqual(self.client.get("/business/account/").status_code, 302)
        login = self.client.post("/business/sign-in/", {"username": "company-a", "password": "test-company-secret"})
        self.assertRedirects(login, "/business/account/overview/")
        page = self.client.get("/business/account/", {"site": self.site_a.pk})
        self.assertContains(page, "Оптовик А")
        self.assertContains(page, "Манты")
        self.assertContains(page, str(self.order.pk))
        self.assertNotContains(page, "Оптовик Б")
        self.assertEqual(self.client.get("/business/account/", {"site": self.site_b.pk}).status_code, 404)
        self.assertEqual(self.client.get(API + "/partners/sites/" + str(self.site_b.pk)).status_code, 404)

    def test_cabinet_shows_site_navigation_and_contract_price_without_scripts(self):
        Membership.objects.create(user=self.client_a, site=self.site_b)
        SitePrice.objects.create(site=self.site_b, product=self.product, amount_minor=21000, multiple=3)
        self.client.force_login(self.client_a)
        page = self.client.get('/business/account/', {'site': self.site_a.pk, 'q': 'S-1'})
        self.assertContains(page, 'aria-label="Разделы кабинета"')
        for section in ('partner-catalog', 'partner-cart', 'partner-orders'):
            self.assertContains(page, f'href="#{section}"')
        self.assertContains(page, '<span class="partner-sku">Арт. S-1</span>', html=True)
        self.assertContains(page, '<strong class="partner-price">180,00 сом</strong>', html=True)
        self.assertContains(page, 'data-step="2"')
        self.assertContains(page, '<span class="retail-state" data-state="fulfilled">Выполнен</span>', html=True)
        other_site = self.client.get('/business/account/', {'site': self.site_b.pk, 'q': 'S-1'})
        self.assertContains(other_site, '210,00 сом')
        self.assertContains(other_site, 'data-step="3"')
        self.assertNotContains(other_site, str(self.order.pk))
        empty = self.client.get('/business/account/', {'site': self.site_b.pk, 'q': 'нет совпадений'})
        self.assertContains(empty, 'По запросу товары не найдены.')

    def test_wholesale_catalog_filters_categories_within_the_selected_price_list(self):
        Membership.objects.create(user=self.client_a, site=self.site_b)
        other = Product.objects.create(external_id="1c-3", sku="S-3", name="Колбаса", category="Колбасы",
                                       unit="уп.", retail_price_minor=30000, available=12)
        SitePrice.objects.create(site=self.site_b, product=other, amount_minor=22000, multiple=3)
        self.client.force_login(self.client_a)
        url = "/business/account/"
        page = self.client.get(url, {"site": self.site_a.pk, "q": "S-1", "category": "Заморозка"})
        self.assertContains(page, '<option value="Заморозка" selected>Заморозка</option>', html=True)
        self.assertNotContains(page, '<option value="Колбасы">')
        self.assertEqual([item["sku"] for item in page.context["products"]], ["S-1"])
        self.assertContains(page, 'aria-labelledby="partner-catalog-results-title"')
        switched = self.client.get(url, {"site": self.site_b.pk, "category": "Заморозка"})
        self.assertContains(switched, '<option value="Колбасы">Колбасы</option>', html=True)
        self.assertEqual([item["sku"] for item in switched.context["products"]], ["S-3"])

    def test_wholesale_stock_filter_uses_one_full_pack_and_sort_uses_the_selected_price(self):
        Membership.objects.create(user=self.client_a, site=self.site_b)
        SitePrice.objects.create(site=self.site_b, product=self.product, amount_minor=900, multiple=1)
        for sku, amount, available in (("S-3", 13000, 8), ("S-4", 1000, 2)):
            product = Product.objects.create(external_id=sku, sku=sku, name=sku, unit="уп.",
                                             category="Заморозка", retail_price_minor=50000, available=available)
            SitePrice.objects.create(site=self.site_a, product=product, amount_minor=amount, multiple=2)
            if sku == "S-4":
                OrderLine.objects.create(order=self.order, product=product, sku=sku, name=sku, unit="уп.",
                                         unit_price_minor=amount, quantity=1, held=True)
        self.client.force_login(self.client_a)
        page = self.client.get("/business/account/", {"site": self.site_a.pk, "in_stock": "1", "sort": "price_asc"})
        self.assertEqual([(item["sku"], item["unit_price_minor"]) for item in page.context["products"]],
                         [("S-3", 13000), ("S-1", 18000)])
        self.assertContains(page, '<input type="checkbox" name="in_stock" value="1" checked>', html=True)
        self.assertContains(page, '<option value="price_asc" selected>Сначала дешевле</option>', html=True)

    def test_wholesale_catalog_pages_keep_filters_and_use_selected_outlet_prices(self):
        products = Product.objects.bulk_create([
            Product(external_id=f"paging-{index}", sku=f"PAGE-{index:03}", name="Учебные манты",
                    category="Заморозка", unit="уп.", retail_price_minor=1000, available=8)
            for index in range(25)
        ])
        SitePrice.objects.bulk_create([
            SitePrice(site=self.site_a, product=product, amount_minor=1000 + index, multiple=2)
            for index, product in enumerate(products)
        ])
        SitePrice.objects.create(site=self.site_b, product=products[-1], amount_minor=5000)
        self.client.force_login(self.client_a)
        url = "/business/account/"
        filters = {"site": self.site_a.pk, "q": "Учебные манты", "category": "Заморозка",
                   "sort": "price_desc", "in_stock": "1"}
        first = self.client.get(url, filters)
        self.assertEqual([item["sku"] for item in first.context["products"]],
                         [product.sku for product in reversed(products[1:])])
        second_query = urlencode(filters | {"catalog_page": 2})
        self.assertContains(first, f'<a href="?{second_query.replace("&", "&amp;")}#partner-catalog" rel="next">'
                                   'Следующая страница</a>', html=True)
        second = self.client.get(url + "?" + second_query)
        self.assertEqual([item["sku"] for item in second.context["products"]], [products[0].sku])
        self.assertContains(second, "Страница 2")
        self.assertContains(second, 'rel="prev"')
        self.assertNotContains(second, 'rel="next"')
        for invalid in ("0", "-1", "abc", "9999999999", "3"):
            with self.subTest(page=invalid):
                response = self.client.get(url, filters | {"catalog_page": invalid})
                self.assertEqual(response.context["products"], first.context["products"])

    def test_web_application_groups_fields_and_explains_tax_id_format(self):
        response = self.client.get("/business/")
        for legend in ("Компания", "Контакты", "Доставка и закупки"):
            self.assertContains(response, f"<legend>{legend}</legend>", html=True)
        self.assertContains(response, 'aria-describedby="application-tax-id-hint"')
        self.assertContains(response, 'id="application-tax-id-hint"')

    def test_web_application_links_to_invalid_field_and_keeps_submitted_values(self):
        key = self.client.get("/business/").context["key"]
        response = self.client.post("/business/", {
            "key": key, "company_name": "Учебный магазин", "tax_id": "123",
        })
        self.assertContains(response, 'href="#application-tax_id"', status_code=400)
        self.assertContains(response, 'aria-invalid="true"', status_code=400)
        self.assertContains(response, 'value="Учебный магазин"', status_code=400)
        self.assertContains(response, f'name="key" value="{key}"', status_code=400)
        self.assertFalse(PartnerApplication.objects.exists())

    def test_web_application_shows_receipt_once_for_repeated_submission(self):
        key = self.client.get("/business/").context["key"]
        fields = {
            "key": key, "company_name": "Учебное кафе", "tax_id": "12345678901234",
            "kind": "store", "contact_name": "Учебный контакт", "phone": "+996555018017",
            "site_name": "Первая точка", "delivery_address": "Бишкек, учебный адрес",
        }
        for _ in range(2):
            response = self.client.post("/business/", fields)
            self.assertContains(response, 'aria-labelledby="application-receipt-title"')
            self.assertContains(response, "Заявка принята")
        application = PartnerApplication.objects.get(idempotency_key=key)
        self.assertContains(response, str(application.pk))
        self.assertNotContains(response, 'name="company_name"')
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_partner_login_provides_password_visibility_control_and_application_link(self):
        response = self.client.get("/business/sign-in/")
        self.assertContains(response, 'aria-labelledby="partner-form-heading"')
        self.assertContains(response, 'id="partner-password" type="password"')
        self.assertContains(response, 'type="button" aria-controls="partner-password" hidden>Показать пароль</button>')
        self.assertContains(response, 'href="/business/">Подать заявку на сотрудничество</a>')

    def test_partner_login_associates_validation_with_the_input_and_never_repeats_the_password(self):
        path = "/business/sign-in/"
        empty = self.client.post(path, {"username": "company-a", "password": ""})
        self.assertContains(empty, "Введите пароль.", status_code=400)
        self.assertContains(empty, 'name="username" value="company-a"', status_code=400)
        self.assertContains(empty, 'aria-invalid="true" aria-describedby="partner-login-error" autofocus',
                            status_code=400, count=1)

        invalid = self.client.post(path, {"username": "company-a", "password": "incorrect-test-password"})
        self.assertContains(invalid, "Проверьте логин и пароль.", status_code=401)
        self.assertContains(invalid, 'aria-invalid="true" aria-describedby="partner-login-error"',
                            status_code=401, count=2)
        self.assertNotContains(invalid, "incorrect-test-password", status_code=401)

    def test_order_history_search_matches_line_or_order_id_within_selected_site(self):
        Membership.objects.create(user=self.client_a, site=self.site_b)
        other = Order.objects.create(user=self.client_b, site=self.site_b, total_minor=30000,
                                     idempotency_key="different-site")
        OrderLine.objects.create(order=other, product=self.product, sku=self.product.sku, name=self.product.name,
                                 unit="уп.", unit_price_minor=15000, quantity=2)
        unrelated = Order.objects.create(user=self.client_a, site=self.site_a, total_minor=10000,
                                         idempotency_key="unrelated")
        url = "/business/account/"
        self.client.force_login(self.client_a)
        for search in (self.product.sku.lower(), self.product.name, str(self.order.pk)):
            with self.subTest(search=search):
                page = self.client.get(url, {"site": self.site_a.pk, "order_q": search})
                self.assertContains(page, f'data-repeat="{self.order.pk}"')
                self.assertNotIn(f'data-repeat="{other.pk}"', page.content.decode())
                self.assertNotIn(f'data-repeat="{unrelated.pk}"', page.content.decode())
        wrong_site = self.client.get(url, {"site": self.site_b.pk, "order_q": str(self.order.pk)})
        self.assertNotIn(f'data-repeat="{self.order.pk}"', wrong_site.content.decode())

    def test_older_partner_order_preserves_history_context_and_repeats_at_current_price(self):
        Order.objects.filter(pk=self.order.pk).update(created_at=timezone.now() - timedelta(days=1))
        orders = Order.objects.bulk_create([
            Order(user=self.client_a, site=self.site_a, total_minor=20000, status="fulfilled",
                  idempotency_key=f"history-{index}")
            for index in range(30)
        ])
        OrderLine.objects.bulk_create([
            OrderLine(order=order, product=self.product, sku=self.product.sku, name=self.product.name,
                      unit="уп.", unit_price_minor=10000, quantity=2, held=False) for order in orders
        ])
        self.client.force_login(self.client_a)
        url = "/business/account/"
        filters = f"site={self.site_a.pk}&q=S-1&order_q=S-1"
        first = self.client.get(f"{url}?{filters}")
        self.assertNotIn(f'data-repeat="{self.order.pk}"', first.content.decode())
        params = f"{filters}&orders_page=2"
        escaped = params.replace("&", "&amp;")
        self.assertIn(f'?{escaped}#partner-orders', first.content.decode())
        older = self.client.get(f"{url}?{params}")
        self.assertContains(older, f'data-repeat="{self.order.pk}"')
        order_url = f"{url}orders/{self.order.pk}/"
        detail_context = "q=S-1&order_q=S-1&orders_page=2"
        self.assertContains(older, f'{order_url}?{detail_context.replace("&", "&amp;")}')
        detail = self.client.get(f"{order_url}?{detail_context}")
        self.assertContains(detail, f'href="{url}?{escaped}#partner-orders"')
        repeated = self.client.get(API + f"/orders/{self.order.pk}/repeat").json()
        self.assertEqual(repeated["items"][0]["unit_price_minor"], 18000)
        self.assertEqual(repeated["items"][0]["changes"], ["price_changed"])

    def test_order_detail_opens_a_repeat_confirmation_in_its_site_cart(self):
        self.client.force_login(self.client_a)
        Membership.objects.create(user=self.client_a, site=self.site_b)
        foreign_order = Order.objects.create(user=self.client_b, site=self.site_b, total_minor=10000,
                                             idempotency_key="other-site-repeat")
        detail = self.client.get(f"/business/account/orders/{self.order.pk}/")
        query = f"site={self.site_a.pk}&repeat={self.order.pk}"
        self.assertContains(detail, f'/business/account/?{query.replace("&", "&amp;")}#basket-title')
        self.assertContains(detail, "Повторить заказ")

        cart = self.client.get("/business/account/", {"site": self.site_a.pk, "repeat": self.order.pk,
                                                     "order_q": "no matches"})
        self.assertContains(cart, f'id="confirm-order-repeat" data-repeat="{self.order.pk}"')
        self.assertContains(cart, "Заменить корзину этим заказом")
        self.assertNotContains(cart, 'id="repeat-draft"')
        for rejected_id in (foreign_order.pk, "invalid"):
            result = self.client.get("/business/account/", {"site": self.site_a.pk, "repeat": rejected_id})
            self.assertNotContains(result, 'id="confirm-order-repeat"')

    def test_order_history_combines_search_status_and_inclusive_local_dates(self):
        self.client.force_login(self.client_a)
        matching_day = datetime(2026, 6, 1, 18, tzinfo=utc_timezone.utc)
        last_minute = matching_day + timedelta(hours=23, minutes=59)
        Order.objects.filter(pk=self.order.pk).update(created_at=matching_day)
        hidden = []
        for key, status, stamp in (
            ("prior-day", "fulfilled", matching_day - timedelta(minutes=1)),
            ("following-day", "fulfilled", matching_day + timedelta(days=1)),
            ("cancelled", "cancelled", matching_day),
            ("different-product", "fulfilled", matching_day),
            ("last-minute", "fulfilled", last_minute),
        ):
            order = Order.objects.create(user=self.client_a, site=self.site_a, total_minor=18000,
                                         status=status, idempotency_key=key)
            Order.objects.filter(pk=order.pk).update(created_at=stamp)
            if key != "different-product":
                OrderLine.objects.create(order=order, product=self.product, sku=self.product.sku,
                                         name=self.product.name, unit=self.product.unit,
                                         unit_price_minor=18000, quantity=1, held=False)
            if key != "last-minute":
                hidden.append(order.pk)
        url = "/business/account/"
        params = (f"site={self.site_a.pk}&order_q=S-1&order_status=fulfilled"
                  "&order_from=2026-06-02&order_to=2026-06-02")
        with timezone.override(ZoneInfo("Asia/Bishkek")):
            page = self.client.get(f"{url}?{params}")
            self.assertContains(page, f'data-repeat="{self.order.pk}"')
            self.assertContains(page, f'data-repeat="{order.pk}"')
            for order_id in hidden:
                self.assertNotContains(page, f'data-repeat="{order_id}"')
            self.assertContains(page, f'href="?site={self.site_a.pk}&amp;q=#partner-orders"')
            detail_query = params.split("&", 1)[1] + "&orders_page=1"
            detail = self.client.get(f"{url}orders/{self.order.pk}/?{detail_query}")
            expected = (params + "&orders_page=1").replace("&", "&amp;")
            self.assertContains(detail, f'href="{url}?{expected}#partner-orders"')

    def test_order_history_quick_status_keeps_search_and_period_and_resets_page(self):
        self.client.force_login(self.client_a)
        cancelled = Order.objects.create(user=self.client_a, site=self.site_a, total_minor=18000,
                                         status="cancelled", idempotency_key="history-cancelled")
        OrderLine.objects.create(order=cancelled, product=self.product, sku=self.product.sku,
                                 name=self.product.name, unit=self.product.unit, unit_price_minor=18000,
                                 quantity=1, held=False)
        url = "/business/account/"
        today = timezone.localdate().isoformat()
        base = {"site": self.site_a.pk, "order_q": self.product.sku, "order_from": today, "order_to": today}
        page = self.client.get(url, base | {"order_status": "fulfilled", "orders_page": 2})
        self.assertContains(page, 'aria-label="Быстрые фильтры истории заказов"')
        self.assertContains(page, 'aria-current="true">Выполнен</a>')
        cancelled_query = urlencode(base | {"order_status": "cancelled"}).replace("&", "&amp;")
        self.assertContains(page, f'<a href="?{cancelled_query}#partner-orders">Отменён</a>', html=True)
        self.assertContains(page, f'data-repeat="{self.order.pk}"')
        self.assertNotContains(page, f'data-repeat="{cancelled.pk}"')
        filtered = self.client.get(url, base | {"order_status": "cancelled"})
        self.assertContains(filtered, f'data-repeat="{cancelled.pk}"')
        self.assertNotContains(filtered, f'data-repeat="{self.order.pk}"')
        self.assertContains(filtered, 'aria-current="true">Отменён</a>')

    def test_order_history_explains_invalid_status_and_date_filters(self):
        self.client.force_login(self.client_a)
        url = "/business/account/"
        for filters, message in (
            ({"order_status": "unknown"}, "Выберите статус из списка."),
            ({"order_from": "2026-02-30"}, "Укажите корректную дату."),
            ({"order_from": "2026-06-03", "order_to": "2026-06-02"},
             "Дата окончания должна быть не раньше даты начала."),
        ):
            with self.subTest(filters=filters):
                result = self.client.get(url, {"site": self.site_a.pk, **filters})
                self.assertContains(result, message)
                self.assertNotContains(result, f'data-repeat="{self.order.pk}"')

    def test_order_api_combines_site_search_and_status_before_paging(self):
        Membership.objects.create(user=self.client_a, site=self.site_b)
        for key, site, status in (("same-site", self.site_a, "fulfilled"),
                                  ("other-site", self.site_b, "fulfilled"),
                                  ("cancelled", self.site_a, "cancelled"),
                                  ("unrelated", self.site_a, "fulfilled")):
            order = Order.objects.create(user=self.client_a, site=site, total_minor=18000,
                                         status=status, idempotency_key=key)
            if key != "unrelated":
                OrderLine.objects.create(order=order, product=self.product, sku=self.product.sku,
                                         name=self.product.name, unit=self.product.unit,
                                         unit_price_minor=18000, quantity=1, held=False)
        self.client.force_login(self.client_a)
        url = API + "/orders"
        params = {"site_id": self.site_a.pk, "q": "s-1", "status": "fulfilled", "limit": 1}
        first = self.client.get(url, params).json()
        self.assertEqual(first["next_offset"], 1)
        second = self.client.get(url, params | {"offset": first["next_offset"]}).json()
        ids = {item["id"] for page in (first, second) for item in page["items"]}
        self.assertEqual(ids, {str(self.order.pk), str(Order.objects.get(idempotency_key="same-site").pk)})
        self.assertIsNone(second["next_offset"])
        self.assertEqual(self.client.get(url, params | {"site_id": self.site_b.pk,
                                                       "q": str(self.order.pk)}).json()["items"], [])
        self.client.force_login(self.client_b)
        self.assertEqual(self.client.get(url, params).json()["items"], [])

    def test_order_api_period_uses_bishkek_day_and_keeps_site_search_and_status(self):
        midnight = datetime(2026, 6, 1, 18, tzinfo=utc_timezone.utc)
        Order.objects.filter(pk=self.order.pk).update(created_at=midnight)
        for key, when in (("pre-period", midnight - timedelta(seconds=1)),
                          ("within", midnight + timedelta(days=1, seconds=-1)),
                          ("post-period", midnight + timedelta(days=1))):
            order = Order.objects.create(user=self.client_a, site=self.site_a, total_minor=18000,
                                         status="fulfilled", idempotency_key=key)
            Order.objects.filter(pk=order.pk).update(created_at=when)
            OrderLine.objects.create(order=order, product=self.product, sku=self.product.sku,
                                     name=self.product.name, unit=self.product.unit,
                                     unit_price_minor=18000, quantity=1, held=False)
        self.client.force_login(self.client_a)
        response = self.client.get(API + "/orders", {
            "site_id": self.site_a.pk, "q": "S-1", "status": "fulfilled",
            "start": "2026-06-02", "end": "2026-06-02",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["id"] for row in response.json()["items"]], [
            str(Order.objects.get(idempotency_key="within").pk), str(self.order.pk),
        ])

    def test_repeat_is_read_only_and_uses_current_site_price(self):
        url = API + f"/orders/{self.order.pk}/repeat"
        self.client.force_login(self.client_b)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.client_a)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["site_id"], str(self.site_a.pk))
        self.assertEqual(data["items"][0]["unit_price_minor"], 18000)
        self.assertEqual(data["items"][0]["changes"], ["price_changed"])
        self.assertEqual(data["items"][1]["changes"], ["product_unavailable"])
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(OrderLine.objects.get(order=self.order, sku="S-1").unit_price_minor, 12500)


class PartnerApplicationScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.first = users.create_user("partner-manager-first")
        cls.second = users.create_user("partner-manager-second")
        cls.director = users.create_user("partner-director")
        for actor, role in ((cls.first, "manager"), (cls.second, "manager"), (cls.director, "director")):
            StaffProfile.objects.create(user=actor, role=role)
        cls.company = Company.objects.create(name="Transferred company", manager=cls.second)
        site = Site.objects.create(company=cls.company, name="Transferred site")
        cls.queued = PartnerApplication.objects.create(company_name="Queued applicant", idempotency_key="queued")
        cls.pending = PartnerApplication.objects.create(company_name="Assigned applicant", idempotency_key="assigned",
                                                        status="reviewing", reviewer=cls.first, version=2)
        cls.approved = PartnerApplication.objects.create(company_name="Approved applicant", idempotency_key="approved",
                                                         status="approved", reviewer=cls.first, site=site, version=3)

    def test_office_application_search_combines_status_and_manager_scope(self):
        url = "/office/partners/"
        PartnerApplication.objects.filter(pk=self.pending.pk).update(tax_id="12345678901234", phone="+996555112233")
        PartnerApplication.objects.filter(pk=self.approved.pk).update(tax_id="12345678901234")
        self.client.force_login(self.first)
        filtered = self.client.get(url, {"q": "applicant", "status": "reviewing"})
        self.assertContains(filtered, self.pending.company_name)
        self.assertNotIn(self.queued.company_name, filtered.content.decode())
        for query in ("12345678901234", "555112233"):
            with self.subTest(query=query):
                found = self.client.get(url, {"q": query})
                self.assertContains(found, self.pending.company_name)
                self.assertNotIn(self.approved.company_name, found.content.decode())
                self.assertNotIn(self.queued.company_name, found.content.decode())
        self.client.force_login(self.director)
        self.assertContains(self.client.get(url, {"q": "12345678901234"}), self.approved.company_name)

    def test_office_older_application_retains_search_context_through_review(self):
        PartnerApplication.objects.bulk_create([
            PartnerApplication(company_name=f"New applicant {index}", idempotency_key=f"queue-{index}")
            for index in range(100)
        ])
        self.client.force_login(self.first)
        url = "/office/partners/"
        filters = "q=applicant&status=new"
        first = self.client.get(f"{url}?{filters}")
        self.assertNotIn(self.queued.company_name, first.content.decode())
        second = f"{filters}&page=2"
        self.assertIn(f'?{second.replace("&", "&amp;")}', first.content.decode())
        selected = f"{url}?{second}&id={self.queued.pk}"
        self.assertContains(self.client.get(f"{url}?{second}"), selected[len(url):].replace("&", "&amp;"))
        decision = {"id": self.queued.pk, "version": 1, "action": "start", "reason": "Проверяем заявку"}
        self.assertRedirects(self.client.post(selected, decision), selected)
        self.queued.refresh_from_db()
        self.assertEqual((self.queued.status, self.queued.reviewer), ("reviewing", self.first))
        detail = self.client.get(selected)
        self.assertContains(detail, "Проверяем заявку")
        self.assertContains(detail, 'name="q" type="search" value="applicant"')

    def test_office_api_and_report_show_the_same_queue(self):
        url = "/office/partners/"
        api = API + "/partner-applications"
        all_rows = (self.queued, self.pending, self.approved)
        for actor, visible in ((self.first, all_rows[:2]), (self.second, (self.queued, self.approved)),
                               (self.director, all_rows)):
            with self.subTest(actor=actor.username):
                self.client.force_login(actor)
                office = self.client.get(url)
                response = self.client.get(api)
                self.assertEqual(response.status_code, 200)
                self.assertCountEqual([item["id"] for item in response.json()["items"]],
                                      [str(row.pk) for row in visible])
                for row in all_rows:
                    expected = 200 if row in visible else 404
                    with self.subTest(application=row.company_name):
                        if expected == 200:
                            self.assertContains(office, row.company_name)
                        else:
                            self.assertNotContains(office, row.company_name)
                        self.assertEqual(self.client.get(url, {"id": row.pk}).status_code, expected)
                        self.assertEqual(self.client.get(f"{api}/{row.pk}").status_code, expected)
                report = self.client.get("/office/reports/b2b/partners/")
                self.assertEqual(report.context["metrics"]["submitted_applications"], len(visible))

    def test_first_review_claims_queue_and_director_has_read_only_access(self):
        url = "/office/partners/"
        api = f"{API}/partner-applications/{self.queued.pk}"
        self.client.force_login(self.first)
        start = self.client.post(f"{api}/review", {"action": "start", "version": 1, "reason": "Checking"},
                                 content_type="application/json")
        self.assertEqual(start.status_code, 200)
        self.assertEqual(start.json()["reviewer"], self.first.username)
        reject = {"action": "reject", "version": 2, "reason": "Review finished"}
        self.client.force_login(self.second)
        self.assertEqual(self.client.get(api).status_code, 404)
        self.assertEqual(self.client.post(f"{api}/review", reject, content_type="application/json").status_code, 404)
        self.assertEqual(self.client.post(url, {"id": self.queued.pk, **reject}).status_code, 404)
        self.client.force_login(self.director)
        detail = self.client.get(url, {"id": self.queued.pk})
        self.assertContains(detail, self.first.username)
        self.assertContains(detail, 'href="/office/partners/" aria-current="page"')
        self.assertNotContains(detail, 'name="action"')
        self.assertEqual(self.client.post(f"{api}/review", reject, content_type="application/json").status_code, 403)
        self.assertEqual(self.client.post(url, {"id": self.queued.pk, **reject}).status_code, 403)
        self.queued.refresh_from_db()
        self.assertEqual(self.queued.reviewer, self.first)
        self.assertEqual(self.queued.version, 2)
        self.assertEqual(self.queued.decisions.count(), 1)
        self.client.force_login(self.first)
        self.assertEqual(self.client.post(f"{api}/review", reject, content_type="application/json").status_code, 200)
