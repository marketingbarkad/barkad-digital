import re
from datetime import datetime
from uuid import UUID

from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .contracts import Problem, bad_input, check_version, forbidden, missing, text_field
from .models import Audit, Order, Outbox, Product, StockRejection, StockUpdate
from .sales import InvalidStockOrderReference, audit


ORDER_CURSOR_SALT = "commerce.exchange.pending-orders"
ERROR_STATES = {"transport": "transport_error", "data": "data_error", "unknown": "unknown"}
QUEUE_STATES = {
    "pending": "В очереди",
    "acknowledged": "Подтверждён в 1С",
    "transport_error": "Ошибка связи",
    "data_error": "Ошибка данных",
    "unknown": "Результат неизвестен",
    "cancelled": "Отменён до передачи",
}


def pending_messages():
    return Outbox.objects.filter(acknowledged_at__isnull=True, state="pending").order_by("created_at", "pk")


def event_view(event):
    return {"id": str(event.pk), "type": "order.accepted", "schema_version": 1,
            "version": event.version, "payload": event.payload}


@transaction.atomic
def exported_page(offset, limit, *, cursor=None):
    pending = pending_messages().select_for_update()
    if cursor:
        if len(cursor) > 256:
            raise bad_input("cursor")
        try:
            timestamp, event_id = signing.loads(cursor, salt=ORDER_CURSOR_SALT)
            created_at = datetime.fromisoformat(timestamp)
            pk = UUID(event_id)
        except (signing.BadSignature, TypeError, ValueError):
            raise bad_input("cursor") from None
        pending = pending.filter(Q(created_at__gt=created_at) | Q(created_at=created_at, pk__gt=pk))
    rows = list(pending[offset:offset + limit + 1])
    page = rows[:limit]
    new_ids = [row.pk for row in page if row.first_exposed_at is None]
    if new_ids:
        Outbox.objects.filter(pk__in=new_ids).update(first_exposed_at=timezone.now())
    result = {"items": [event_view(row) for row in page]}
    has_more = len(rows) > limit
    if cursor is None:
        result["next_offset"] = offset + limit if has_more else None
    else:
        result["next_cursor"] = None
        if has_more:
            last = page[-1]
            result["next_cursor"] = signing.dumps((last.created_at.isoformat(), str(last.pk)), salt=ORDER_CURSOR_SALT)
    return result


def require_operator(user):
    if not user or not user.has_perm("commerce.operate_exchange"):
        raise forbidden()


def search_stock_rows(rows, query):
    if query:
        return rows.filter(Q(sku__icontains=query) | Q(external_id__icontains=query))
    return rows


def stock_history(user, query):
    require_operator(user)
    return search_stock_rows(StockUpdate.objects.order_by("-applied_at", "-pk"), query)


def stock_rejections(user, query):
    require_operator(user)
    return search_stock_rows(StockRejection.objects.order_by("-rejected_at", "-pk"), query)


STOCK_INPUT_REASONS = {
    "external_id": StockRejection.Reason.INVALID_PRODUCT,
    "available": StockRejection.Reason.INVALID_QUANTITY,
    "version": StockRejection.Reason.INVALID_VERSION,
    "reflected_order_ids": StockRejection.Reason.INVALID_ORDER_LIST,
}


def submitted_number(data, field, maximum):
    value = data.get(field)
    return value if type(value) is int and 0 <= value <= maximum else None


def record_stock_rejection(data, problem):
    if isinstance(problem, InvalidStockOrderReference):
        reason = StockRejection.Reason.INVALID_ORDER_REFERENCE
    elif problem.code == "not_found":
        reason = StockRejection.Reason.UNKNOWN_PRODUCT
    elif problem.code == "external_version_conflict":
        reason = StockRejection.Reason.CONFLICT
    else:
        invalid_field = next(iter(problem.details.get("field_errors", {})), None)
        reason = STOCK_INPUT_REASONS.get(invalid_field)
    if reason is None:
        return

    submitted_id = data.get("external_id")
    external_id = submitted_id.strip() if isinstance(submitted_id, str) else ""
    if len(external_id) > 160 or not external_id.isprintable():
        external_id = ""
    sku = ""
    if external_id and reason != StockRejection.Reason.UNKNOWN_PRODUCT:
        sku = Product.objects.filter(external_id=external_id).values_list("sku", flat=True).first() or ""
    StockRejection.objects.create(
        reason=reason, external_id=external_id, sku=sku,
        version=submitted_number(data, "version", 9_223_372_036_854_775_807),
        available=submitted_number(data, "available", 2_147_483_647),
    )


def operator_queue(user, state=None):
    require_operator(user)
    rows = Outbox.objects.order_by("-created_at", "pk")
    if state:
        if state not in QUEUE_STATES:
            raise bad_input("state")
        if state == "acknowledged":
            return rows.filter(acknowledged_at__isnull=False)
        return rows.filter(state=state, acknowledged_at__isnull=True)
    return rows


def queue_view(event):
    return {
        "id": str(event.pk), "order_id": str(event.order_id),
        "state": "acknowledged" if event.acknowledged_at else event.state, "version": event.version,
        "failures": event.failures, "error_code": event.error_code, "created_at": event.created_at.isoformat(),
        "updated_at": event.updated_at.isoformat() if event.updated_at else None,
    }


HISTORY_ACTIONS = {
    "1c_failure": "Ошибка передачи",
    "1c_retry": "Повтор запущен",
    "order_cancel_local": "Отменён до передачи",
}


def order_history(user, event_id):
    event = operator_queue(user).defer("payload").filter(pk=event_id).first()
    if event is None:
        raise missing()

    timeline = [{"at": event.created_at, "label": "Поставлен в очередь"}]
    if event.first_exposed_at:
        timeline.append({"at": event.first_exposed_at, "label": "Впервые выдан адаптеру"})
    changes = (Audit.objects.filter(order_id=event.order_id, action__in=HISTORY_ACTIONS)
               .select_related("actor").order_by("happened_at", "pk"))
    timeline.extend({
        "at": change.happened_at, "label": HISTORY_ACTIONS[change.action],
        "reason": change.reason, "actor": change.actor.get_username() if change.actor_id else "",
    } for change in changes)
    elapsed_seconds = None
    if event.acknowledged_at:
        timeline.append({"at": event.acknowledged_at, "label": "Подтверждён в 1С"})
        if event.first_exposed_at and event.first_exposed_at <= event.acknowledged_at:
            elapsed_seconds = int((event.acknowledged_at - event.first_exposed_at).total_seconds())
    return {
        "event": event, "timeline": sorted(timeline, key=lambda entry: entry["at"]),
        "elapsed_seconds": elapsed_seconds,
    }


def locked_event(event_id, data):
    event = Outbox.objects.select_for_update().filter(pk=event_id).first()
    if event is None:
        raise missing()
    check_version(event, data)
    if event.acknowledged_at:
        raise Problem("already_acknowledged", "Сообщение уже подтверждено.", 409)
    return event


def record(event, actor, action, state, reason):
    order = Order.objects.select_for_update().get(pk=event.order_id)
    previous = order.exchange_status
    order.exchange_status = state
    order.save(update_fields=("exchange_status",))
    audit(order, actor, action, previous, state, reason)


@transaction.atomic
def failure(event_id, data):
    event = locked_event(event_id, data)
    if event.state != "pending":
        raise Problem("exchange_not_pending", "Сообщение уже ожидает разбора.", 409)
    kind = text_field(data, "kind", 20)
    error_code = text_field(data, "error_code", 40)
    if kind not in ERROR_STATES:
        raise bad_input("kind")
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,39}", error_code):
        raise bad_input("error_code")
    event.state = ERROR_STATES[kind]
    event.failures += 1
    event.error_code = error_code
    event.updated_at = timezone.now()
    event.version += 1
    event.save(update_fields=("state", "failures", "error_code", "updated_at", "version"))
    record(event, None, "1c_failure", event.state, error_code)
    return queue_view(event)


@transaction.atomic
def retry(user, event_id, data):
    operator_queue(user)
    event = locked_event(event_id, data)
    reason = text_field(data, "reason", 400)
    if event.state == "unknown":
        raise Problem("exchange_unknown", "Сначала сверяйте результат с учётной системой.", 409)
    if event.state not in {"transport_error", "data_error"}:
        raise Problem("exchange_not_failed", "Повтор доступен для сообщения с ошибкой.", 409)
    event.state = "pending"
    event.error_code = ""
    event.updated_at = timezone.now()
    event.version += 1
    event.save(update_fields=("state", "error_code", "updated_at", "version"))
    record(event, user, "1c_retry", "pending", reason)
    return queue_view(event)
