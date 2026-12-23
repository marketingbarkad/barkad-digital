from uuid import UUID

from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from . import dispatch, referrals
from .access import staff_role
from .claim_discussion import COMMENT_EVENT, allowed_claims
from .contracts import (Problem, bad_input, check_version, forbidden, identity, missing, natural,
                        operation_key, temperature_celsius, text_field)
from .fulfillment import PICKING_READY_ACTIONS, require_role
from .models import (Audit, Cancellation, Claim, Delivery, NotificationReceipt, Order, Outbox, Picking,
                     ReturnMeasurement, UnidentifiedReturn, WarehouseReturn)
from .order_tracking import STAGE_LABELS
from .redelivery import REDISPATCH_DECISION, may_release
from .sales import audit, office_orders, visible_orders


EVENT_LABELS = {
    "accept": STAGE_LABELS["accepted"],
    "confirm": STAGE_LABELS["confirmed"],
    "delivery_depart": STAGE_LABELS["in_transit"],
    "delivery_deliver": STAGE_LABELS["delivered"],
    "delivery_partial": STAGE_LABELS["partial"],
    "delivery_fail": STAGE_LABELS["failed"],
    "delivery_retry": STAGE_LABELS["retry"],
    "order_cancel_local": STAGE_LABELS["cancelled"],
    "order_cancel_external": STAGE_LABELS["cancelled"],
    "claim_review": "Претензия рассматривается",
    "claim_accept": "Претензия одобрена",
    "claim_reject": "Претензия отклонена",
    "cancel_request": "Запрос на отмену зарегистрирован",
    "cancel_review": "Запрос на отмену рассмотрен",
}
CLAIM_DECISION_EVENTS = {"claim_review", "claim_accept", "claim_reject"}
SHIPPING_READY_LABEL = "Заказ готов к отгрузке"
ROUTE_CANCELLATION_LABEL = "Заказ отменён и исключён из маршрута"
RETURN_CONDITIONS = {"unknown": "Не определено", "intact": "Без видимых повреждений", "damaged": "Повреждён"}
RETURN_DECISIONS = {
    "recheck": "Дополнительная проверка", "reject": "Отклонить возврат",
    "quarantine": "Карантин", "dispose_review": "Передать на рассмотрение списания",
    "accounting_review": "Передать на учётную проверку",
    REDISPATCH_DECISION: "Разрешить повторную доставку",
}


def return_tasks(user):
    require_role(user, "warehouse", "quality", "director")
    return WarehouseReturn.objects.select_related("delivery").order_by("-created_at", "pk")


def unidentified_returns(user):
    require_role(user, "warehouse", "quality", "director")
    return (UnidentifiedReturn.objects.filter(warehouse_return__isnull=True)
            .select_related("registered_by").order_by("created_at", "pk"))


def return_condition(data):
    condition = text_field(data, "condition", 12, required=False) or "unknown"
    if condition not in RETURN_CONDITIONS:
        raise bad_input("condition")
    return condition


def register_unidentified_return(user, data):
    require_role(user, "warehouse")
    fields = {
        "reported_product": text_field(data, "reported_product", 120, required=False),
        "quantity": natural(data, "quantity"),
        "condition": return_condition(data),
        "notes": text_field(data, "notes", 400),
        "registered_by_id": user.pk,
    }
    registration_id = data.get("registration_id")
    if not registration_id:
        return UnidentifiedReturn.objects.create(**fields)
    entry, created = UnidentifiedReturn.objects.get_or_create(pk=identity(registration_id), defaults=fields)
    if not created and any(getattr(entry, name) != value for name, value in fields.items()):
        raise Problem("idempotency_conflict", "Ключ уже использован для другого запроса.", 409)
    return entry


@transaction.atomic
def identify_return(user, data):
    require_role(user, "warehouse")
    entry_id = identity(data.get("entry_id"))
    delivery_id = identity(data.get("delivery_id"))
    resolution = text_field(data, "resolution", 400)
    entry = UnidentifiedReturn.objects.select_for_update().filter(pk=entry_id).first()
    if entry is None:
        raise missing()
    if entry.warehouse_return_id:
        raise Problem("invalid_transition", "Поставка по этому возврату уже установлена.", 409)
    row = WarehouseReturn.objects.select_for_update().filter(delivery_id=delivery_id).first()
    if row is None:
        raise missing()
    entry.warehouse_return = row
    entry.identified_by = user
    entry.identified_at = timezone.now()
    entry.resolution = resolution
    entry.save(update_fields=("warehouse_return", "identified_by", "identified_at", "resolution"))


def return_view(row):
    return {"id": str(row.pk), "order_id": str(row.delivery.order_id), "delivery_id": str(row.delivery_id),
            "status": row.status, "version": row.version, "expected_lines": row.expected_lines,
            "actual_lines": row.actual_lines, "decision": row.decision,
            "conditions": row.conditions or {}, "transport_notes": row.transport_notes,
            **({"acceptance": row.delivery.acceptance} if row.delivery.acceptance else {}),
            "received_at": row.received_at.isoformat() if row.received_at else None,
            "assessed_at": row.assessed_at.isoformat() if row.assessed_at else None}


def lock_return(return_id, data, status):
    row = WarehouseReturn.objects.select_for_update().filter(pk=return_id).first()
    if row is None:
        raise missing()
    check_version(row, data)
    if row.status != status:
        raise Problem("invalid_transition", "Действие недоступно на этом этапе возврата.", 409)
    return row


def record_return_measurement(event, temperature, minutes=None):
    if temperature is not None or minutes is not None:
        ReturnMeasurement.objects.create(audit=event, temperature_c=temperature, minutes_outside_storage=minutes)


@transaction.atomic
def receive_return(user, return_id, data):
    require_role(user, "warehouse")
    row = lock_return(return_id, data, "expected")
    lines = data.get("actual_lines")
    if not isinstance(lines, list) or len(lines) != len(row.expected_lines):
        raise bad_input("actual_lines")
    actual = {}
    conditions = {}
    for line in lines:
        if not isinstance(line, dict):
            raise bad_input("actual_lines")
        sku = text_field(line, "sku", 64)
        if sku in actual or sku not in row.expected_lines:
            raise bad_input("actual_lines")
        actual[sku] = natural(line, "quantity", 0, row.expected_lines[sku])
        condition = return_condition(line)
        if actual[sku]:
            conditions[sku] = condition
    reason = text_field(data, "reason", 400, required=actual != row.expected_lines)
    temperature = temperature_celsius(data.get("temperature_c"))
    minutes = None
    if data.get("minutes_outside_storage") is not None:
        minutes = natural(data, "minutes_outside_storage", minimum=0)
    row.status = "received"
    row.actual_lines = actual
    row.conditions = conditions
    row.transport_notes = text_field(data, "transport_notes", 400, required=False)
    row.version += 1
    row.received_at = timezone.now()
    row.save(update_fields=("status", "actual_lines", "conditions", "transport_notes", "version", "received_at"))
    event = audit(row.delivery.order, user, "warehouse_receive", "expected", row.status, reason, delivery=row.delivery)
    record_return_measurement(event, temperature, minutes)
    return return_view(row)


@transaction.atomic
def assess_return(user, return_id, data):
    require_role(user, "quality")
    row = lock_return(return_id, data, "received")
    decision = text_field(data, "decision", 24)
    if decision not in RETURN_DECISIONS:
        raise bad_input("decision")
    if decision == REDISPATCH_DECISION and not may_release(row):
        raise Problem("invalid_transition", "Для повтора в демо нужен полный возврат после сбоя и отметка об отсутствии повреждений по каждой позиции.", 409)
    reason = text_field(data, "reason", 400)
    temperature = temperature_celsius(data.get("temperature_c"))
    row.status = "received" if decision == "recheck" else "assessed"
    row.decision = decision
    row.version += 1
    row.assessed_at = timezone.now() if row.status == "assessed" else None
    row.save(update_fields=("status", "decision", "version", "assessed_at"))
    event = audit(row.delivery.order, user, "warehouse_quality", "received", decision, reason, delivery=row.delivery)
    record_return_measurement(event, temperature)
    return return_view(row)


def cancellation_view(row):
    return {"id": str(row.pk), "order_id": str(row.order_id), "status": row.status, "version": row.version,
            "reason": row.reason, "review_reason": row.review_reason, "created_at": row.created_at.isoformat()}


@transaction.atomic
def request_cancellation(user, order_id, data, key):
    operation_key(key)
    reason = text_field(data, "reason", 400)
    order = visible_orders(user).select_for_update().filter(pk=order_id).first()
    if order is None:
        raise missing()
    replay = order.cancellations.filter(idempotency_key=key).first()
    if replay:
        if replay.reason != reason or replay.user_id != user.pk:
            raise Problem("idempotency_conflict", "Ключ уже использован для другого запроса.", 409)
        return cancellation_view(replay), 200
    check_version(order, data)
    if order.status in {"fulfilled", "cancelled"}:
        raise Problem("invalid_transition", "На этом этапе используйте претензию по поставке.", 409)
    if order.cancellations.filter(status__in=["pending_review", "external_pending"]).exists():
        raise Problem("cancellation_exists", "Запрос уже рассматривается.", 409)
    row = order.cancellations.create(user=user, reason=reason, idempotency_key=key)
    audit(order, user, "cancel_request", "", row.status)
    return cancellation_view(row), 202


def cancellations(user):
    return Cancellation.objects.filter(order__in=visible_orders(user)).order_by("-created_at", "pk")


@transaction.atomic
def decide_cancellation(user, cancellation_id, data):
    require_role(user, "manager")
    row = cancellations(user).select_for_update().filter(pk=cancellation_id).first()
    if row is None:
        raise missing()
    check_version(row, data)
    action = text_field(data, "action", 16)
    allowed = {"pending_review": {"reject", "external", "cancel_local"},
               "external_pending": {"confirm_external"}}
    if action not in allowed.get(row.status, ()):
        raise Problem("invalid_transition", "Действие недоступно для этого запроса.", 409)
    row.review_reason = text_field(data, "reason", 400)
    if action == "cancel_local":
        cancel_before_export(row.order_id, user)
    elif action == "confirm_external":
        confirm_external_cancellation(row.order_id, user, row.review_reason)
    previous = row.status
    row.status = {"reject": "rejected", "external": "external_pending",
                  "cancel_local": "cancelled", "confirm_external": "cancelled"}[action]
    row.version += 1
    row.save(update_fields=("status", "version", "review_reason"))
    audit(row.order, user, "cancel_review", previous, row.status, row.review_reason)
    return cancellation_view(row)


def cancel_before_export(order_id, actor):
    event = Outbox.objects.select_for_update().filter(order_id=order_id).first()
    order = Order.objects.select_for_update().get(pk=order_id)
    pending = (event is not None and event.state == "pending" and event.first_exposed_at is None
               and event.acknowledged_at is None and order.exchange_status == "pending")
    payment_uncharged = order.payment_status == "unpaid" or order.payment_method == "bonuses"
    if not (pending and payment_uncharged and order.status == "accepted" and order.pricing.get("bonus_minor")):
        raise Problem("invalid_transition", "Локальная отмена доступна для бонусного заказа до выдачи в 1С.", 409)
    referrals.restore(order)
    order.lines.update(held=False)
    order.status = order.exchange_status = "cancelled"
    if order.payment_method == "bonuses":
        order.payment_status = "refunded"
    order.version += 1
    order.save(update_fields=("status", "exchange_status", "payment_status", "version"))
    event.state = "cancelled"
    event.updated_at = timezone.now()
    event.version += 1
    event.save(update_fields=("state", "updated_at", "version"))
    audit(order, actor, "order_cancel_local", "accepted", "cancelled")


def externally_cancellable(order):
    return (order.status == "confirmed" and order.exchange_status == "acknowledged"
            and order.payment_method == "cash_on_delivery" and order.payment_status == "unpaid"
            and not order.pricing.get("bonus_minor") and not hasattr(order, "retailreceipt"))


def support_cancellations(user):
    assigned_stop = Delivery.objects.filter(order_id=OuterRef("order_id"), is_current=True, attempt=1,
                                            plan__isnull=False, position__isnull=False, status="assigned")
    return (Cancellation.objects.filter(order__in=office_orders(user)).order_by("-created_at", "pk")
            .select_related("order__picking", "order__retailreceipt", "order__outbox")
            .annotate(assigned_stop=Exists(assigned_stop)))


def confirm_external_cancellation(order_id, actor, reason):
    dispatch.cancel_stop(order_id, actor, reason)
    order = Order.objects.select_for_update().get(pk=order_id)
    task = Picking.objects.select_for_update().filter(order=order, status="pending").first()
    if not (task and externally_cancellable(order)):
        raise Problem("invalid_transition", "Подтверждение доступно до начала сборки для заказа без предоплаты и бонусов.", 409)
    task.status = "cancelled"
    task.version += 1
    task.save(update_fields=("status", "version"))
    order.lines.update(held=False)
    order.status = "cancelled"
    order.version += 1
    order.save(update_fields=("status", "version"))
    audit(order, actor, "order_cancel_external", "confirmed", "cancelled", reason)


def notifications(user, *, site=None):
    role = staff_role(user)
    if role in {"courier", "expediter"}:
        events = Audit.objects.filter(
            action__in=(dispatch.CANCEL_STOP, "delivery_retry"),
            delivery__assignee=user,
            order__site__isnull=role == "courier",
        )
    elif role == "logist":
        events = Audit.objects.filter(action__in=PICKING_READY_ACTIONS, current="ready")
    elif role == "manager" or not role:
        audience = Q(pk__in=[])
        if role is None:
            audience |= Q(order__in=visible_orders(user), action__in=EVENT_LABELS, recipient__isnull=True)
        if role == "manager" or not user.is_staff:
            audience |= Q(action=COMMENT_EVENT, recipient=user, claim__in=allowed_claims(user),
                          claim__line__order_id=F("order_id")) & ~Q(actor=user)
        events = Audit.objects.filter(audience)
    else:
        raise forbidden()
    if site is not None:
        events = events.filter(order__site=site)
    receipts = NotificationReceipt.objects.filter(event_id=OuterRef("pk"), user=user)
    return events.annotate(
        already_read=Exists(receipts),
    ).order_by("-happened_at", "-pk")


def notification_view(event):
    if event.action == dispatch.CANCEL_STOP:
        label = ROUTE_CANCELLATION_LABEL
    elif event.action in PICKING_READY_ACTIONS:
        label = SHIPPING_READY_LABEL
    elif event.action == COMMENT_EVENT:
        label = "Новый комментарий к претензии"
    else:
        label = EVENT_LABELS[event.action]
    data = {"id": event.pk, "order_id": str(event.order_id), "event": event.action,
            "label": label, "read": event.already_read, "created_at": event.happened_at.isoformat()}
    if event.action == COMMENT_EVENT:
        data.update(claim_id=str(event.claim_id), destination="claim_discussion")
    elif event.action in CLAIM_DECISION_EVENTS:
        claim_id = notification_claim_id(event)
        if claim_id is not None:
            data["claim_id"] = str(claim_id)
    return data


def notification_claim_id(event):
    # Claim decisions record a canonical reference in the audit reason.
    prefix, separator, value = event.reason.partition("=")
    if prefix != "claim_id" or not separator:
        return None
    try:
        claim_id = UUID(value)
    except ValueError:
        return None
    if value == str(claim_id) and Claim.objects.filter(
        pk=claim_id, line__order_id=event.order_id, line__order__site__isnull=False,
    ).exists():
        return claim_id
    return None


def mark_notification(user, event_id, *, site=None):
    if not notifications(user, site=site).filter(pk=event_id).exists():
        raise missing()
    NotificationReceipt.objects.get_or_create(user=user, event_id=event_id)
    return {"id": event_id, "read": True}
