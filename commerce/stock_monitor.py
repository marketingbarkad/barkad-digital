from datetime import timedelta

from django.db.models import Count, Exists, F, OuterRef, Q, Sum, Value
from django.utils import timezone

from .access import staff_role
from .contracts import bad_input
from .fulfillment import PICKING_LABELS, require_role, visible_picking
from .models import Picking, Product, StockRejection, StockUpdate
from .sales import search_products


FRESH_FOR_MINUTES = 60
FRESHNESS = ("fresh", "stale", "unknown")
PROBLEM_FILTERS = {
    "reserve_shortfall": Q(stock_at__isnull=False, local_holds__gt=F("available")),
    "exchange_conflict": Q(exchange_conflict=True),
}
MONITORED_PICKING = ("pending", "working", "quality_pending", "discrepancy", "ready")


def products(user, params):
    require_role(user, "warehouse", "director")
    freshness = params.get("freshness", "")
    query = params.get("q", "").strip()
    if freshness not in ("", *FRESHNESS) or len(query) > 180:
        raise bad_input("freshness/q")
    problem = params.get("problem", "")
    if problem and problem not in PROBLEM_FILTERS:
        raise bad_input("problem")
    cutoff = timezone.now() - timedelta(minutes=FRESH_FOR_MINUTES)
    filters = {
        "": Q(), "fresh": Q(stock_at__gte=cutoff), "stale": Q(stock_at__lt=cutoff),
        "unknown": Q(stock_at__isnull=True),
    }
    rows = search_products(Product.objects.filter(active=True).filter(filters[freshness]), query)
    conflicts = StockRejection.objects.filter(
        reason=StockRejection.Reason.CONFLICT, external_id=OuterRef("external_id"),
        version=OuterRef("stock_version"), rejected_at__gte=OuterRef("stock_at"),
    )
    return rows.annotate(
        local_holds=Sum("orderline__quantity", filter=Q(orderline__held=True), default=0),
        exchange_conflict=Exists(conflicts), cutoff=Value(cutoff),
    ).filter(PROBLEM_FILTERS.get(problem, Q())).order_by("sku")


def last_applied_at():
    return StockUpdate.objects.order_by("-applied_at").values_list("applied_at", flat=True).first()


def picking_summary(user):
    require_role(user, "warehouse", "director")
    if staff_role(user) == "director" or user.has_perm("commerce.dispatch_picking"):
        rows = Picking.objects.all()
    else:
        rows = visible_picking(user)
    counts = dict(rows.filter(status__in=MONITORED_PICKING).values("status")
                  .annotate(total=Count("pk")).values_list("status", "total"))
    return {status: counts.get(status, 0) for status in MONITORED_PICKING}


def picking_cards(counts):
    return [{"code": status, "label": PICKING_LABELS[status], "count": count} for status, count in counts.items()]


def view(row):
    freshness = "unknown" if row.stock_at is None else "fresh" if row.stock_at >= row.cutoff else "stale"
    difference = row.available - row.local_holds
    return {
        "sku": row.sku, "name": row.name, "unit": row.unit, "freshness": freshness,
        "stock_at": row.stock_at.isoformat() if row.stock_at else None, "stock_version": row.stock_version,
        "source_available": row.available if row.stock_at else None, "local_holds": row.local_holds,
        "estimated_free": max(0, difference) if row.stock_at else None,
        "reserve_shortfall": max(0, -difference) if row.stock_at else None,
        "exchange_conflict": row.exchange_conflict,
    }
