from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .contracts import bad_input, identity
from .fulfillment import DELIVERY_STATES, require_role
from .models import Audit, Delivery
from .redelivery import REDISPATCH_DECISION, may_release


STATUSES = {"assigned": "Назначено", "collected": "Получено на складе", "in_transit": "В пути",
            "delivered": "Доставлено", "partial": "Частично принято", "failed": "Сбой доставки"}
TIMINGS = {"unknown": "Нет данных", "pending": "В работе", "early": "Раньше интервала",
           "on_time": "В интервале", "late": "Завершено с опозданием", "overdue": "Просрочено"}


def event_time(*actions):
    legacy = Q(delivery__isnull=True) & Q(order__delivery_attempts__pk=OuterRef("pk"),
                                         order__delivery_attempts__attempt=1)
    event = (Audit.objects.filter(Q(delivery_id=OuterRef("pk")) | legacy,
                                 order_id=OuterRef("order_id"), action__in=actions)
             .order_by("-happened_at", "-pk"))
    return Subquery(event.values("happened_at")[:1])


def deliveries(user, params):
    require_role(user, "logist", "director")
    rows = Delivery.objects.exclude(status="cancelled").select_related("assignee", "order", "plan", "warehouse_return")
    status, channel, assignee = (params.get(key, "") for key in ("status", "channel", "assignee_id"))
    if status:
        if status not in STATUSES:
            raise bad_input("status")
        rows = rows.filter(status=status)
    if channel:
        if channel not in ("b2c", "b2b"):
            raise bad_input("channel")
        rows = rows.filter(order__site_id__isnull=channel == "b2c")
    if plan_id := params.get("plan_id"):
        rows = rows.filter(plan_id=identity(plan_id))
    if assignee:
        if not assignee.isascii() or not assignee.isdecimal() or len(assignee) > 10 or not 0 < int(assignee) < 2**31:
            raise bad_input("assignee_id")
        rows = rows.filter(assignee_id=int(assignee))
    return rows.annotate(
        collected_at=event_time("delivery_collect"), departed_at=event_time("delivery_depart"),
        finished_at=event_time("delivery_deliver", "delivery_partial", "delivery_fail"),
    ).order_by("-created_at", "-pk")


def promised_interval(pricing):
    window = pricing.get("delivery_window") or {}
    try:
        start, end = (parse_datetime(window[key]) for key in ("starts_at", "ends_at"))
        if start and end and timezone.is_aware(start) and timezone.is_aware(end) and start < end:
            return start, end
    except (KeyError, TypeError, ValueError):
        pass
    return None, None


def timing(row, start, end, now):
    if not end or row.status == DELIVERY_STATES["fail"]:
        return "unknown"
    if row.status in (DELIVERY_STATES["deliver"], DELIVERY_STATES["partial"]):
        if row.finished_at is None:
            return "unknown"
        if row.finished_at < start:
            return "early"
        return "late" if row.finished_at > end else "on_time"
    return "overdue" if now > end else "pending"


def attempt_interval(row):
    if row.attempt > 1:
        return row.retry_starts_at, row.retry_ends_at
    return promised_interval(row.order.pricing)


def view(row, now):
    start, end = attempt_interval(row)
    result = timing(row, start, end, now)
    returned = getattr(row, "warehouse_return", None)
    return {
        "id": str(row.pk), "order_id": str(row.order_id), "delivery_status": row.status,
        "status_label": STATUSES.get(row.status, row.status),
        "assignee_id": row.assignee_id, "assignee": row.assignee.username,
        "channel": "b2b" if row.order.site_id else "b2c", "plan": row.plan.name if row.plan_id else None,
        "timing": result, "timing_label": TIMINGS[result], "promised_start": start, "promised_end": end,
        "collected_at": row.collected_at, "departed_at": row.departed_at,
        "finished_at": row.finished_at,
        "attempt": row.attempt, "current_attempt": row.is_current, "version": row.version,
        "can_retry": bool(returned and returned.status == "assessed" and returned.decision == REDISPATCH_DECISION
                          and may_release(returned)),
    }
