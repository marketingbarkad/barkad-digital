from datetime import datetime, time, timedelta

from django.db.models import Count, Q, Sum
from django.utils import timezone

from .fulfillment import require_role
from .models import Audit, Delivery
from .reporting import BISHKEK, date_field


def read(user, params):
    require_role(user, "courier")
    day = date_field(params, "day", timezone.localdate(timezone=BISHKEK))
    start = datetime.combine(day, time.min, BISHKEK)
    end = datetime.combine(day + timedelta(days=1), time.min, BISHKEK)
    events = Audit.objects.filter(actor=user, action="delivery_deliver", happened_at__gte=start, happened_at__lt=end)
    current = Q(pk__in=events.filter(delivery_id__isnull=False).values("delivery_id"))
    legacy = Q(attempt=1, order_id__in=events.filter(delivery_id__isnull=True).values("order_id"))
    rows = Delivery.objects.filter(current | legacy, assignee=user, order__site__isnull=True, status="delivered")
    cash = Q(order__payment_method="cash_on_delivery")
    documented = cash & Q(order__retailreceipt__isnull=False)
    metrics = {
        "deliveries": Count("pk"),
        "expected_cash_minor": Sum("order__total_minor", filter=cash, default=0),
        "documented_cash_minor": Sum("order__total_minor", filter=documented, default=0),
        "cash_needs_confirmation_minor": Sum("order__total_minor", filter=cash & ~documented, default=0),
        "online_deliveries": Count("pk", filter=Q(order__payment_method="gopay")),
    }
    totals = rows.aggregate(**metrics)
    routes = list(rows.values("plan_id", "plan__name", "plan__shift").annotate(**metrics)
                  .order_by("plan__shift", "plan__name", "plan_id"))
    return {"day": day.isoformat(), "time_zone": str(BISHKEK), "currency": "KGS",
            "source": "recorded_deliveries_and_cash_receipts", "totals": totals, "routes": routes}
