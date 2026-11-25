from datetime import datetime, timezone
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from commerce.models import (
    Claim, Company, ContentImage, ContentPage, Delivery, Order, OrderLine, PartnerApplication, Product, Site,
    StaffProfile, WarehouseReturn,
)


class LocalFeatureTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.buyer = users.create_user("customer:+996555010977")
        self.other = users.create_user("customer:+996555010978")
        self.product = Product.objects.create(external_id="live", sku="LIVE", name="Манты", category="Полуфабрикаты",
                                              unit="уп.", retail_price_minor=18000, available=20)
        self.retired = Product.objects.create(external_id="retired", sku="OLD", name="Тесто", category="Тесто",
                                              unit="уп.", retail_price_minor=1000, active=False)

    def order(self, key, when=None, *, status="fulfilled", site=None, product=None, count=1, price=15000):
        order = Order.objects.create(user=self.buyer, site=site, status=status, total_minor=price * count,
                                     contact="+996555010977", address="Закрытый адрес", payment_method="cash_on_delivery",
                                     idempotency_key=key, request_hash="fixture")
        if when:
            Order.objects.filter(pk=order.pk).update(created_at=when)
        self.line(order, product or self.product, count, price)
        return order

    def line(self, order, product, count, price):
        return OrderLine.objects.create(order=order, product=product, sku=product.sku, name=product.name,
                                        unit=product.unit, quantity=count, unit_price_minor=price, held=False)

    def test_retail_web_repeat_shows_current_terms_and_hides_foreign_order(self):
        order = self.order("history", count=2)
        self.line(order, self.retired, 1, 1000)
        link = "/?repeat=" + str(order.pk)
        self.client.force_login(self.buyer)
        self.assertContains(self.client.get(f"/account/orders/{order.pk}/"), "Повторить заказ")
        draft = self.client.get(link)
        self.assertContains(draft, 'id="repeat-draft"')
        items = {item["sku"]: item for item in draft.context["repeat_draft"]["items"]}
        self.assertEqual(items["LIVE"]["unit_price_minor"], 18000)
        self.assertEqual(items["LIVE"]["previous_unit_price_minor"], 15000)
        self.assertEqual(items["LIVE"]["changes"], ["price_changed"])
        self.assertEqual(items["OLD"]["changes"], ["product_unavailable"])
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(list(order.lines.order_by("sku").values_list("unit_price_minor", flat=True)), [15000, 1000])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(link).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(link).status_code, 404)

    def test_assortment_uses_bishkek_period_order_line_values_and_channel(self):
        self.product.sku = "=SKU"
        self.product.save(update_fields=("sku",))
        begin = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)
        before = datetime(2026, 11, 18, 17, 59, tzinfo=timezone.utc)
        end = datetime(2026, 11, 19, 18, tzinfo=timezone.utc)
        self.order("before", before)
        self.order("boundary", begin, count=3, price=1_000_000_000)
        multi = self.order("second", begin, count=2, price=9000)
        self.line(multi, self.retired, 7, 100)
        self.order("end", end)
        self.order("cancelled", begin, status="cancelled", count=90)
        site = Site.objects.create(company=Company.objects.create(name="Компания"), name="Точка")
        self.order("wholesale", begin, site=site)
        manager = get_user_model().objects.create_user("local-manager")
        StaffProfile.objects.create(user=manager, role="manager")
        filters = {"start": "2026-11-19", "end": "2026-11-19", "channel": "b2c", "ranking": "value"}
        url = "/api/v1/office/assortment"
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(url, filters).status_code, 403)
        self.assertEqual(self.client.get(url + ".csv", filters).status_code, 403)
        self.client.force_login(manager)
        response = self.client.get(url, filters | {"limit": 1})
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(result["source"], "digital_order_lines")
        self.assertEqual(result["next_offset"], 1)
        self.assertEqual(result["status"], "fulfilled")
        self.assertEqual(result["items"][0], {
            "sku": "=SKU", "name": "Манты", "category": "Полуфабрикаты", "unit": "уп.",
            "orders": 2, "quantity": 5, "line_value_minor": 3_000_018_000,
        })
        rest = self.client.get(url, filters | {"ranking": "quantity"}).json()["items"]
        self.assertEqual([row["sku"] for row in rest], ["OLD", "=SKU"])
        category = self.client.get(url, filters | {"category": "Тесто"}).json()
        self.assertEqual([row["sku"] for row in category["items"]], ["OLD"])
        export = self.client.get(url + ".csv", filters)
        self.assertContains(export, "'=SKU")
        self.assertNotContains(export, "Закрытый адрес")
        self.assertContains(self.client.get("/office/reports/assortment/", filters), "Ассортимент цифровых заказов")
        self.assertEqual(self.client.get(url, filters | {"ranking": "unsupported"}).status_code, 400)

    def test_b2b_purchase_report_filters_partners_by_distinct_categories_in_current_period(self):
        narrow = Company.objects.create(name="Одна категория")
        wide = Company.objects.create(name="Две категории")
        inactive = Company.objects.create(name="Только в прошлом периоде")
        narrow_site = Site.objects.create(company=narrow, name="Первая точка")
        second_site = Site.objects.create(company=narrow, name="Вторая точка")
        wide_site = Site.objects.create(company=wide, name="Точка")
        inactive_site = Site.objects.create(company=inactive, name="Точка")
        current = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)
        previous = datetime(2026, 11, 17, 18, tzinfo=timezone.utc)
        end = datetime(2026, 11, 19, 18, tzinfo=timezone.utc)
        self.order("narrow-first", current, site=narrow_site)
        self.order("narrow-second", current, site=second_site)
        self.order("narrow-previous", previous, site=second_site, product=self.retired)
        self.order("narrow-later", end, site=second_site, product=self.retired)
        self.order("narrow-cancelled", current, site=second_site, product=self.retired, status="cancelled")
        mixed = self.order("wide-mixed", current, site=wide_site, price=15000)
        self.line(mixed, self.retired, 1, 1000)
        self.order("inactive-category", previous, site=inactive_site)
        manager = get_user_model().objects.create_user("b2b-category-breadth-manager")
        StaffProfile.objects.create(user=manager, role="manager")
        self.client.force_login(manager)
        url = "/office/reports/b2b/"
        params = {"start": "2026-11-19", "end": "2026-11-19"}

        def rows(**filters):
            response = self.client.get(url, params | filters)
            self.assertEqual(response.status_code, 200)
            return {row["company_id"]: (row["category_count"], row["orders"], row["ordered_minor"])
                    for row in response.context["items"]}

        self.assertEqual(rows(), {narrow.pk: (1, 2, 30000), wide.pk: (2, 1, 15000), inactive.pk: (0, 0, 0)})
        self.assertEqual(rows(max_categories=1), {narrow.pk: (1, 2, 30000)})
        self.assertEqual(rows(max_categories=1, status="all"), {})
        self.assertEqual(rows(max_categories=1, trend="growth"), {narrow.pk: (1, 2, 30000)})
        page = self.client.get(url, params | {"max_categories": 2, "limit": 1})
        self.assertIn("max_categories=2", page.context["next_query"])
        self.assertContains(page, 'name="max_categories"')
        self.assertContains(page, "Категорий в закупках")
        self.assertEqual(self.client.get(url, params | {"max_categories": "0"}).status_code, 400)

    def test_b2b_purchase_trend_filter_distinguishes_first_purchase_and_stopped_orders(self):
        earlier = datetime(2026, 11, 16, 18, tzinfo=timezone.utc)
        previous = datetime(2026, 11, 17, 18, tzinfo=timezone.utc)
        current = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)

        def partner(name, before, now):
            company = Company.objects.create(name=name)
            site = Site.objects.create(company=company, name="Точка")
            if before is not None:
                self.order(f"{name}-before", previous, site=site, price=before)
            if now is not None:
                self.order(f"{name}-now", current, site=site, price=now)
            return company.pk, site

        grown, _ = partner("Рост", 1000, 4000)
        grown_second, _ = partner("Рост 2", 2000, 3000)
        reduced, _ = partner("Снижение", 1000, 0)
        stopped, stopped_site = partner("Прекращение", 0, None)
        first, _ = partner("Первый заказ", None, 3000)
        resumed, resumed_site = partner("Возобновление", None, 3000)
        same, _ = partner("Без изменений", 1000, 1000)
        self.order("resumed-earlier", earlier, site=resumed_site)
        self.order("stopped-cancelled", current, site=stopped_site, status="cancelled")
        manager = get_user_model().objects.create_user("purchase-trends-manager")
        StaffProfile.objects.create(user=manager, role="manager")
        self.client.force_login(manager)
        url = "/office/reports/b2b/"
        params = {"start": "2026-11-19", "end": "2026-11-19"}

        def companies(**filters):
            response = self.client.get(url, params | filters)
            self.assertEqual(response.status_code, 200)
            return [row["company_id"] for row in response.context["items"]]

        self.assertEqual(companies(trend="growth"), [grown, grown_second])
        self.assertEqual(companies(trend="decline"), [reduced])
        self.assertEqual(companies(trend="stopped"), [stopped])
        self.assertEqual(companies(trend="first"), [first])
        self.assertEqual(set(companies()), {grown, grown_second, reduced, stopped, first, resumed, same})
        self.assertEqual(companies(trend="first", status="cancelled"), [stopped])
        page = self.client.get(url, params | {"trend": "growth", "limit": 1})
        self.assertContains(page, '<option value="growth" selected>Рост закупок</option>')
        self.assertIn("trend=growth", page.context["next_query"])
        self.assertEqual(companies(trend="growth", limit=1, offset=1), [grown_second])
        self.assertEqual(self.client.get(url, params | {"trend": "invalid"}).status_code, 400)

    def test_b2b_purchase_report_measures_frequency_and_order_size_without_counting_line_duplicates(self):
        company = Company.objects.create(name="Партнёр с закупками")
        site = Site.objects.create(company=company, name="Точка 1")
        other_site = Site.objects.create(company=company, name="Точка 2")
        former = Company.objects.create(name="Партнёр без закупок")
        former_site = Site.objects.create(company=former, name="Точка 3")
        start = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)
        self.order("prior-size", datetime(2026, 11, 17, 18, tzinfo=timezone.utc), site=former_site, count=12)
        first = self.order("first-size", start, site=site, count=2, price=14000)
        self.line(first, self.retired, 3, 1000)
        self.order("second-size", datetime(2026, 11, 20, 12, tzinfo=timezone.utc), site=other_site, count=4, price=1000)
        self.order("cancelled-size", start, site=site, count=100, status="cancelled")
        self.order("retail-size", start, count=200)
        self.order("after-size", datetime(2026, 11, 20, 18, tzinfo=timezone.utc), site=site, count=300)
        director = get_user_model().objects.create_user("b2b-size-director")
        StaffProfile.objects.create(user=director, role="director")
        self.client.force_login(director)
        url = "/office/reports/b2b/"
        params = {"start": "2026-11-19", "end": "2026-11-20"}
        response = self.client.get(url, params)
        self.assertContains(response, "Заказов в неделю")
        self.assertContains(response, "Товарных единиц в заказе")
        rows = {row["company_id"]: row for row in response.context["items"]}
        row = rows[company.pk]
        self.assertEqual((row["orders"], row["ordering_sites"], row["ordered_minor"]), (2, 2, 32000))
        self.assertEqual((row["weekly_orders"], row["average_units"]), (Decimal("7"), Decimal("4.5")))
        row = rows[former.pk]
        self.assertEqual((row["weekly_orders"], row["average_units"]), (Decimal("0"), None))
        cancelled = self.client.get(url, params | {"status": "cancelled"}).context["items"][0]
        self.assertEqual((cancelled["weekly_orders"], cancelled["average_units"]), (Decimal("3.5"), Decimal("100")))

    def test_b2b_inactivity_filter_uses_calendar_days_and_the_last_delivered_order(self):
        def partner(key, when=None):
            company = Company.objects.create(name=key)
            site = Site.objects.create(company=company, name="Точка")
            if when:
                self.order(key, when, site=site)
            return company, site

        oldest, _ = partner("Долгий перерыв", datetime(2026, 10, 19, 18, tzinfo=timezone.utc))
        boundary, boundary_site = partner("Ровно три дня", datetime(2026, 11, 16, 17, 59, tzinfo=timezone.utc))
        recent, _ = partner("Два дня", datetime(2026, 11, 16, 18, tzinfo=timezone.utc))
        never, _ = partner("Без истории закупок")
        self.order("future-delivered", datetime(2026, 11, 19, 18, tzinfo=timezone.utc), site=boundary_site)
        self.order("cancelled-in-period", datetime(2026, 11, 18, 18, tzinfo=timezone.utc),
                   site=boundary_site, status="cancelled")
        manager = get_user_model().objects.create_user("inactivity-report-manager")
        StaffProfile.objects.create(user=manager, role="manager")
        self.client.force_login(manager)
        url = "/office/reports/b2b/partners/"
        params = {"start": "2026-11-19", "end": "2026-11-19"}
        response = self.client.get(url, params | {"activity": "inactive", "inactive_days": 3})
        self.assertContains(response, "Давно без заказов")
        self.assertEqual([(row["id"], row["days_since_order"]) for row in response.context["items"]],
                         [(oldest.pk, 30), (boundary.pk, 3)])
        default = self.client.get(url, params | {"activity": "inactive"})
        self.assertEqual([row["id"] for row in default.context["items"]], [oldest.pk])
        all_rows = {row["id"]: row for row in self.client.get(url, params).context["items"]}
        self.assertEqual(all_rows[recent.pk]["days_since_order"], 2)
        self.assertIsNone(all_rows[never.pk]["days_since_order"])
        page = self.client.get(url, params | {"activity": "inactive", "inactive_days": 3, "limit": 1})
        self.assertIn("inactive_days=3", page.context["next_query"])
        self.assertIn("activity=inactive", page.context["next_query"])
        for invalid in ("0", "3651", "abc"):
            self.assertEqual(self.client.get(url, params | {"activity": "inactive", "inactive_days": invalid}).status_code, 400)

    def test_b2b_partner_activity_counts_claims_and_received_returns_by_event_date(self):
        company = Company.objects.create(name="Партнёр с претензиями")
        site = Site.objects.create(company=company, name="Основная точка")
        second_site = Site.objects.create(company=company, name="Вторая точка")
        other = Company.objects.create(name="Другой партнёр")
        other_site = Site.objects.create(company=other, name="Другая точка")
        prior = datetime(2026, 11, 17, 18, tzinfo=timezone.utc)
        start = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)
        end = datetime(2026, 11, 19, 18, tzinfo=timezone.utc)
        order = self.order("claim-earlier-order", prior, site=site)
        second_order = self.order("return-earlier-order", prior, site=second_site, status="cancelled")
        matching = self.order("other-b2b-event", prior, site=other_site)
        retail = self.order("retail-event", prior)

        def claim(order, key, when, status="open"):
            row = Claim.objects.create(line=order.lines.get(), user=self.buyer, quantity=1, status=status,
                                       idempotency_key=key, reason="Закрытый комментарий")
            Claim.objects.filter(pk=row.pk).update(created_at=when)

        def returned(order, received, *, attempt=1):
            delivery = Delivery.objects.create(order=order, assignee=self.buyer, attempt=attempt,
                                               is_current=attempt == 1)
            WarehouseReturn.objects.create(delivery=delivery, expected_lines={}, received_at=received,
                                           status="received" if received else "expected")

        claim(order, "within-first", start)
        claim(order, "within-second", start, status="rejected")
        claim(order, "too-early", prior)
        claim(order, "too-late", end)
        claim(retail, "retail", start)
        returned(order, end)
        returned(order, None, attempt=2)
        returned(second_order, start)
        returned(matching, prior)
        returned(retail, start)
        manager = get_user_model().objects.create_user("partner-case-report-manager")
        StaffProfile.objects.create(user=manager, role="manager")
        self.client.force_login(manager)
        response = self.client.get("/office/reports/b2b/partners/", {
            "start": "2026-11-19", "end": "2026-11-19", "activity": "no_orders",
        })
        self.assertEqual(response.status_code, 200)
        rows = {row["id"]: row for row in response.context["items"]}
        self.assertEqual((rows[company.pk]["claims_opened"], rows[company.pk]["returns_received"]), (2, 1))
        self.assertEqual((rows[other.pk]["claims_opened"], rows[other.pk]["returns_received"]), (0, 0))
        self.assertContains(response, "Подано претензий")
        self.assertContains(response, "Принято возвратов на склад")
        self.assertNotContains(response, "Закрытый комментарий")

    def test_b2b_partner_activity_uses_first_approval_and_digital_purchases(self):
        manager = get_user_model().objects.create_user("partner-activity-manager")
        StaffProfile.objects.create(user=manager, role="manager")
        old = datetime(2026, 11, 17, 18, tzinfo=timezone.utc)
        start = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)
        end = datetime(2026, 11, 19, 18, tzinfo=timezone.utc)
        existing = Company.objects.create(name="Действующий партнёр")
        new = Company.objects.create(name="Новый партнёр")
        manual = Company.objects.create(name="Ручная карточка", active=False)
        shop = Site.objects.create(company=existing, name="Основная точка")
        second = Site.objects.create(company=existing, name="Вторая точка", active=False)
        new_shop = Site.objects.create(company=new, name="Новая точка")
        Site.objects.create(company=manual, name="Точка отключённого партнёра")

        def application(key, created, site=None, approved=None):
            app = PartnerApplication.objects.create(
                company_name="Скрытый заявитель", phone="+996555000001", idempotency_key=key, site=site,
                status="approved" if approved else "new",
            )
            PartnerApplication.objects.filter(pk=app.pk).update(created_at=created)
            if approved:
                decision = app.decisions.create(actor=manager, version=2, action="approve",
                                                before="reviewing", after="approved")
                app.decisions.filter(pk=decision.pk).update(created_at=approved)

        application("first-approval", old, shop, old)
        application("second-point-approval", start, second, start)
        application("new-approval", old, new_shop, start)
        application("pending-application", start)
        application("after-period", end)
        self.order("active-in-period", start, site=shop)
        self.order("active-in-period-again", start, site=shop)
        self.order("after-period-purchase", end, site=new_shop)
        self.order("old-purchase", old, site=new_shop)
        self.order("cancelled-purchase", start, site=new_shop, status="cancelled")
        self.order("retail-purchase", start)
        params = {"start": "2026-11-19", "end": "2026-11-19"}
        url = "/office/reports/b2b/partners/"
        self.client.force_login(manager)
        response = self.client.get(url, params)
        self.assertContains(response, "Регистрация и активность B2B-партнёров")
        self.assertNotContains(response, "Скрытый заявитель")
        self.assertEqual(response.context["metrics"], {
            "registered_companies": 3, "submitted_applications": 2, "approved_companies": 2,
            "new_partners": 1, "active_sites": 2,
        })
        rows = {row["id"]: row for row in response.context["items"]}
        self.assertEqual((rows[existing.pk]["first_approved_at"], rows[existing.pk]["last_order_at"],
                          rows[existing.pk]["orders"], rows[existing.pk]["ordering_sites"]), (old, start, 2, 1))
        self.assertEqual((rows[new.pk]["first_approved_at"], rows[new.pk]["last_order_at"], rows[new.pk]["orders"]),
                         (start, old, 0))
        self.assertIsNone(rows[manual.pk]["first_approved_at"])
        self.assertIsNone(rows[manual.pk]["last_order_at"])
        inactivity = self.client.get(url, params | {"activity": "no_orders", "limit": 1})
        self.assertContains(inactivity, "Следующая страница")
        self.assertEqual(inactivity.context["next_offset"], 1)
        self.assertEqual(inactivity.context["items"][0]["orders"], 0)
        self.assertContains(self.client.get("/office/reports/"), f'href="{url}"')
        self.assertEqual(self.client.get(url, params | {"activity": "invalid"}).status_code, 400)
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(url, params).status_code, 403)

    def test_b2b_category_trends_compare_order_lines_for_all_companies_or_one(self):
        first = Company.objects.create(name="Партнёр А")
        second = Company.objects.create(name="Партнёр Б")
        shop_a = Site.objects.create(company=first, name="Точка А")
        shop_b = Site.objects.create(company=second, name="Точка Б")
        current = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)
        previous = datetime(2026, 11, 17, 18, tzinfo=timezone.utc)
        order = self.order("category-current", current, site=shop_a, count=2, price=1100)
        self.line(order, self.product, 1, 300)
        self.order("category-prior", previous, site=shop_a, price=1200)
        self.order("prior-only", previous, site=shop_a, product=self.retired, price=500)
        self.order("category-other", current, site=shop_b, price=700)
        self.order("category-not-b2b", current, price=800)
        self.order("category-cancelled", current, site=shop_a, price=600, status="cancelled")
        self.order("category-after", datetime(2026, 11, 19, 18, tzinfo=timezone.utc), site=shop_a)
        manager = get_user_model().objects.create_user("category-report-manager")
        StaffProfile.objects.create(user=manager, role="manager")
        self.client.force_login(manager)
        url = "/office/reports/b2b/categories/"
        params = {"start": "2026-11-19", "end": "2026-11-19"}

        def row_values(response):
            self.assertEqual(response.status_code, 200)
            return [(row["category"], row["orders"], row["previous_orders"], row["line_value_minor"],
                     row["previous_line_value_minor"], row["change_minor"]) for row in response.context["items"]]

        report = self.client.get(url, params)
        self.assertEqual(row_values(report), [(self.product.category, 2, 1, 3200, 1200, 2000),
                                              (self.retired.category, 0, 1, 0, 500, -500)])
        self.assertContains(report, "2026-11-18")
        self.assertEqual(row_values(self.client.get(url, params | {"company": first.pk})), [
            (self.product.category, 1, 1, 2500, 1200, 1300), (self.retired.category, 0, 1, 0, 500, -500),
        ])
        self.assertEqual(row_values(self.client.get(url, params | {"status": "cancelled"})), [
            (self.product.category, 1, 0, 600, 0, 600),
        ])
        self.assertContains(self.client.get("/office/reports/b2b/", params),
                            f'{url}?start=2026-11-19&amp;end=2026-11-19&amp;status=fulfilled&amp;company={first.pk}')
        self.assertEqual(self.client.get(url, params | {"company": "invalid"}).status_code, 400)
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(url, params).status_code, 403)

    def test_b2b_purchase_report_groups_sites_and_filters_by_bishkek_date_and_status(self):
        first = Company.objects.create(name="Партнёр А")
        second = Company.objects.create(name="Партнёр Б")
        shop_a = Site.objects.create(company=first, name="Точка 1", address="Закрытый адрес точки")
        shop_b = Site.objects.create(company=first, name="Точка 2")
        shop_c = Site.objects.create(company=second, name="Точка 3")
        start = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)
        last = datetime(2026, 11, 19, 12, tzinfo=timezone.utc)
        self.order("wholesale-first", start, site=shop_a, price=10000)
        later = self.order("wholesale-last", last, site=shop_b, price=13001)
        self.line(later, self.retired, 2, 2000)
        self.order("wholesale-second-company", start, site=shop_c, price=21000)
        self.order("wholesale-cancelled", start, site=shop_a, price=99999, status="cancelled")
        self.order("retail-report", start, price=45000)
        self.order("before-report", datetime(2026, 11, 18, 17, 59, tzinfo=timezone.utc), site=shop_a)
        self.order("after-report", datetime(2026, 11, 19, 18, tzinfo=timezone.utc), site=shop_b)
        manager = get_user_model().objects.create_user("b2b-report-manager")
        StaffProfile.objects.create(user=manager, role="manager")
        self.client.force_login(manager)
        url = "/office/reports/b2b/"
        params = {"start": "2026-11-19", "end": "2026-11-19"}
        self.assertContains(self.client.get("/office/reports/"), f'href="{url}"')
        report = self.client.get(url, params)
        self.assertContains(report, "Партнёр А")
        self.assertContains(report, "Партнёр Б")
        self.assertNotContains(report, "Закрытый адрес")
        self.assertEqual([
            (row["company_id"], row["orders"], row["ordering_sites"], row["ordered_minor"], row["average_minor"], row["last_order_at"])
            for row in report.context["items"]
        ], [(first.pk, 2, 2, 23001, 11501, last), (second.pk, 1, 1, 21000, 21000, start)])
        cancelled = self.client.get(url, params | {"status": "cancelled"})
        self.assertEqual([(row["company_id"], row["orders"]) for row in cancelled.context["items"]], [(first.pk, 1)])
        second_page = self.client.get(url, params | {"offset": 1, "limit": 1})
        self.assertEqual([row["company_id"] for row in second_page.context["items"]], [second.pk])
        self.assertEqual(self.client.get(url, params | {"status": "invalid"}).status_code, 400)

    def test_b2b_report_compares_equal_periods_and_counts_company_repeats(self):
        recurring = Company.objects.create(name="Повторный партнёр")
        inactive = Company.objects.create(name="Партнёр без новых заказов")
        newcomer = Company.objects.create(name="Новый партнёр")
        shop_a = Site.objects.create(company=recurring, name="Точка А")
        shop_b = Site.objects.create(company=recurring, name="Точка Б")
        shop_c = Site.objects.create(company=inactive, name="Точка В")
        shop_d = Site.objects.create(company=newcomer, name="Точка Г")
        previous_start = datetime(2026, 11, 16, 18, tzinfo=timezone.utc)
        current_start = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)
        current_end = datetime(2026, 11, 20, 18, tzinfo=timezone.utc)
        self.order("earlier-repeat", datetime(2026, 11, 16, 17, 59, tzinfo=timezone.utc), site=shop_a, price=99000)
        self.order("previous-repeat", previous_start, site=shop_a, price=10000)
        self.order("previous-only", previous_start, site=shop_c, price=4000)
        self.order("cancelled-before-new", previous_start, site=shop_d, status="cancelled", price=8000)
        self.order("current-repeat", current_start, site=shop_b, price=25000)
        self.order("new-first", current_start, site=shop_d, price=5000)
        self.order("new-repeat-same-time", current_start, site=shop_d, price=6000)
        self.order("retail-growth", current_start, price=80000)
        self.order("outside-end", current_end, site=shop_b, price=99000)
        director = get_user_model().objects.create_user("b2b-trends-director")
        StaffProfile.objects.create(user=director, role="director")
        self.client.force_login(director)

        url = "/office/reports/b2b/"
        response = self.client.get(url, {"start": "2026-11-19", "end": "2026-11-20"})
        self.assertContains(response, "Предыдущий период")
        self.assertContains(response, "Доля повторных заказов")
        self.assertEqual(response.context["previous_period"], {"start": "2026-11-17", "end": "2026-11-18", "channel": "b2b"})
        self.assertEqual([
            (row["company_id"], row["orders"], row["previous_orders"], row["ordered_minor"], row["previous_ordered_minor"],
             row["change_minor"], row["repeat_orders"], row["repeat_percent"])
            for row in response.context["items"]
        ], [(recurring.pk, 1, 1, 25000, 10000, 15000, 1, 100),
            (newcomer.pk, 2, 0, 11000, 0, 11000, 1, 50),
            (inactive.pk, 0, 1, 0, 4000, -4000, 0, None)])
        prior_only = response.context["items"][-1]
        self.assertIsNone(prior_only["last_order_at"])
        self.assertIsNone(prior_only["average_minor"])

    def test_b2b_purchase_report_requires_commercial_role(self):
        url = "/office/reports/b2b/"
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(url).status_code, 403)
        manager = get_user_model().objects.create_user("b2b-report-director")
        StaffProfile.objects.create(user=manager, role="director")
        self.client.force_login(manager)
        self.assertContains(self.client.get(url), "За выбранный период закупок нет")

    def test_media_library_blocks_removal_and_lists_active_and_historical_dependencies(self):
        users = get_user_model().objects
        editor = users.create_superuser("local-editor", password="demo-only-editor")
        images = [
            ContentImage.objects.create(alt=alt, body=b"synthetic", width=1, height=1, uploaded_by=editor)
            for alt in ("Используемый баннер", "Свободный баннер")
        ]
        used, spare = images
        self.retired.image = used
        self.retired.save(update_fields=("image",))
        self.client.force_login(editor)
        content = "/office/content/"
        page = self.client.post("/api/v1/content/drafts", {
            "slug": "media-used", "language": "ru", "kind": "page", "title": "История публикации",
            "body": "Тест", "image_id": str(used.pk),
        }, content_type="application/json").json()
        publish = self.client.post(f"/api/v1/content/{page['id']}/publish",
                                   {"version": 1, "channels": ["web"]}, content_type="application/json")
        self.assertEqual(publish.status_code, 200)
        ContentPage.objects.filter(pk=page["id"]).update(image=None)
        response = self.client.get(content, {"asset_q": "Свободный"})
        self.assertEqual(list(response.context["library"].values_list("pk", flat=True)), [spare.pk])
        conflict = self.client.post(content, {"action": "remove_asset", "asset_id": used.pk})
        self.assertEqual(conflict.status_code, 409, conflict.content)
        self.assertContains(conflict, "Тесто", status_code=409)
        self.assertContains(conflict, "История публикации", status_code=409)
        ordinary_editor = users.create_user("content-editor")
        ordinary_editor.user_permissions.add(Permission.objects.get(codename="change_contentpage"))
        self.client.force_login(ordinary_editor)
        self.assertEqual(self.client.post(content, {"action": "remove_asset", "asset_id": spare.pk}).status_code, 403)
        self.client.force_login(editor)
        self.assertRedirects(self.client.post(content, {"action": "remove_asset", "asset_id": spare.pk}), content)
        self.assertFalse(ContentImage.objects.filter(pk=spare.pk).exists())
        self.assertTrue(ContentImage.objects.filter(pk=used.pk).exists())
