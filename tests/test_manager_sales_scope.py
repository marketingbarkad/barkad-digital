import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from commerce.models import Company, Order, Site, StaffProfile


class ManagerSalesScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.first = users.create_user('manager-north')
        cls.second = users.create_user('manager-south')
        cls.director = users.create_user('sales-director')
        for user, role in ((cls.first, 'manager'), (cls.second, 'manager'), (cls.director, 'director')):
            StaffProfile.objects.create(user=user, role=role)
        buyer = users.create_user('sales-scope-buyer')
        cls.north = Company.objects.create(name='Северный партнёр', manager=cls.first)
        cls.south = Company.objects.create(name='Южный партнёр', manager=cls.second)
        queue = Company.objects.create(name='Общая очередь')
        orders = []
        for name, company, total in (('north', cls.north, 11000), ('south', cls.south, 22000),
                                     ('queue', queue, 33000), ('retail', None, 44000)):
            site = Site.objects.create(company=company, name='Учебная точка') if company else None
            orders.append(Order.objects.create(user=buyer, site=site, address='Бишкек', total_minor=total,
                                               idempotency_key=name, exchange_status='acknowledged'))
        cls.north_order, cls.south_order, cls.queued_order, cls.retail_order = orders

    def test_registry_reports_and_export_follow_the_same_scope(self):
        all_orders = (self.north_order, self.south_order, self.queued_order, self.retail_order)
        for actor, excluded in ((self.first, self.south_order), (self.second, self.north_order),
                                (self.director, None)):
            with self.subTest(actor=actor.username):
                self.client.force_login(actor)
                visible = [order for order in all_orders if order != excluded]
                registry = self.client.get(reverse('sales_registry'))
                export = self.client.get('/api/v1/office/orders.csv')
                for order in visible:
                    url = reverse('sales_order', args=[order.pk])
                    self.assertContains(registry, url)
                    self.assertContains(export, str(order.pk))
                    self.assertEqual(self.client.get(url).status_code, 200)
                if excluded:
                    url = reverse('sales_order', args=[excluded.pk])
                    self.assertNotContains(registry, url)
                    search = self.client.get(reverse('sales_registry'), {'q': excluded.site.company.name})
                    self.assertNotContains(search, url)
                    self.assertNotContains(export, str(excluded.pk))
                    self.assertEqual(self.client.get(url).status_code, 404)
                    orders = self.client.get('/api/v1/orders').json()['items']
                    self.assertCountEqual([row['id'] for row in orders], [str(order.pk) for order in visible])
                    self.assertEqual(self.client.get(f'/api/v1/orders/{excluded.pk}').status_code, 404)
                dashboard = self.client.get('/api/v1/office/dashboard').json()
                self.assertEqual(dashboard['metrics']['orders'], len(visible))
                self.assertEqual(dashboard['metrics']['ordered_total_minor'], sum(o.total_minor for o in visible))

    def test_partner_reports_follow_company_assignment(self):
        self.client.force_login(self.first)
        for name in ('b2b_purchases_office', 'b2b_category_trends_office', 'b2b_partner_activity_office'):
            with self.subTest(report=name):
                self.assertNotContains(self.client.get(reverse(name)), self.south.name)
        categories = reverse('b2b_category_trends_office')
        self.assertEqual(self.client.get(categories, {'company': self.south.pk}).status_code, 404)
        Company.objects.filter(pk=self.south.pk).update(manager=self.first)
        self.assertContains(self.client.get(reverse('sales_registry')), str(self.south_order.pk))
        self.assertContains(self.client.get(reverse('b2b_partner_activity_office')), self.south.name)
        self.client.force_login(self.second)
        self.assertEqual(self.client.get(categories, {'company': self.south.pk}).status_code, 404)

    def test_order_changes_require_access_to_company(self):
        self.client.force_login(self.first)
        base = f'/api/v1/orders/{self.south_order.pk}'
        for path, payload in (('actions', {'action': 'confirm', 'version': 1}),
                              ('corrections', {'comment': 'Уточнение', 'reason': 'Заказ', 'version': 1})):
            with self.subTest(path=path):
                response = self.client.post(f'{base}/{path}', json.dumps(payload), content_type='application/json')
                self.assertEqual(response.status_code, 404)
        self.south_order.refresh_from_db()
        self.assertEqual(self.south_order.version, 1)
