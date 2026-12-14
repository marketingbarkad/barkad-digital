from collections import Counter
from datetime import datetime, time, timedelta
from itertools import groupby
from statistics import mean

from django.db.models import Count, Q
from django.utils import timezone

from .access import staff_role
from .contracts import forbidden
from .fulfillment import PICKING_READY_ACTIONS, QUALITY_CHECKS
from .models import Audit, Picking, WarehouseReturn
from .reporting import (
    BISHKEK, Period, build_summary_file, record_report_activity, report_source, summary_download,
)


ACTIONS = (*PICKING_READY_ACTIONS, 'picking_start', 'picking_discrepancy', 'picking_reopen')


PROBLEM_LABELS = {
    'shortage': 'Недостача по количеству',
    'packaging_intact': 'Повреждение упаковки',
    'label_readable': 'Проблема с маркировкой',
    'items_match': 'Несоответствие товара',
    'quantity_verified': 'Количество не подтверждено ОТК',
    'other': 'Причина без категории',
}
LOT_CHECKS = {'packaging_intact', 'label_readable', 'items_match'}


class ProblemRankings:
    def __init__(self):
        self.reasons = Counter()
        self.products = Counter()
        self.lots = Counter()
        self.names = {}

    def record(self, lines, check, reasons, products, lots):
        if not check:
            reasons.add('other')
            return
        failed = {key for key in QUALITY_CHECKS if check.checks.get(key) is False}
        missing = {line.sku for line in lines if line.sku in check.actual_lines
                   and check.actual_lines[line.sku] < line.quantity}
        reasons.update(failed)
        if missing:
            reasons.add('shortage')
            products.update(missing)
        if not failed and not missing:
            reasons.add('other')
        for line in lines:
            self.names.setdefault(line.sku, line.name)
        if len(lines) != 1 or not failed:
            return
        line = lines[0]
        products.add(line.sku)
        recorded_lots = check.lots.get(line.sku, [])
        if failed & LOT_CHECKS and check.actual_lines.get(line.sku) == line.quantity and len(recorded_lots) == 1:
            lots.add((line.sku, recorded_lots[0]['code']))

    def add_order(self, reasons, products, lots):
        self.reasons.update(reasons)
        self.products.update(products)
        self.lots.update(lots)

    def rows(self):
        def ranked(counter):
            return sorted(counter.items(), key=lambda entry: (-entry[1], entry[0]))

        return {
            'problem_reasons': [{'code': code, 'label': PROBLEM_LABELS[code], 'orders': count}
                                for code, count in ranked(self.reasons)],
            'problem_products': [{'sku': sku, 'name': self.names[sku], 'orders': count}
                                 for sku, count in ranked(self.products)],
            'problem_lots': [{'sku': sku, 'name': self.names[sku], 'lot': lot, 'orders': count}
                             for (sku, lot), count in ranked(self.lots)],
        }


def can_view(user):
    role = staff_role(user)
    return role == 'director' or (role == 'warehouse' and user.has_perm('commerce.dispatch_picking'))


def average_minutes(durations):
    return round(mean(durations) / 60, 1) if durations else None



def record_lead_times(row, event, admitted_at):
    row['completed'] += 1
    created_at, ready_at = event.order.created_at, event.happened_at
    if created_at <= ready_at:
        row['orders'].append((ready_at - created_at).total_seconds())
    if admitted_at is not None and created_at <= admitted_at <= ready_at:
        row['warehouse'].append((ready_at - admitted_at).total_seconds())


def lead_time_rows(totals, channel):
    return [{
        'channel': code.upper(), 'completed': row['completed'],
        'orders_measured': len(row['orders']), 'warehouse_measured': len(row['warehouse']),
        'order_minutes': average_minutes(row['orders']), 'warehouse_minutes': average_minutes(row['warehouse']),
    } for code, row in totals.items() if channel in ('all', code)]


def report(user, params):
    if not can_view(user):
        raise forbidden()
    period = Period.read(params)
    start = datetime.combine(period.start, time.min, BISHKEK)
    end = datetime.combine(period.end + timedelta(days=1), time.min, BISHKEK)
    tasks = Picking.objects.all()
    if period.channel != 'all':
        tasks = tasks.filter(order__site__isnull=period.channel == 'b2c')
    events = Audit.objects.filter(order_id__in=tasks.values('order_id'))
    in_period = events.filter(happened_at__gte=start, happened_at__lt=end)
    received_orders = in_period.filter(action='confirm', current='confirmed').values('order_id')
    channels = {}
    for code in ('b2c', 'b2b'):
        if period.channel not in ('all', code):
            continue
        counts = tasks.filter(order__site__isnull=code == 'b2c').aggregate(
            received=Count('pk', filter=Q(order_id__in=received_orders)),
            ready_now=Count('pk', filter=Q(status='ready')),
        )
        channels[code] = {
            'channel': code.upper(), **counts, 'completed': 0, 'positions': 0,
            'errors': 0, 'partial': 0, 'late': 0, 'durations': [],
        }
    active = tasks.filter(status__in=('pending', 'working', 'quality_pending', 'discrepancy'))
    queue = active.aggregate(queued=Count('pk', filter=Q(status='pending')),
                             overdue_open=Count('pk', filter=Q(due_at__lt=timezone.now())))
    summary = {
        'received': sum(row['received'] for row in channels.values()),
        'completed': 0, 'on_time': 0, 'late': 0, 'partial': 0, 'discrepancies': 0, **queue,
        'returns': WarehouseReturn.objects.filter(delivery__order_id__in=tasks.values('order_id'),
                                                  received_at__gte=start, received_at__lt=end).count(),
    }
    quality = Counter(dict.fromkeys((*QUALITY_CHECKS, 'shortage', 'accepted', 'rejected'), 0))
    employees = {}
    rankings = ProblemRankings()
    lead_times = {code: {'completed': 0, 'orders': [], 'warehouse': []} for code in ('b2c', 'b2b')}
    history = events.filter(
        happened_at__lt=end,
        order_id__in=in_period.filter(action__in=ACTIONS).values('order_id'),
    ).filter(Q(action__in=ACTIONS) | Q(action='confirm', current='confirmed')
             ).select_related('order__picking', 'actor', 'pickingcheck').prefetch_related('order__lines')
    ordered = history.order_by('order_id', 'happened_at', 'pk').iterator(chunk_size=500)
    for (_, is_retail), timeline in groupby(ordered, key=lambda event: (event.order_id, event.order.site_id is None)):
        code = 'b2c' if is_retail else 'b2b'
        first_ready, admitted_at = analyze_task(timeline, start, summary, quality, employees, channels[code], rankings)
        if first_ready is not None:
            record_lead_times(lead_times[code], first_ready, admitted_at)

    summary['average_minutes'] = average_minutes([elapsed for row in channels.values() for elapsed in row['durations']])
    for row in channels.values():
        row['average_minutes'] = average_minutes(row.pop('durations'))
    for row in employees.values():
        row['average_minutes'] = average_minutes(row.pop('durations'))
        row['quantities_by_unit'] = sorted(row['quantities_by_unit'].items())
    return {'period': period.params(), 'summary': summary, 'quality': dict(quality), **rankings.rows(),
            'lead_times': lead_time_rows(lead_times, period.channel), 'channel_operations': list(channels.values()),
            'employees': sorted(employees.values(), key=lambda row: row['employee'].casefold())}


def summary_report(user, params):
    with report_source('warehouse_activity'):
        result = report(user, params)
    return result['period'], result['summary']


SUMMARY_HEADERS = {
    'ru': ('Начало периода', 'Конец периода', 'Канал', 'Поступило', 'Готово к отгрузке', 'В срок', 'С опозданием',
           'Частичная комплектация', 'Расхождения', 'Возвраты', 'Среднее время, мин', 'Текущая очередь',
           'Текущие просроченные задания', 'Часовой пояс'),
    'ky': ('Мезгилдин башталышы', 'Мезгилдин аягы', 'Канал', 'Түшкөн тапшырмалар', 'Жөнөтүүгө даяр', 'Өз убагында',
           'Кечиккен', 'Жарым-жартылай жыйналган', 'Айырмачылыктар', 'Кайтаруулар', 'Орточо убакыт, мүн',
           'Учурдагы кезек', 'Учурдагы кечиккен тапшырмалар', 'Убакыт алкагы'),
}


def summary_file(period, summary, file_format, *, language=''):
    historical_fields = (
        'received', 'completed', 'on_time', 'late', 'partial', 'discrepancies', 'returns', 'average_minutes',
    )
    columns = ('start', 'end', 'channel', *historical_fields, 'queued_now', 'overdue_open_now', 'timezone')
    values = (period['start'], period['end'], period['channel'], *(summary[key] for key in historical_fields),
              summary['queued'], summary['overdue_open'], str(BISHKEK))
    filename = f"barkad-warehouse-{period['start']}-{period['end']}-{period['channel']}"
    return build_summary_file(filename, SUMMARY_HEADERS.get(language, columns), (values,), file_format)


def export_summary(user, params, file_format, *, preset=None, language=''):
    period, summary = summary_report(user, params)
    response = summary_download(*summary_file(period, summary, file_format, language=language))
    record_report_activity(user, 'warehouse', period, preset=preset, file_format=file_format)
    return response


def employee_row(employees, actor):
    return employees.setdefault(actor.pk, {
        'employee': actor.get_username(), 'name': actor.get_full_name() or actor.get_username(),
        'completed': 0, 'positions': 0, 'quantities_by_unit': Counter(),
        'on_time': 0, 'late': 0, 'corrections': 0,
        'discrepancies': 0, 'errors': 0, 'durations': [],
    })


def analyze_task(timeline, start, summary, quality, employees, channel, rankings):
    attempt_started = picker = elapsed = admitted_at = first_ready = None
    completed = partial = discrepancy = error = False
    reasons, products, lots = set(), set(), set()
    for event in timeline:
        action = event.action
        if action == 'confirm':
            admitted_at = admitted_at or event.happened_at
            continue
        seen = event.happened_at >= start
        if action in ('picking_start', 'picking_reopen'):
            attempt_started = event.happened_at
            if seen and action == 'picking_reopen' and event.actor:
                employee_row(employees, event.actor)['corrections'] += 1
        if action in ('picking_submit', 'picking_ready'):
            picker = event.actor
            elapsed = (event.happened_at - attempt_started).total_seconds() if attempt_started else None
        first_completion = event.current == 'ready' and not completed
        completed = completed or first_completion
        if not seen:
            continue
        lines = list(event.order.lines.all())
        if action == 'picking_quality':
            quality['accepted' if event.current == 'ready' else 'rejected'] += 1
        if event.current == 'discrepancy':
            discrepancy = True
            actor = picker if action == 'picking_quality' else event.actor
            row = employee_row(employees, actor) if actor else None
            check = getattr(event, 'pickingcheck', None)
            rankings.record(lines, check, reasons, products, lots)
            if row is not None:
                row['discrepancies'] += 1
            if check:
                failed_checks = [key for key in QUALITY_CHECKS if check.checks.get(key) is False]
                quality.update(failed_checks)
                if row is not None and failed_checks:
                    row['errors'] += 1
                shortage = any(check.actual_lines.get(line.sku, 0) < line.quantity for line in lines)
                error = error or bool(failed_checks) or shortage
                # OTK records a snapshot of the submission. Count the shortage at its point of detection.
                if shortage and action != 'picking_quality':
                    quality['shortage'] += 1
                    partial = partial or any(check.actual_lines.values())
        if first_completion:
            first_ready = event
            summary['completed'] += 1
            channel['completed'] += 1
            channel['positions'] += len(lines)
            due_at = event.order.picking.due_at
            timing = ('on_time' if event.happened_at <= due_at else 'late') if due_at else None
            if timing:
                summary[timing] += 1
                channel['late'] += timing == 'late'
            if elapsed is not None:
                channel['durations'].append(elapsed)
            if picker:
                row = employee_row(employees, picker)
                row['completed'] += 1
                row['positions'] += len(lines)
                for line in lines:
                    row['quantities_by_unit'][line.unit.strip() or 'без ед.'] += line.quantity
                if timing:
                    row[timing] += 1
                if elapsed is not None:
                    row['durations'].append(elapsed)
    summary['partial'] += partial
    summary['discrepancies'] += discrepancy
    channel['errors'] += error
    channel['partial'] += partial
    rankings.add_order(reasons, products, lots)
    return first_ready, admitted_at
