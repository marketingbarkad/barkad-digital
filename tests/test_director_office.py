from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from commerce.models import Company, StaffProfile


class DirectorOfficeTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.director = users.create_user('director', password='isolated-director-test')
        StaffProfile.objects.create(user=self.director, role=StaffProfile.Role.DIRECTOR)
        self.manager = users.create_user('manager')
        StaffProfile.objects.create(user=self.manager, role=StaffProfile.Role.MANAGER)
        self.company = Company.objects.create(name='Партнёр другого отдела', manager=self.manager)

    def test_login_and_navigation_cover_business_and_technical_oversight(self):
        response = self.client.post(reverse('office_login'), {
            'username': self.director.username, 'password': 'isolated-director-test',
        }, follow=True)
        self.assertRedirects(response, reverse('office'))
        nav = response.content.decode().split('aria-label="Навигация Back Office"', 1)[1].split('</nav>', 1)[0]
        urls = [reverse(route) for route in (
            'sales_registry', 'crm_office', 'stock_office', 'picking_office',
            'delivery_control', 'finance_receivables', 'finance_documents', 'report_office',
        )]
        urls += [f'/office/oversight/{section}/' for section in (
            'catalog', 'pricing', 'marketing', 'content', 'staff', 'integrations', 'settings', 'routes',
        )]
        for url in urls:
            with self.subTest(url=url):
                self.assertIn(f'href="{url}"', nav)
                self.assertEqual(self.client.get(url).status_code, 200)
        self.assertNotIn('href="/admin/"', nav)

    def test_company_is_visible_and_operational_changes_are_denied(self):
        self.client.force_login(self.director)
        crm = reverse('crm_office')
        self.assertContains(self.client.get(crm, {'company': self.company.pk}), self.company.name)
        self.assertNotContains(self.client.get(crm, {'company': self.company.pk}), 'Добавить заметку')
        self.assertEqual(self.client.post(crm, {'action': 'note', 'company': self.company.pk,
                                               'text': 'test'}).status_code, 403)
        self.assertEqual(self.client.post(reverse('picking_office'), {'action': 'assign'}).status_code, 403)
        self.assertEqual(self.client.get(reverse('settings_office')).status_code, 403)
        self.assertEqual(self.client.get(reverse('staff_office')).status_code, 403)

    def test_oversight_is_read_only_and_limited_to_active_directors(self):
        url = '/office/oversight/integrations/'
        self.client.force_login(self.director)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {'action': 'retry'}).status_code, 405)
        self.assertEqual(self.client.get('/office/oversight/unknown/').status_code, 404)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(url).status_code, 403)
