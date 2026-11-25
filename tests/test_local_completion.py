from datetime import datetime, timezone

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from commerce.models import Company, ContentImage, ContentPage, Order, OrderLine, Product, Site, StaffProfile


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
