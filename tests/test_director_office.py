from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import OperationalError, connection
from django.test import TestCase
from django.urls import reverse

from commerce.contracts import Problem
from commerce.models import Audit, Company, Delivery, DeliveryPlan, Order, OrderLine, Outbox, Picking, Product, Site, StaffProfile


class DirectorOfficeTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.director = users.create_user('director', password='isolated-director-test')
        StaffProfile.objects.create(user=self.director, role=StaffProfile.Role.DIRECTOR)
        self.manager = users.create_user('manager')
        StaffProfile.objects.create(user=self.manager, role=StaffProfile.Role.MANAGER)
        self.company = Company.objects.create(name='Партнёр другого отдела', manager=self.manager)
        buyer = users.create_user('buyer')
        self.order = Order.objects.create(user=buyer, address='Учебный адрес', total_minor=18000,
                                          idempotency_key='director-view')
        Outbox.objects.create(order=self.order, payload={'internal': 'private-order-payload'})
        Picking.objects.create(order=self.order)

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
        self.assertContains(response, 'Открыть в реестре')
        detail = reverse('sales_order', args=[self.order.pk])
        self.assertContains(self.client.get(reverse('sales_registry')), detail)
        response = self.client.get(detail)
        self.assertContains(response, 'Учебный адрес')
        self.assertFalse(response.context['record']['can_correct'])
        self.assertEqual(self.client.post(detail, {'version': self.order.version}).status_code, 403)
        picking = self.client.get(reverse('picking_office'), {'task': self.order.pk})
        self.assertContains(picking, str(self.order.pk))
        self.assertNotContains(picking, 'Начать сборку')
        self.assertNotContains(picking, 'Назначить сборку')

    def test_director_quick_actions_link_to_six_working_pages_and_keep_supported_filters(self):
        self.client.force_login(self.director)
        filters = {'start': '2026-11-01', 'end': '2026-11-03', 'channel': 'b2b', 'status': 'confirmed'}
        page = self.client.get(reverse('office'), filters)
        self.assertIn('Быстрые действия', page.content.decode())
        block = page.content.decode().split('aria-labelledby="director-quick-actions"', 1)[1].split('</section>', 1)[0]
        self.assertEqual(block.count('<a '), 6)
        query = 'start=2026-11-01&end=2026-11-03&channel=b2b&status=confirmed'
        for route, label in (
            ('sales_registry', 'Заказы'), ('crm_office', 'Клиенты и партнёры'),
            ('stock_office', 'Остатки'), ('delivery_control', 'Доставка'),
            ('finance_receivables', 'Дебиторская задолженность'), ('report_office', 'Отчёты'),
        ):
            with self.subTest(route=route):
                url = reverse(route)
                filtered = route in ('sales_registry', 'report_office')
                link = f'{url}?{query}' if filtered else url
                self.assertIn(f'href="{link.replace("&", "&amp;")}">{label}</a>', block)
                destination = self.client.get(link)
                self.assertEqual(destination.status_code, 200)
                if filtered:
                    self.assertEqual(destination.context['period'], {key: filters[key] for key in ('start', 'end', 'channel')})
                    self.assertEqual(destination.context['order_status'], filters['status'])
        self.client.force_login(self.manager)
        manager_page = self.client.get(reverse('office'), filters)
        self.assertNotContains(manager_page, 'Быстрые действия')
        self.assertContains(manager_page, 'Заявки партнёров')

    def test_director_quick_actions_keep_filters_when_order_metrics_unavailable(self):
        self.client.force_login(self.director)
        filters = {'start': '2026-11-01', 'end': '2026-11-03', 'channel': 'b2c', 'status': 'cancelled'}
        with patch('commerce.reporting.dashboard', side_effect=Problem('report_source_unavailable', 'Тестовый сбой', 503)):
            page = self.client.get(reverse('office'), filters)
        self.assertEqual(page.status_code, 503)
        self.assertIn('Быстрые действия', page.content.decode())
        query = 'start=2026-11-01&amp;end=2026-11-03&amp;channel=b2c&amp;status=cancelled'
        self.assertContains(page, f'href="{reverse("report_office")}?{query}">Отчёты</a>', status_code=503)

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
        result = self.client.get(url)
        self.assertContains(result, str(self.order.pk))
        self.assertContains(result, 'Ожидает отправки')
        self.assertNotContains(result, 'private-order-payload')
        self.assertEqual(self.client.post(url, {'action': 'retry'}).status_code, 405)
        self.assertEqual(self.client.get('/office/oversight/unknown/').status_code, 404)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_invite_and_activate_separate_director_account_from_back_office(self):
        admin = get_user_model().objects.create_superuser('technical-admin')
        self.client.force_login(admin)
        response = self.client.post(reverse('staff_office'), {
            'action': 'invite', 'username': 'demo-director', 'role': 'director',
            'name': 'Учебный руководитель', 'reason': 'Приёмка Back Office',
        })
        self.assertEqual(response.status_code, 200)
        code = response.context['invitation']['activation_code']
        password = 'isolated-invitation-Password42'
        self.client.logout()
        activation = self.client.post(reverse('staff_activation'), {'code': code, 'password': password})
        self.assertEqual(activation.status_code, 200)
        account = get_user_model().objects.get(username='demo-director')
        self.assertTrue(account.is_active)
        self.assertFalse(account.is_superuser)
        self.assertFalse(account.is_staff)
        self.assertEqual(account.staff_profile.role, StaffProfile.Role.DIRECTOR)
        self.assertRedirects(self.client.post(reverse('office_login'), {
            'username': account.username, 'password': password,
        }), reverse('office'))
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)


class DirectorDashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.director = users.create_user('director-dashboard')
        StaffProfile.objects.create(user=cls.director, role='director')
        cls.buyer = users.create_user('director-dashboard-buyer')
        site = Site.objects.create(company=Company.objects.create(name='Dashboard partner'), name='Shop')
        cls.orders = []
        for index in range(8):
            order = Order.objects.create(
                user=cls.buyer, site=site if index % 2 else None, total_minor=10000 + index * 100,
                status='cancelled' if index == 7 else 'fulfilled', idempotency_key=f'dashboard-{index}',
            )
            created = datetime(2026, 11, 18, 17 + (index > 0), index, tzinfo=timezone.utc)
            Order.objects.filter(pk=order.pk).update(created_at=created)
            cls.orders.append(order)
        cls.period = {'start': '2026-11-19', 'end': '2026-11-19', 'channel': 'all'}

    def test_channel_cards_and_latest_orders_match_the_filtered_registry(self):
        self.client.force_login(self.director)
        registry_url = reverse('sales_registry')
        page = self.client.get(reverse('office'), self.period)
        self.assertContains(page, 'id="director-recent-orders"')
        self.assertContains(page, 'data-channel="b2c"')
        self.assertContains(page, 'data-channel="b2b"')
        self.assertContains(page, f'{registry_url}?start=2026-11-19&amp;end=2026-11-19&amp;channel=all')
        overview = page.context['overview']
        self.assertEqual(overview['channels'], {
            'b2c': {'orders': 3, 'ordered_total_minor': 31200},
            'b2b': {'orders': 4, 'ordered_total_minor': 41600},
        })
        self.assertEqual(overview['states'], {'fulfilled': 6, 'cancelled': 1})
        registry = self.client.get(registry_url, self.period)
        registry_ids = [item['order'].pk for item in registry.context['items']]
        self.assertEqual(registry_ids, [order.pk for order in reversed(self.orders[1:])])
        self.assertEqual([row['order'].pk for row in overview['recent_orders']], registry_ids[:5])
        for order_id in registry_ids[:5]:
            self.assertContains(page, reverse('sales_order', args=[order_id]))
        for order in self.orders[:3]:
            self.assertNotContains(page, reverse('sales_order', args=[order.pk]))

    def test_channel_status_and_empty_period_apply_to_cards_and_rows(self):
        self.client.force_login(self.director)
        filters = self.period | {'channel': 'b2b', 'status': 'fulfilled'}
        page = self.client.get(reverse('office'), filters)
        overview = page.context['overview']
        self.assertEqual(overview['metrics'], {'orders': 3, 'ordered_total_minor': 30900})
        self.assertEqual([row['order'].pk for row in overview['recent_orders']],
                         [self.orders[index].pk for index in (5, 3, 1)])
        registry_url = reverse('sales_registry')
        self.assertContains(page, f'{registry_url}?start=2026-11-19&amp;end=2026-11-19&amp;channel=b2b&amp;status=fulfilled')
        self.assertNotContains(page, reverse('sales_order', args=[self.orders[7].pk]))
        self.assertNotContains(page, 'data-channel="b2c"')
        empty = self.client.get(reverse('office'), self.period | {'start': '2026-11-20', 'end': '2026-11-20'})
        self.assertEqual(empty.context['overview']['metrics'], {'orders': 0, 'ordered_total_minor': 0})
        self.assertEqual(empty.context['overview']['recent_orders'], [])
        self.assertContains(empty, 'id="director-recent-orders"')

    def test_daily_dynamics_fill_bishkek_dates_and_reconcile_with_order_totals(self):
        self.client.force_login(self.director)
        filters = self.period | {'start': '2026-11-18', 'end': '2026-11-20', 'status': 'fulfilled'}
        dashboard = self.client.get(reverse('office'), filters)
        overview = dashboard.context['overview']
        daily = overview['daily_orders']
        self.assertEqual([row['day'].isoformat() for row in daily], ['2026-11-18', '2026-11-19', '2026-11-20'])
        self.assertEqual([(row['b2c']['orders'], row['b2b']['orders']) for row in daily], [(1, 0), (3, 3), (0, 0)])
        self.assertEqual([(row['b2c']['ordered_total_minor'], row['b2b']['ordered_total_minor']) for row in daily],
                         [(10000, 0), (31200, 30900), (0, 0)])
        self.assertEqual(sum(row[channel]['ordered_total_minor'] for row in daily for channel in ('b2c', 'b2b')),
                         overview['metrics']['ordered_total_minor'])
        self.assertContains(dashboard, 'Динамика заказов по дням')
        self.assertContains(dashboard, 'Точные значения по дням')
        self.assertContains(dashboard, '20.11.2026')
        b2b = self.client.get(reverse('office'), filters | {'channel': 'b2b'})
        self.assertEqual([row['b2c']['orders'] for row in b2b.context['overview']['daily_orders']], [0, 0, 0])
        self.assertNotContains(b2b, 'data-series="b2c"')
        self.assertContains(b2b, 'data-series="b2b"')

    def test_top_products_use_order_snapshots_and_match_assortment_report(self):
        products = {
            sku: Product.objects.create(external_id=sku, sku=sku, name=f'New title {sku}', retail_price_minor=99999)
            for sku in ('DASH-A', 'DASH-B', 'DASH-OLD', 'DASH-CANCEL')
        }
        for index, sku, quantity, unit_price in (
            (2, 'DASH-A', 4, 1000), (3, 'DASH-B', 2, 2500), (5, 'DASH-B', 3, 1500),
            (0, 'DASH-OLD', 10, 8000), (7, 'DASH-CANCEL', 10, 9000),
        ):
            OrderLine.objects.create(order=self.orders[index], product=products[sku], sku=sku,
                                     name=f'Order title {sku}', unit='pack', quantity=quantity,
                                     unit_price_minor=unit_price)
        self.client.force_login(self.director)
        filters = self.period | {'status': 'fulfilled'}
        page = self.client.get(reverse('office'), filters)
        top = page.context['overview']['top_products']
        self.assertEqual([(row['sku'], row['quantity'], row['line_value_minor'], row['orders']) for row in top],
                         [('DASH-B', 5, 9500, 2), ('DASH-A', 4, 4000, 1)])
        self.assertContains(page, 'Order title DASH-B')
        self.assertNotContains(page, 'New title DASH-B')
        report_url = reverse('assortment_office')
        self.assertContains(page, f'{report_url}?start=2026-11-19&amp;end=2026-11-19&amp;channel=all&amp;status=fulfilled&amp;ranking=value')
        report = self.client.get(report_url, filters | {'ranking': 'value'})
        self.assertEqual([(row['sku'], row['line_value_minor']) for row in report.context['items']],
                         [(row['sku'], row['line_value_minor']) for row in top])
        all_statuses = self.client.get(reverse('office'), self.period | {'channel': 'b2b'})
        self.assertEqual([row['sku'] for row in all_statuses.context['overview']['top_products']],
                         ['DASH-CANCEL', 'DASH-B'])
        self.assertContains(all_statuses, 'channel=b2b&amp;status=all&amp;ranking=value')
        empty = self.client.get(reverse('office'), self.period | {'start': '2026-11-20', 'end': '2026-11-20'})
        self.assertEqual(empty.context['overview']['top_products'], [])
        self.assertContains(empty, 'За выбранный период позиций нет.')


class DirectorDeliveryTodayTests(TestCase):
    now = datetime(2026, 11, 18, 18, 30, tzinfo=timezone.utc)
    day = date(2026, 11, 19)

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.director = users.create_user('delivery-panel-director')
        StaffProfile.objects.create(user=cls.director, role='director')
        cls.manager = users.create_user('delivery-panel-manager')
        StaffProfile.objects.create(user=cls.manager, role='manager')
        worker = users.create_user('delivery-panel-worker')
        buyer = users.create_user('delivery-panel-buyer')
        site = Site.objects.create(company=Company.objects.create(name='Delivery partner'), name='Shop')

        def route(name, day, channel='b2c', **fields):
            return DeliveryPlan.objects.create(name=name, day=day, shift='morning', channel=channel,
                                               capacity=10, assignee=worker, **fields)

        def stop(key, status, *, plan=None, channel='b2c', order=None, created=None, **fields):
            if order is None:
                order = Order.objects.create(user=buyer, idempotency_key=key, total_minor=100,
                                             site=site if channel == 'b2b' else None)
            delivery = Delivery.objects.create(order=order, plan=plan, status=status, assignee=worker, **fields)
            Delivery.objects.filter(pk=delivery.pk).update(created_at=created or cls.now)
            return delivery

        today = route('Today', cls.day)
        closed = route('Closed', cls.day, closed_at=cls.now)
        wholesale = route('Wholesale', cls.day, channel='b2b')
        yesterday = route('Yesterday', cls.day - timedelta(days=1))
        cls.in_transit = stop('ongoing', 'in_transit', plan=today, created=cls.now - timedelta(days=1))
        cls.delivered = stop('delivered', 'delivered', plan=closed)
        cls.partial = stop('partial', 'partial', plan=wholesale, channel='b2b')
        cls.failed = stop('failed', 'failed', channel='b2b')
        old = stop('old-attempt', 'failed', plan=today, is_current=False)
        cls.retry = stop('retry', 'assigned', order=old.order, attempt=2, created=cls.now - timedelta(days=1),
                         retry_starts_at=cls.now, retry_ends_at=cls.now + timedelta(hours=1))
        stop('yesterday', 'assigned', plan=yesterday)
        stop('cancelled', 'cancelled', plan=today)
        stop('unplanned-yesterday', 'assigned', created=cls.now - timedelta(days=1))
        prior = stop('future-previous-attempt', 'failed', is_current=False)
        stop('future-retry', 'assigned', order=prior.order, attempt=2, retry_starts_at=cls.now + timedelta(days=1),
             retry_ends_at=cls.now + timedelta(days=1, hours=1))

    def test_today_uses_bishkek_route_and_retry_dates_and_links_to_same_rows(self):
        self.client.force_login(self.director)
        with patch('django.utils.timezone.now', return_value=self.now):
            page = self.client.get(reverse('office'), {'start': '2026-11-15', 'end': '2026-11-15', 'status': 'cancelled'})
        self.assertContains(page, 'Доставка сегодня')
        self.assertContains(page, '19.11.2026')
        delivery = page.context['delivery_today']
        self.assertEqual(delivery['total'], 5)
        self.assertEqual(delivery['active_routes'], 1)
        self.assertEqual({row['code']: row['count'] for row in delivery['cards']},
                         {'in_transit': 1, 'delivered': 1, 'partial': 1, 'failed': 1})
        rows = (self.in_transit, self.delivered, self.partial, self.failed, self.retry)
        registry = reverse('delivery_control')
        self.assertContains(page, f'{registry}?day=2026-11-19&amp;current=1')
        response = self.client.get(f'{registry}?{delivery["query"]}')
        self.assertCountEqual([row['id'] for row in response.context['items']], [str(row.pk) for row in rows])
        for card, row in zip(delivery['cards'], rows):
            self.assertContains(page, f'{registry}?day=2026-11-19&amp;current=1&amp;status={card["code"]}')
            response = self.client.get(f'{registry}?{card["query"]}')
            self.assertEqual([item['id'] for item in response.context['items']], [str(row.pk)])
        self.assertContains(response, 'value="2026-11-19"')
        self.assertContains(response, 'name="current" value="1" checked')

    def test_channel_filters_apply_on_dashboard_and_api_and_manager_has_no_panel(self):
        self.client.force_login(self.director)
        with patch('django.utils.timezone.now', return_value=self.now):
            page = self.client.get(reverse('office'), {'channel': 'b2b'})
        delivery = page.context['delivery_today']
        self.assertEqual(delivery['total'], 2)
        self.assertEqual(delivery['active_routes'], 0)
        self.assertIn('channel=b2b', delivery['query'])
        api = '/api/v1/office/deliveries'
        response = self.client.get(f'{api}?{delivery["query"]}')
        self.assertCountEqual([row['id'] for row in response.json()['items']],
                              [str(self.partial.pk), str(self.failed.pk)])
        self.assertEqual(self.client.get(api, {'day': '2026-11-31'}).status_code, 400)
        self.assertEqual(self.client.get(api, {'current': 'other'}).status_code, 400)
        self.client.force_login(self.manager)
        self.assertNotContains(self.client.get(reverse('office')), 'Доставка сегодня')
        self.assertEqual(self.client.get(f'{api}?{delivery["query"]}').status_code, 403)

    def test_unavailable_delivery_source_leaves_order_metrics_visible(self):
        def fail_delivery_read(execute, sql, params, many, context):
            if sql.startswith('SELECT') and 'FROM "commerce_delivery"' in sql:
                raise OperationalError('Delivery source unavailable')
            return execute(sql, params, many, context)

        self.client.force_login(self.director)
        with self.assertLogs('commerce.reporting', level='ERROR'), connection.execute_wrapper(fail_delivery_read):
            page = self.client.get(reverse('office'))
        self.assertContains(page, 'Последние заказы')
        self.assertContains(page, 'Данные о доставках временно недоступны.')


class DirectorEventsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.director = users.create_user('events-director')
        StaffProfile.objects.create(user=cls.director, role='director')
        cls.manager = users.create_user('events-manager')
        StaffProfile.objects.create(user=cls.manager, role='manager')
        buyer = users.create_user('events-buyer')
        site = Site.objects.create(company=Company.objects.create(name='Events partner'), name='Shop')
        cls.retail = Order.objects.create(user=buyer, idempotency_key='event-retail', total_minor=15000)
        cls.wholesale = Order.objects.create(user=buyer, idempotency_key='event-wholesale',
                                             total_minor=35000, site=site)

    def event(self, order, action, minute):
        row = Audit.objects.create(order=order, action=action, current='recorded', reason='private-audit-payload')
        Audit.objects.filter(pk=row.pk).update(happened_at=datetime(2026, 12, 1, 18, minute, tzinfo=timezone.utc))

    def test_events_use_audit_time_show_both_channels_and_open_the_order(self):
        self.event(self.wholesale, 'accept', 1)
        self.event(self.retail, 'delivery_fail', 5)
        self.event(self.retail, 'gopay_test_paid', 5)
        self.event(self.retail, 'order_fail', 6)
        self.client.force_login(self.director)
        page = self.client.get(reverse('office'), {'start': '2026-11-01', 'end': '2026-11-02', 'status': 'cancelled'})
        self.assertContains(page, 'Уведомления и события')
        self.assertContains(page, '02.12.2026 00:05')
        self.assertNotContains(page, 'private-audit-payload')
        events = page.context['director_events']
        self.assertEqual([event['label'] for event in events], [
            'Тестовая оплата подтверждена', 'Не удалось доставить заказ', 'Новый заказ',
        ])
        self.assertEqual([event['channel'] for event in events], ['B2C', 'B2C', 'B2B'])
        order_url = reverse('sales_order', args=[self.wholesale.pk])
        self.assertContains(page, f'href="{order_url}"')
        self.assertEqual(self.client.get(order_url).status_code, 200)

    def test_channel_applies_before_limit_and_panel_is_director_only(self):
        self.event(self.wholesale, 'accept', 1)
        for minute in range(2, 11):
            self.event(self.retail, 'delivery_retry', minute)
        self.client.force_login(self.director)
        url = reverse('office')
        self.assertEqual(len(self.client.get(url).context['director_events']), 6)
        filtered = self.client.get(url, {'channel': 'b2b'})
        self.assertEqual([event['order_id'] for event in filtered.context['director_events']], [self.wholesale.pk])
        Audit.objects.filter(order=self.wholesale).delete()
        self.assertContains(self.client.get(url, {'channel': 'b2b'}), 'Пока нет событий по заказам.')
        self.client.force_login(self.manager)
        self.assertNotContains(self.client.get(url), 'Уведомления и события')

    def test_audit_read_failure_leaves_other_panels_available(self):
        def fail_audit_read(execute, sql, params, many, context):
            if sql.startswith('SELECT') and 'FROM "commerce_audit"' in sql:
                raise OperationalError('Audit source unavailable')
            return execute(sql, params, many, context)

        self.client.force_login(self.director)
        with self.assertLogs('commerce.reporting', level='ERROR'), connection.execute_wrapper(fail_audit_read):
            page = self.client.get(reverse('office'))
        self.assertContains(page, 'События временно недоступны.')
        self.assertContains(page, 'Последние заказы')
        self.assertContains(page, 'Доставка сегодня')
