from datetime import datetime, timezone as utc_timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.access import new_session
from commerce.models import Company, Membership, Order, Site


OVERVIEW = "/business/account/overview/"


class PartnerOverviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.buyer = users.objects.create_user("overview-buyer")
        cls.finance_only = users.objects.create_user("overview-finance", password="test-finance-secret")
        cls.staff = users.objects.create_user("overview-staff", is_staff=True)
        company = Company.objects.create(name="Проверочный партнёр")
        cls.first = Site.objects.create(company=company, name="А. Север")
        cls.second = Site.objects.create(company=company, name="Б. Юг")
        cls.other = Site.objects.create(company=Company.objects.create(name="Другая компания"), name="Центр")
        retired = Site.objects.create(company=company, name="Закрытая точка", active=False)
        Membership.objects.create(user=cls.buyer, site=cls.first, finance_access=True)
        Membership.objects.create(user=cls.buyer, site=cls.second)
        Membership.objects.create(user=cls.finance_only, site=retired, finance_access=True)
        Membership.objects.create(user=cls.staff, site=cls.first)

        def order(key, site, status, amount, timestamp):
            row = Order.objects.create(user=cls.buyer, site=site, status=status, total_minor=amount,
                                       payment_method="cash_on_delivery", idempotency_key=key)
            Order.objects.filter(pk=row.pk).update(created_at=datetime.fromisoformat(timestamp))
            return row

        cls.recent = order("pending", cls.first, "accepted", 12500, "2026-12-04T08:15:00+00:00")
        cls.canceled = order("canceled", cls.first, "cancelled", 81700, "2026-12-03T08:15:00+00:00")
        cls.boundary = order("included", cls.first, "fulfilled", 25000, "2026-11-04T18:00:00+00:00")
        cls.old = order("excluded", cls.first, "fulfilled", 110000, "2026-11-04T17:59:59+00:00")
        cls.disallowed = order("other", cls.other, "accepted", 35555, "2026-12-04T08:15:00+00:00")
        cls.retail = order("retail", None, "accepted", 25555, "2026-12-04T08:15:00+00:00")

    def test_overview_uses_bishkek_days_and_recent_orders_from_selected_site(self):
        self.client.force_login(self.buyer)
        instant = datetime(2026, 12, 4, 12, tzinfo=utc_timezone.utc)
        with patch("django.utils.timezone.now", return_value=instant):
            response = self.client.get(OVERVIEW)
        self.assertContains(response, "Обзор закупок")
        self.assertContains(response, "05.11.2026")
        self.assertContains(response, "04.12.2026")
        self.assertEqual(response.context["metrics"], {"orders": 3, "ordered_total_minor": 37500, "in_progress": 1})
        self.assertEqual([row.pk for row in response.context["recent_orders"]],
                         [self.recent.pk, self.canceled.pk, self.boundary.pk])
        self.assertContains(response, f'/business/account/orders/{self.recent.pk}/')
        self.assertContains(response, '<span class="retail-state" data-state="accepted">Принят</span>', html=True)
        self.assertContains(response, '<span class="retail-state" data-state="cancelled">Отменён</span>', html=True)
        self.assertContains(response, 'aria-labelledby="partner-quick-actions-title"')
        self.assertContains(response, f'href="/business/account/finance/?site={self.first.pk}#finance-documents"')
        for order in (self.old, self.disallowed, self.retail):
            self.assertNotContains(response, str(order.pk))
        self.assertIn("no-store", response["Cache-Control"])

    def test_switching_point_updates_links_and_hides_finances_for_the_selected_point(self):
        self.client.force_login(self.buyer)
        first = self.client.get(OVERVIEW)
        self.assertContains(first, f'/business/account/finance/?site={self.first.pk}')
        second = self.client.get(OVERVIEW, {"site": self.second.pk})
        self.assertContains(second, "За этот период заказов нет")
        self.assertContains(second, 'aria-labelledby="partner-quick-actions-title"')
        self.assertNotContains(second, "Открыть документы")
        for section in ("partner-catalog", "partner-cart", "partner-orders"):
            self.assertContains(second, f'/business/account/?site={self.second.pk}#{section}')
        self.assertNotContains(second, "/business/account/finance/")
        self.assertNotContains(second, str(self.recent.pk))
        catalog = self.client.get("/business/account/", {"site": self.second.pk})
        self.assertContains(catalog, f'href="{OVERVIEW}?site={self.second.pk}"')

    def test_overview_rejects_unavailable_points_and_accounts_without_purchase_access(self):
        self.assertEqual(self.client.get(OVERVIEW).status_code, 302)
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(OVERVIEW, {"site": self.other.pk}).status_code, 404)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(OVERVIEW).status_code, 403)
        login = self.client.post("/business/sign-in/", {
            "username": self.finance_only.username, "password": "test-finance-secret",
        })
        self.assertRedirects(login, "/business/account/finance/")
        self.assertEqual(self.client.get(OVERVIEW).status_code, 403)

    def test_mobile_purchase_overview_matches_web_and_limits_fields(self):
        self.client.force_login(self.buyer)
        token = new_session(self.buyer)["token"]
        instant = datetime(2026, 12, 4, 12, tzinfo=utc_timezone.utc)
        with patch("django.utils.timezone.now", return_value=instant):
            web = self.client.get(OVERVIEW)
            mobile = self.client.get(f"/api/v1/partner/sites/{self.first.pk}/overview",
                                     headers={"Authorization": f"Bearer {token}"})
            empty = self.client.get(f"/api/v1/partner/sites/{self.second.pk}/overview",
                                    headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(mobile.status_code, 200)
        self.assertIn("no-store", mobile["Cache-Control"])
        data = mobile.json()
        self.assertEqual((data["since"], data["until"]), ("2026-11-05", "2026-12-04"))
        self.assertEqual(data["metrics"], web.context["metrics"])
        self.assertEqual([row["id"] for row in data["recent_orders"]],
                         [str(row.pk) for row in web.context["recent_orders"]])
        self.assertEqual(set(data["recent_orders"][0]), {"id", "created_at", "status", "total_minor"})
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.json()["recent_orders"], [])
        self.assertEqual(empty.json()["metrics"], {"orders": 0, "ordered_total_minor": 0, "in_progress": 0})

    def test_mobile_purchase_overview_requires_purchase_access_to_point(self):
        def read(site, user=None):
            headers = {"Authorization": "Bearer " + new_session(user)["token"]} if user else {}
            return self.client.get(f"/api/v1/partner/sites/{site.pk}/overview", headers=headers)

        self.assertEqual(read(self.first).status_code, 401)
        self.assertEqual(read(self.other, self.buyer).status_code, 404)
        self.assertEqual(read(Site.objects.get(name="Закрытая точка"), self.finance_only).status_code, 404)
        self.assertEqual(read(self.first, self.staff).status_code, 403)
