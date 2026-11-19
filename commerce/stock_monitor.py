from datetime import timedelta

from django.db.models import Q, Sum, Value
from django.utils import timezone

from .contracts import bad_input
from .fulfillment import require_role
from .models import Product
from .sales import search_products


FRESH_FOR_MINUTES = 60
FRESHNESS = ("fresh", "stale", "unknown")


def products(user, params):
    require_role(user, "warehouse", "director")
    freshness = params.get("freshness", "")
    query = params.get("q", "").strip()
    if freshness not in ("", *FRESHNESS) or len(query) > 180:
        raise bad_input("freshness/q")
    cutoff = timezone.now() - timedelta(minutes=FRESH_FOR_MINUTES)
    filters = {
        "": Q(), "fresh": Q(stock_at__gte=cutoff), "stale": Q(stock_at__lt=cutoff),
        "unknown": Q(stock_at__isnull=True),
    }
    rows = search_products(Product.objects.filter(active=True).filter(filters[freshness]), query)
    return rows.annotate(local_holds=Sum("orderline__quantity", filter=Q(orderline__held=True), default=0),
                         cutoff=Value(cutoff)).order_by("sku")


def view(row):
    freshness = "unknown" if row.stock_at is None else "fresh" if row.stock_at >= row.cutoff else "stale"
    return {
        "sku": row.sku, "name": row.name, "unit": row.unit, "freshness": freshness,
        "stock_at": row.stock_at.isoformat() if row.stock_at else None, "stock_version": row.stock_version,
        "source_available": row.available if row.stock_at else None, "local_holds": row.local_holds,
        "estimated_free": max(0, row.available - row.local_holds) if row.stock_at else None,
    }
