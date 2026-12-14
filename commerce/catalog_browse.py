from datetime import timedelta

from django.db.models import BigIntegerField, F, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from . import content
from .models import Audit, HomeBlock, OrderLine


SORTS = {
    "": "По умолчанию",
    "price_asc": "Сначала дешевле",
    "price_desc": "Сначала дороже",
    "popular": "По популярности",
}
SECTIONS = {"": "Все товары", **dict(HomeBlock.CatalogSection.choices)}


def controls(data):
    return {
        "section": content.query_code(data, "section", SECTIONS, ""),
        "sort": content.query_code(data, "sort", SORTS, ""),
        "in_stock": content.query_code(data, "in_stock", ("", "0", "1"), "") == "1",
    }


def active_home_blocks(channel, language):
    now = timezone.now()
    return HomeBlock.objects.filter(
        Q(starts_at__isnull=True) | Q(starts_at__lte=now),
        Q(ends_at__isnull=True) | Q(ends_at__gt=now),
        enabled=True, language=language, **{"website" if channel == "web" else "mobile": True},
    )


def rank(products, *, section, sort, in_stock, channel, language, site):
    if section:
        collections = active_home_blocks(channel, language or "ru").filter(
            kind=HomeBlock.Kind.COLLECTION, catalog_section=section,
        ).values_list("product_ids", flat=True)
        products = products.filter(pk__in={pk for ids in collections for pk in ids})
    if in_stock:
        reserved = OrderLine.objects.filter(product_id=OuterRef("pk"), held=True)
        minimum = F("outlet_price__multiple") if site else 1
        products = products.alias(reserved=units(reserved)).filter(available__gte=F("reserved") + minimum)
    if sort == "popular":
        now = timezone.now()
        delivered = Audit.objects.filter(
            action="delivery_deliver", current="delivered",
            happened_at__gte=now - timedelta(days=30), happened_at__lte=now,
        ).values("order_id")
        sold = OrderLine.objects.filter(
            product_id=OuterRef("pk"), order_id__in=delivered, order__site__isnull=True, order__status="fulfilled",
        )
        return products.alias(sold=units(sold)).order_by("-sold", "sku")
    if sort in ("price_asc", "price_desc"):
        price = "outlet_price__amount_minor" if site else "retail_price_minor"
        return products.order_by(("-" if sort == "price_desc" else "") + price, "sku")
    return products.order_by("sku")


def units(lines):
    total = lines.order_by().values("product_id").annotate(total=Sum("quantity")).values("total")
    return Coalesce(Subquery(total, output_field=BigIntegerField()), 0, output_field=BigIntegerField())
