from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, OuterRef, Subquery
from django.utils import timezone

from . import marketing, push
from .models import Audit, CampaignNotice, Order, ReactivationScenario
from .pricing import profiles_with_scenario_promo, scenario_promo


@transaction.atomic
def configure(user, data):
    marketing.require_launch(user)
    scenario, _ = ReactivationScenario.objects.select_for_update().get_or_create(pk=1)
    marketing.update_scenario(scenario, user, data, delay_field="delay_days", max_delay=365)
    scenario.promo = scenario_promo(data)
    scenario.save()


def qualifying_profiles(scenario, now):
    retail_orders = Order.objects.filter(user_id=OuterRef("user_id"), site__isnull=True)
    active = retail_orders.exclude(status__in=("cancelled", "fulfilled", "delivered"))
    deliveries = Audit.objects.filter(order__user_id=OuterRef("user_id"), order__site__isnull=True,
                                      order__status__in=("fulfilled", "delivered"), action="delivery_deliver",
                                      current="delivered", happened_at__lte=now).order_by("-happened_at", "-pk")
    profiles = marketing.consenting_retail_profiles().annotate(
        last_delivery_at=Subquery(deliveries.values("happened_at")[:1]),
        last_delivery_order_id=Subquery(deliveries.values("order_id")[:1]),
    ).filter(~Exists(active), last_delivery_at__lte=now - timedelta(days=scenario.delay_days))
    return profiles_with_scenario_promo(profiles, scenario.promo, now)


def ready_profiles(scenario, now):
    already_sent = CampaignNotice.objects.filter(user_id=OuterRef("user_id"),
                                                 reactivation_order_id=OuterRef("last_delivery_order_id"))
    recent = CampaignNotice.objects.filter(user_id=OuterRef("user_id"), sent_at__gt=now - marketing.CAMPAIGN_INTERVAL)
    return qualifying_profiles(scenario, now).filter(~Exists(already_sent), ~Exists(recent))


def still_relevant(notice, now):
    scenario = ReactivationScenario.objects.filter(pk=1, enabled_since__lte=notice.sent_at, channel="push").first()
    return (scenario is not None and marketing.authorized_scenario(scenario) and
            qualifying_profiles(scenario, now).filter(user_id=notice.user_id,
                                                       last_delivery_order_id=notice.reactivation_order_id).exists())


def make_notice(scenario, user_id, order_id, language, now):
    if language == "ky":
        label, message = "Кайра кош келиңиз", scenario.message_ky
    else:
        label, message = "Возвращайтесь в BARKAD", scenario.message_ru
    if scenario.promo_id:
        message = f"{message} · Промокод {scenario.promo.code}"
    return CampaignNotice(user_id=user_id, reactivation_order_id=order_id, sent_at=now,
                          scenario_label=label, scenario_message=message)


@transaction.atomic
def run(limit):
    scenario = ReactivationScenario.objects.select_for_update().filter(pk=1, enabled_since__isnull=False).first()
    if scenario is None or not marketing.authorized_scenario(scenario):
        return 0, 0
    now = timezone.now()
    batch = ready_profiles(scenario, now).order_by("last_delivery_at", "user_id").values("user_id")[:limit]
    candidates = list(get_user_model().objects.filter(pk__in=batch).order_by("pk")
                      .select_for_update().values_list("pk", flat=True))
    if not candidates:
        return 0, 0
    # Checkout, consent changes and other campaigns share the account lock.
    recipients = ready_profiles(scenario, now).filter(user_id__in=candidates).values_list(
        "user_id", "last_delivery_order_id", "language",
    )
    notices = [make_notice(scenario, user_id, order_id, language, now) for user_id, order_id, language in recipients]
    CampaignNotice.objects.bulk_create(notices)
    queued = push.queue(notices, now) if scenario.channel == "push" else 0
    return len(notices), queued
