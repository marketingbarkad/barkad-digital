import re

from django.conf import settings
from django.db.models import Count, Q, Sum
from django.utils import timezone

from . import delivery_zones
from .access import has_partner_access
from .contracts import Problem, bad_input, identity, text_field
from .models import DeliveryWindow, Order, PromoCode


def code_from(data):
    code = text_field(data, "promo_code", 40, required=False).upper()
    if code and not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,39}", code):
        raise bad_input("promo_code")
    return code


def choices_for(user, site):
    if site is None and has_partner_access(user):
        raise bad_input("site_id")
    in_zone = Q(zone_id__in=delivery_zones.active_zones().values("pk"))
    coverage = in_zone if settings.BARKAD_REQUIRE_DELIVERY_ZONE else in_zone | Q(zone_id__isnull=True)
    return DeliveryWindow.objects.filter(coverage, active=True, channel="b2b" if site else "b2c",
                                         starts_at__gt=timezone.now())


def booked_orders():
    return Order.objects.exclude(status="cancelled")


def window_view(row, booked=None, *, zone=None):
    occupied = row.booked if booked is None else booked
    if booked is None and row.zone_id:
        zone = delivery_zones.view(row.zone)
    result = {"id": str(row.pk), "name": row.name, "starts_at": row.starts_at.isoformat(),
              "ends_at": row.ends_at.isoformat(), "fee_minor": row.fee_minor,
              "minimum_minor": row.minimum_minor, "remaining": max(0, row.capacity - occupied)}
    if zone is not None:
        result["zone"] = zone
    return result


def listed_windows(user, site):
    return choices_for(user, site).select_related("zone").annotate(
        booked=Count("order", filter=~Q(order__status="cancelled")),
    ).order_by("starts_at", "pk")


def select_window(user, site, supplied, subtotal, *, address, lock, current_order=None):
    if supplied is None:
        if settings.BARKAD_REQUIRE_DELIVERY_ZONE:
            raise Problem("delivery_zone_required", "Выберите интервал с доступной зоной доставки.", 409)
        return None, None
    rows = choices_for(user, site)
    if lock:
        rows = rows.select_for_update()
    try:
        window = rows.filter(pk=identity(supplied)).first()
    except Problem:
        raise bad_input("delivery_window_id") from None
    if window is None or window.starts_at <= timezone.now():
        raise Problem("delivery_unavailable", "Интервал доставки недоступен.", 409)
    zone = delivery_zones.check_window_address(window, address, lock=lock)
    reservations = booked_orders().filter(delivery_window=window)
    if current_order is not None:
        reservations = reservations.exclude(pk=current_order.pk)
    occupied = reservations.count()
    if occupied >= window.capacity:
        raise Problem("delivery_full", "На этот интервал больше нет мест.", 409)
    if subtotal < window.minimum_minor:
        raise Problem("delivery_minimum", "Сумма товаров меньше минимума для выбранного интервала.", 409)
    terms = window_view(window, occupied, zone=zone)
    terms.pop("remaining")
    return window, terms


def select_promo(user, site, code, lines, products, subtotal, *, lock):
    if not code:
        return None, 0
    rows = PromoCode.objects.filter(code=code, active=True)
    if lock:
        rows = rows.select_for_update()
    promo = rows.first() if site is None else None
    now = timezone.now()
    if (not promo or not promo.starts_at <= now < promo.ends_at or
            promo.target_user_id not in (None, user.pk)):
        raise Problem("promo_unavailable", "Промокод недоступен для этого заказа.", 409)
    if subtotal < promo.minimum_minor:
        raise Problem("promo_minimum", "Сумма товаров меньше минимума по промокоду.", 409)
    eligible = sum(row["unit_price_minor"] * row["quantity"] for row in lines
                   if not promo.category or products[row["sku"]].category == promo.category)
    discount = min(eligible, promo.fixed_minor) if promo.fixed_minor is not None else eligible * promo.rate_bps // 10000
    if not discount:
        raise Problem("promo_products", "В корзине нет подходящих товаров для промокода.", 409)
    totals = promo.redemptions.exclude(order__status="cancelled").aggregate(uses=Count("pk"), used_by_customer=Count("pk", filter=Q(user=user)),
                                         spent=Sum("discount_minor", default=0))
    if (totals["used_by_customer"] >= promo.per_user_limit or
            (promo.max_uses is not None and totals["uses"] >= promo.max_uses) or
            (promo.budget_minor is not None and totals["spent"] + discount > promo.budget_minor)):
        raise Problem("promo_limit", "Лимит промокода исчерпан.", 409)
    return promo, discount


def terms_for(user, site, lines, products, subtotal, code, window_id, *, address=None, lock=False, current_order=None):
    window, delivery = select_window(user, site, window_id, subtotal, address=address, lock=lock,
                                     current_order=current_order)
    promo, discount = select_promo(user, site, code, lines, products, subtotal, lock=lock)
    fee = window.fee_minor if window else 0
    return window, promo, {
        "subtotal_minor": subtotal, "discount_minor": discount, "delivery_fee_minor": fee,
        "promo_code": code, "delivery_window": delivery,
    }
