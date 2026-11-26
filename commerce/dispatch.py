from django.db import transaction
from django.utils import timezone

from .access import staff_role
from .contracts import bad_input, check_version, identity, missing, natural, text_field
from .fulfillment import conflict, delivery_view, eligible_assignee, handoff_in_progress, require_role
from .models import Delivery, DeliveryPlan, Order
from .reporting import date_field
from .sales import audit


CANCEL_STOP = "delivery_plan_cancel"


def order_ids(data):
    values = data.get("order_ids")
    if not isinstance(values, list) or not 1 <= len(values) <= 100:
        raise bad_input("order_ids")
    result = [identity(value) for value in values]
    if len(result) != len(set(result)):
        raise bad_input("order_ids")
    return result


def plan_view(plan, *, include_stops=True):
    response = {"id": str(plan.pk), "name": plan.name, "day": plan.day.isoformat(), "shift": plan.shift,
                "vehicle": plan.vehicle, "channel": plan.channel, "capacity": plan.capacity,
                "assignee_id": plan.assignee_id, "version": plan.version,
                "closed_at": plan.closed_at.isoformat() if plan.closed_at else None}
    if include_stops:
        stops = plan.stops.exclude(status="cancelled").select_related("order__site", "order__retailreceipt", "order__picking", "plan")
        response["stops"] = [delivery_view(row) for row in stops.order_by("position")]
    return response


def visible_plans(user):
    require_role(user, "logist", "courier", "expediter")
    rows = DeliveryPlan.objects.order_by("-day", "-created_at", "pk")
    if staff_role(user) == "logist":
        return rows
    return rows.filter(assignee=user, channel="b2c" if staff_role(user) == "courier" else "b2b")


def plan_detail(user, plan_id):
    row = visible_plans(user).filter(pk=plan_id).first()
    if row is None:
        raise missing()
    return plan_view(row)


@transaction.atomic
def create(user, data):
    require_role(user, "logist")
    ids = order_ids(data)
    day = date_field(data, "day", None)
    if day is None or day < timezone.localdate():
        raise bad_input("day")
    channel = text_field(data, "channel", 3)
    if channel not in {"b2c", "b2b"}:
        raise bad_input("channel")
    capacity = natural(data, "capacity", maximum=100)
    if len(ids) > capacity:
        raise conflict("Превышено число точек маршрута.")
    orders = {row.pk: row for row in Order.objects.select_for_update().filter(pk__in=ids).order_by("pk")}
    if len(orders) != len(ids):
        raise missing()
    if any(row.status != "confirmed" or bool(row.site_id) != (channel == "b2b") for row in orders.values()):
        raise conflict("Маршрут требует подтверждённых заказов одного направления.")
    if Delivery.objects.filter(order_id__in=ids).exists():
        raise conflict("Один из заказов уже назначен.")
    assignee = eligible_assignee(orders[ids[0]], natural(data, "assignee_id"))
    plan = DeliveryPlan.objects.create(
        name=text_field(data, "name", 160), day=day, shift=text_field(data, "shift", 80),
        vehicle=text_field(data, "vehicle", 80), capacity=capacity, channel=channel, assignee=assignee,
    )
    stops = [Delivery(order=orders[order_id], assignee=assignee, plan=plan, position=index)
             for index, order_id in enumerate(ids, 1)]
    Delivery.objects.bulk_create(stops)
    for stop in stops:
        audit(stop.order, user, "delivery_plan_assign", "", "assigned", str(plan.pk), delivery=stop)
    return plan_view(plan), 201


@transaction.atomic
def change(user, plan_id, data, *, reassign=False):
    require_role(user, "logist")
    plan = DeliveryPlan.objects.select_for_update().filter(pk=plan_id).first()
    if plan is None:
        raise missing()
    check_version(plan, data)
    if plan.closed_at:
        raise conflict("Рейс уже закрыт.")
    stops = list(Delivery.objects.select_for_update().filter(plan=plan).exclude(status="cancelled").order_by("pk"))
    if not stops or any(row.status != "assigned" or handoff_in_progress(row) for row in stops):
        raise conflict("Изменение доступно до получения товара со склада.")
    reason = text_field(data, "reason", 400)
    if reassign:
        target = eligible_assignee(stops[0].order, natural(data, "assignee_id"))
        if target.pk == plan.assignee_id:
            raise conflict("Этот сотрудник уже назначен.")
        previous = str(plan.assignee_id)
        plan.assignee = target
        for row in stops:
            row.assignee = target
            row.reviewed_content_hash = ""
            row.version += 1
            audit(row.order, user, "delivery_plan_reassign", previous, str(target.pk), reason, delivery=row)
        Delivery.objects.bulk_update(stops, ["assignee", "reviewed_content_hash", "version"])
    else:
        ids = order_ids(data)
        lookup = {row.order_id: row for row in stops}
        if set(lookup) != set(ids):
            raise bad_input("order_ids")
        Delivery.objects.filter(plan=plan).update(position=None)
        for index, order_id in enumerate(ids, 1):
            row = lookup[order_id]
            audit(row.order, user, "delivery_plan_reorder", str(row.position), str(index), reason, delivery=row)
            row.position = index
        Delivery.objects.bulk_update(stops, ["position"])
    plan.version += 1
    plan.save(update_fields=("version", "assignee"))
    return plan_view(plan)


def cancel_stop(order_id, actor, reason):
    stop_query = Delivery.objects.filter(order_id=order_id, is_current=True, plan__isnull=False)
    plan_id = stop_query.values_list("plan_id", flat=True).first()
    if plan_id is None:
        raise conflict("Заказ должен быть назначен на маршрут.")
    plan = DeliveryPlan.objects.select_for_update().get(pk=plan_id)
    stop = stop_query.select_for_update().filter(plan=plan, attempt=1).first()
    if stop is None or stop.status != "assigned" or stop.position is None:
        raise conflict("Точку можно исключить при отмене до получения товара со склада.")

    position = stop.position
    stop.status = "cancelled"
    stop.position = None
    stop.version += 1
    stop.save(update_fields=("status", "position", "version"))
    # Clear occupied positions before shifting to satisfy the per-route unique constraint.
    later = list(plan.stops.select_for_update().filter(position__gt=position).order_by("position"))
    plan.stops.filter(pk__in=[row.pk for row in later]).update(position=None)
    for row in later:
        row.position -= 1
    Delivery.objects.bulk_update(later, ["position"])
    plan.version += 1
    plan.save(update_fields=("version",))
    audit(stop.order, actor, CANCEL_STOP, str(position), "Отменена", reason, delivery=stop)
