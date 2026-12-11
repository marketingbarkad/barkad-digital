from datetime import datetime, timezone

from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.models import Company, Membership, Order, Site, StaffProfile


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
