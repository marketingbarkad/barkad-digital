from csv import DictReader
from datetime import datetime, timezone
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from commerce.models import Company, Membership, Order, ReportPreset, Site, StaffProfile


API = "/api/v1"


class OfficeRegistryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.first = users.objects.create_user("manager-one")
        cls.second = users.objects.create_user("manager-two")
        cls.client_user = users.objects.create_user("partner")
        for person in [cls.first, cls.second]:
            StaffProfile.objects.create(user=person, role="manager")
        cls.company = Company.objects.create(name="Учебная компания", manager=cls.first)
        cls.site = Site.objects.create(company=cls.company, name="Розничная точка")
        Membership.objects.create(user=cls.client_user, site=cls.site)

    def post(self, path, fields):
        return self.client.post(API + path, fields, content_type="application/json")

    def test_transfer_preserves_notes_and_removes_old_access(self):
        path = f"/crm/companies/{self.company.pk}"
        self.client.force_login(self.first)
        detail = self.client.get(API + path)
        self.assertEqual(detail.status_code, 200, detail.content)
        self.assertEqual(detail.json()["sites"][0]["name"], "Розничная точка")
        note = self.post(path + "/notes", {"text":"Внутренний звонок"})
        self.assertEqual(note.status_code, 201, note.content)
        result = self.post(path + "/transfer", {"version":1,"manager_id":self.second.pk,"reason":"Смена участка"})
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(self.client.get(API + path).status_code, 404)
        self.client.force_login(self.second)
        body = self.client.get(API + path).json()
        self.assertEqual(body["notes"][0]["text"], "Внутренний звонок")
        self.assertEqual(body["transfers"][0]["reason"], "Смена участка")
        self.assertEqual(body["version"], 2)
        self.client.force_login(self.client_user)
        self.assertNotContains(self.client.get(API + f"/partners/sites/{self.site.pk}"), "Внутренний звонок")
        self.assertEqual(self.client.get(API + path).status_code, 403)

    def test_saved_report_owns_parameters_and_checks_access_at_export(self):
        self.client.force_login(self.first)
        result = self.post("/office/saved-reports", {"name":"Дневной опт","start":"2026-11-19",
                                                    "end":"2026-11-19","channel":"b2b","status":"accepted"})
        self.assertEqual(result.status_code, 201, result.content)
        path = result.json()["export_url"]
        self.assertContains(self.client.get(path), "ordered_minor")
        self.assertContains(self.client.get("/office/reports/"), "Дневной опт")
        self.client.force_login(self.second)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.client.force_login(self.first)
        StaffProfile.objects.filter(user=self.first).update(role="warehouse")
        self.assertEqual(self.client.get(path).status_code, 403)


    def test_back_office_opens_saved_report_using_current_manager_scope(self):
        other_company = Company.objects.create(name="Other company", manager=self.second)
        other_site = Site.objects.create(company=other_company, name="Other site")
        for key, site, status in (
            ("included", self.site, "accepted"),
            ("wrong-status", self.site, "cancelled"),
            ("out-of-scope", other_site, "accepted"),
        ):
            order = Order.objects.create(user=self.client_user, site=site, total_minor=1500,
                                         idempotency_key=key, status=status)
            Order.objects.filter(pk=order.pk).update(created_at=datetime(2026, 11, 19, 12, tzinfo=timezone.utc))

        self.client.force_login(self.first)
        filters = {"start": "2026-11-19", "end": "2026-11-19", "channel": "b2b", "status": "accepted"}
        preset = self.post("/office/saved-reports", {"name": "Дневной опт", **filters}).json()
        url = f"/office/reports/?preset={preset['id']}"
        self.assertContains(self.client.get("/office/reports/"), f'href="{url}"')
        response = self.client.get(url + "&status=cancelled")
        self.assertContains(response, "Дневной опт")
        self.assertEqual(response.context["period"], {key: filters[key] for key in ("start", "end", "channel")})
        self.assertEqual(response.context["order_status"], "accepted")
        self.assertEqual(response.context["overview"]["metrics"], {"orders": 1, "ordered_total_minor": 1500})
        self.assertEqual(self.client.get("/office/reports/?preset=bad-id").status_code, 400)

        self.client.force_login(self.second)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.first)
        Company.objects.filter(pk=self.company.pk).update(manager=self.second)
        self.assertEqual(self.client.get(url).context["overview"]["metrics"]["orders"], 0)
        StaffProfile.objects.filter(user=self.first).update(role="warehouse")
        self.assertEqual(self.client.get(url).status_code, 403)


    def test_director_schedules_previous_bishkek_day_once(self):
        director = get_user_model().objects.create_user("daily-director")
        StaffProfile.objects.create(user=director, role="director")
        self.client.force_login(director)
        result = self.post("/office/saved-reports", {"name": "Ежедневные заказы", "channel": "b2b"})
        self.assertEqual(result.status_code, 201)
        preset = ReportPreset.objects.get(pk=result.json()["id"])
        route = f"/office/reports/{preset.pk}/daily/"
        self.client.force_login(self.first)
        self.assertEqual(self.client.post(route, {"enabled": "1"}).status_code, 403)
        self.client.force_login(director)
        self.assertContains(self.client.get("/office/reports/"), route)
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 19, 8, tzinfo=timezone.utc)):
            self.assertRedirects(self.client.post(route, {"enabled": "1"}), "/office/reports/")

        for key, amount, hour, site in (("included", 1500, 17, self.site), ("next-day", 2500, 18, self.site),
                                        ("wrong-channel", 5000, 17, None)):
            order = Order.objects.create(user=self.client_user, site=site, total_minor=amount, idempotency_key=key)
            Order.objects.filter(pk=order.pk).update(created_at=datetime(2026, 11, 19, hour, tzinfo=timezone.utc))

        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 19, 18, tzinfo=timezone.utc)):
            call_command("generate_daily_order_reports", stdout=StringIO())
            preset.refresh_from_db()
            expected = {"date": "2026-11-19", "orders": 1, "ordered_total_minor": 1500}
            self.assertEqual(preset.daily_result, expected)
            Order.objects.filter(idempotency_key="included").update(total_minor=9000)
            call_command("generate_daily_order_reports", stdout=StringIO())
            preset.refresh_from_db()
            self.assertEqual(preset.daily_result, expected)
        page = self.client.get("/office/reports/")
        self.assertContains(page, "Последний ежедневный отчёт")
        self.assertContains(page, "1500")

        StaffProfile.objects.filter(user=director).update(role="manager")
        self.assertNotContains(self.client.get("/office/reports/"), "Последний ежедневный отчёт")
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 20, 18, tzinfo=timezone.utc)):
            call_command("generate_daily_order_reports", stdout=StringIO())
        preset.refresh_from_db()
        self.assertEqual(preset.daily_result, expected)

        StaffProfile.objects.filter(user=director).update(role="director")
        self.assertRedirects(self.client.post(route, {"enabled": "0"}), "/office/reports/")
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 21, 18, tzinfo=timezone.utc)):
            call_command("generate_daily_order_reports", stdout=StringIO())
        preset.refresh_from_db()
        self.assertEqual(preset.daily_result, expected)


    def test_daily_report_csv_downloads_the_snapshot_and_rechecks_owner_and_role(self):
        director = get_user_model().objects.create_user("csv-director")
        other_director = get_user_model().objects.create_user("other-director")
        for user in (director, other_director):
            StaffProfile.objects.create(user=user, role="director")
        preset = ReportPreset.objects.create(user=director, name="Учебная сводка", parameters={
            "start": "2026-11-01", "end": "2026-11-15", "channel": "b2b", "status": "accepted",
        })
        download = f"/office/reports/{preset.pk}/daily.csv"
        self.client.force_login(director)
        self.assertNotContains(self.client.get("/office/reports/"), download)
        self.assertEqual(self.client.get(download).status_code, 404)
        preset.daily_result = {"date": "2026-11-20", "orders": 3, "ordered_total_minor": 432100}
        preset.save(update_fields=("daily_result",))

        self.assertContains(self.client.get("/office/reports/"), f'href="{download}"')
        response = self.client.get(download)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn('filename="barkad-daily-orders-2026-11-20.csv"', response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        rows = list(DictReader(StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual(rows, [{
            "date": "2026-11-20", "channel": "b2b", "order_status": "accepted", "orders": "3",
            "ordered_total_minor": "432100", "currency": "KGS", "timezone": "Asia/Bishkek",
        }])
        self.assertEqual(self.client.post(download).status_code, 405)

        self.client.force_login(other_director)
        self.assertEqual(self.client.get(download).status_code, 404)
        self.client.force_login(director)
        StaffProfile.objects.filter(user=director).update(role="manager")
        self.assertEqual(self.client.get(download).status_code, 403)
