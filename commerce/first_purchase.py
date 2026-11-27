from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from . import marketing, push
from .models import CampaignNotice, FirstPurchaseScenario, Order
from .pricing import profiles_with_scenario_promo, scenario_promo


@transaction.atomic
def configure(user, data):
    marketing.require_launch(user)
    scenario, _ = FirstPurchaseScenario.objects.select_for_update().get_or_create(pk=1)
    marketing.update_scenario(scenario, user, data)
    scenario.promo = scenario_promo(data)
    scenario.save()


def eligible_profiles(scenario, now):
    orders = Order.objects.filter(user_id=OuterRef("user_id"), site__isnull=True)
    sent = CampaignNotice.objects.filter(user_id=OuterRef("user_id"), campaign__isnull=True,
                                         cart_version__isnull=True, reactivation_order__isnull=True)
    recent = CampaignNotice.objects.filter(user_id=OuterRef("user_id"), sent_at__gt=now - marketing.CAMPAIGN_INTERVAL)
    profiles = marketing.consenting_retail_profiles().filter(
        ~Exists(orders), ~Exists(sent), ~Exists(recent), user__date_joined__gte=scenario.enabled_since,
        user__date_joined__lte=now - timedelta(hours=scenario.delay_hours),
    )
    return profiles_with_scenario_promo(profiles, scenario.promo, now)


def make_notice(scenario, user_id, language, now):
    if language == "ky":
        label, message = "Биринчи сатып алуу", scenario.message_ky
    else:
        label, message = "Первая покупка", scenario.message_ru
    if scenario.promo_id:
        message = f"{message} · Промокод {scenario.promo.code}"
    return CampaignNotice(user_id=user_id, sent_at=now, scenario_label=label, scenario_message=message)


@transaction.atomic
def run(limit):
    scenario = FirstPurchaseScenario.objects.select_for_update().filter(pk=1, enabled_since__isnull=False).first()
    if scenario is None:
        return 0, 0
    if not marketing.authorized_scenario(scenario):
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
