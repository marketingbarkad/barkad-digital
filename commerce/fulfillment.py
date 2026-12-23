import hashlib
import json
from datetime import date
from datetime import timezone as datetime_timezone

from django.contrib.auth import get_user_model
from django.conf import settings
from django.db import transaction
from django.db.models import Case, F, Prefetch, Q, Sum, When
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import delivery_review, order_tracking, referrals, retail_rewards, site_options

from .access import financial_sites, staff_role
from .contracts import Problem, bad_input, check_version, forbidden, identity, missing, natural, operation_key, temperature_celsius, text_field
from .models import (Claim, ClaimDecision, Delivery, DeliveryActionReceipt, DeliveryHandoff, Order,
                     Picking, PickingCheck, StaffProfile, WarehouseReturn)
from .sales import audit, order_view, require_user, visible_orders


def require_role(user, *roles):
    require_user(user)
    if staff_role(user) not in roles:
        raise forbidden()


def conflict(message):
    return Problem("invalid_transition", message, 409)


def order_confirmation_blocker(order):
    if order.status != "accepted" or order.exchange_status != "acknowledged":
        return "Подтверждение доступно после регистрации заказа в 1С."
    if order.payment_method == "gopay" and not (settings.BARKAD_DEMO and order.payment_status == "test_paid"):
        return "Дождитесь подтверждения оплаты GoPay."
    return ""


@transaction.atomic
def order_action(user, order_id, data):
    require_role(user, "manager")
    order = visible_orders(user).select_for_update().filter(pk=identity(order_id)).first()
    if order is None:
        raise missing()
    check_version(order, data)
    action = text_field(data, "action", 32)
    if action != "confirm":
        raise conflict("Подтверждение доступно после регистрации заказа в 1С.")
    if blocker := order_confirmation_blocker(order):
        raise conflict(blocker)
    previous = order.status
    order.status = "confirmed"
    order.version += 1
    order.save(update_fields=("status", "version"))
    Picking.objects.create(order=order)
    audit(order, user, action, previous, order.status)
    return order_view(order)


PICKING_LABELS = {"pending": "Ожидает сборки", "working": "В работе", "ready": "Готово",
                  "handed_off": "Передано", "discrepancy": "Расхождение",
                  "quality_pending": "На проверке качества"}
DELIVERY_ACTIONS = {
    "assigned": ("collect",),
    "collected": ("depart",),
    "in_transit": ("deliver", "partial", "fail"),
}
DELIVERY_STATES = {"depart": "in_transit", "deliver": "delivered",
                   "partial": "partial", "fail": "failed"}


def counted_quantities(order, data, *, allow_excess=False):
    expected = dict(order.lines.values_list("sku", "quantity"))
    rows = data.get("actual_lines")
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise bad_input("actual_lines")
    actual = {}
    for row in rows:
        if not isinstance(row, dict):
            raise bad_input("actual_lines")
        sku = text_field(row, "sku", 64)
        if sku not in expected or sku in actual:
            raise bad_input("actual_lines")
        actual[sku] = natural(row, "quantity", 0) if allow_excess else natural(row, "quantity", 0, expected[sku])
    return actual, expected


def picking_lot_expiration(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return value
    except (TypeError, ValueError):
        pass
    raise Problem("invalid_input", "Укажите срок годности партии в формате ГГГГ-ММ-ДД.",
                  field_errors={"expires_on": "invalid"})


def picking_lots(rows, actual):
    by_sku = {}
    for row in rows:
        sku = row["sku"].strip()
        supplied = row.get("lots", [])
        if not isinstance(supplied, list) or len(supplied) > actual[sku]:
            raise bad_input("lots")
        if not supplied:
            continue
        codes = set()
        lots = []
        for entry in supplied:
            if not isinstance(entry, dict):
                raise bad_input("lots")
            code = text_field(entry, "code", 64)
            if code in codes or not code.isprintable():
                raise bad_input("lots")
            codes.add(code)
            lot = {"code": code, "quantity": natural(entry, "quantity", 1, actual[sku])}
            if "expires_on" in entry:
                lot["expires_on"] = picking_lot_expiration(entry["expires_on"])
            lots.append(lot)
        if sum(lot["quantity"] for lot in lots) != actual[sku]:
            raise Problem("invalid_input", "Сумма количеств по партиям должна совпадать с количеством при сборке.",
                          field_errors={"lots": "quantity_mismatch"})
        by_sku[sku] = lots
    return by_sku


def confirmed_quantities(order, data):
    actual, expected = counted_quantities(order, data)
    if actual == expected:
        raise bad_input("actual_lines")
    return actual


def partial_acceptance(data, accepted, shipped):
    details = data.get("acceptance")
    if not isinstance(details, dict):
        raise bad_input("acceptance")
    recipient = text_field(details, "recipient", 120)
    reasons = details.get("line_reasons")
    return_due = {sku: quantity - accepted[sku] for sku, quantity in shipped.items()}
    if not isinstance(reasons, dict) or reasons.keys() != {sku for sku in return_due if return_due[sku]}:
        raise bad_input("line_reasons")
    return {"recipient": recipient, "lines": [
        {"sku": sku, "shipped": shipped[sku], "accepted": accepted[sku], "return_due": return_due[sku],
         "reason": text_field(reasons, sku, 300) if return_due[sku] else ""}
        for sku in sorted(shipped)
    ]}


PICKING_READY_ACTIONS = ("picking_submit", "picking_quality", "picking_ready")
PACKAGING_CHECKS = {"packaging_intact": "Упаковка целая", "label_readable": "Маркировка читаема"}
QUALITY_CHECKS = {**PACKAGING_CHECKS, "items_match": "Товар соответствует заказу",
                  "quantity_verified": "Количество проверено"}


def picking_check_values(data, field, labels):
    checks = data.get(field)
    if not isinstance(checks, dict) or checks.keys() != labels.keys():
        raise bad_input(field)
    if any(type(value) is not bool for value in checks.values()):
        raise bad_input(field)
    return checks


def record_picking_check(task, actor, action, previous, reason, checks=None, *, temperature_c=None):
    event = audit(task.order, actor, action, previous, task.status, reason)
    if checks is not None:
        PickingCheck.objects.create(task=task, audit=event, checks=checks, actual_lines=task.actual_lines,
                                    lots=task.lots, temperature_c=temperature_c)


def picking_view(task):
    return {"id": str(task.pk), "order_id": str(task.order_id), "status": task.status,
            "status_label": PICKING_LABELS[task.status], "version": task.version, "actual_lines": task.actual_lines,
            "lots": task.lots, "assignee_id": task.assignee_id, "quality_required": task.quality_required,
            "priority": task.priority, "warehouse": task.warehouse, "due_at": task.due_at,
            "lines": list(task.order.lines.order_by("sku").values("sku", "name", "quantity", "unit"))}


def visible_picking(user):
    require_role(user, "warehouse")
    return Picking.objects.filter(Q(assignee__isnull=True) | Q(assignee=user)).exclude(status="cancelled")


def filter_picking_priority(rows, priority):
    if not priority:
        return rows
    if priority not in Picking.Priority.values:
        raise bad_input("priority")
    return rows.filter(priority=priority)


def order_picking_queue(rows):
    priority_rank = Case(When(priority=Picking.Priority.HIGH, then=0),
                         When(priority=Picking.Priority.NORMAL, then=1), default=2)
    return rows.order_by(priority_rank, F("due_at").asc(nulls_last=True), "order__created_at", "pk")


def picking_deadline(data):
    if data["due_at"] is None:
        return None
    value = text_field(data, "due_at", 40)
    try:
        deadline = parse_datetime(value)
        if deadline is not None and timezone.is_aware(deadline):
            return deadline.astimezone(datetime_timezone.utc)
    except (ValueError, OverflowError):
        pass
    raise bad_input("due_at")


@transaction.atomic
def assign_picking(user, order_id, data):
    require_role(user, "warehouse")
    assignee = natural(data, "assignee_id")
    dispatch = user.has_perm("commerce.dispatch_picking")
    planning_fields = {"priority", "warehouse", "due_at"} & data.keys()
    if not dispatch and (assignee != user.pk or planning_fields):
        raise forbidden()
    row = Picking.objects.select_for_update().filter(order_id=order_id).first()
    if row is None or not dispatch and row.assignee_id not in (None, user.pk):
        raise missing()
    check_version(row, data)
    if row.status != "pending":
        raise conflict("Назначение меняется до начала сборки.")
    if not get_user_model().objects.filter(pk=assignee, is_active=True, staff_profile__role="warehouse").exists():
        raise bad_input("assignee_id")
    gated = data.get("quality_required", False)
    if type(gated) is not bool or (row.quality_required and not gated and not dispatch):
        raise bad_input("quality_required")
    previous = row.assignee_id
    row.assignee_id, row.quality_required = assignee, gated
    before = {field: getattr(row, field) for field in sorted(planning_fields)}
    if "priority" in planning_fields:
        row.priority = text_field(data, "priority", 6)
        if row.priority not in Picking.Priority.values:
            raise bad_input("priority")
    if "warehouse" in planning_fields:
        row.warehouse = text_field(data, "warehouse", 80, required=False)
    if "due_at" in planning_fields:
        row.due_at = picking_deadline(data)
    changes = [f"{field}: {old} → {getattr(row, field)}" for field, old in before.items()
               if old != getattr(row, field)]
    row.version += 1
    row.save(update_fields=("assignee", "quality_required", "version", *before))
    audit(row.order, user, "picking_assign", str(previous or ""), str(assignee), " | ".join(changes))
    return picking_view(row)


@transaction.atomic
def picking_action(user, order_id, data):
    task = visible_picking(user).select_for_update().filter(order_id=identity(order_id)).first()
    if task is None:
        raise missing()
    check_version(task, data)
    action = text_field(data, "action", 32)
    transitions = {
        ("pending", "start"): "working", ("working", "ready"): "ready",
        ("working", "discrepancy"): "discrepancy",
        ("working", "submit"): "ready", ("discrepancy", "reopen"): "working",
    }
    status = transitions.get((task.status, action))
    if status is None:
        raise conflict("Действие недоступно для текущего состояния сборки.")
    reason = ""
    checks = None
    if action == "ready":
        raise conflict("Сначала подтвердите количество, упаковку и маркировку.")
    if action == "discrepancy":
        task.actual_lines = confirmed_quantities(task.order, data)
        task.lots = picking_lots(data["actual_lines"], task.actual_lines)
        checks = {}
        reason = text_field(data, "reason", 400)
    if action == "reopen":
        task.lots = {}
        reason = text_field(data, "reason", 400)
    if action == "submit":
        actual, expected = counted_quantities(task.order, data)
        task.actual_lines = actual
        task.lots = picking_lots(data["actual_lines"], actual)
        checks = picking_check_values(data, "packaging", PACKAGING_CHECKS)
        if actual != expected or not all(checks.values()):
            status = "discrepancy"
            reason = text_field(data, "reason", 400)
        elif task.quality_required:
            status = "quality_pending"
    previous = task.status
    task.status = status
    task.version += 1
    task.save(update_fields=("status", "version", "actual_lines", "lots"))
    record_picking_check(task, user, "picking_" + action, previous, reason, checks)
    return picking_view(task)


@transaction.atomic
def inspect_picking(user, order_id, data):
    require_role(user, "quality")
    task = Picking.objects.select_for_update().filter(order_id=order_id).first()
    if task is None:
        raise missing()
    check_version(task, data)
    if task.status != "quality_pending":
        raise conflict("Задание не ожидает проверки качества.")
    decision = text_field(data, "decision", 16)
    if decision not in {"accept", "reject"}:
        raise bad_input("decision")
    reason = text_field(data, "reason", 400)
    checks = picking_check_values(data, "inspection", QUALITY_CHECKS)
    if decision == "accept" and not all(checks.values()):
        raise bad_input("inspection")
    temperature = temperature_celsius(data.get("temperature_c"))
    task.status = "ready" if decision == "accept" else "discrepancy"
    task.version += 1
    task.save(update_fields=("status", "version"))
    record_picking_check(task, user, "picking_quality", "quality_pending", reason, checks,
                         temperature_c=temperature)
    return picking_view(task)


def delivery_payment(order):
    if order.site_id is not None:
        return None
    method, status = order.payment_method, order.payment_status
    received = method == "cash_on_delivery" and getattr(order, "retailreceipt", None) is not None
    due = order.total_minor if method == "cash_on_delivery" and status == "unpaid" and not received else 0
    return {"method": method, "status": status, "cash_due_minor": due, "cash_receipt_recorded": received}


def current_handoff(delivery):
    history = delivery.handoffs.filter(collector_id=delivery.assignee_id)
    if delivery.status == "assigned":
        return history.filter(delivery_version=delivery.version).first()
    return history.filter(status="confirmed").first()


def handoff_in_progress(delivery):
    return delivery.handoffs.filter(collector_id=delivery.assignee_id, delivery_version=delivery.version,
                                    status="waiting").exists()


def warehouse_rejected_handoff(receipt):
    return bool(receipt and receipt.status == "discrepancy" and receipt.warehouse_at)


def requires_handoff_retry_approval(receipt):
    return warehouse_rejected_handoff(receipt) and not receipt.retry_approved_at


def receive_handoff(delivery, order, actor, data):
    task = Picking.objects.select_for_update().filter(order=order, status="ready").first()
    if task is None:
        raise conflict("Склад ещё не подтвердил готовность.")
    previous = current_handoff(delivery)
    if previous and previous.status == "waiting":
        raise conflict("Получение уже подтверждено. Дождитесь отметки склада.")
    latest = previous or delivery.handoffs.order_by("-pk").first()
    if requires_handoff_retry_approval(latest):
        raise conflict("Дождитесь согласования повторной передачи руководителем склада.")
    received, ordered = counted_quantities(order, data, allow_excess=True)
    # Older ready tasks may predate the requirement to record picking quantities.
    packed = task.actual_lines or ordered
    discrepancy = received != packed
    reason = text_field(data, "reason", 400, required=discrepancy)
    places = natural(data, "places", minimum=0 if discrepancy else 1)
    temperature = temperature_celsius(data.get("temperature_c"))
    delivery.version += 1
    delivery.save(update_fields=("version",))
    DeliveryHandoff.objects.create(delivery=delivery, collector=actor, delivery_version=delivery.version,
                                   status="discrepancy" if discrepancy else "waiting", packed_lines=packed,
                                   lots=task.lots, received_lines=received, places=places, reason=reason,
                                   collector_temperature_c=temperature)
    return delivery_view(delivery)


def can_handle_colleagues_handoffs(user):
    return user.has_perm("commerce.confirm_warehouse_handoff") or user.has_perm("commerce.dispatch_picking")


@transaction.atomic
def confirm_handoff(actor, delivery_id, data):
    require_role(actor, "warehouse")
    delivery = Delivery.objects.select_for_update().filter(pk=delivery_id, is_current=True).first()
    if delivery is None:
        raise missing()
    order = Order.objects.select_for_update().get(pk=delivery.order_id)
    task = Picking.objects.select_for_update().filter(order=order).first()
    if task is None or (task.assignee_id not in (None, actor.pk) and not can_handle_colleagues_handoffs(actor)):
        raise missing()
    check_version(delivery, data)
    if delivery.status != "assigned" or task.status != "ready" or order.status != "confirmed":
        raise conflict("Передача сейчас недоступна.")
    receipt = current_handoff(delivery)
    if receipt is None or receipt.status != "waiting":
        raise conflict("Нужно подтверждение исполнителя без расхождений.")
    decision = data.get("decision")
    if decision not in ("confirm", "reject"):
        raise bad_input("decision")
    receipt.warehouse_reason = text_field(data, "reason", 400, required=decision == "reject")
    receipt.warehouse_temperature_c = temperature_celsius(data.get("temperature_c"))
    receipt.warehouse_user = actor
    receipt.warehouse_at = timezone.now()
    receipt.status = "confirmed" if decision == "confirm" else "discrepancy"
    receipt.save(update_fields=("status", "warehouse_user", "warehouse_at", "warehouse_reason",
                                "warehouse_temperature_c"))
    if decision == "reject":
        return
    task.status = "handed_off"
    task.version += 1
    task.save(update_fields=("status", "version"))
    delivery.status = "collected"
    delivery.version += 1
    delivery.save(update_fields=("status", "version"))
    order.status = "in_progress"
    order.version += 1
    order.save(update_fields=("status", "version"))
    audit(order, actor, "picking_handoff", "ready", task.status, delivery=delivery)
    audit(order, receipt.collector, "delivery_collect", "assigned", delivery.status, delivery=delivery)
    audit(order, actor, "order_collect", "confirmed", order.status)
    return order.pk


@transaction.atomic
def approve_handoff_retry(actor, delivery_id, data):
    require_role(actor, "warehouse")
    if not actor.has_perm("commerce.approve_handoff_retry"):
        raise forbidden()
    delivery = Delivery.objects.select_for_update().filter(pk=delivery_id, is_current=True).first()
    if delivery is None:
        raise missing()
    check_version(delivery, data)
    order = Order.objects.select_for_update().get(pk=delivery.order_id)
    task = Picking.objects.select_for_update().filter(order=order).first()
    receipt = delivery.handoffs.order_by("-pk").first()
    if (delivery.status != "assigned" or order.status != "confirmed" or task is None or task.status != "ready"
            or not requires_handoff_retry_approval(receipt)):
        raise conflict("Согласование повторной передачи сейчас недоступно.")
    reason = text_field(data, "reason", 400)
    receipt.retry_approved_by = actor
    receipt.retry_approved_at = timezone.now()
    receipt.retry_approval_reason = reason
    receipt.save(update_fields=("retry_approved_by", "retry_approved_at", "retry_approval_reason"))
    audit(order, actor, "handoff_retry_approved", "discrepancy", "retry_approved", reason, delivery=delivery)


@transaction.atomic
def schedule_handoff(actor, delivery_id, data):
    require_role(actor, "logist")
    delivery = Delivery.objects.select_for_update().filter(pk=delivery_id, is_current=True).first()
    if delivery is None:
        raise missing()
    check_version(delivery, data)
    receipt = current_handoff(delivery)
    if delivery.status != "assigned" or (receipt and receipt.status == "waiting"):
        raise conflict("Изменить план передачи можно до подтверждения исполнителя.")
    notes = text_field(data, "transport_notes", 400, required=False)
    delivery.handoff_scheduled_at = data["scheduled_at"]
    delivery.transport_notes = notes
    delivery.version += 1
    delivery.save(update_fields=("handoff_scheduled_at", "transport_notes", "version"))
    audit(delivery.order, actor, "handoff_schedule", "", "scheduled", notes, delivery=delivery)


def delivery_view(delivery):
    order = delivery.order
    window = None
    if delivery.attempt == 1:
        window = order_tracking.delivery_window(order.pricing)
    elif delivery.retry_starts_at and delivery.retry_ends_at:
        window = {
            "name": "Повторная доставка",
            "starts_at": delivery.retry_starts_at,
            "ends_at": delivery.retry_ends_at,
        }
    receipt = current_handoff(delivery)
    actions = [action for action in DELIVERY_ACTIONS.get(delivery.status, ()) if action != "partial" or order.site_id]
    ready = None
    retry_status = None
    if delivery.status == "assigned":
        ready = getattr(getattr(order, "picking", None), "status", None) == "ready"
        latest = receipt or delivery.handoffs.order_by("-pk").first()
        if warehouse_rejected_handoff(latest):
            retry_status = "approved" if latest.retry_approved_at else "pending"
            if latest.collector_id == delivery.assignee_id:
                receipt = latest
        if not ready or (receipt and receipt.status == "waiting") or retry_status == "pending":
            actions = []
    return {
        "id": str(delivery.pk), "order_id": str(delivery.order_id), "status": delivery.status,
        "version": delivery.version, "address": order.address, "contact": order.contact,
        "payment": delivery_payment(order),
        "actions": actions,
        "ready_for_handoff": ready,
        **({"handoff_retry_status": retry_status} if retry_status else {}),
        "handoff_scheduled_at": delivery.handoff_scheduled_at.isoformat() if delivery.handoff_scheduled_at else None,
        "transport_notes": delivery.transport_notes,
        "handoff": {"status": receipt.status, "places": receipt.places,
                    "reason": receipt.warehouse_reason or receipt.reason,
                    **({"collector_temperature_c": format(receipt.collector_temperature_c, ".2f")}
                       if receipt.collector_temperature_c is not None else {})} if receipt else None,
        "actual_lines": delivery.actual_lines,
        **({"completion_temperature_c": format(delivery.completion_temperature_c, ".2f")}
           if delivery.completion_temperature_c is not None else {}),
        **({"acceptance": delivery.acceptance} if delivery.acceptance else {}),
        "plan_id": str(delivery.plan_id) if delivery.plan_id else None,
        "position": delivery.position,
        "attempt": delivery.attempt,
        "plan_name": delivery.plan.name if delivery.plan_id else None,
        "plan_day": delivery.plan.day.isoformat() if delivery.plan_id else None,
        "site_id": str(order.site_id) if order.site_id else None,
        "site_name": order.site.name if order.site_id else None,
        "delivery_window": {"name": window["name"], "starts_at": window["starts_at"].isoformat(),
                            "ends_at": window["ends_at"].isoformat()} if window else None,
        "lines": delivery_review.order_lines(order),
    }


@transaction.atomic
def create_delivery(user, data):
    require_role(user, "logist")
    order_id = identity(data.get("order_id"))
    assignee_id = natural(data, "assignee_id")
    order = Order.objects.select_for_update().filter(pk=order_id).first()
    if order is None:
        raise missing()
    if order.status != "confirmed":
        raise conflict("Назначение доступно для подтверждённого заказа.")
    assignee = eligible_assignee(order, assignee_id)
    if Delivery.objects.filter(order=order).exists():
        raise conflict("Исполнитель уже назначен.")
    delivery = Delivery.objects.create(order=order, assignee=assignee)
    audit(order, user, "delivery_assign", "", delivery.status, f"assignee_id={assignee.pk}")
    return delivery_view(delivery)


def delivery_assignees(*, wholesale):
    role = "expediter" if wholesale else "courier"
    return get_user_model().objects.filter(is_active=True, staff_profile__role=role)


def eligible_assignee(order, assignee_id):
    assignee = delivery_assignees(wholesale=order.site_id is not None).filter(pk=assignee_id).first()
    if assignee is None:
        raise missing()
    return assignee


@transaction.atomic
def reassign(user, delivery_id, data):
    require_role(user, "logist")
    delivery = Delivery.objects.select_for_update().filter(pk=identity(delivery_id)).first()
    if delivery is None:
        raise missing()
    check_version(delivery, data)
    if delivery.status != "assigned" or handoff_in_progress(delivery):
        raise conflict("Переназначение доступно до получения товара со склада.")
    if delivery.plan_id:
        raise conflict("Измените исполнителя всего маршрута.")
    reason = text_field(data, "reason", 320)
    old_id = delivery.assignee_id
    delivery.assignee = eligible_assignee(delivery.order, natural(data, "assignee_id"))
    if old_id == delivery.assignee_id:
        raise conflict("Этот исполнитель уже назначен.")
    delivery.version += 1
    delivery.save(update_fields=("assignee", "version"))
    audit(delivery.order, user, "delivery_reassign", str(old_id), str(delivery.assignee_id), reason)
    return delivery_view(delivery)


def own_deliveries(user):
    require_role(user, "courier", "expediter")
    return Delivery.objects.filter(assignee=user, is_current=True,
                                   order__site__isnull=staff_role(user) == "courier").exclude(status="cancelled")


@transaction.atomic
def delivery_action(user, delivery_id, data, key=None):
    delivery = own_deliveries(user).select_for_update().filter(pk=identity(delivery_id)).first()
    if delivery is None:
        raise missing()
    if key is not None:
        operation_key(key)
        fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        receipt = DeliveryActionReceipt.objects.filter(delivery=delivery, actor=user, key=key).first()
        if receipt:
            if receipt.request_hash != fingerprint:
                raise Problem("idempotency_conflict", "Ключ уже использован для другого запроса.", 409)
            order = delivery.order
            return receipt.result | {"address": order.address, "contact": order.contact}
    check_version(delivery, data)
    action = text_field(data, "action", 32)
    if action not in DELIVERY_ACTIONS.get(delivery.status, ()) or (action == "partial" and not delivery.order.site_id):
        raise conflict("Действие недоступно для текущего состояния доставки.")
    reason = text_field(data, "reason", 400, required=action in {"deliver", "fail", "partial"})
    order = Order.objects.select_for_update().get(pk=delivery.order_id)
    if action in {"deliver", "partial"} and order.site_id and delivery.plan_id:
        delivery_review.require_current(delivery, order)
    if action == "partial":
        accepted, shipped = counted_quantities(order, data)
        if accepted == shipped or not any(accepted.values()):
            raise bad_input("actual_lines")
        delivery.actual_lines = accepted
        if delivery.plan_id:
            delivery.acceptance = partial_acceptance(data, accepted, shipped)
    if action == "collect":
        if order.status != "confirmed":
            raise conflict("Заказ недоступен для передачи.")
        result = receive_handoff(delivery, order, user, data)
    else:
        if action in {"deliver", "fail", "partial"}:
            delivery.completion_temperature_c = temperature_celsius(data.get("temperature_c"))
        result = advance_delivery(delivery, order, user, action, reason)
    if key is not None:
        snapshot = {field: value for field, value in result.items() if field not in {"address", "contact"}}
        DeliveryActionReceipt.objects.create(delivery=delivery, actor=user, key=key,
                                             request_hash=fingerprint, result=snapshot)
    return result


def advance_delivery(delivery, order, user, action, reason):
    previous = delivery.status
    delivery.status = DELIVERY_STATES[action]
    delivery.version += 1
    delivery.save(update_fields=("status", "version", "actual_lines", "acceptance", "completion_temperature_c"))
    audit(order, user, "delivery_" + action, previous, delivery.status, reason, delivery=delivery)
    if action in {"fail", "partial"}:
        shipped = dict(order.lines.values_list("sku", "quantity"))
        expected = {sku: count - delivery.actual_lines.get(sku, 0) for sku, count in shipped.items()
                    if count > delivery.actual_lines.get(sku, 0)}
        if expected:
            WarehouseReturn.objects.create(delivery=delivery, expected_lines=expected)
    if action in {"deliver", "fail", "partial"}:
        previous = order.status
        order.status = {"deliver": "fulfilled", "fail": "exception",
                        "partial": "exception"}[action]
        order.version += 1
        order.save(update_fields=("status", "version"))
        audit(order, user, "order_" + action, previous, order.status)
        if action == "deliver":
            retail_rewards.after_delivery(order)
    return delivery_view(delivery)


def remaining_claim_quantities(order, delivery):
    if delivery is None or delivery.status not in {"delivered", "partial"}:
        return {}
    accepted = (delivery.actual_lines if delivery.status == "partial" else
                dict(order.lines.values_list("sku", "quantity")))
    reserved = dict(Claim.objects.filter(line__order=order).exclude(status="rejected")
                    .values("line__sku").annotate(total=Sum("quantity")).values_list("line__sku", "total"))
    remaining = {sku: quantity - reserved.get(sku, 0) for sku, quantity in accepted.items()}
    return {sku: quantity for sku, quantity in remaining.items() if quantity > 0}


def order_details(user, order_id):
    order = (visible_orders(user).select_related("site__company__manager__staff_profile")
             .filter(pk=identity(order_id)).first())
    if order is None:
        raise missing()
    data = order_view(order)
    data["payment_method"] = order.payment_method
    if order.site_id and financial_sites(user).filter(site_id=order.site_id).exists():
        data["documents_path"] = reverse("partner_finance", query={"site": order.site_id, "order_id": order.pk})
    if order.site_id is None and order.user_id == user.pk:
        data["bonus_payment"] = referrals.order_payment(order)
    delivery = Delivery.objects.filter(order=order, is_current=True).first()
    data["delivery_status"] = delivery.status if delivery else None
    if order.site_id and delivery and delivery.status == "partial" and delivery.acceptance:
        data["partial_delivery_lines"] = [
            {"sku": line["sku"], "shipped": line["shipped"], "accepted": line["accepted"], "return_due": line["return_due"]}
            for line in delivery.acceptance["lines"]
        ]
    cancellation = order.cancellations.order_by("-created_at", "-pk").first()
    data["cancellation_status"] = cancellation.status if cancellation else None
    data["can_request_cancellation"] = (order.status not in {"fulfilled", "cancelled"} and
                                       data["cancellation_status"] not in {"pending_review", "external_pending"})
    data["claim_eligible_lines"] = remaining_claim_quantities(order, delivery)
    data["claim_photo_cases"] = [
        {"id": str(claim_id), "sku": sku}
        for claim_id, sku in Claim.objects.filter(line__order=order, user=user)
        .order_by("-created_at", "pk").values_list("pk", "line__sku")
    ]
    if order.site_id:
        options = site_options.public_view()
        data["claim_support"] = {"phone": options.get("support_phone", ""), "email": options.get("support_email", "")}
        manager = order.site.company.manager
        profile = getattr(manager, "staff_profile", None)
        if (manager and manager.is_active and profile and profile.role == StaffProfile.Role.MANAGER
                and (profile.client_phone or profile.client_email)):
            data["claim_support"] = {"phone": profile.client_phone, "email": profile.client_email, "recipient": "manager"}
        decisions = ClaimDecision.objects.order_by("created_at", "pk")
        cases = (Claim.objects.filter(line__order=order).select_related("line")
                 .prefetch_related(Prefetch("decisions", queryset=decisions)).order_by("-created_at", "pk")[:60])
        data["claim_cases"] = [
            {"id": str(case.pk), "sku": case.line.sku, "name": case.line.name,
             "quantity": case.quantity, "status": case.status, "reason": case.reason,
             "history": [
                 {"state": event.state, "reason": event.reason, "created_at": event.created_at}
                 for event in case.decisions.all()
             ]}
            for case in cases
        ]
    data["history"] = list(order.audit.filter(recipient__isnull=True).order_by("happened_at", "pk")
                           .values("action", "current", "happened_at"))
    data["tracking"] = order_tracking.view(order, data["delivery_status"], data["history"])
    return data
