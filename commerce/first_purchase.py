from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Sum
from django.utils import timezone

from . import marketing, push
from .contracts import bad_input, check_version, natural, text_field
from .models import CampaignNotice, FirstPurchaseScenario, Order, PromoCode
from .pricing import promo_limit_reached


@transaction.atomic
def configure(user, data):
    marketing.require_launch(user)
    scenario, _ = FirstPurchaseScenario.objects.select_for_update().get_or_create(pk=1)
    check_version(scenario, data)
    enabled = data.get("enabled") == "on"
    channel = data.get("channel")
    if channel not in marketing.LAUNCH_CHANNELS:
        raise bad_input("channel")
    code = text_field(data, "promo_code", 40, required=False).upper()
    promo = None
    if code:
        promo = PromoCode.objects.filter(code=code, target_user__isnull=True).first()
        if promo is None:
            raise bad_input("promo_code")
    scenario.delay_hours = natural(data, "delay_hours", maximum=720)
    scenario.channel = channel
    scenario.message_ru = text_field(data, "message_ru", 2000, required=enabled)
    scenario.message_ky = text_field(data, "message_ky", 2000, required=enabled)
    scenario.promo = promo
    scenario.enabled_since = (scenario.enabled_since or timezone.now()) if enabled else None
    scenario.authorized_by = user if enabled else None
    scenario.version += 1
    scenario.save()


def eligible_profiles(scenario, now):
    orders = Order.objects.filter(user_id=OuterRef("user_id"), site__isnull=True)
    sent = CampaignNotice.objects.filter(user_id=OuterRef("user_id"), campaign__isnull=True)
    recent = CampaignNotice.objects.filter(user_id=OuterRef("user_id"), sent_at__gt=now - marketing.CAMPAIGN_INTERVAL)
    profiles = marketing.consenting_retail_profiles().filter(
        ~Exists(orders), ~Exists(sent), ~Exists(recent), user__date_joined__gte=scenario.enabled_since,
        user__date_joined__lte=now - timedelta(hours=scenario.delay_hours),
    )
    promo = scenario.promo
    if promo:
        if not promo.active or not promo.starts_at <= now < promo.ends_at or promo.target_user_id:
            return profiles.none()
        if promo.max_uses is not None or promo.budget_minor is not None:
            totals = promo.redemptions.exclude(order__status="cancelled").aggregate(
                uses=Count("pk"), spent=Sum("discount_minor", default=0),
            )
            if promo_limit_reached(promo, used_by_customer=0, discount=1, **totals):
                return profiles.none()
        if promo.audience_segment_id:
            profiles = profiles.filter(pk__in=marketing.audience_profiles(promo.audience_segment).values("pk"))
    return profiles


def make_notice(scenario, user_id, language, now):
    if language == "ky":
        label, message = "Биринчи сатып алуу", scenario.message_ky
    else:
        label, message = "Первая покупка", scenario.message_ru
    if scenario.promo_id:
        message = f"{message} · Промокод {scenario.promo.code}"
    return CampaignNotice(user_id=user_id, sent_at=now, first_purchase_label=label, first_purchase_message=message)


@transaction.atomic
def run(limit):
    scenario = FirstPurchaseScenario.objects.select_for_update().filter(pk=1, enabled_since__isnull=False).first()
    if scenario is None:
        return 0, 0
    operator = scenario.authorized_by
    if operator is None or not operator.is_active or not operator.has_perms((marketing.PERMISSION, marketing.LAUNCH_PERMISSION)):
        return 0, 0
    now = timezone.now()
    profiles = eligible_profiles(scenario, now)
    batch = profiles.order_by("user__date_joined", "user_id").values("user_id")[:limit]
    candidates = list(get_user_model().objects.filter(pk__in=batch).order_by("pk")
                      .select_for_update().values_list("pk", flat=True))
    # Checkout, consent changes, and other campaigns lock these same user rows.
    recipients = profiles.filter(user_id__in=candidates).values_list("user_id", "language")
    notices = [make_notice(scenario, user_id, language, now) for user_id, language in recipients]
    CampaignNotice.objects.bulk_create(notices)
    queued = push.queue(notices, now) if scenario.channel == "push" else 0
    return len(notices), queued
