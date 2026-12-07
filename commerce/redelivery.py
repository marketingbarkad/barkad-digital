from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .contracts import bad_input, check_version, missing, natural, text_field
from .fulfillment import conflict, delivery_view, eligible_assignee, require_role
from .models import Delivery, Order, Picking, WarehouseReturn
from .sales import audit


REDISPATCH_DECISION = "redelivery"


def may_release(row):
    complete = bool(row.expected_lines) and row.actual_lines == row.expected_lines
    intact = row.conditions == dict.fromkeys(row.expected_lines, "intact")
    legacy_approval = row.conditions is None and row.status == "assessed" and row.decision == REDISPATCH_DECISION
    return (settings.BARKAD_DEMO and row.delivery.is_current and row.delivery.status == "failed"
            and complete and (intact or legacy_approval))


def planned_interval(data, *, local=False):
    values = []
    for field in ("starts_at", "ends_at"):
        raw = text_field(data, field, 40)
        try:
            value = parse_datetime(raw)
            if value is not None and local and timezone.is_naive(value):
                value = timezone.make_aware(value)
        except (ValueError, OverflowError):
            raise bad_input(field) from None
        if value is None or timezone.is_naive(value):
            raise bad_input(field)
        values.append(value)
    start, end = values
    if not timezone.now() < start < end:
        raise bad_input("starts_at/ends_at")
    return start, end


@transaction.atomic
def retry(actor, delivery_id, data, *, local=False):
    require_role(actor, "logist")
    prior = Delivery.objects.select_for_update().filter(pk=delivery_id).first()
    if prior is None:
        raise missing()
    check_version(prior, data)
    if not settings.BARKAD_DEMO or prior.status != "failed" or not prior.is_current:
        raise conflict("Повтор доступен для текущей неудачной доставки на учебном стенде.")
    returned = WarehouseReturn.objects.select_for_update().filter(delivery=prior, status="assessed",
                                                                 decision=REDISPATCH_DECISION).first()
    order = Order.objects.select_for_update().get(pk=prior.order_id)
    if (order.status != "exception" or order.exchange_status != "acknowledged"
            or order.cancellations.filter(status__in=("pending_review", "external_pending")).exists()):
        raise conflict("Сначала разберите учёт и запросы на отмену заказа.")
    original_lines = dict(order.lines.values_list("sku", "quantity"))
    if returned is None or not may_release(returned) or returned.actual_lines != original_lines:
        raise conflict("Склад и контроль качества должны подтвердить полный возврат.")
    picking = Picking.objects.select_for_update().filter(order=order, status="handed_off").first()
    if picking is None:
        raise conflict("В истории отсутствует передача заказа со склада.")
    assignee = eligible_assignee(order, natural(data, "assignee_id"))
    reason = text_field(data, "reason", 400)
    start, end = planned_interval(data, local=local)
    prior.is_current = False
    prior.version += 1
    prior.save(update_fields=("is_current", "version"))
    delivery = Delivery.objects.create(order=order, assignee=assignee, attempt=prior.attempt + 1,
                                       retry_starts_at=start, retry_ends_at=end)
    order.status = "confirmed"
    order.version += 1
    order.save(update_fields=("status", "version"))
    picking.status = "pending"
    picking.assignee_id = None
    picking.actual_lines = {}
    picking.lots = {}
    picking.quality_required = True
    picking.version += 1
    picking.save(update_fields=("status", "assignee", "actual_lines", "lots", "quality_required", "version"))
    audit(order, actor, "delivery_retry", "failed", "assigned", reason, delivery=delivery)
    return delivery_view(delivery), 201
