from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from . import referrals
from .access import staff_role
from .contracts import Problem, bad_input, check_version, forbidden, missing, natural, operation_key, text_field
from .fulfillment import require_role
from .models import Audit, Cancellation, NotificationReceipt, Order, Outbox, WarehouseReturn
from .order_tracking import STAGE_LABELS
from .redelivery import REDISPATCH_DECISION, may_release
from .sales import audit, visible_orders


EVENT_LABELS = {
    "accept": STAGE_LABELS["accepted"],
    "confirm": STAGE_LABELS["confirmed"],
    "delivery_depart": STAGE_LABELS["in_transit"],
    "delivery_deliver": STAGE_LABELS["delivered"],
    "delivery_partial": STAGE_LABELS["partial"],
    "delivery_fail": STAGE_LABELS["failed"],
    "delivery_retry": STAGE_LABELS["retry"],
    "order_cancel_local": STAGE_LABELS["cancelled"],
    "claim_review": "Претензия рассматривается",
    "claim_accept": "Претензия одобрена",
    "claim_reject": "Претензия отклонена",
    "cancel_request": "Запрос на отмену зарегистрирован",
    "cancel_review": "Запрос на отмену рассмотрен",
}
RETURN_DECISIONS = {
    "quarantine": "Карантин", "dispose_review": "Передать на рассмотрение списания",
    "accounting_review": "Передать на учётную проверку",
    REDISPATCH_DECISION: "Разрешить повторную доставку",
}


def return_tasks(user):
    require_role(user, "warehouse", "quality")
    return WarehouseReturn.objects.select_related("delivery").order_by("-created_at", "pk")


def return_view(row):
    return {"id": str(row.pk), "order_id": str(row.delivery.order_id), "delivery_id": str(row.delivery_id),
            "status": row.status, "version": row.version, "expected_lines": row.expected_lines,
            "actual_lines": row.actual_lines, "decision": row.decision,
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


@transaction.atomic
def receive_return(user, return_id, data):
    require_role(user, "warehouse")
    row = lock_return(return_id, data, "expected")
    lines = data.get("actual_lines")
    if not isinstance(lines, list) or len(lines) != len(row.expected_lines):
        raise bad_input("actual_lines")
    actual = {}
    for line in lines:
        if not isinstance(line, dict):
            raise bad_input("actual_lines")
        sku = text_field(line, "sku", 64)
        if sku in actual or sku not in row.expected_lines:
            raise bad_input("actual_lines")
        actual[sku] = natural(line, "quantity", 0, row.expected_lines[sku])
    reason = text_field(data, "reason", 400, required=actual != row.expected_lines)
    row.status = "received"
    row.actual_lines = actual
    row.version += 1
    row.received_at = timezone.now()
    row.save(update_fields=("status", "actual_lines", "version", "received_at"))
    audit(row.delivery.order, user, "warehouse_receive", "expected", row.status, reason)
    return return_view(row)


@transaction.atomic
def assess_return(user, return_id, data):
    require_role(user, "quality")
    row = lock_return(return_id, data, "received")
    decision = text_field(data, "decision", 24)
    if decision not in RETURN_DECISIONS:
        raise bad_input("decision")
    if decision == REDISPATCH_DECISION and not may_release(row):
        raise Problem("invalid_transition", "Повтор доступен после полного возврата неудачной доставки в демо.", 409)
    reason = text_field(data, "reason", 400)
    row.status = "assessed"
    row.decision = decision
    row.version += 1
    row.assessed_at = timezone.now()
    row.save(update_fields=("status", "decision", "version", "assessed_at"))
    audit(row.delivery.order, user, "warehouse_quality", "received", decision, reason)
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
    row = Cancellation.objects.select_for_update().filter(pk=cancellation_id).first()
    if row is None:
        raise missing()
    check_version(row, data)
    action = text_field(data, "action", 16)
    if row.status != "pending_review" or action not in {"reject", "external", "cancel_local"}:
        raise Problem("invalid_transition", "Действие недоступно для этого запроса.", 409)
    row.review_reason = text_field(data, "reason", 400)
    if action == "cancel_local":
        cancel_before_export(row.order_id, user)
    row.status = {"reject": "rejected", "external": "external_pending", "cancel_local": "cancelled"}[action]
    row.version += 1
    row.save(update_fields=("status", "version", "review_reason"))
    audit(row.order, user, "cancel_review", "pending_review", row.status, row.review_reason)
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


def notifications(user):
    orders = visible_orders(user)
    if staff_role(user):
        raise forbidden()
    receipts = NotificationReceipt.objects.filter(event_id=OuterRef("pk"), user=user)
    return Audit.objects.filter(order__in=orders, action__in=EVENT_LABELS).annotate(
        already_read=Exists(receipts),
    ).order_by("-happened_at", "-pk")


def notification_view(event):
    return {"id": event.pk, "order_id": str(event.order_id), "event": event.action,
            "label": EVENT_LABELS[event.action], "read": event.already_read, "created_at": event.happened_at.isoformat()}


def mark_notification(user, event_id):
    if not notifications(user).filter(pk=event_id).exists():
        raise missing()
    NotificationReceipt.objects.get_or_create(user=user, event_id=event_id)
    return {"id": event_id, "read": True}
