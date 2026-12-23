from django.test import TestCase
from django.urls import reverse


class WebsiteRedesignTests(TestCase):
    def test_retail_shell_keeps_navigation_search_and_checkout_actions(self):
        for language in ('ru', 'ky'):
            with self.subTest(language=language):
                page = self.client.get(reverse('storefront'), {'language': language})
                self.assertContains(page, f'<html lang="{language}">')
                for marker in ('commerce/website.css', 'class="retail-utility"',
                               'class="store-hero-actions"', 'class="website-footer"',
                               'id="site-menu-toggle"', 'id="header-cart-count"',
                               'action="/#catalog"', 'id="basket-title"',
                               'href="/business/"', 'href="/business/sign-in/"'):
                    self.assertContains(page, marker)

    def test_partner_sign_in_uses_website_design_and_office_sign_in_does_not(self):
        partner = self.client.get(reverse('partner_login'))
        self.assertContains(partner, 'commerce/website.css')
        self.assertContains(partner, 'class="website-footer"')
        office = self.client.get(reverse('office_login'))
        self.assertNotContains(office, 'commerce/website.css')
        self.assertNotContains(office, 'class="website-footer"')
