from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings

from commerce.models import Audit, Company, Delivery, Order, OrderLine, Picking, Product, Site, StaffProfile, WarehouseReturn


class WarehouseAnalyticsTests(TestCase):
    url = '/office/warehouse/analytics/'
    period = {'start': '2026-11-26', 'end': '2026-11-26'}
    packaging = {'packaging_intact': True, 'label_readable': True}

    def employee(self, name, role):
        user = get_user_model().objects.create_user(name)
        StaffProfile.objects.create(user=user, role=role)
        return user

    def setUp(self):
        self.director = self.employee('director', 'director')
        self.lead = self.employee('lead', 'warehouse')
        self.lead.user_permissions.add(Permission.objects.get(content_type__app_label='commerce',
                                                              codename='dispatch_picking'))
        self.picker = self.employee('picker', 'warehouse')
        self.other = self.employee('second-picker', 'warehouse')
        self.quality = self.employee('inspector', 'quality')
        self.buyer = get_user_model().objects.create_user('buyer')
        self.courier = self.employee('courier', 'courier')

    def at(self, hour, minute=0, *, day=26):
        return datetime(2026, 11, day, hour, minute, tzinfo=ZoneInfo('Asia/Bishkek'))

    def task(self, key, assignee, positions, *, quality=False, confirmed_at=None):
        order = Order.objects.create(user=self.buyer, idempotency_key=key, request_hash='hash',
                                     total_minor=100, status='confirmed')
        with patch('django.utils.timezone.now', return_value=confirmed_at or self.at(0)):
            Audit.objects.create(order=order, action='confirm', current='confirmed')
        for position in range(positions):
            sku = f'{key}-{position}'
            product = Product.objects.create(external_id=sku, sku=sku, name=sku, retail_price_minor=50)
            OrderLine.objects.create(order=order, product=product, sku=sku, name=sku, quantity=2,
                                     unit='шт', unit_price_minor=50)
        return Picking.objects.create(order=order, assignee=assignee, due_at=self.at(2), quality_required=quality)

    def action(self, task, user, at, action, **fields):
        self.client.force_login(user)
        task.refresh_from_db()
        endpoint = 'quality' if action == 'inspect' else 'actions'
        payload = {'version': task.version, **fields}
        if endpoint == 'actions':
            payload['action'] = action
        with patch('django.utils.timezone.now', return_value=at):
            response = self.client.post(f'/api/v1/picking-tasks/{task.order_id}/{endpoint}', payload,
                                        content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)

    def test_report_uses_warehouse_history_and_attributes_quality_to_the_picker(self):
        first = self.task('first', self.picker, 1, quality=True, confirmed_at=self.at(23, 50, day=25))
        second = self.task('second', self.other, 2)
        site = Site.objects.create(company=Company.objects.create(name='Оптовый партнёр'), name='Точка')
        Order.objects.filter(pk=second.order_id).update(site=site)
        queued = self.task('queued', self.other, 0)
        Picking.objects.filter(pk=queued.pk).update(due_at=datetime(2000, 1, 1, tzinfo=ZoneInfo('Asia/Bishkek')))
        self.action(first, self.picker, self.at(23, 55, day=25), 'start')
        self.action(first, self.picker, self.at(0, 15), 'submit',
                    actual_lines=[{'sku': 'first-0', 'quantity': 2}], packaging=self.packaging)
        self.action(first, self.quality, self.at(1), 'inspect', decision='accept', reason='Проверено',
                    inspection={**self.packaging, 'items_match': True, 'quantity_verified': True})
        self.action(second, self.other, self.at(1, 45), 'start')
        self.action(second, self.other, self.at(2), 'submit', reason='Недостача',
                    actual_lines=[{'sku': 'second-0', 'quantity': 1}, {'sku': 'second-1', 'quantity': 2}],
                    packaging={**self.packaging, 'packaging_intact': False})
        self.action(second, self.other, self.at(2, 5), 'reopen', reason='Исправление')
        self.action(second, self.other, self.at(2, 15), 'submit', packaging=self.packaging,
                    actual_lines=[{'sku': 'second-0', 'quantity': 2}, {'sku': 'second-1', 'quantity': 2}])
        delivery = Delivery.objects.create(order=second.order, assignee=self.courier)
        WarehouseReturn.objects.create(delivery=delivery, expected_lines={'second-0': 1}, received_at=self.at(4))
        Picking.objects.filter(pk=second.pk).update(status='handed_off')

        self.client.force_login(self.director)
        response = self.client.get(self.url, self.period)
        self.assertContains(response, 'Аналитика склада')
        self.assertEqual(response.context['summary'], {
            'received': 2, 'completed': 2, 'queued': 1, 'average_minutes': 15, 'on_time': 1, 'late': 1,
            'partial': 1, 'discrepancies': 1, 'returns': 1, 'overdue_open': 1,
        })
        rows = {row['employee']: row for row in response.context['employees']}
        self.assertEqual(set(rows), {'picker', 'second-picker'})
        self.assertEqual((rows['picker']['positions'], rows['picker']['average_minutes'], rows['picker']['on_time']),
                         (1, 20, 1))
        self.assertEqual((rows['second-picker']['positions'], rows['second-picker']['corrections']), (2, 1))
        self.assertEqual(response.context['quality']['shortage'], 1)
        self.assertEqual(response.context['quality']['packaging_intact'], 1)
        self.assertEqual(response.context['quality']['accepted'], 1)
        self.assertEqual(response.context['channel_operations'], [
            {'channel': 'B2C', 'received': 1, 'completed': 1, 'positions': 1, 'average_minutes': 20,
             'errors': 0, 'partial': 0, 'late': 0, 'ready_now': 1},
            {'channel': 'B2B', 'received': 1, 'completed': 1, 'positions': 2, 'average_minutes': 10,
             'errors': 1, 'partial': 1, 'late': 1, 'ready_now': 0},
        ])
        self.assertContains(response, 'Сравнение комплектации B2C и B2B')
        self.assertContains(response, 'Готовы к отгрузке сейчас')
        filtered = self.client.get(self.url, self.period | {'channel': 'b2b'})
        self.assertEqual(filtered.context['channel_operations'], response.context['channel_operations'][1:])
        later = self.client.get(self.url, {'start': '2026-11-27', 'end': '2026-11-27'})
        self.assertEqual(later.context['summary']['completed'], 0)
        self.assertIsNone(later.context['summary']['average_minutes'])

    def test_problem_rankings_use_explicit_evidence_and_count_each_order_once(self):
        one = self.task('one', self.picker, 1)
        two = self.task('two', self.picker, 2)
        three = self.task('three', self.picker, 1, quality=True)
        line = one.order.lines.get()
        for task in (two, three):
            task.order.lines.filter(sku=f'{task.order.idempotency_key}-0').update(
                product=line.product, sku=line.sku, name=line.name,
            )
        full = [{'sku': line.sku, 'quantity': 2, 'lots': [{'code': 'LOT-A', 'quantity': 2}]}]
        shortage = [{'sku': line.sku, 'quantity': 1, 'lots': [{'code': 'LOT-B', 'quantity': 1}]}]
        damaged = {**self.packaging, 'packaging_intact': False}
        self.action(one, self.picker, self.at(0), 'start')
        self.action(one, self.picker, self.at(0, 5), 'submit', actual_lines=full,
                    packaging=damaged, reason='Повреждение')
        self.action(one, self.picker, self.at(0, 10), 'reopen', reason='Повторная проверка')
        self.action(one, self.picker, self.at(0, 15), 'submit', actual_lines=full,
                    packaging=damaged, reason='Повреждение')
        self.action(two, self.picker, self.at(0), 'start')
        self.action(two, self.picker, self.at(0, 5), 'submit',
                    actual_lines=[*shortage, {'sku': 'two-1', 'quantity': 2}],
                    packaging=damaged, reason='Недостача и упаковка')
        self.action(three, self.picker, self.at(0), 'start')
        self.action(three, self.picker, self.at(0, 5), 'submit', actual_lines=full, packaging=self.packaging)
        self.action(three, self.quality, self.at(0, 10), 'inspect', decision='reject', reason='Повреждение',
                    inspection={**damaged, 'items_match': True, 'quantity_verified': True})

        self.client.force_login(self.director)
        response = self.client.get(self.url, self.period)
        self.assertContains(response, 'Причины расхождений')
        self.assertContains(response, 'Проблемные товары')
        self.assertContains(response, 'Партии в расхождениях')
        self.assertEqual([(r['code'], r['orders']) for r in response.context['problem_reasons']],
                         [('packaging_intact', 3), ('shortage', 1)])
        self.assertEqual([(r['sku'], r['orders']) for r in response.context['problem_products']], [(line.sku, 3)])
        self.assertEqual([(r['sku'], r['lot'], r['orders']) for r in response.context['problem_lots']],
                         [(line.sku, 'LOT-A', 2)])
        filtered = self.client.get(self.url, {**self.period, 'channel': 'b2b'})
        self.assertEqual(filtered.context['problem_products'], [])
        later = self.client.get(self.url, {'start': '2026-11-27', 'end': '2026-11-27'})
        self.assertEqual(later.context['problem_reasons'], [])

    def test_employee_workload_counts_quantities_by_order_unit_and_channel(self):
        retail = self.task('small', self.picker, 1)
        wholesale = self.task('large', self.picker, 3, quality=True)
        unfinished = self.task('unfinished', self.picker, 1)
        site = Site.objects.create(company=Company.objects.create(name='Учебный партнёр'), name='Точка')
        Order.objects.filter(pk=wholesale.order_id).update(site=site)
        for position, quantity, unit in ((0, 120, 'шт'), (1, 8, 'кг'), (2, 3, 'кг')):
            wholesale.order.lines.filter(sku=f'large-{position}').update(quantity=quantity, unit=unit)
        unfinished.order.lines.update(quantity=1000)
        for task, hour in ((retail, 0), (wholesale, 1), (unfinished, 2)):
            self.action(task, self.picker, self.at(hour), 'start')
            if task != unfinished:
                self.action(task, self.picker, self.at(hour, 20), 'submit', packaging=self.packaging,
                            actual_lines=list(task.order.lines.values('sku', 'quantity')))
        self.action(wholesale, self.quality, self.at(1, 30), 'inspect', decision='accept', reason='Проверено',
                    inspection={**self.packaging, 'items_match': True, 'quantity_verified': True})
        with patch('django.utils.timezone.now', return_value=self.at(3)):
            Audit.objects.create(order=wholesale.order, actor=self.picker, action='picking_ready', current='ready')

        self.client.force_login(self.director)
        response = self.client.get(self.url, self.period)
        self.assertContains(response, 'Объём сборки по единицам')
        self.assertContains(response, '122 шт')
        self.assertContains(response, '11 кг')
        row, = response.context['employees']
        self.assertEqual((row['completed'], row['positions'], row['quantities_by_unit']),
                         (2, 4, [('кг', 11), ('шт', 122)]))
        wholesale_report = self.client.get(self.url, self.period | {'channel': 'b2b'})
        wholesale_row, = wholesale_report.context['employees']
        self.assertEqual((wholesale_row['completed'], wholesale_row['quantities_by_unit']),
                         (1, [('кг', 11), ('шт', 120)]))

    def test_lead_times_include_waits_and_compare_b2c_and_b2b_at_first_readiness(self):
        retail = self.task('retail', self.picker, 1, quality=True, confirmed_at=self.at(23, 30, day=25))
        wholesale = self.task('wholesale', self.other, 1, confirmed_at=self.at(0, 30))
        legacy = self.task('legacy', self.other, 1)
        Audit.objects.filter(order=legacy.order, action='confirm').delete()
        site = Site.objects.create(company=Company.objects.create(name='Учебный партнёр'), name='Точка')
        Order.objects.filter(pk=retail.order_id).update(created_at=self.at(22, day=25))
        Order.objects.filter(pk=wholesale.order_id).update(created_at=self.at(0), site=site)
        Order.objects.filter(pk=legacy.order_id).update(created_at=self.at(2), site=site)
        self.action(retail, self.picker, self.at(0), 'start')
        self.action(retail, self.picker, self.at(0, 20), 'submit',
                    actual_lines=[{'sku': 'retail-0', 'quantity': 2}], packaging=self.packaging)
        self.action(retail, self.quality, self.at(1), 'inspect', decision='accept', reason='Проверено',
                    inspection={**self.packaging, 'items_match': True, 'quantity_verified': True})
        for task, sku, hour in ((wholesale, 'wholesale-0', 1), (legacy, 'legacy-0', 2)):
            self.action(task, self.other, self.at(hour), 'start')
            self.action(task, self.other, self.at(hour, 30), 'submit',
                        actual_lines=[{'sku': sku, 'quantity': 2}], packaging=self.packaging)
        with patch('django.utils.timezone.now', return_value=self.at(3)):
            Audit.objects.create(order=retail.order, action='picking_ready', current='ready')
        with patch('django.utils.timezone.now', return_value=self.at(3, day=27)):
            Audit.objects.create(order=retail.order, action='picking_ready', current='ready')

        self.client.force_login(self.director)
        response = self.client.get(self.url, self.period)
        self.assertContains(response, 'От поступления заказа до готовности к отгрузке')
        rows = response.context['lead_times']
        self.assertEqual(rows, [
            {'channel': 'B2C', 'completed': 1, 'orders_measured': 1, 'warehouse_measured': 1,
             'order_minutes': 180, 'warehouse_minutes': 90},
            {'channel': 'B2B', 'completed': 2, 'orders_measured': 2, 'warehouse_measured': 1,
             'order_minutes': 60, 'warehouse_minutes': 60},
        ])
        wholesale_report = self.client.get(self.url, {**self.period, 'channel': 'b2b'})
        self.assertEqual(wholesale_report.context['lead_times'], rows[1:])
        tomorrow = self.client.get(self.url, {'start': '2026-11-27', 'end': '2026-11-27'})
        self.assertEqual([row['completed'] for row in tomorrow.context['lead_times']], [0, 0])
        self.assertIsNone(tomorrow.context['lead_times'][0]['order_minutes'])

    def test_only_director_and_warehouse_dispatcher_can_open_report(self):
        for employee, expected in ((self.buyer, 403), (self.picker, 403), (self.quality, 403),
                                   (self.lead, 200), (self.director, 200)):
            with self.subTest(employee=employee.username):
                self.client.force_login(employee)
                self.assertEqual(self.client.get(self.url, self.period).status_code, expected)
        self.assertIn(f'href="{self.url}"', self.client.get('/office/stock/').content.decode())
        self.assertEqual(self.client.get(self.url, {**self.period, 'end': '2026-11-25'}).status_code, 400)


    def test_warehouse_export_uses_displayed_filters_and_records_only_authorized_downloads(self):
        from csv import DictReader
        from io import BytesIO, StringIO

        from openpyxl import load_workbook

        from commerce.models import ReportActivity

        retail = self.task('retail-private-sku', self.picker, 1)
        wholesale = self.task('wholesale-private-sku', self.other, 0)
        site = Site.objects.create(company=Company.objects.create(name='Private company'), name='Private site')
        Order.objects.filter(pk=wholesale.order_id).update(site=site)
        self.action(retail, self.picker, self.at(0, 5), 'start')
        self.action(retail, self.picker, self.at(0, 15), 'submit', packaging=self.packaging,
                    actual_lines=[{'sku': 'retail-private-sku-0', 'quantity': 2}])
        filters = self.period | {'channel': 'b2c'}
        csv_url, xlsx_url = self.url + 'export.csv', self.url + 'export.xlsx'
        self.client.force_login(self.lead)
        page = self.client.get(self.url, filters)
        self.assertContains(page, csv_url + '?start=2026-11-26&amp;end=2026-11-26&amp;channel=b2c')
        self.assertContains(page, xlsx_url)
        response = self.client.get(csv_url, filters | {'ignored': 'private value'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response['Cache-Control'])
        file_text = response.content.decode('utf-8-sig')
        row, = DictReader(StringIO(file_text))
        self.assertEqual({key: row[key] for key in filters}, filters)
        for metric in ('received', 'completed', 'discrepancies', 'returns'):
            self.assertEqual(row[metric], str(page.context['summary'][metric]))
        self.assertEqual((row['received'], row['completed']), ('1', '1'))
        for private_value in ('retail-private-sku', 'Private company', self.picker.username):
            self.assertNotIn(private_value, file_text)
        self.assertEqual(self.client.get(csv_url, filters | {'channel': 'invalid'}).status_code, 400)
        self.client.force_login(self.director)
        response = self.client.get(xlsx_url, filters | {'channel': 'b2b'})
        self.assertEqual(response.status_code, 200)
        headers, values = load_workbook(BytesIO(response.content), read_only=True).active.values
        self.assertEqual((values[headers.index('channel')], values[headers.index('completed')]), ('b2b', 0))
        self.client.force_login(self.picker)
        self.assertEqual(self.client.get(xlsx_url, filters).status_code, 403)
        self.lead.user_permissions.clear()
        self.client.force_login(self.lead)
        self.assertEqual(self.client.get(csv_url, filters).status_code, 403)
        self.assertEqual(list(ReportActivity.objects.order_by('pk').values_list('actor_id', 'dataset', 'file_format', 'filters')), [
            (self.lead.pk, 'warehouse', 'csv', filters),
            (self.director.pk, 'warehouse', 'xlsx', filters | {'channel': 'b2b'}),
        ])


    @override_settings(BARKAD_REPORT_EMAIL_ENABLED=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_warehouse_dispatcher_schedules_own_weekly_summary_and_loses_access_on_revocation(self):
        from csv import DictReader
        from io import StringIO

        from django.core import mail
        from django.core.management import call_command

        from commerce.models import ReportPreset

        self.lead.email = 'warehouse@example.test'
        self.lead.save(update_fields=['email'])
        self.client.force_login(self.lead)
        self.assertContains(self.client.get(self.url, self.period), 'Сохранённые отчёты и расписание')
        self.assertContains(self.client.get('/office/reports/'), 'value="warehouse"')
        self.assertNotContains(self.client.get('/office/reports/'), 'value="delivery"')
        self.assertEqual(self.client.post('/api/v1/office/saved-reports', {
            'name': 'Foreign dataset', 'dataset': 'delivery', **self.period,
        }, content_type='application/json').status_code, 403)
        created = self.client.post('/api/v1/office/saved-reports', {
            'name': 'Weekly warehouse', 'dataset': 'warehouse', 'channel': 'b2c', **self.period,
        }, content_type='application/json')
        self.assertEqual(created.status_code, 201)
        preset = ReportPreset.objects.get(pk=created.json()['id'])
        self.assertEqual(preset.report_cadence, 'weekly')
        url = f'/office/reports/{preset.pk}'
        with patch('django.utils.timezone.now', return_value=self.at(8, day=23)):
            self.assertRedirects(self.client.post(url + '/daily/', {'enabled': '1'}), '/office/reports/')
            self.assertRedirects(self.client.post(url + '/daily-email/', {'enabled': '1'}), '/office/reports/')
        task = self.task('weekly-retail', self.picker, 1)
        self.action(task, self.picker, self.at(0, 5), 'start')
        self.action(task, self.picker, self.at(0, 15), 'submit', packaging=self.packaging,
                    actual_lines=[{'sku': 'weekly-retail-0', 'quantity': 2}])
        self.client.force_login(self.lead)
        with patch('django.utils.timezone.now', return_value=self.at(8, day=30)):
            call_command('generate_daily_order_reports', stdout=StringIO())
            call_command('deliver_daily_order_reports', stdout=StringIO())
            self.assertContains(self.client.get('/office/reports/'), '2026-11-23 — 2026-11-29')
            self.assertContains(self.client.get(f'/office/reports/?preset={preset.pk}', follow=True), 'Аналитика склада')
            self.assertEqual(self.client.get(created.json()['export_url']).status_code, 200)
            response = self.client.get(url + '/daily.csv')
            self.assertEqual(response.status_code, 200)
        row, = DictReader(StringIO(response.content.decode('utf-8-sig')))
        self.assertEqual((row['start'], row['end'], row['channel'], row['completed']),
                         ('2026-11-23', '2026-11-29', 'b2c', '1'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.lead.email])
        self.assertIn('сводка склада', mail.outbox[0].subject)
        self.assertIn('barkad-warehouse', mail.outbox[0].attachments[0].filename)
        self.client.force_login(self.director)
        self.assertEqual(self.client.get(url + '/daily.csv').status_code, 404)

        def december(day):
            return datetime(2026, 12, day, 8, tzinfo=ZoneInfo('Asia/Bishkek'))

        with patch('django.utils.timezone.now', return_value=december(7)):
            call_command('generate_daily_order_reports', stdout=StringIO())
            self.lead.user_permissions.clear()
            call_command('deliver_daily_order_reports', stdout=StringIO())
        self.client.force_login(self.lead)
        self.assertEqual(self.client.get(url + '/daily.csv').status_code, 403)
        with patch('django.utils.timezone.now', return_value=december(14)):
            call_command('generate_daily_order_reports', stdout=StringIO())
        preset.refresh_from_db()
        self.assertEqual(preset.daily_result['date'], '2026-12-06')
        self.assertEqual(len(mail.outbox), 1)
