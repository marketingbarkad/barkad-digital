from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from commerce.models import StaffProfile


class OfficeNavigationTests(TestCase):
    def employee(self, username, *, role=None, permissions=()):
        user = get_user_model().objects.create_user(username, password="staff-test-password")
        if role:
            StaffProfile.objects.create(user=user, role=role)
        user.user_permissions.set(Permission.objects.filter(
            content_type__app_label="commerce", codename__in=permissions,
        ))
        return user

    def assert_nav(self, user, landing, visible, hidden):
        self.client.force_login(user)
        response = self.client.get(reverse(landing))
        self.assertEqual(response.status_code, 200)
        nav = response.content.decode().split('aria-label="Навигация Back Office"', 1)[1].split('</nav>', 1)[0]
        for route in visible:
            with self.subTest(route=route):
                self.assertIn(f'href="{reverse(route)}"', nav)
                self.assertEqual(self.client.get(reverse(route)).status_code, 200)
        for route in hidden:
            with self.subTest(route=route):
                self.assertNotIn(f'href="{reverse(route)}"', nav)
                self.assertEqual(self.client.get(reverse(route)).status_code, 403)
        self.assertIn(f'href="{reverse(landing)}" aria-current="page"', nav)

    def test_existing_operations_are_discoverable_by_role(self):
        for role, landing, visible, hidden in (
            ("manager", "office", ("crm_office", "report_office", "assortment_office"), ("return_office", "delivery_plan_office")),
            ("director", "office", ("report_office", "stock_office", "crm_office", "picking_office"), ("staff_office", "settings_office")),
            ("warehouse", "office", ("return_office", "picking_office", "stock_office"), ("report_office", "finance_documents")),
            ("quality", "picking_office", ("return_office",), ("shipping_office", "stock_office")),
            ("logist", "office", ("delivery_plan_office", "delivery_control", "shipping_office", "report_office"), ("return_office", "finance_documents")),
        ):
            with self.subTest(role=role):
                self.assert_nav(self.employee(role, role=role), landing, visible, hidden)

    def test_specialized_accounts_see_only_their_authorized_sections(self):
        for username, permissions, landing, visible, hidden in (
            ("refunds", ("view_refundcase",), "refund_cases", (), ("finance_documents", "staff_office")),
            ("marketing", ("manage_word_campaign", "manage_referrals"), "word_campaign_office", ("referral_office",), ("marketing_office", "finance_documents")),
            ("content", ("publish_contentpage",), "content_office", ("homepage_office", "review_office", "catalog_translations", "website_navigation"), ("finance_documents", "staff_office")),
        ):
            with self.subTest(username=username):
                self.assert_nav(self.employee(username, permissions=permissions), landing, visible, hidden)

    def test_employee_without_django_admin_flag_can_enter_requested_office_section(self):
        actor = self.employee("finance-reader", permissions=("view_accountingdocument",))
        target = reverse("finance_documents")
        login = "/office/sign-in/"
        self.assertRedirects(self.client.get(target), f"{login}?next={target}", fetch_redirect_response=False)
        self.assertContains(self.client.get(reverse("partner_apply")), f'href="{escape(login)}"')
        response = self.client.post(login, {"username": actor.username, "password": "staff-test-password", "next": target})
        self.assertRedirects(response, target)
        self.assertFalse(self.client.get(reverse("admin:index")).status_code == 200)

    def test_office_login_rejects_customers_and_external_next(self):
        buyer = self.employee("public-buyer")
        login = "/office/sign-in/"
        form = {"username": buyer.username, "password": "staff-test-password"}
        self.assertEqual(self.client.post(login, form).status_code, 401)
        self.assertNotIn("_auth_user_id", self.client.session)
        actor = self.employee("staff-admin", permissions=("manage_staffprofile",))
        form.update(username=actor.username, next="https://outside.example/office/")
        self.assertRedirects(self.client.post(login, form), reverse("staff_office"))
