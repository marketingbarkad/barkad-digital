from collections import Counter

from django.utils import timezone

from .contracts import bad_input
from .delivery_monitor import attempt_interval, timing
from .fulfillment import DELIVERY_STATES, require_role
from .models import Delivery, DeliveryPlan
from .reporting import date_field


FINISHED = {DELIVERY_STATES[action] for action in ("deliver", "partial", "fail")}


def progress():
    return Counter(total=0, completed=0, failed=0, overdue=0, capacity=0, route_count=0)


def route_progress(plans, now):
    routes = {plan.pk: (plan, progress())
              for plan in plans.select_related("assignee").order_by("shift", "name", "pk")}
    for plan, counts in routes.values():
        counts.update(capacity=plan.capacity, route_count=1)

    stops = (Delivery.objects.filter(plan_id__in=routes).exclude(status="cancelled").select_related("order")
             .only("plan_id", "status", "attempt", "is_current", "retry_starts_at", "retry_ends_at", "order__pricing"))
    for stop in stops.iterator():
        counts = routes[stop.plan_id][1]
        counts["total"] += 1
        if stop.status in FINISHED:
            counts["completed"] += 1
            counts["failed"] += stop.status == DELIVERY_STATES["fail"]
        elif stop.is_current and timing(stop, *attempt_interval(stop), now) == "overdue":
            counts["overdue"] += 1

    return routes


def period_totals(start, end, channel, now):
    plans = DeliveryPlan.objects.filter(day__range=(start, end))
    if channel != "all":
        plans = plans.filter(channel=channel)
    totals = progress()
    for _, counts in route_progress(plans, now).values():
        totals.update(counts)
    return dict(totals)


def overview(user, params):
    require_role(user, "logist", "director")
    now = timezone.now()
    day = date_field(params, "day", timezone.localtime(now).date())
    channel = params.get("channel", "")
    if channel and channel not in ("b2c", "b2b"):
        raise bad_input("channel")

    plans = DeliveryPlan.objects.filter(day=day)
    if channel:
        plans = plans.filter(channel=channel)
    routes = route_progress(plans, now)
    employees = {}
    totals = progress()
    for plan, counts in routes.values():
        _, employee_counts = employees.setdefault(plan.assignee_id, (plan.assignee, progress()))
        employee_counts.update(counts)
        totals.update(counts)
    return {"day": day, "channel": channel, "totals": totals,
            "routes": [{"plan": plan, **counts} for plan, counts in routes.values()],
            "employees": [{"name": user.get_username(), **counts} for user, counts in
                          sorted(employees.values(), key=lambda entry: entry[0].get_username())]}
