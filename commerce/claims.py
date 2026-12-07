from django.contrib.auth import get_user_model
from django.db import transaction

from .access import staff_role
from .contracts import Problem, check_version, forbidden, identity, missing, natural, operation_key, text_field
from .fulfillment import remaining_claim_quantities, require_role
from .models import Claim, Delivery
from .sales import audit, visible_orders


def claim_view(claim):
    return {
        "id": str(claim.pk), "order_id": str(claim.line.order_id), "sku": claim.line.sku,
        "name": claim.line.name, "quantity": claim.quantity, "reason": claim.reason, "status": claim.status,
        "created_at": claim.created_at.isoformat(), "version": claim.version,
    }


def visible_claims(user):
    orders = visible_orders(user)
    return Claim.objects.filter(line__order__in=orders).select_related("line").order_by("-created_at", "pk")


@transaction.atomic
def create_claim(user, data, key):
    if staff_role(user):
        raise forbidden()
    operation_key(key)
    order_id = identity(data.get("order_id"))
    sku = text_field(data, "sku", 64)
    quantity = natural(data, "quantity", maximum=10000)
    reason = text_field(data, "reason", 400)
    get_user_model().objects.select_for_update().get(pk=user.pk)
    order = visible_orders(user).select_for_update().filter(pk=order_id).first()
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


@transaction.atomic
def decide_claim(user, claim_id, data):
    require_role(user, "manager")
    order_id = Claim.objects.filter(pk=claim_id).values_list("line__order_id", flat=True).first()
    if order_id is None:
        raise missing()
    order = visible_orders(user).select_for_update().get(pk=order_id)
    claim = Claim.objects.select_for_update().get(pk=claim_id)
    check_version(claim, data)
    action = text_field(data, "action", 16)
    transitions = {"review": ("reviewing", {"open"}), "reject": ("rejected", {"open", "reviewing"}),
                   "accept": ("accepted", {"reviewing"})}
    transition = transitions.get(action)
    if transition is None or claim.status not in transition[1]:
        raise Problem("invalid_transition", "Действие недоступно для этой претензии.", 409)
    previous = claim.status
    reason = text_field(data, "reason", 400)
    claim.status = transition[0]
    claim.version += 1
    claim.save(update_fields=("status", "version"))
    claim.decisions.create(actor=user, state=claim.status, reason=reason)
    audit(order, user, "claim_" + action, previous, claim.status, f"claim_id={claim.pk}")
    return claim_detail(user, claim_id)
