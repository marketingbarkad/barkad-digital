from csv import DictReader
from datetime import date, datetime, timezone
from io import BytesIO, StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from openpyxl import load_workbook

from commerce.models import (
    Company, Delivery, DeliveryPlan, Membership, Order, OrderLine, Product, ReportPreset, Site, StaffProfile,
)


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


    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_daily_email_requires_owner_opt_in_and_claims_each_date_once(self):
        director = get_user_model().objects.create_user("email-director", email="director@example.com")
        StaffProfile.objects.create(user=director, role="director")
        preset = ReportPreset.objects.create(
            user=director, name="Сводка по почте", parameters={"channel": "b2b"}, daily_from=date(2026, 11, 19),
            daily_result={"date": "2026-11-19", "orders": 3, "ordered_total_minor": 432100},
        )
        route = f"/office/reports/{preset.pk}/daily-email/"
        self.client.force_login(self.first)
        self.assertEqual(self.client.post(route, {"enabled": "1"}).status_code, 403)
        self.client.force_login(director)
        self.assertContains(self.client.get("/office/reports/"), route)
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 20, 0, tzinfo=timezone.utc)):
            call_command("deliver_daily_order_reports", stdout=StringIO())
            self.assertFalse(getattr(mail, "outbox", []))
            self.assertRedirects(self.client.post(route, {"enabled": "1", "email": "other@example.com"}),
                                 "/office/reports/")
            for _ in range(2):
                call_command("deliver_daily_order_reports", stdout=StringIO())
            message, = mail.outbox
            self.assertEqual(message.to, ["director@example.com"])
            filename, csv, mime = message.attachments[0]
            self.assertEqual((filename, mime), ("barkad-daily-orders-2026-11-19.csv", "text/csv"))
            self.assertIn("2026-11-19,b2b,all,3,432100,KGS,Asia/Bishkek", csv)

        get_user_model().objects.filter(pk=director.pk).update(email="changed@example.com")
        preset.daily_result = {"date": "2026-11-20", "orders": 5, "ordered_total_minor": 539000}
        preset.save(update_fields=("daily_result",))
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 21, 0, tzinfo=timezone.utc)):
            call_command("deliver_daily_order_reports", stdout=StringIO())
            self.assertEqual(len(mail.outbox), 1)
            self.assertRedirects(self.client.post(route, {"enabled": "1"}), "/office/reports/")
            with patch("django.core.mail.EmailMessage.send", side_effect=OSError) as smtp:
                for _ in range(2):
                    call_command("deliver_daily_order_reports", stdout=StringIO())
                smtp.assert_called_once()
        self.assertContains(self.client.get("/office/reports/"), "Отправка не подтверждена")


    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_weekly_schedule_uses_first_full_bishkek_week_and_delivers_once(self):
        director = get_user_model().objects.create_user("weekly-director", email="weekly@example.com")
        StaffProfile.objects.create(user=director, role="director")
        preset = ReportPreset.objects.create(user=director, name="За неделю", parameters={"channel": "b2b"})
        schedule = f"/office/reports/{preset.pk}/daily/"
        self.client.force_login(director)
        self.assertContains(self.client.get("/office/reports/"), 'value="weekly"')
        self.assertEqual(self.client.post(schedule, {"enabled": "1", "cadence": "invalid"}).status_code, 400)
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 19, 8, tzinfo=timezone.utc)):
            self.assertRedirects(self.client.post(schedule, {"enabled": "1", "cadence": "weekly"}), "/office/reports/")
            self.assertRedirects(self.client.post(f"/office/reports/{preset.pk}/daily-email/", {"enabled": "1"}),
                                 "/office/reports/")
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 22, 18, tzinfo=timezone.utc)):
            call_command("generate_daily_order_reports", stdout=StringIO())
        preset.refresh_from_db()
        self.assertEqual(preset.daily_result, {})

        for key, day, hour, amount in (("before", 22, 17, 100), ("start", 22, 18, 1300),
                                       ("end", 29, 17, 2400), ("after", 29, 18, 100)):
            order = Order.objects.create(user=self.client_user, site=self.site, total_minor=amount, idempotency_key=key)
            Order.objects.filter(pk=order.pk).update(created_at=datetime(2026, 11, day, hour, tzinfo=timezone.utc))
        expected = {"period_start": "2026-11-23", "date": "2026-11-29", "orders": 2, "ordered_total_minor": 3700}
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 30, 18, tzinfo=timezone.utc)):
            call_command("generate_daily_order_reports", stdout=StringIO())
            preset.refresh_from_db()
            self.assertEqual(preset.daily_result, expected)
            response = self.client.get(f"/office/reports/{preset.pk}/daily.csv")
            self.assertIn('filename="barkad-weekly-orders-2026-11-23-2026-11-29.csv"', response["Content-Disposition"])
            call_command("deliver_daily_order_reports", stdout=StringIO())
            message, = mail.outbox
            self.assertIn("2026-11-23", message.subject)
            self.assertIn("2026-11-29", message.subject)
        Order.objects.filter(idempotency_key="start").update(total_minor=9000)
        with patch("django.utils.timezone.now", return_value=datetime(2026, 12, 1, 18, tzinfo=timezone.utc)):
            call_command("generate_daily_order_reports", stdout=StringIO())
            call_command("deliver_daily_order_reports", stdout=StringIO())
        preset.refresh_from_db()
        self.assertEqual(preset.daily_result, expected)
        self.assertEqual(len(mail.outbox), 1)


    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_monthly_schedule_counts_leap_day_and_waits_for_first_full_month(self):
        director = get_user_model().objects.create_user("monthly-director", email="monthly@example.com")
        StaffProfile.objects.create(user=director, role="director")
        preset = ReportPreset.objects.create(user=director, name="За месяц", parameters={"channel": "b2b"})
        url = f"/office/reports/{preset.pk}"
        with patch("django.utils.timezone.now", return_value=datetime(2028, 1, 15, 8, tzinfo=timezone.utc)):
            self.client.force_login(director)
            self.assertContains(self.client.get("/office/reports/"), 'value="monthly"')
            self.assertRedirects(self.client.post(f"{url}/daily/", {"enabled": "1", "cadence": "monthly"}),
                                 "/office/reports/")
            self.assertRedirects(self.client.post(f"{url}/daily-email/", {"enabled": "1"}), "/office/reports/")
        with patch("django.utils.timezone.now", return_value=datetime(2028, 1, 31, 18, tzinfo=timezone.utc)):
            call_command("generate_daily_order_reports", stdout=StringIO())
        preset.refresh_from_db()
        self.assertEqual(preset.daily_result, {})

        for key, month, day, hour, amount in (("before", 1, 31, 17, 100), ("start", 1, 31, 18, 1400),
                                              ("leap", 2, 29, 17, 2700), ("after", 2, 29, 18, 100)):
            order = Order.objects.create(user=self.client_user, site=self.site, total_minor=amount, idempotency_key=key)
            Order.objects.filter(pk=order.pk).update(created_at=datetime(2028, month, day, hour, tzinfo=timezone.utc))
        with patch("django.utils.timezone.now", return_value=datetime(2028, 2, 29, 18, tzinfo=timezone.utc)):
            call_command("generate_daily_order_reports", stdout=StringIO())
            call_command("deliver_daily_order_reports", stdout=StringIO())
        preset.refresh_from_db()
        self.assertEqual(preset.daily_result, {"cadence": "monthly", "period_start": "2028-02-01",
                                              "date": "2028-02-29", "orders": 2, "ordered_total_minor": 4100})
        self.assertContains(self.client.get("/office/reports/"), "Последний ежемесячный отчёт")
        response = self.client.get(f"{url}/daily.csv")
        expected_filename = "barkad-monthly-orders-2028-02-01-2028-02-29.csv"
        self.assertIn(expected_filename, response["Content-Disposition"])
        message, = mail.outbox
        self.assertEqual(message.attachments[0][0], expected_filename)
        with patch("django.utils.timezone.now", return_value=datetime(2028, 3, 12, 18, tzinfo=timezone.utc)):
            call_command("generate_daily_order_reports", stdout=StringIO())
            call_command("deliver_daily_order_reports", stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_report_email_waits_for_configured_bishkek_time(self):
        director = get_user_model().objects.create_user("timed-director", email="director@example.com")
        StaffProfile.objects.create(user=director, role="director")
        preset = ReportPreset.objects.create(
            user=director, name="Сводка по времени", parameters={"channel": "b2b"}, daily_from=date(2026, 11, 19),
            daily_result={"date": "2026-11-19", "orders": 3, "ordered_total_minor": 432100},
        )
        route = f"/office/reports/{preset.pk}/daily-email/"
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 20, 3, 29, tzinfo=timezone.utc)):
            self.client.force_login(director)
            self.assertEqual(self.client.post(route, {"enabled": "1", "send_time": "25:00"}).status_code, 400)
            self.assertRedirects(self.client.post(route, {"enabled": "1", "send_time": "09:30"}), "/office/reports/")
            self.assertContains(self.client.get("/office/reports/"), 'value="09:30"')
            call_command("deliver_daily_order_reports", stdout=StringIO())
            self.assertFalse(getattr(mail, "outbox", []))
            preset.refresh_from_db()
            self.assertEqual(preset.daily_email_delivery, {})
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 20, 3, 30, tzinfo=timezone.utc)):
            for _ in range(2):
                call_command("deliver_daily_order_reports", stdout=StringIO())
        message, = mail.outbox
        self.assertEqual(message.to, [director.email])
        self.assertEqual(message.attachments[0][0], "barkad-daily-orders-2026-11-19.csv")

    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_weekly_order_summary_can_be_downloaded_and_emailed_as_excel(self):
        director = get_user_model().objects.create_user("excel-director", email="director@example.com")
        StaffProfile.objects.create(user=director, role="director")
        preset = ReportPreset.objects.create(
            user=director, name="За неделю в Excel", parameters={"channel": "b2b"}, report_cadence="weekly",
            daily_from=date(2026, 11, 23), daily_result={"period_start": "2026-11-23", "date": "2026-11-29",
                                                        "orders": 3, "ordered_total_minor": 432100},
        )
        url = f"/office/reports/{preset.pk}"
        content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = "barkad-weekly-orders-2026-11-23-2026-11-29.xlsx"
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 30, 4, tzinfo=timezone.utc)):
            self.client.force_login(director)
            self.assertContains(self.client.get("/office/reports/"), f"{url}/daily.xlsx")
            self.assertEqual(self.client.post(f"{url}/daily-email/", {"enabled": "1", "file_format": "exe"}).status_code, 400)
            self.assertRedirects(self.client.post(f"{url}/daily-email/", {"enabled": "1", "file_format": "xlsx"}),
                                 "/office/reports/")
            self.assertContains(self.client.get("/office/reports/"), 'value="xlsx" selected')
            response = self.client.get(f"{url}/daily.xlsx")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], content_type)
            self.assertEqual(response["Content-Disposition"], f'attachment; filename="{filename}"')
            call_command("deliver_daily_order_reports", stdout=StringIO())
        message, = mail.outbox
        attached_name, attachment, mime = message.attachments[0]
        self.assertEqual((attached_name, mime), (filename, content_type))
        for content in (response.content, attachment):
            workbook = load_workbook(BytesIO(content), read_only=True)
            try:
                self.assertEqual(list(workbook.active.values), [
                    ("period_start", "date", "channel", "order_status", "orders", "ordered_total_minor", "currency", "timezone"),
                    ("2026-11-23", "2026-11-29", "b2b", "all", 3, 432100, "KGS", "Asia/Bishkek"),
                ])
            finally:
                workbook.close()

        other = get_user_model().objects.create_user("other-excel-director")
        StaffProfile.objects.create(user=other, role="director")
        self.client.force_login(other)
        self.assertEqual(self.client.get(f"{url}/daily.xlsx").status_code, 404)

    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_summary_language_applies_to_download_and_email(self):
        director = get_user_model().objects.create_user("language-director", email="director@example.com")
        StaffProfile.objects.create(user=director, role="director")
        preset = ReportPreset.objects.create(
            user=director, name="Сводка на кыргызском", parameters={"channel": "b2b"}, daily_from=date(2026, 11, 19),
            daily_result={"date": "2026-11-19", "orders": 3, "ordered_total_minor": 432100},
        )
        url = f"/office/reports/{preset.pk}"
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 20, 0, tzinfo=timezone.utc)):
            self.client.force_login(director)
            self.assertEqual(self.client.post(f"{url}/daily-email/", {"enabled": "1", "language": "xx"}).status_code, 400)
            self.assertRedirects(self.client.post(f"{url}/daily-email/", {"enabled": "1", "language": "ru"}),
                                 "/office/reports/")
            self.assertIn("Дата,Канал,Статус заказа", self.client.get(f"{url}/daily.csv").content.decode("utf-8-sig"))
            self.assertRedirects(self.client.post(f"{url}/daily-email/", {"enabled": "1", "language": "ky"}),
                                 "/office/reports/")
            self.assertContains(self.client.get("/office/reports/"), 'value="ky" selected')
            content = self.client.get(f"{url}/daily.csv").content.decode("utf-8")
            self.assertIn("Күнү,Канал,Буйрутманын абалы", content)
            self.assertIn("2026-11-19,b2b,all,3,432100,KGS,Asia/Bishkek", content)
            call_command("deliver_daily_order_reports", stdout=StringIO())
        message, = mail.outbox
        self.assertIn("буйрутмалар боюнча отчёт", message.subject)
        self.assertEqual(message.body, "Буйрутмалар боюнча отчёт тиркемеде.")
        self.assertEqual(message.attachments[0][1], content)

    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, BARKAD_REPORT_PUBLIC_ORIGIN="https://office.example.com",
                       EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_protected_summary_link_checks_owner_role_and_snapshot_date(self):
        director = get_user_model().objects.create_user(
            "link-director", email="director@example.com", password="test-office-link-password",
        )
        profile = StaffProfile.objects.create(user=director, role="director")
        preset = ReportPreset.objects.create(
            user=director, name="Сводка по ссылке", parameters={"channel": "b2b"}, daily_from=date(2026, 11, 19),
            daily_result={"date": "2026-11-19", "orders": 3, "ordered_total_minor": 432100},
        )
        url = f"/office/reports/{preset.pk}"
        download = f"{url}/daily.xlsx?date=2026-11-19"
        settings = {"enabled": "1", "file_format": "xlsx", "delivery_mode": "link"}
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 20, 0, tzinfo=timezone.utc)):
            self.client.force_login(director)
            with override_settings(BARKAD_REPORT_PUBLIC_ORIGIN="http://office.example.com"):
                self.assertEqual(self.client.post(f"{url}/daily-email/", settings).status_code, 400)
            self.assertRedirects(self.client.post(f"{url}/daily-email/", settings), "/office/reports/")
            self.assertContains(self.client.get("/office/reports/"), 'value="link" selected')
            with override_settings(BARKAD_REPORT_PUBLIC_ORIGIN=""):
                call_command("deliver_daily_order_reports", stdout=StringIO())
                self.assertFalse(getattr(mail, "outbox", []))
            call_command("deliver_daily_order_reports", stdout=StringIO())
            self.assertEqual(self.client.get(download).status_code, 200)
        message, = mail.outbox
        self.assertEqual(message.attachments, [])
        self.assertIn(f"https://office.example.com{download}", message.body)
        self.assertNotIn("432100", message.body)

        self.client.logout()
        login = self.client.get(download)
        self.assertEqual(login.status_code, 302)
        self.assertContains(self.client.get(login.url), 'name="next"')
        self.assertRedirects(self.client.post(login.url, {
            "username": director.username, "password": "test-office-link-password", "next": download,
        }), download)
        other = get_user_model().objects.create_user("other-link-director")
        StaffProfile.objects.create(user=other, role="director")
        self.client.force_login(other)
        self.assertEqual(self.client.get(download).status_code, 404)
        self.client.force_login(director)
        StaffProfile.objects.filter(pk=profile.pk).update(role="manager")
        self.assertEqual(self.client.get(download).status_code, 403)
        StaffProfile.objects.filter(pk=profile.pk).update(role="director")
        preset.daily_result["date"] = "2026-11-20"
        preset.save(update_fields=("daily_result",))
        self.assertEqual(self.client.get(download).status_code, 404)

    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_weekly_assortment_summary_uses_saved_filters_and_order_line_prices(self):
        director = get_user_model().objects.create_user("assortment-director", email="director@example.com")
        StaffProfile.objects.create(user=director, role="director")
        filters = {"start": "2026-11-23", "end": "2026-11-29", "channel": "b2b", "status": "fulfilled"}
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 23, 1, tzinfo=timezone.utc)):
            self.client.force_login(director)
            self.assertContains(self.client.get("/office/reports/"), 'value="assortment"')
            self.assertRedirects(self.client.post("/office/reports/", filters | {"name": "Товары за неделю",
                                                                                "dataset": "assortment"}), "/office/reports/")
            preset = ReportPreset.objects.get(user=director)
            url = f"/office/reports/{preset.pk}"
            self.assertRedirects(self.client.post(f"{url}/daily/", {"enabled": "1", "cadence": "weekly"}), "/office/reports/")
            self.assertRedirects(self.client.post(f"{url}/daily-email/", {"enabled": "1"}), "/office/reports/")
        product = Product.objects.create(external_id="weekly-sku", sku="weekly-sku", name="Новое имя",
                                         category="Пельмени", retail_price_minor=9900)
        for key, status, day, hour, quantity, price in (
            ("include-one", "fulfilled", 22, 18, 2, 550), ("include-two", "fulfilled", 29, 17, 3, 700),
            ("before-week", "fulfilled", 22, 17, 9, 900), ("cancelled", "cancelled", 25, 17, 9, 900),
            ("next-week", "fulfilled", 29, 18, 9, 900),
        ):
            order = Order.objects.create(user=self.client_user, site=self.site, status=status, idempotency_key=key,
                                         total_minor=quantity * price)
            Order.objects.filter(pk=order.pk).update(created_at=datetime(2026, 11, day, hour, tzinfo=timezone.utc))
            OrderLine.objects.create(order=order, product=product, sku=product.sku, name="=1+1", unit="pack",
                                     quantity=quantity, unit_price_minor=price)
        retail = Order.objects.create(user=self.client_user, status="fulfilled", idempotency_key="retail-other-channel",
                                      total_minor=1000)
        Order.objects.filter(pk=retail.pk).update(created_at=datetime(2026, 11, 25, 10, tzinfo=timezone.utc))
        OrderLine.objects.create(order=retail, product=product, sku=product.sku, name="=1+1", unit="pack",
                                 quantity=10, unit_price_minor=100)
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 29, 18, tzinfo=timezone.utc)):
            call_command("generate_daily_order_reports", stdout=StringIO())
            self.assertContains(self.client.get("/office/reports/"), "Строк отчёта по товарам 1")
            self.assertRedirects(self.client.get(f"/office/reports/?preset={preset.pk}"),
                                 "/office/reports/assortment/?start=2026-11-23&end=2026-11-29&channel=b2b&status=fulfilled")
            response = self.client.get(f"{url}/daily.csv")
            self.assertIn("barkad-weekly-assortment-2026-11-23-2026-11-29.csv", response["Content-Disposition"])
            content = response.content.decode("utf-8")
            rows = list(DictReader(StringIO(content.lstrip("\ufeff"))))
            self.assertEqual(rows, [{"period_start": "2026-11-23", "date": "2026-11-29", "channel": "b2b",
                                     "order_status": "fulfilled", "sku": "weekly-sku", "name": "'=1+1",
                                     "category": "Пельмени", "unit": "pack", "orders": "2", "quantity": "5",
                                     "line_value_minor": "3200", "currency": "KGS", "timezone": "Asia/Bishkek"}])
            manual_export = self.client.get(f"{API}/office/saved-reports/{preset.pk}/export")
            self.assertIn("barkad-assortment.csv", manual_export["Content-Disposition"])
            excel = self.client.get(f"{url}/daily.xlsx")
            workbook = load_workbook(BytesIO(excel.content), read_only=True)
            try:
                product_name = workbook.active["F2"]
                self.assertEqual((product_name.value, product_name.data_type), ("=1+1", "s"))
                self.assertEqual(workbook.active["K2"].value, 3200)
            finally:
                workbook.close()
            call_command("deliver_daily_order_reports", stdout=StringIO())
        message, = mail.outbox
        self.assertIn("по товарам", message.subject)
        self.assertEqual(message.attachments[0][1], content)

    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_weekly_delivery_summary_uses_route_dates_and_channel(self):
        director = get_user_model().objects.create_user("delivery-report-director", email="director@example.com")
        StaffProfile.objects.create(user=director, role="director")
        payload = {"name": "Доставка за неделю", "dataset": "delivery", "start": "2026-11-23",
                   "end": "2026-11-29", "channel": "b2c"}
        self.client.force_login(self.first)
        self.assertEqual(self.client.post("/office/reports/", payload).status_code, 403)
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 23, 2, tzinfo=timezone.utc)):
            self.client.force_login(director)
            self.assertContains(self.client.get("/office/reports/"), 'value="delivery"')
            self.assertRedirects(self.client.post("/office/reports/", payload), "/office/reports/")
            preset = ReportPreset.objects.get(user=director)
            url = f"/office/reports/{preset.pk}"
            self.assertRedirects(self.client.post(f"{url}/daily/", {"enabled": "1", "cadence": "weekly"}), "/office/reports/")
            self.assertRedirects(self.client.post(f"{url}/daily-email/", {"enabled": "1"}), "/office/reports/")
        for day, channel, statuses in (
            (22, "b2c", ["delivered"]), (23, "b2c", ["delivered", "failed", "cancelled"]),
            (29, "b2c", ["partial", "in_transit"]), (29, "b2b", ["delivered"]), (30, "b2c", ["delivered"]),
        ):
            plan = DeliveryPlan.objects.create(name="Маршрут", day=date(2026, 11, day), channel=channel,
                                               capacity=5, assignee=director)
            for status in statuses:
                key = f"{day}-{channel}-{status}"
                order = Order.objects.create(user=self.client_user, idempotency_key=key, total_minor=100,
                                             address="Скрытый адрес", contact="+996555020000", pricing={
                                                 "delivery_window": {"starts_at": "2026-11-29T08:00:00+00:00",
                                                                     "ends_at": "2026-11-29T10:00:00+00:00"},
                                             })
                Delivery.objects.create(order=order, plan=plan, assignee=director, status=status)
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 29, 18, tzinfo=timezone.utc)):
            call_command("generate_daily_order_reports", stdout=StringIO())
            report = self.client.get(f"/office/reports/?preset={preset.pk}")
            self.assertContains(report, "Эффективность доставки")
            content = self.client.get(f"{url}/daily.csv").content.decode("utf-8")
            self.assertNotIn("Скрытый адрес", content)
            self.assertNotIn("+996555020000", content)
            self.assertEqual(list(DictReader(StringIO(content.lstrip("\ufeff")))), [
                {"period_start": "2026-11-23", "date": "2026-11-29", "channel": "b2c", "route_count": "2",
                 "total": "4", "completed": "3", "failed": "1", "overdue": "1", "capacity": "10", "timezone": "Asia/Bishkek"},
            ])
            manual = self.client.get(f"{API}/office/saved-reports/{preset.pk}/export")
            self.assertEqual(manual.content.decode("utf-8"), content)
            call_command("deliver_daily_order_reports", stdout=StringIO())
        message, = mail.outbox
        self.assertIn("доставки", message.subject)
        self.assertEqual(message.attachments[0][1], content)


    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_monthly_company_kpi_matches_dashboard_and_excludes_other_channels(self):
        director = get_user_model().objects.create_user("kpi-director", email="director@example.com")
        StaffProfile.objects.create(user=director, role="director")
        start = datetime(2026, 10, 31, 18, tzinfo=timezone.utc)
        end = datetime(2026, 11, 30, 18, tzinfo=timezone.utc)
        filters = {"start": "2026-11-01", "end": "2026-11-30", "channel": "b2b"}
        payload = {"name": "Операционные KPI за ноябрь", "dataset": "company_kpi", **filters}
        self.client.force_login(self.first)
        self.assertEqual(self.client.post("/office/reports/", payload).status_code, 403)
        with patch("django.utils.timezone.now", return_value=start):
            self.client.force_login(director)
            self.assertContains(self.client.get("/office/reports/"), 'value="company_kpi"')
            self.assertEqual(self.client.post("/office/reports/", payload | {"status": "fulfilled"}).status_code, 400)
            self.assertRedirects(self.client.post("/office/reports/", payload), "/office/reports/")
            preset = ReportPreset.objects.get(user=director)
            self.assertEqual(preset.report_cadence, "monthly")
            url = f"/office/reports/{preset.pk}"
            self.assertRedirects(self.client.post(f"{url}/daily/", {"enabled": "1"}), "/office/reports/")
            self.assertRedirects(self.client.post(f"{url}/daily-email/", {"enabled": "1"}), "/office/reports/")
        for key, state, amount, site, clock in (
            ("delivered", "fulfilled", 1000, self.site, start),
            ("cancelled", "cancelled", 2000, self.site, start),
            ("pending", "accepted", 3000, self.site, start),
            ("retail", "fulfilled", 4000, None, start),
            ("next-month", "fulfilled", 5000, self.site, end),
        ):
            order = Order.objects.create(user=self.client_user, site=site, status=state, total_minor=amount,
                                         idempotency_key=key, contact="+996555020000", address="Личный адрес")
            Order.objects.filter(pk=order.pk).update(created_at=clock)
        with patch("django.utils.timezone.now", return_value=end):
            self.client.force_login(director)
            dashboard = self.client.get(f"{API}/office/dashboard", filters).json()
            expected = {"orders": 3, "ordered_total_minor": 6000, "fulfilled_orders": 1, "cancelled_orders": 1,
                        "cancelled_share_percent": 33.33}
            self.assertEqual(dashboard["operational_kpi"], expected)
            empty = self.client.get(f"{API}/office/dashboard", filters | {"start": "2026-11-02"}).json()
            self.assertIsNone(empty["operational_kpi"]["cancelled_share_percent"])
            self.assertContains(self.client.get(f"/office/reports/?preset={preset.pk}"), "Операционные KPI компании")
            call_command("generate_daily_order_reports", stdout=StringIO())
            preset.refresh_from_db()
            self.assertEqual(preset.daily_result["company_kpi"], expected)
            response = self.client.get(f"{url}/daily.csv")
            self.assertNotContains(response, "Личный адрес")
            self.assertNotContains(response, "+996555020000")
            content = response.content.decode("utf-8")
            self.assertEqual(list(DictReader(StringIO(content.lstrip("\ufeff")))), [
                {"period_start": "2026-11-01", "date": "2026-11-30", "channel": "b2b", "currency": "KGS",
                 "timezone": "Asia/Bishkek", **{key: str(value) for key, value in expected.items()}},
            ])
            manual = self.client.get(f"{API}/office/saved-reports/{preset.pk}/export")
            self.assertEqual(manual.content, response.content)
            call_command("deliver_daily_order_reports", stdout=StringIO())
        message, = mail.outbox
        self.assertIn("KPI", message.subject)
        self.assertEqual(message.attachments[0][1], content)


    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_logist_schedules_only_own_delivery_reports_and_role_loss_stops_email(self):
        users = get_user_model().objects
        logist = users.create_user("report-logist", email="logistics@example.com")
        profile = StaffProfile.objects.create(user=logist, role="logist")
        colleague = users.create_user("report-logist-colleague")
        StaffProfile.objects.create(user=colleague, role="logist")
        params = {"dataset": "delivery", "start": "2026-11-23", "end": "2026-11-29", "channel": "all"}
        restricted = ReportPreset.objects.create(user=logist, name="Закрытая сводка заказов",
                                                 parameters=params | {"dataset": "orders"})
        self.client.force_login(logist)
        content = self.client.get("/office/reports/")
        self.assertContains(content, 'value="delivery"')
        self.assertNotContains(content, 'value="company_kpi"')
        self.assertNotContains(content, restricted.name)
        for dataset in ("orders", "assortment", "marketing", "company_kpi"):
            self.assertEqual(self.client.post("/office/reports/", params | {"dataset": dataset, "name": dataset}).status_code,
                             403)
        self.assertEqual(self.client.post(f"/office/reports/{restricted.pk}/daily/", {"enabled": "1"}).status_code, 404)
        self.assertEqual(self.client.get(f"{API}/office/saved-reports/{restricted.pk}/export").status_code, 404)
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 23, 2, tzinfo=timezone.utc)):
            self.client.force_login(logist)
            self.assertRedirects(self.client.post("/office/reports/", params | {"name": "Маршруты за неделю"}),
                                 "/office/reports/")
            preset = ReportPreset.objects.get(user=logist, parameters__dataset="delivery")
            url = f"/office/reports/{preset.pk}"
            self.assertRedirects(self.client.post(f"{url}/daily/", {"enabled": "1", "cadence": "weekly"}),
                                 "/office/reports/")
            self.assertRedirects(self.client.post(f"{url}/daily-email/", {"enabled": "1"}), "/office/reports/")
            self.assertContains(self.client.get(f"/office/reports/?preset={preset.pk}"), "Эффективность доставки")
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 29, 18, tzinfo=timezone.utc)):
            call_command("generate_daily_order_reports", stdout=StringIO())
            self.assertContains(self.client.get(f"{url}/daily.csv"), "2026-11-29")
            self.client.force_login(colleague)
            self.assertEqual(self.client.get(f"{url}/daily.csv").status_code, 404)
            self.assertEqual(self.client.post(f"{url}/daily-email/", {"enabled": "1"}).status_code, 404)
            self.assertEqual(self.client.get(f"/office/reports/?preset={preset.pk}").status_code, 404)
            StaffProfile.objects.filter(pk=profile.pk).update(role="warehouse")
            self.client.force_login(logist)
            self.assertEqual(self.client.get(f"{url}/daily.csv").status_code, 403)
            call_command("deliver_daily_order_reports", stdout=StringIO())
            self.assertFalse(getattr(mail, "outbox", []))
            StaffProfile.objects.filter(pk=profile.pk).update(role="logist")
            call_command("deliver_daily_order_reports", stdout=StringIO())
            message, = mail.outbox
            self.assertEqual(message.to, [logist.email])


    def test_report_history_records_effective_filters_and_only_successful_files(self):
        from django.apps import apps

        users = get_user_model()
        director = users.objects.create_user("history-director")
        StaffProfile.objects.create(user=director, role="director")
        filters = {"start": "2026-11-01", "end": "2026-11-15", "channel": "b2b", "status": "accepted"}
        self.client.force_login(director)
        saved = self.post("/office/saved-reports", filters | {"name": "History"}).json()
        self.assertEqual(self.client.get(f"{API}/office/orders.csv", filters | {"ignored": "private"}).status_code, 200)
        self.assertEqual(self.client.get(saved["export_url"], {"channel": "b2c"}).status_code, 200)
        self.assertEqual(self.client.get(f"{API}/office/assortment.csv", filters).status_code, 200)
        journal = "/admin/commerce/reportactivity/"
        self.client.force_login(users.objects.create_superuser("history-admin"))
        self.assertContains(self.client.get(journal), "history-director")
        self.assertEqual(self.client.get(journal + "add/").status_code, 403)
        history = apps.get_model("commerce", "ReportActivity").objects.order_by("pk")
        self.assertEqual(list(history.values_list("action", "dataset", "file_format")), [
            ("export", "orders", "csv"), ("export", "orders", "csv"), ("export", "assortment", "csv"),
        ])
        self.assertEqual(history[0].filters, filters)
        self.assertEqual(history[1].filters, filters)
        self.assertEqual(str(history[1].preset_id), saved["id"])
        self.assertEqual(history[2].filters, filters | {"ranking": "quantity", "category": ""})

        self.client.force_login(director)
        preset = ReportPreset.objects.get(pk=saved["id"])
        preset.daily_from = date(2026, 11, 19)
        preset.save(update_fields=("daily_from",))
        timestamp = datetime(2026, 11, 21, 8, tzinfo=timezone.utc)
        with patch("django.utils.timezone.now", return_value=timestamp):
            for _ in range(2):
                call_command("generate_daily_order_reports", stdout=StringIO())
            download = f"/office/reports/{preset.pk}/daily.xlsx"
            self.assertEqual(self.client.get(download, {"date": "2026-11-19"}).status_code, 404)
            self.assertEqual(self.client.get(download, {"date": "2026-11-20"}).status_code, 200)
            self.client.force_login(self.first)
            self.assertEqual(self.client.get(download).status_code, 403)
        self.assertEqual(history.count(), 5)
        for event, action, file_format in zip(history[3:], ("generate", "export"), ("", "xlsx")):
            self.assertEqual((event.action, event.file_format), (action, file_format))
            self.assertEqual(event.actor_id, director.pk)
            self.assertEqual(event.preset_id, preset.pk)
            self.assertEqual(event.filters, filters | {"start": "2026-11-20", "end": "2026-11-20"})
            self.assertEqual(event.created_at, timestamp)


    def test_report_journal_uses_effective_dataset_filters(self):
        from django.apps import apps

        director = get_user_model().objects.create_user("journal-director")
        StaffProfile.objects.create(user=director, role="director")
        self.client.force_login(director)
        dates = {"start": "2026-11-01", "end": "2026-11-15"}
        saved = self.post("/office/saved-reports", dates | {"name": "Marketing", "dataset": "marketing"}).json()
        self.assertEqual(self.client.get(saved["export_url"]).status_code, 200)
        event = apps.get_model("commerce", "ReportActivity").objects.get()
        self.assertEqual(event.filters, dates | {"channel": "b2c"})


    def test_scheduled_report_source_failure_leaves_previous_snapshot_and_other_reports_available(self):
        from django.core.management.base import CommandError
        from django.db import OperationalError

        director = get_user_model().objects.create_user("schedule-recovery-director")
        StaffProfile.objects.create(user=director, role="director")
        self.client.force_login(director)
        previous = {"date": "2026-10-31", "period_start": "2026-10-01", "cadence": "monthly",
                    "marketing_totals": {"promo_uses": 3, "referral_registered": 1}}
        marketing = ReportPreset.objects.create(
            id="00000000-0000-0000-0000-000000000001", user=director, name="Marketing recovery",
            parameters={"dataset": "marketing", "channel": "b2c"}, report_cadence="monthly",
            daily_from=date(2026, 10, 1), daily_result=previous,
        )
        orders = ReportPreset.objects.create(
            id="00000000-0000-0000-0000-000000000002", user=director, name="Orders recovery",
            parameters={"channel": "all"}, daily_from=date(2026, 12, 1),
        )
        now = datetime(2026, 12, 14, 8, tzinfo=timezone.utc)
        with patch("django.utils.timezone.now", return_value=now):
            with patch("commerce.marketing_metrics.totals", side_effect=OperationalError("unavailable")):
                with self.assertLogs("commerce.reporting", level="ERROR"):
                    with self.assertRaises(CommandError):
                        call_command("generate_daily_order_reports", stdout=StringIO())
            orders.refresh_from_db()
            marketing.refresh_from_db()
            self.assertEqual(orders.daily_result["date"], "2026-12-13")
            self.assertEqual(marketing.daily_result, previous)
            notice = "Нет сводки за период 2026-11-01 — 2026-11-30"
            page = self.client.get("/office/reports/")
            self.assertContains(page, notice)
            self.assertContains(page, "2026-10-01 — 2026-10-31")
            output = StringIO()
            call_command("generate_daily_order_reports", stdout=output)
            self.assertIn("generated=1", output.getvalue())
            marketing.refresh_from_db()
            self.assertEqual(marketing.daily_result["date"], "2026-11-30")
            self.assertNotContains(self.client.get("/office/reports/"), notice)
