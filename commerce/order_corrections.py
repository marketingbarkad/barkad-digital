from django.conf import settings
from django.db import transaction

from . import delivery_zones, pricing, sales
from .access import staff_role
from .contracts import bad_input, check_version, missing, text_field
from .fulfillment import conflict, order_confirmation_blocker, require_role
from .models import Claim, OrderLine, Outbox
from .sales import audit, order_view


def may_correct(order, event):
    return (settings.BARKAD_DEMO and event is not None and event.first_exposed_at is None
            and event.state == "pending" and event.acknowledged_at is None and event.external_id is None
            and order.status == "accepted" and order.exchange_status == "pending" and order.payment_status == "unpaid"
            and not order.cancellations.filter(status__in=("pending_review", "external_pending")).exists())


def may_change_lines(order):
    return (order.payment_method == "cash_on_delivery"
            and not order.pricing.get("promo_code") and not order.pricing.get("discount_minor")
            and not order.pricing.get("bonus_minor") and not hasattr(order, "promoredemption")
            and not hasattr(order, "picking") and not order.delivery_attempts.exists()
            and not order.lines.filter(held=False).exists()
            and not Claim.objects.filter(line__order=order).exists()
            and (not order.site_id or (order.site.active and order.site.company.active)))


def view(order, event, *, can_edit=True):
    history = order.corrections.select_related("actor").order_by("-version")[:60]
    allowed = can_edit and may_correct(order, event)
    return {
        **order_view(order),
        "comment": order.comment,
        "can_correct": allowed, "can_change_lines": allowed and may_change_lines(order),
        "corrections": [{"version": row.version, "actor": row.actor.username, "before": row.before, "after": row.after,
                         "reason": row.reason, "created_at": row.created_at} for row in history],
    }


def details(user, order_id):
    require_role(user, "manager", "director")
    order = sales.office_orders(user).filter(pk=order_id).first()
    if order is None:
        raise missing()
    event = Outbox.objects.filter(order=order).first()
    can_edit = staff_role(user) == "manager"
    confirmation = {}
    if can_edit and order.status == "accepted":
        blocker = order_confirmation_blocker(order)
        confirmation = {"can_confirm": not blocker, "confirmation_blocker": blocker}
    return view(order, event, can_edit=can_edit) | confirmation


@transaction.atomic
def amend(user, order_id, data):
    require_role(user, "manager")
    orders = sales.office_orders(user).filter(pk=order_id)
    event = Outbox.objects.select_for_update().filter(order__in=orders).first()
    order = orders.select_for_update().first()
    if order is None:
        raise missing()
    check_version(order, data)
    if not may_correct(order, event):
        raise conflict("Уточнение доступно до первой выдачи заказа в 1С на учебном стенде.")
    editable = {"address", "comment", "lines"}
    if data.keys() - (editable | {"version", "reason"}) or not data.keys() & editable:
        raise bad_input("changes")
    before = {"address": order.address, "comment": order.comment}
    after = before.copy()
    if "address" in data:
        after["address"] = text_field(data, "address", 400)
        if "lines" not in data and after["address"] != before["address"]:
            delivery_zones.check_window_address(order.delivery_window, after["address"], lock=True)
    if "comment" in data:
        after["comment"] = text_field(data, "comment", 500, required=False)
    reason = text_field(data, "reason", 400)
    updated_fields = ["address", "comment", "version"]
    if "lines" in data:
        quantities = sales.requested_lines(data)
        if not may_change_lines(order):
            raise conflict("Состав доступен для изменения в неоплаченном заказе с оплатой при получении без скидок и бонусов.")
        before.update(lines=order_view(order)["lines"], total_minor=order.total_minor, pricing=order.pricing)
        lines, products = sales.calculate(quantities, order.site, lock=True, current_order=order)
        _, _, terms = pricing.terms_for(
            order.user, order.site, lines, products, sales.amount(lines), "",
            str(order.delivery_window_id) if order.delivery_window_id else None,
            address=after["address"], lock=True, current_order=order,
        )
        after.update(lines=lines, total_minor=sales.total(terms), pricing=terms)
        if before["lines"] != lines:
            order.lines.all().delete()
            OrderLine.objects.bulk_create([
                OrderLine(order=order, product=products[line["sku"]], **line) for line in lines
            ])
        order.total_minor, order.pricing = after["total_minor"], terms
        updated_fields.extend(("total_minor", "pricing"))
    if before == after:
        raise bad_input("changes")
    order.address = after["address"]
    order.comment = after["comment"]
    order.version += 1
    order.save(update_fields=updated_fields)
    event.payload = {**event.payload, **after}
    event.version += 1
    event.save(update_fields=("payload", "version"))
    order.corrections.create(actor=user, version=order.version, before=before, after=after, reason=reason)
    audit(order, user, "order_correction", str(order.version - 1), str(order.version))
    return view(order, event)
