from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from . import marketing, push
from .models import CampaignNotice, CartReminderScenario, Order


@transaction.atomic
def configure(user, data):
    marketing.require_launch(user)
    scenario, _ = CartReminderScenario.objects.select_for_update().get_or_create(pk=1)
    marketing.update_scenario(scenario, user, data)
    scenario.save()


def eligible_profiles(scenario, now):
    orders = Order.objects.filter(user_id=OuterRef("user_id"), site__isnull=True,
                                  created_at__gte=OuterRef("user__sharedcart__changed_at"))
    prior = CampaignNotice.objects.filter(user_id=OuterRef("user_id"), cart_version=OuterRef("user__sharedcart__version"))
    recent = CampaignNotice.objects.filter(user_id=OuterRef("user_id"), sent_at__gt=now - marketing.CAMPAIGN_INTERVAL)
    return marketing.consenting_retail_profiles().filter(
        ~Exists(orders), ~Exists(prior), ~Exists(recent),
        user__sharedcart__changed_at__gte=scenario.enabled_since,
        user__sharedcart__changed_at__lte=now - timedelta(hours=scenario.delay_hours),
    ).exclude(user__sharedcart__quantities={})


def make_notice(scenario, user_id, version, language, now):
    label = "Аяктабаган себет" if language == "ky" else "Незавершённая корзина"
    return CampaignNotice(user_id=user_id, cart_version=version, sent_at=now, scenario_label=label,
                          scenario_message=scenario.message_ky if language == "ky" else scenario.message_ru)


@transaction.atomic
def run(limit):
    scenario = CartReminderScenario.objects.select_for_update().filter(pk=1, enabled_since__isnull=False).first()
    if scenario is None or not marketing.authorized_scenario(scenario):
        return 0, 0
    now = timezone.now()
    profiles = eligible_profiles(scenario, now)
    batch = profiles.order_by("user__sharedcart__changed_at", "user_id").values("user_id")[:limit]
    candidates = list(get_user_model().objects.filter(pk__in=batch).order_by("pk")
                      .select_for_update().values_list("pk", flat=True))
    # Recheck against cart edits, consent changes, and checkout under the account lock.
    recipients = profiles.filter(user_id__in=candidates).values_list("user_id", "user__sharedcart__version", "language")
    notices = [make_notice(scenario, user_id, version, language, now) for user_id, version, language in recipients]
    CampaignNotice.objects.bulk_create(notices)
    queued = push.queue(notices, now) if scenario.channel == "push" else 0
    return len(notices), queued
