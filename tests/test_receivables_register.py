from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.utils import timezone

from commerce.models import Company, Membership, Site, StaffProfile


@override_settings(BARKAD_1C_TOKEN="test-receivables-import")
class ReceivablesRegisterTests(TestCase):
    url = "/office/finance/receivables/"

    @classmethod
    def setUpTestData(cls):
        cls.finance = get_user_model().objects.create_user("finance-employee")
        cls.finance.user_permissions.add(Permission.objects.get(
            content_type__app_label="commerce", codename="view_accountsnapshot",
        ))
        cls.partner = get_user_model().objects.create_user("external-partner")
        company = Company.objects.create(name="Альфа, опт")
        cls.first = Site.objects.create(company=company, name="Север")
        cls.second = Site.objects.create(company=company, name="Юг", active=False)
        cls.missing = Site.objects.create(company=Company.objects.create(name="Бета"), name="Центр")
        Membership.objects.create(user=cls.partner, site=cls.first, finance_access=True)
        cls.as_of = (timezone.now() - timedelta(days=3)).replace(microsecond=0)

    def report(self, site, version, days_before, debt, overdue, limit=None):
        response = self.client.post(f"/api/v1/integration/1c/finance/{site.pk}/balance", {
            "version": version, "as_of": (self.as_of - timedelta(days=days_before)).isoformat(),
            "debt_minor": debt, "overdue_minor": overdue, "credit_limit_minor": limit,
        }, content_type="application/json", HTTP_AUTHORIZATION="Bearer test-receivables-import")
        self.assertEqual(response.status_code, 200, response.content)

    def test_latest_balance_keeps_zero_missing_and_inactive_locations_distinct(self):
        self.report(self.first, 1, 1, 70000, 10000)
        self.report(self.first, 3, 0, 45000, 5000, 85000)
        self.report(self.first, 2, 0, 60000, 60000)
        self.report(self.second, 1, 0, 0, 0)
        self.client.force_login(self.finance)
        response = self.client.get(self.url)
        self.assertContains(response, "Последняя сверка")
        self.assertContains(response, "Данные ещё не поступили")
        self.assertContains(response, "Неактивная точка")
        self.assertContains(response, "850")
        rows = {row["site_id"]: row for row in response.context["items"]}
        self.assertEqual(rows[self.first.pk]["as_of"], self.as_of)
        self.assertEqual(rows[self.first.pk]["amounts"]["debt_minor"], 45000)
        self.assertEqual(rows[self.second.pk]["amounts"]["debt_minor"], 0)
        self.assertIsNone(rows[self.missing.pk]["amounts"])

    def test_register_shows_current_debt_and_responsible_manager(self):
        manager = get_user_model().objects.create_user("responsible-b2b-manager")
        StaffProfile.objects.create(user=manager, role="manager")
        Company.objects.filter(pk=self.first.company_id).update(manager=manager)
        self.report(self.first, 1, 1, 50000, 10000)
        self.report(self.first, 2, 0, 45000, 6000)
        self.report(self.second, 1, 0, 0, 0)
        self.client.force_login(self.finance)
        response = self.client.get(self.url)
        self.assertContains(response, "Не просрочено")
        self.assertContains(response, "Ответственный менеджер")
        self.assertContains(response, manager.username, count=2)
        rows = {row["site_id"]: row for row in response.context["items"]}
        self.assertEqual(rows[self.first.pk]["current_debt_minor"], 39000)
        self.assertEqual(rows[self.second.pk]["current_debt_minor"], 0)
        self.assertIsNone(rows[self.missing.pk]["current_debt_minor"])
        self.assertIsNone(rows[self.missing.pk]["manager"])

    def test_filters_use_latest_snapshot_and_apply_before_pagination(self):
        self.report(self.first, 1, 1, 40000, 10000)
        self.report(self.first, 2, 0, 40000, 0)
        self.report(self.second, 1, 0, 30000, 3000)
        self.client.force_login(self.finance)
        for filters, expected in (
            ({"company": "Альфа"}, [self.first, self.second]),
            ({"site": "Юг"}, [self.second]),
            ({"company": "Альфа", "overdue": "yes", "limit": 1}, [self.second]),
            ({"overdue": "no"}, [self.first]),
            ({"overdue": "unknown"}, [self.missing]),
        ):
            with self.subTest(filters=filters):
                response = self.client.get(self.url, filters)
                self.assertEqual(response.status_code, 200)
                self.assertEqual([row["site_id"] for row in response.context["items"]],
                                 [site.pk for site in expected])
        response = self.client.get(self.url, {"company": "Альфа", "limit": 1})
        self.assertIsNotNone(response.context["next_offset"])
        second_page = self.client.get(self.url + "?" + response.context["next_query"])
        self.assertEqual([row["site_id"] for row in second_page.context["items"]], [self.second.pk])
        self.assertEqual(self.client.get(self.url, {"overdue": "invalid"}).status_code, 400)

    def test_only_finance_permission_allows_access(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.partner)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.finance)
        self.assertRedirects(self.client.get("/office/"), self.url)
        response = self.client.get(self.url)
        self.assertContains(response, f'href="{self.url}" aria-current="page"')
        self.assertIn("no-store", response.headers["Cache-Control"])
