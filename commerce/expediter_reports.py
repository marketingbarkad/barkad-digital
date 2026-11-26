from django.db import transaction
from django.utils import timezone

from .access import staff_role
from .contracts import check_version, missing
from .dispatch import visible_plans
from .fulfillment import conflict, require_role
from .models import DeliveryPlan


FINISHED = ("delivered", "partial", "failed")


def report_view(plan):
    rows = plan.stops.exclude(status="cancelled").select_related("order__site", "warehouse_return").order_by("position")
    counts = dict.fromkeys(("active", *FINISHED), 0)
    stops = []
    for delivery in rows:
        counts[delivery.status if delivery.status in FINISHED else "active"] += 1
        returned = getattr(delivery, "warehouse_return", None)
        outstanding = {} if returned is None else {
            sku: expected - returned.actual_lines.get(sku, 0)
            for sku, expected in sorted(returned.expected_lines.items())
            if expected > returned.actual_lines.get(sku, 0)
        }
        order = delivery.order
        stops.append({
            "order_id": str(order.pk), "position": delivery.position,
            "site_name": order.site.name, "status": delivery.status,
            "return_expected": returned.expected_lines if returned else {},
            "outstanding_return": outstanding,
            "payment_unconfirmed": (delivery.status in ("partial", "delivered")
                                    and order.payment_status not in ("paid", "test_paid")),
        })
    return {
        "id": str(plan.pk), "name": plan.name, "day": plan.day.isoformat(), "version": plan.version,
        "closed_at": plan.closed_at.isoformat() if plan.closed_at else None,
        "can_close": plan.closed_at is None and counts["active"] == 0,
        "counts": counts, "stops": stops,
    }


def report(user, plan_id):
    require_role(user, "expediter", "logist")
    plan = visible_plans(user).filter(pk=plan_id, channel="b2b").first()
    if plan is None:
        raise missing()
    result = report_view(plan)
    if staff_role(user) == "logist":
        result["can_close"] = False
    return result


@transaction.atomic
def close(user, plan_id, data):
    require_role(user, "expediter")
    plan = DeliveryPlan.objects.select_for_update().filter(pk=plan_id, channel="b2b", assignee=user).first()
    if plan is None:
        raise missing()
    if plan.closed_at is None:
        check_version(plan, data)
        pending = plan.stops.exclude(status__in=(*FINISHED, "cancelled"))
        if pending.exists():
            raise conflict("Завершите все поставки перед закрытием рейса.")
        plan.closed_at = timezone.now()
        plan.closed_by = user
        plan.version += 1
        plan.save(update_fields=("closed_at", "closed_by", "version"))
    return report_view(plan)
