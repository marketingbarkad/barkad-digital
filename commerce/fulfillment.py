from django.contrib.auth import get_user_model
from django.db import transaction

from .access import staff_role
from .contracts import Problem, check_version, forbidden, identity, missing, natural, text_field
from .models import Delivery, Order, Picking
from .sales import audit, require_user, visible_orders


def require_role(user, *roles):
    require_user(user)
    if staff_role(user) not in roles:
        raise forbidden()


def conflict(message):
    return Problem("invalid_transition", message, 409)


@transaction.atomic
def order_action(user, order_id, data):
    from .sales import order_view

    require_role(user, "manager")
    order = Order.objects.select_for_update().filter(pk=identity(order_id)).first()
    if order is None:
        raise missing()
    check_version(order, data)
    action = text_field(data, "action", 32)
    if action != "confirm" or order.status != "accepted" or order.exchange_status != "acknowledged":
        raise conflict("Подтверждение доступно после регистрации заказа в 1С.")
    previous = order.status
    order.status = "confirmed"
    order.version += 1
    order.save(update_fields=("status", "version"))
    Picking.objects.create(order=order)
    audit(order, user, action, previous, order.status)
    return order_view(order)


PICKING_LABELS = {"pending": "Ожидает сборки", "working": "В работе", "ready": "Готово", "handed_off": "Передано"}
DELIVERY_ACTIONS = {
    "assigned": ("collect",),
    "collected": ("depart",),
    "in_transit": ("deliver", "fail"),
}
DELIVERY_STATES = {"collect": "collected", "depart": "in_transit", "deliver": "delivered", "fail": "failed"}


def picking_view(task):
    return {"id": str(task.pk), "order_id": str(task.order_id), "status": task.status,
            "status_label": PICKING_LABELS[task.status], "version": task.version,
            "lines": list(task.order.lines.order_by("sku").values("sku", "name", "quantity", "unit"))}


@transaction.atomic
def picking_action(user, order_id, data):
    require_role(user, "warehouse")
    task = Picking.objects.select_for_update().filter(order_id=identity(order_id)).first()
    if task is None:
        raise missing()
    check_version(task, data)
    action = text_field(data, "action", 32)
    transitions = {("pending", "start"): "working", ("working", "ready"): "ready"}
    status = transitions.get((task.status, action))
    if status is None:
        raise conflict("Действие недоступно для текущего состояния сборки.")
    previous = task.status
    task.status = status
    task.version += 1
    task.save(update_fields=("status", "version"))
    audit(task.order, user, "picking_" + action, previous, status)
    return picking_view(task)


def delivery_view(delivery):
    return {
        "id": str(delivery.pk), "order_id": str(delivery.order_id), "status": delivery.status,
        "version": delivery.version, "address": delivery.order.address, "contact": delivery.order.contact,
        "actions": list(DELIVERY_ACTIONS.get(delivery.status, ())),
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
    assignee = get_user_model().objects.filter(
        pk=assignee_id, is_active=True, staff_profile__role="expediter" if order.site_id else "courier",
    ).first()
    if assignee is None:
        raise missing()
    if Delivery.objects.filter(order=order).exists():
        raise conflict("Исполнитель уже назначен.")
    delivery = Delivery.objects.create(order=order, assignee=assignee)
    audit(order, user, "delivery_assign", "", delivery.status, f"assignee_id={assignee.pk}")
    return delivery_view(delivery)


def own_deliveries(user):
    require_role(user, "courier", "expediter")
    return Delivery.objects.filter(assignee=user, order__site__isnull=staff_role(user) == "courier")


@transaction.atomic
def delivery_action(user, delivery_id, data):
    delivery = own_deliveries(user).select_for_update().filter(pk=identity(delivery_id)).first()
    if delivery is None:
        raise missing()
    check_version(delivery, data)
    action = text_field(data, "action", 32)
    if action not in DELIVERY_ACTIONS.get(delivery.status, ()):
        raise conflict("Действие недоступно для текущего состояния доставки.")
    reason = text_field(data, "reason", 400, required=action in {"deliver", "fail"})
    order = Order.objects.select_for_update().get(pk=delivery.order_id)
    if action == "collect":
        task = Picking.objects.select_for_update().filter(order=order, status="ready").first()
        if task is None:
            raise conflict("Склад ещё не подтвердил готовность.")
        task.status = "handed_off"
        task.version += 1
        task.save(update_fields=("status", "version"))
        audit(order, user, "picking_handoff", "ready", task.status)
    previous = delivery.status
    delivery.status = DELIVERY_STATES[action]
    delivery.version += 1
    delivery.save(update_fields=("status", "version"))
    audit(order, user, "delivery_" + action, previous, delivery.status, reason)
    if action in {"collect", "deliver", "fail"}:
        previous = order.status
        order.status = {"collect": "in_progress", "deliver": "fulfilled", "fail": "exception"}[action]
        order.version += 1
        order.save(update_fields=("status", "version"))
        audit(order, user, "order_" + action, previous, order.status)
    return delivery_view(delivery)


def order_details(user, order_id):
    from .sales import order_view

    order = visible_orders(user).filter(pk=identity(order_id)).first()
    if order is None:
        raise missing()
    data = order_view(order)
    delivery = Delivery.objects.filter(order=order).first()
    data["delivery_status"] = delivery.status if delivery else None
    data["history"] = list(order.audit.order_by("happened_at", "pk").values("action", "current", "happened_at"))
    return data
