import csv
import io
from datetime import datetime, timedelta, timezone as tz
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.db import OperationalError, connection
from django.test import TestCase

from commerce.models import Company, Delivery, Order, Picking, Site, StaffProfile


API = "/api/v1"


class ContentTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.editor = users.objects.create_user("editor")
        self.publisher = users.objects.create_user("publisher")
        model, _ = ContentType.objects.get_or_create(app_label="commerce", model="contentpage")
        for user, codename in [(self.editor, "change_contentpage"), (self.publisher, "publish_contentpage")]:
            permission, _ = Permission.objects.get_or_create(content_type=model, codename=codename,
                                                              defaults={"name": codename})
            user.user_permissions.add(permission)
        self.clock = datetime(2026, 11, 19, 4, 0, tzinfo=tz.utc)

    def post(self, path, data):
        return self.client.post(API + path, data, content_type="application/json")

    def draft(self, *, language="ru", version=None, page_id=None, title="О компании"):
        payload = {"slug": "about", "language": language, "kind": "page", "title": title,
                   "body": "Текст <script>unsafe()</script>", "seo_description": "Описание", "indexable": True}
        if version is not None:
            payload["version"] = version
        self.client.force_login(self.editor)
        response = self.post("/content/drafts" + ("/" + page_id if page_id else ""), payload)
        self.assertIn(response.status_code, (200, 201), response.content)
        return response.json()

    def publish(self, page, channels, starts=None, ends=None):
        self.client.force_login(self.publisher)
        return self.post("/content/" + page["id"] + "/publish", {
            "version": page["version"], "channels": channels,
            "starts_at": (starts or self.clock).isoformat(),
            **({"ends_at": ends.isoformat()} if ends else {}),
        })

    def test_scheduled_content_is_channel_scoped_and_immutable(self):
        page = self.draft()
        path = "/pages/ru/about/"
        self.assertEqual(self.client.get(path).status_code, 404)
        start = self.clock + timedelta(hours=1)
        end = start + timedelta(hours=2)
        with patch("commerce.content.timezone.now", return_value=self.clock):
            result = self.publish(page, ["web"], start, end)
            self.assertEqual(result.status_code, 200, result.content)
            self.assertEqual(self.client.get(path).status_code, 404)
        with patch("commerce.content.timezone.now", return_value=start):
            self.assertContains(self.client.get(path), "О компании")
            self.assertContains(self.client.get(path), "&lt;script&gt;")
            self.assertContains(self.client.get("/sitemap.xml"), path)
            mobile = self.client.get(API + "/content/public", {"channel": "mobile"}).json()
            self.assertEqual(mobile["items"], [])
            self.draft(version=result.json()["version"], page_id=page["id"], title="Ещё черновик")
            self.assertNotContains(self.client.get(path), "Ещё черновик")
        with patch("commerce.content.timezone.now", return_value=end):
            self.assertEqual(self.client.get(path).status_code, 404)
            self.assertNotContains(self.client.get("/sitemap.xml"), path)

    def test_publication_and_withdrawal_require_rights_and_current_version(self):
        page = self.draft(language="ky", title="Компания жөнүндө")
        target = "/content/" + page["id"]
        self.assertEqual(self.post(target + "/publish", {"version": 1, "channels": ["mobile"]}).status_code, 403)
        with patch("commerce.content.timezone.now", return_value=self.clock):
            published = self.publish(page, ["mobile"])
            self.assertEqual(published.status_code, 200, published.content)
            self.assertEqual(self.publish(page, ["web"]).status_code, 409)
            self.assertEqual(self.client.get("/pages/ky/about/").status_code, 404)
            self.assertEqual(self.client.get(API + "/content/public", {"channel":"mobile","language":"ru"}).json()["items"], [])
            self.assertEqual(self.client.get(API + "/content/public", {"channel":"mobile","language":"ky"}).json()["items"][0]["title"],
                             "Компания жөнүндө")
            result = self.post(target + "/withdraw", {"version": published.json()["version"], "reason": "Правка"})
            self.assertEqual(result.status_code, 200, result.content)
            self.assertEqual(self.client.get(API + "/content/public", {"channel":"mobile","language":"ky"}).json()["items"], [])
            history = self.client.get(API + target + "/revisions").json()["items"]
            self.assertEqual([item["action"] for item in history], ["withdraw", "publish"])
            self.assertEqual(history[0]["actor"], "publisher")


class ReportTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.manager = users.objects.create_user("manager")
        self.warehouse = users.objects.create_user("warehouse")
        self.logist = users.objects.create_user("logist")
        self.buyer = users.objects.create_user("buyer")
        for user, role in [(self.manager, "manager"), (self.warehouse, "warehouse"), (self.logist, "logist")]:
            StaffProfile.objects.create(user=user, role=role)
        self.filters = {"start": "2026-11-19", "end": "2026-11-19", "channel": "b2c"}
        site = Site.objects.create(company=Company.objects.create(name="Test"), name="Shop")
        self.internal = self.order("A", "confirmed", 12700, datetime(2026, 11, 18, 18, 0, tzinfo=tz.utc))
        self.order("B", "accepted", 4500, datetime(2026, 11, 19, 18, 0, tzinfo=tz.utc))
        self.order("C", "exception", 5500, datetime(2026, 11, 19, 6, 0, tzinfo=tz.utc), site)
        Picking.objects.create(order=self.internal, status="ready")
        Delivery.objects.create(order=self.internal, assignee=self.logist, status="assigned")

    def order(self, key, status, total, created, site=None):
        row = Order.objects.create(user=self.buyer, site=site, status=status, total_minor=total, contact="+996555010000",
                                   address="Личные данные", payment_method="cash_on_delivery",
                                   idempotency_key=key, request_hash="hash")
        Order.objects.filter(pk=row.pk).update(created_at=created)
        return row

    def test_dashboard_orders_and_csv_share_local_day_and_channel(self):
        self.client.force_login(self.manager)
        dashboard = self.client.get(API + "/office/dashboard", self.filters)
        self.assertEqual(dashboard.status_code, 200, dashboard.content)
        body = dashboard.json()
        self.assertEqual(body["source"], "digital_orders")
        self.assertEqual(body["metrics"], {"orders": 1, "ordered_total_minor": 12700})
        self.assertIsNone(body["accounting_revenue_minor"])
        self.assertEqual(body["states"], {"confirmed": 1})
        rows = self.client.get(body["registry_url"]).json()["items"]
        self.assertEqual([row["id"] for row in rows], [str(self.internal.pk)])
        export = self.client.get(API + "/office/orders.csv", self.filters)
        self.assertEqual(export.status_code, 200, export.content)
        self.assertEqual(export["Content-Type"], "text/csv; charset=utf-8")
        self.assertContains(export, str(self.internal.pk))
        self.assertNotContains(export, "Личные данные")
        self.assertContains(self.client.get("/office/", self.filters), "Главная панель")

    def test_status_filter_and_kpi_definitions_match_dashboard_report_and_csv(self):
        self.client.force_login(self.manager)
        self.order("D", "cancelled", 21000, datetime(2026, 11, 19, 6, 0, tzinfo=tz.utc))
        filters = self.filters | {"status": "confirmed"}
        dashboard = self.client.get(API + "/office/dashboard", filters).json()
        self.assertEqual(dashboard["metrics"], {"orders": 1, "ordered_total_minor": 12700})
        self.assertEqual(dashboard["states"], {"confirmed": 1})
        self.assertEqual(dashboard["export_query"], urlencode(filters))
        self.assertIsNone(dashboard["accounting_revenue_minor"])
        self.assertEqual(dashboard["kpi"]["orders"]["formula"], "Количество заказов по выбранным фильтрам.")
        self.assertEqual(dashboard["kpi"]["ordered_total_minor"]["unit"], "тыйын")
        self.assertTrue(dashboard["as_of"])
        for url in ("/office/", "/office/reports/"):
            with self.subTest(url=url):
                page = self.client.get(url, filters)
                self.assertContains(page, 'data-minor="12700"')
                self.assertContains(page, 'value="confirmed" selected')
                self.assertContains(page, "Паспорт показателей")
                self.assertContains(page, dashboard["kpi"]["orders"]["formula"])
                self.assertContains(page, "Учётная выручка недоступна.")
        orders = self.client.get(dashboard["registry_url"]).json()["items"]
        self.assertEqual([order["id"] for order in orders], [str(self.internal.pk)])
        export = self.client.get(API + "/office/orders.csv?" + dashboard["export_query"])
        rows = list(csv.DictReader(io.StringIO(export.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), dashboard["metrics"]["orders"])
        self.assertEqual(sum(int(row["ordered_minor"]) for row in rows), dashboard["metrics"]["ordered_total_minor"])

    def test_failed_order_source_reports_503_and_valid_empty_period_reports_zero(self):
        self.client.force_login(self.manager)
        empty = self.filters | {"start": "2026-11-17", "end": "2026-11-17"}
        result = self.client.get(API + "/office/dashboard", empty)
        self.assertEqual(result.json()["metrics"], {"orders": 0, "ordered_total_minor": 0})

        def fail_order_read(execute, sql, params, many, context):
            if sql.startswith("SELECT") and 'FROM "commerce_order"' in sql:
                raise OperationalError("test source offline")
            return execute(sql, params, many, context)

        with self.assertLogs("commerce.reporting", level="ERROR"), connection.execute_wrapper(fail_order_read):
            for url in (API + "/office/dashboard", API + "/office/orders.csv"):
                with self.subTest(url=url):
                    result = self.client.get(url, self.filters)
                    self.assertEqual(result.status_code, 503)
                    self.assertEqual(result.json()["code"], "report_source_unavailable")
                    self.assertNotIn("metrics", result.json())
            for url in ("/office/", "/office/reports/"):
                with self.subTest(url=url):
                    page = self.client.get(url, self.filters)
                    self.assertContains(page, "Источник данных отчёта временно недоступен.", status_code=503)
                    self.assertNotContains(page, "data-minor=", status_code=503)
                    self.assertNotContains(page, "За период нет записей.", status_code=503)

    def test_operations_roles_cannot_fetch_sales_or_export(self):
        for user, states in [(self.warehouse, {"ready":1}), (self.logist, {"assigned":1})]:
            self.client.force_login(user)
            response = self.client.get(API + "/office/dashboard", self.filters)
            self.assertEqual(response.status_code, 200, response.content)
            data = response.json()
            self.assertEqual(data["states"], states)
            self.assertNotIn("ordered_total_minor", data["metrics"])
            self.assertEqual(self.client.get(API + "/office/orders.csv", self.filters).status_code, 403)
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(API + "/office/dashboard", self.filters).status_code, 403)

    def test_bad_filters_return_field_error(self):
        self.client.force_login(self.manager)
        response = self.client.get(API + "/office/dashboard", {**self.filters, "start": "2027-01-01"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("end", response.json()["field_errors"])
