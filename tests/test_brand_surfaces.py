from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from commerce.models import StaffProfile


class BrandSurfacesTests(TestCase):
    def test_retail_partner_and_admin_share_the_official_brand(self):
        admin = get_user_model().objects.create_superuser("admin")
        self.client.force_login(admin)
        for name in ("storefront", "partner_login", "admin:index"):
            with self.subTest(name=name):
                page = self.client.get(reverse(name))
                self.assertContains(page, 'brand-logo.webp')
                self.assertContains(page, 'alt="BARKAD"')
                self.assertNotContains(page, 'id="office-rail"')

    def test_office_navigation_is_role_scoped_and_marks_the_current_page(self):
        employee = get_user_model().objects.create_user("warehouse")
        StaffProfile.objects.create(user=employee, role="warehouse")
        self.client.force_login(employee)
        page = self.client.get(reverse("picking_office"))
        self.assertContains(page, 'id="office-rail"')
        self.assertContains(page, f'href="{reverse("picking_office")}" aria-current="page"')
        self.assertNotContains(page, f'href="{reverse("delivery_plan_office")}"')
        dashboard = self.client.get(reverse("office"))
        self.assertContains(dashboard, 'class="office-metrics"')
        self.assertContains(dashboard, 'Заданий по заказам периода')
