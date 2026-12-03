import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from commerce.models import Cancellation, Company, Order, OrderLine, Product, Site, StaffProfile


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
        for order, sku in ((cls.north_order, 'NORTH'), (cls.south_order, 'SOUTH')):
            product = Product.objects.create(external_id=sku, sku=sku, name=sku, unit='шт.', category=sku,
                                             retail_price_minor=order.total_minor, available=10)
            OrderLine.objects.create(order=order, product=product, sku=sku, name=sku, unit=product.unit,
                                     quantity=1, unit_price_minor=order.total_minor)

    def test_crm_searches_company_phone_within_manager_scope(self):
        Company.objects.filter(pk__in=(self.north.pk, self.south.pk)).update(phone='+996555990099')
        get_user_model().objects.create_user('customer:+996555990099')
        url = reverse('crm_office')
        self.client.force_login(self.first)
        page = self.client.get(url, {'q': '555990099'})
        self.assertIn(self.north.name, page.content.decode())
        self.assertNotIn(self.south.name, page.content.decode())
        self.assertContains(page, '+996555990099')
        self.client.force_login(self.director)
        self.assertContains(self.client.get(url, {'q': '555990099'}), self.south.name)

    def test_crm_paginates_both_lists_and_retains_context_after_note_and_transfer(self):
        Company.objects.bulk_create([
            Company(name=f'page-match {index:02d}', manager=self.first) for index in range(60)
        ])
        company = Company.objects.create(name='page-match last company', manager=self.first)
        users = get_user_model().objects
        users.bulk_create([users.model(username=f'customer:page-match-{index:02d}') for index in range(60)])
        users.create_user('customer:page-match-last-buyer')
        url = reverse('crm_office')
        self.client.force_login(self.first)
        first = self.client.get(url, {'q': 'page-match'})
        self.assertNotIn(company.name, first.content.decode())
        self.assertIn('?q=page-match&amp;companies_page=2#crm-companies', first.content.decode())
        self.assertIn('?q=page-match&amp;customers_page=2#crm-customers', first.content.decode())
        companies = self.client.get(url, {'q': 'page-match', 'companies_page': 2})
        self.assertContains(companies, company.name)
        self.assertNotIn('page-match-last-buyer', companies.content.decode())
        params = 'q=page-match&companies_page=2&customers_page=2'
        last = self.client.get(f'{url}?{params}')
        self.assertContains(last, 'page-match-last-buyer')
        company_query = f'{params}&company={company.pk}'
        self.assertContains(last, f'?{company_query.replace("&", "&amp;")}')
        detail = f'{url}?{company_query}'
        note = {'action': 'note', 'company': company.pk, 'text': 'Согласовали объём закупок'}
        self.assertRedirects(self.client.post(detail, note), detail)
        self.assertContains(self.client.get(detail), note['text'])
        transfer = {'action': 'transfer', 'company': company.pk, 'version': 1, 'manager_id': self.second.pk,
                    'reason': 'Смена зоны обслуживания'}
        self.assertRedirects(self.client.post(detail, transfer), f'{url}?{params}')
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertContains(self.client.get(f'{url}?{params}'), 'page-match-last-buyer')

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
                self.assertNotContains(self.client.get(reverse(name), {'status': 'all'}), self.south.name)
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

    def test_assortment_and_cancellation_use_sales_scope(self):
        self.client.force_login(self.first)
        assortment = self.client.get('/api/v1/office/assortment.csv', {'status': 'all'})
        self.assertContains(assortment, 'NORTH')
        self.assertNotIn('SOUTH', assortment.content.decode('utf-8'))
        cancellation = Cancellation.objects.create(order=self.south_order, user=self.south_order.user,
                                                   reason='Учебный заказ', idempotency_key='cancel')
        response = self.client.post(f'/api/v1/cancellations/{cancellation.pk}/decision',
                                    {'action': 'reject', 'version': 1, 'reason': 'Учебный заказ'},
                                    content_type='application/json')
        self.assertEqual(response.status_code, 404)
        cancellation.refresh_from_db()
        self.assertEqual(cancellation.status, 'pending_review')
