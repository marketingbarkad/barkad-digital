from collections import defaultdict
from datetime import date

from django.contrib.auth import get_user_model
from django.db import transaction

from .access import staff_role
from .contracts import Problem, bad_input, check_version, forbidden, identity, missing, natural, operation_key, text_field
from .fulfillment import remaining_claim_quantities, require_role
from .models import Audit, Claim, ClaimCause, ClaimLot, ClaimRepeatLink, Delivery, DeliveryHandoff
from .sales import audit, visible_orders


ACTIVE_CLAIM_STATUSES = ("open", "reviewing")


def claim_view(claim):
    return {
        "id": str(claim.pk), "order_id": str(claim.line.order_id), "sku": claim.line.sku,
        "name": claim.line.name, "quantity": claim.quantity, "reason": claim.reason, "status": claim.status,
        "created_at": claim.created_at.isoformat(), "version": claim.version,
    }


def visible_claims(user):
    orders = visible_orders(user)
    return Claim.objects.filter(line__order__in=orders).select_related("line").order_by("-created_at", "pk")


MAX_CLAIM_QUANTITY = 10000


@transaction.atomic
def create_claim(user, data, key):
    if staff_role(user):
        raise forbidden()
    operation_key(key)
    order_id = identity(data.get("order_id"))
    sku = text_field(data, "sku", 64)
    quantity = natural(data, "quantity", maximum=MAX_CLAIM_QUANTITY)
    reason = text_field(data, "reason", 400)
    get_user_model().objects.select_for_update().get(pk=user.pk)
    order = visible_orders(user).select_for_update(of=("self",)).filter(pk=order_id).first()
    if order is None:
        raise missing()
    line = order.lines.filter(sku=sku).first()
    if line is None:
        raise missing()
    delivery = Delivery.objects.filter(order=order, is_current=True, status__in=["delivered", "partial"]).first()
    replay = Claim.objects.filter(user=user, idempotency_key=key).select_related("line").first()
    if replay:
        if (replay.line_id, replay.quantity, replay.reason) != (line.pk, quantity, reason):
            raise Problem("idempotency_conflict", "Ключ уже использован для другой претензии.", 409)
        remaining = remaining_claim_quantities(order, delivery)
        return claim_view(replay) | {"claim_eligible_lines": remaining}, 200
    if delivery is None:
        raise Problem("delivery_unconfirmed", "Ожидается подтверждение приёмки.", 409)
    remaining = remaining_claim_quantities(order, delivery)
    if quantity > remaining.get(sku, 0):
        raise Problem("claim_quantity", "Количество превышает доступное для обращения.", 409)
    claim = Claim.objects.create(line=line, user=user, quantity=quantity, reason=reason, idempotency_key=key)
    audit(order, user, "claim_open", "", "open", f"claim_id={claim.pk}")
    remaining[sku] -= quantity
    if remaining[sku] == 0:
        del remaining[sku]
    return claim_view(claim) | {"claim_eligible_lines": remaining}, 201


def claim_detail(user, claim_id):
    claim = visible_claims(user).filter(pk=claim_id).first()
    if claim is None:
        raise missing()
    return claim_view(claim) | {"history": [
        {"state": event.state, "reason": event.reason, "created_at": event.created_at.isoformat()}
        for event in claim.decisions.order_by("created_at", "pk")
    ]}


def active_managers():
    return get_user_model().objects.filter(is_active=True, staff_profile__role="manager").order_by("username", "pk")


def company_manager_id(order):
    return order.site.company.manager_id if order.site_id else None


def lock_for_handling(user, claim_id):
    require_role(user, "manager")
    order_id = Claim.objects.filter(pk=claim_id).values_list("line__order_id", flat=True).first()
    order = visible_orders(user).select_for_update(of=("self",)).filter(pk=order_id).first()
    if order is None:
        raise missing()
    claim = Claim.objects.select_for_update(of=("self",)).filter(pk=claim_id, line__order=order).first()
    if claim is None:
        raise missing()
    return order, claim


def delivery_attempts_for_claims(rows):
    completions = defaultdict(list)
    events = Audit.objects.filter(
        order_id__in={row.line.order_id for row in rows},
        action__in=("delivery_deliver", "delivery_partial"),
        delivery__status__in=("delivered", "partial"),
    ).select_related("delivery")
    for event in events:
        completions[event.order_id].append(event)
    attempts = {}
    for row in rows:
        order_id, sku = row.line.order_id, row.line.sku
        linked = list(row.lot_links.all())
        if linked:
            candidates = {link.handoff.delivery.attempt for link in linked
                          if link.handoff.status == "confirmed" and link.handoff.delivery.order_id == order_id
                          and link.handoff.delivery.status in {"delivered", "partial"}}
        else:
            candidates = {event.delivery.attempt for event in completions[order_id]
                          if event.happened_at <= row.created_at and event.delivery.order_id == order_id
                          and (event.delivery.status == "delivered" or event.delivery.actual_lines.get(sku, 0) > 0)}
        if len(candidates) == 1:
            attempts[row.pk] = candidates.pop()
    return attempts


def delivered_handoffs(order_ids):
    return DeliveryHandoff.objects.filter(
        delivery__order_id__in=order_ids, delivery__is_current=True,
        delivery__status__in=("delivered", "partial"), status="confirmed",
    ).order_by("delivery_version", "pk")


@transaction.atomic
def set_claim_lots(user, claim_id, data):
    order, claim = lock_for_handling(user, claim_id)
    check_version(claim, data)
    if claim.assigned_to_id not in (None, user.pk):
        raise forbidden()
    handoff = delivered_handoffs([order.pk]).last()
    available = {lot["code"] for lot in handoff.lots.get(claim.line.sku, [])} if handoff else set()
    submitted = data["lot_codes"]
    selected = set(submitted)
    if len(selected) != len(submitted) or len(selected) > claim.quantity or not selected.issubset(available):
        raise Problem("invalid_input", "Выберите партии этой позиции из подтверждённой передачи.",
                      field_errors={"lot_codes": "invalid"})
    previous = set(claim.lot_links.values_list("code", flat=True))
    if selected == previous:
        return
    claim.lot_links.filter(code__in=previous - selected).delete()
    ClaimLot.objects.bulk_create([
        ClaimLot(claim=claim, handoff=handoff, code=code) for code in sorted(selected - previous)
    ])
    claim.version += 1
    claim.save(update_fields=("version",))
    audit(order, user, "claim_lots", str(len(previous)), str(len(selected)), f"claim_id={claim.pk}")


def eligible_originals(line_id, user_id, before):
    return Claim.objects.filter(line_id=line_id, user_id=user_id, created_at__lt=before)


@transaction.atomic
def link_original(user, claim_id, data):
    _, claim = lock_for_handling(user, claim_id)
    check_version(claim, data)
    if hasattr(claim, "repeat_link"):
        raise Problem("claim_already_linked", "У претензии уже есть связь с исходной.", 409)
    original_id = identity(data.get("original_id"))
    original = eligible_originals(claim.line_id, claim.user_id, claim.created_at).filter(pk=original_id).first()
    if original is None:
        raise bad_input("original_id")
    note = text_field(data, "note", 400)
    ClaimRepeatLink.objects.create(repeat=claim, original=original, actor=user, note=note)
    claim.version += 1
    claim.save(update_fields=("version",))


@transaction.atomic
def assign_claim(user, claim_id, data):
    order, claim = lock_for_handling(user, claim_id)
    check_version(claim, data)
    if claim.status not in ACTIVE_CLAIM_STATUSES:
        raise Problem("invalid_transition", "Назначение закрытой претензии недоступно.", 409)
    assignee_id = natural(data, "assignee_id", maximum=2**63 - 1)
    manager_id = company_manager_id(order)
    if (manager_id is not None and manager_id != assignee_id) or not active_managers().filter(pk=assignee_id).exists():
        raise bad_input("assignee_id")
    due_on = text_field(data, "due_on", 10)
    try:
        parsed = date.fromisoformat(due_on)
    except ValueError:
        raise bad_input("due_on") from None
    if parsed.isoformat() != due_on:
        raise bad_input("due_on")
    note = text_field(data, "note", 400)
    claim.assigned_to_id = assignee_id
    claim.due_on = parsed
    claim.version += 1
    claim.save(update_fields=("assigned_to", "due_on", "version"))
    claim.assignments.create(actor=user, assignee_id=assignee_id, due_on=parsed, note=note)


@transaction.atomic
def decide_claim(user, claim_id, data):
    order, claim = lock_for_handling(user, claim_id)
    check_version(claim, data)
    if claim.assigned_to_id is not None and claim.assigned_to_id != user.pk:
        raise forbidden()
    action = text_field(data, "action", 16)
    transitions = {"review": ("reviewing", {"open"}), "reject": ("rejected", {"open", "reviewing"}),
                   "accept": ("accepted", {"reviewing"})}
    transition = transitions.get(action)
    if transition is None or claim.status not in transition[1]:
        raise Problem("invalid_transition", "Действие недоступно для этой претензии.", 409)
    previous = claim.status
    reason = text_field(data, "reason", 400)
    cause = text_field(data, "cause", 24, required=False)
    if cause and cause not in ClaimCause.values:
        raise bad_input("cause")
    if claim.assigned_to_id is None:
        claim.assigned_to = user
        claim.assignments.create(actor=user, assignee=user)
    claim.status = transition[0]
    claim.version += 1
    claim.cause = cause or claim.cause
    claim.save(update_fields=("status", "version", "assigned_to", "cause"))
    claim.decisions.create(actor=user, state=claim.status, reason=reason, cause=claim.cause)
    audit(order, user, "claim_" + action, previous, claim.status, f"claim_id={claim.pk}")
    return claim_detail(user, claim_id)
