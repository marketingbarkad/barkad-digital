import re

from django.conf import settings
from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.utils import timezone

from . import delivery_zones, marketing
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


def promo_limit_reached(promo, *, uses, used_by_customer, spent, discount):
    return (used_by_customer >= promo.per_user_limit or
            (promo.max_uses is not None and uses >= promo.max_uses) or
            (promo.budget_minor is not None and spent + discount > promo.budget_minor))


def scenario_promo(data):
    code = code_from(data)
    if not code:
        return None
    promo = PromoCode.objects.filter(code=code, target_user__isnull=True).first()
    if promo is None:
        raise bad_input("promo_code")
    return promo


def profiles_with_scenario_promo(profiles, promo, now):
    if promo is None:
        return profiles
    if not promo.active or not promo.starts_at <= now < promo.ends_at or promo.target_user_id:
        return profiles.none()
    redemptions = promo.redemptions.exclude(order__status="cancelled")
    if promo.max_uses is not None or promo.budget_minor is not None:
        totals = redemptions.aggregate(uses=Count("pk"), spent=Sum("discount_minor", default=0))
        if promo_limit_reached(promo, used_by_customer=0, discount=1, **totals):
            return profiles.none()
    if promo.audience_segment_id:
        profiles = profiles.filter(pk__in=marketing.audience_profiles(promo.audience_segment).values("pk"))
    exhausted = (redemptions.filter(user_id=OuterRef("user_id")).order_by().values("user_id")
                 .annotate(uses=Count("pk")).filter(uses__gte=promo.per_user_limit))
    return profiles.filter(~Exists(exhausted))


def personal_offers(user, language):
    if not user.is_authenticated:
        return []
    now = timezone.now()
    live = Q(redemptions__isnull=False) & ~Q(redemptions__order__status="cancelled")
    offers = (PromoCode.objects.filter(audience_segment__isnull=False, active=True,
                                       starts_at__lte=now, ends_at__gt=now)
              .filter(Q(target_user__isnull=True) | Q(target_user=user))
              .select_related("audience_segment")
              .annotate(uses=Count("redemptions", filter=live),
                        used_by_customer=Count("redemptions", filter=live & Q(redemptions__user=user)),
                        spent=Sum("redemptions__discount_minor", filter=live, default=0))
              .order_by("ends_at", "code"))
    eligible_segments = {}
    result = []
    for promo in offers:
        if promo_limit_reached(promo, uses=promo.uses, used_by_customer=promo.used_by_customer,
                               spent=promo.spent, discount=1):
            continue
        segment_id = promo.audience_segment_id
        if segment_id not in eligible_segments:
            eligible_segments[segment_id] = marketing.audience_profiles(promo.audience_segment).filter(user=user).exists()
        if eligible_segments[segment_id]:
            name = (promo.name_ky or promo.name) if language == "ky" else promo.name
            result.append({"code": promo.code, "name": name})
            if len(result) == 12:
                break
    return result


def select_promo(user, site, code, lines, products, subtotal, *, lock):
    if not code:
        return None, 0
    rows = PromoCode.objects.filter(code=code, active=True)
    if lock:
        rows = rows.select_for_update()
    promo = rows.first() if site is None else None
    now = timezone.now()
    if (not promo or not promo.starts_at <= now < promo.ends_at or
            promo.target_user_id not in (None, user.pk) or
            (promo.audience_segment_id and
             not marketing.audience_profiles(promo.audience_segment).filter(user=user).exists())):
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
    if promo_limit_reached(promo, discount=discount, **totals):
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
