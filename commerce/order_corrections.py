from django.conf import settings
from django.db import transaction

from . import delivery_zones
from .contracts import bad_input, check_version, missing, text_field
from .fulfillment import conflict, require_role
from .models import Order, Outbox
from .sales import audit, order_view


def may_correct(order, event):
    return (settings.BARKAD_DEMO and event is not None and event.first_exposed_at is None
            and event.state == "pending" and event.acknowledged_at is None and event.external_id is None
            and order.status == "accepted" and order.exchange_status == "pending" and order.payment_status == "unpaid"
            and not order.cancellations.filter(status__in=("pending_review", "external_pending")).exists())


def view(order, event):
    history = order.corrections.select_related("actor").order_by("-version")[:60]
    return {
        **order_view(order),
        "comment": order.comment,
        "can_correct": may_correct(order, event),
        "corrections": [{"version": row.version, "actor": row.actor.username, "before": row.before, "after": row.after,
                         "reason": row.reason, "created_at": row.created_at} for row in history],
    }


def details(user, order_id):
    require_role(user, "manager")
    order = Order.objects.filter(pk=order_id).first()
    if order is None:
        raise missing()
    event = Outbox.objects.filter(order=order).first()
    return view(order, event)


@transaction.atomic
def amend(user, order_id, data):
    require_role(user, "manager")
    event = Outbox.objects.select_for_update().filter(order_id=order_id).first()
    order = Order.objects.select_for_update().filter(pk=order_id).first()
    if order is None:
        raise missing()
    check_version(order, data)
    if not may_correct(order, event):
        raise conflict("Уточнение доступно до первой выдачи заказа в 1С на учебном стенде.")
    if data.keys() - {"version", "address", "comment", "reason"} or not data.keys() & {"address", "comment"}:
        raise bad_input("changes")
    before = {"address": order.address, "comment": order.comment}
    after = before.copy()
    if "address" in data:
        after["address"] = text_field(data, "address", 400)
        if after["address"] != before["address"]:
            delivery_zones.check_window_address(order.delivery_window, after["address"], lock=True)
    if "comment" in data:
        after["comment"] = text_field(data, "comment", 500, required=False)
    if before == after:
        raise bad_input("changes")
    reason = text_field(data, "reason", 400)
    order.address = after["address"]
    order.comment = after["comment"]
    order.version += 1
    order.save(update_fields=("address", "comment", "version"))
    event.payload = {**event.payload, **after}
    event.version += 1
    event.save(update_fields=("payload", "version"))
    order.corrections.create(actor=user, version=order.version, before=before, after=after, reason=reason)
    audit(order, user, "order_correction", str(order.version - 1), str(order.version))
    return view(order, event)
