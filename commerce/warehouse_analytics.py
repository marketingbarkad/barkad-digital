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
from .reporting import BISHKEK, Period


ACTIONS = (*PICKING_READY_ACTIONS, 'picking_start', 'picking_discrepancy', 'picking_reopen')


def can_view(user):
    role = staff_role(user)
    return role == 'director' or (role == 'warehouse' and user.has_perm('commerce.dispatch_picking'))


def average_minutes(durations):
    return round(mean(durations) / 60, 1) if durations else None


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
    active = tasks.filter(status__in=('pending', 'working', 'quality_pending', 'discrepancy'))
    queue = active.aggregate(queued=Count('pk', filter=Q(status='pending')),
                             overdue_open=Count('pk', filter=Q(due_at__lt=timezone.now())))
    summary = {
        'received': in_period.filter(action='confirm', current='confirmed').values('order_id').distinct().count(),
        'completed': 0, 'on_time': 0, 'late': 0, 'partial': 0, 'discrepancies': 0, **queue,
        'returns': WarehouseReturn.objects.filter(delivery__order_id__in=tasks.values('order_id'),
                                                  received_at__gte=start, received_at__lt=end).count(),
    }
    quality = Counter(dict.fromkeys((*QUALITY_CHECKS, 'shortage', 'accepted', 'rejected'), 0))
    employees = {}
    durations = []
    history = events.filter(
        action__in=ACTIONS, happened_at__lt=end,
        order_id__in=in_period.filter(action__in=ACTIONS).values('order_id'),
    ).select_related('order__picking', 'actor', 'pickingcheck').prefetch_related('order__lines')
    ordered = history.order_by('order_id', 'happened_at', 'pk').iterator(chunk_size=500)
    for _, timeline in groupby(ordered, key=lambda event: event.order_id):
        analyze_task(timeline, start, summary, quality, employees, durations)

    summary['average_minutes'] = average_minutes(durations)
    for row in employees.values():
        row['average_minutes'] = average_minutes(row.pop('durations'))
    return {'period': period.params(), 'summary': summary, 'quality': dict(quality),
            'employees': sorted(employees.values(), key=lambda row: row['employee'].casefold())}


def employee_row(employees, actor):
    return employees.setdefault(actor.pk, {
        'employee': actor.get_username(), 'name': actor.get_full_name() or actor.get_username(),
        'completed': 0, 'positions': 0, 'on_time': 0, 'late': 0, 'corrections': 0,
        'discrepancies': 0, 'errors': 0, 'durations': [],
    })


def analyze_task(timeline, start, summary, quality, employees, durations):
    attempt_started = picker = elapsed = None
    completed = partial = discrepancy = False
    for event in timeline:
        action = event.action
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
            if row is not None:
                row['discrepancies'] += 1
            if check:
                failed_checks = [key for key in QUALITY_CHECKS if check.checks.get(key) is False]
                quality.update(failed_checks)
                if row is not None and failed_checks:
                    row['errors'] += 1
                shortage = any(check.actual_lines.get(line.sku, 0) < line.quantity for line in lines)
                # OTK records a snapshot of the submission. Count the shortage at its point of detection.
                if shortage and action != 'picking_quality':
                    quality['shortage'] += 1
                    partial = partial or any(check.actual_lines.values())
        if first_completion:
            summary['completed'] += 1
            due_at = event.order.picking.due_at
            timing = ('on_time' if event.happened_at <= due_at else 'late') if due_at else None
            if timing:
                summary[timing] += 1
            if elapsed is not None:
                durations.append(elapsed)
            if picker:
                row = employee_row(employees, picker)
                row['completed'] += 1
                row['positions'] += len(lines)
                if timing:
                    row[timing] += 1
                if elapsed is not None:
                    row['durations'].append(elapsed)
    summary['partial'] += partial
    summary['discrepancies'] += discrepancy
