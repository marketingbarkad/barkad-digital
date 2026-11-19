from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.models import Company, Membership, Site, StaffProfile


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
