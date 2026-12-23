from datetime import datetime, time, timedelta
from urllib.parse import urlencode
from uuid import UUID

from django.db.models import Count, OuterRef, Q, Subquery
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .contracts import bad_input, identity
from .fulfillment import DELIVERY_STATES, require_role
from .models import Audit, Delivery
from .redelivery import REDISPATCH_DECISION, may_release
from .reporting import BISHKEK, date_field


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


def delivery_rows(user, params):
    require_role(user, "logist", "director")
    rows = Delivery.objects.exclude(status="cancelled")
    status, channel, assignee = (params.get(key, "") for key in ("status", "channel", "assignee_id"))
    if status:
        if status not in STATUSES:
            raise bad_input("status")
        rows = rows.filter(status=status)
    if channel:
        if channel not in ("b2c", "b2b"):
            raise bad_input("channel")
        rows = rows.filter(order__site_id__isnull=channel == "b2c")
    for field, lookup in (("delivery_id", "pk"), ("order_id", "order_id")):
        if value := params.get(field, "").strip():
            try:
                identifier = UUID(value)
            except ValueError:
                raise bad_input(field) from None
            rows = rows.filter(**{lookup: identifier})
    if plan_id := params.get("plan_id"):
        rows = rows.filter(plan_id=identity(plan_id))
    if assignee:
        if not assignee.isascii() or not assignee.isdecimal() or len(assignee) > 10 or not 0 < int(assignee) < 2**31:
            raise bad_input("assignee_id")
        rows = rows.filter(assignee_id=int(assignee))
    if day := date_field(params, "day", None):
        start = datetime.combine(day, time.min, BISHKEK)
        end = datetime.combine(day + timedelta(days=1), time.min, BISHKEK)
        rows = rows.filter(
            Q(plan__day=day)
            | Q(plan__isnull=True, retry_starts_at__gte=start, retry_starts_at__lt=end)
            | Q(plan__isnull=True, retry_starts_at__isnull=True, created_at__gte=start, created_at__lt=end)
        )
    current = params.get("current", "")
    if current not in ("", "1"):
        raise bad_input("current")
    return rows.filter(is_current=True) if current else rows


def today(user, channel):
    day = timezone.localdate(timezone=BISHKEK)
    params = {"day": day.isoformat(), "current": "1"}
    if channel != "all":
        params["channel"] = channel
    statuses = ("in_transit", "delivered", "partial", "failed")
    counts = delivery_rows(user, params).aggregate(
        total=Count("pk"),
        active_routes=Count("plan_id", distinct=True, filter=Q(
            plan__closed_at__isnull=True, status__in=("assigned", "collected", "in_transit"),
        )),
        **{code: Count("pk", filter=Q(status=code)) for code in statuses},
    )
    return {
        "day": day, "total": counts["total"], "active_routes": counts["active_routes"],
        "query": urlencode(params),
        "route_query": urlencode({key: value for key, value in params.items() if key != "current"}),
        "cards": [{"code": code, "label": STATUSES[code], "count": counts[code],
                   "query": urlencode({**params, "status": code})} for code in statuses],
    }


def deliveries(user, params):
    rows = delivery_rows(user, params).select_related("assignee", "order", "plan", "warehouse_return")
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
        "completion_temperature_c": (format(row.completion_temperature_c, ".2f")
                                     if row.completion_temperature_c is not None else None),
        "attempt": row.attempt, "current_attempt": row.is_current, "version": row.version,
        "can_retry": bool(returned and returned.status == "assessed" and returned.decision == REDISPATCH_DECISION
                          and may_release(returned)),
    }
