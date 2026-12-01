from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Subquery, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import push
from .contracts import Problem, bad_input, check_version, forbidden, identity, missing, natural, text_field
from .models import (
    AudienceSegment, CampaignDraft, CampaignNotice, ContentPage, CustomerProfile, MarketingConsent, Membership, Order,
    OrderLine, Product,
)


PERMISSION = "commerce.manage_marketing_plans"
LAUNCH_PERMISSION = "commerce.launch_campaign"
CAMPAIGN_INTERVAL = timedelta(hours=24)
AVERAGE_ORDER_MAX_MINOR = 99_999_999_999
LANGUAGES = {"all": "Все", **dict(ContentPage.Language.choices)}
CHANNELS = {"in_app": "Уведомления сайта и приложения", "push": "Push через Firebase"}
LEGACY_CHANNELS = {"sms", "email"}
LAUNCH_CHANNELS = frozenset(CHANNELS)
SCHEDULE_ERRORS = {
    "segment_changed": "Сегмент изменился после подтверждения. Снимите кампанию с расписания и проверьте сегмент.",
    "permission_revoked": "У сотрудника, подтвердившего расписание, больше нет права запуска.",
}


def require(user):
    if not user.has_perm(PERMISSION):
        raise forbidden()


def require_launch(user):
    require(user)
    if not user.has_perm(LAUNCH_PERMISSION):
        raise forbidden()


def update_scenario(scenario, user, data, *, delay_field="delay_hours", max_delay=720):
    check_version(scenario, data)
    enabled = data.get("enabled") == "on"
    channel = data.get("channel")
    if channel not in LAUNCH_CHANNELS:
        raise bad_input("channel")
    setattr(scenario, delay_field, natural(data, delay_field, maximum=max_delay))
    scenario.channel = channel
    scenario.message_ru = text_field(data, "message_ru", 2000, required=enabled)
    scenario.message_ky = text_field(data, "message_ky", 2000, required=enabled)
    scenario.enabled_since = (scenario.enabled_since or timezone.now()) if enabled else None
    scenario.authorized_by = user if enabled else None
    scenario.version += 1


def authorized_scenario(scenario):
    operator = scenario.authorized_by
    return operator and operator.is_active and operator.has_perms((PERMISSION, LAUNCH_PERMISSION))


def segments(user):
    require(user)
    return AudienceSegment.objects.order_by("name", "pk")


def category_criteria(segment):
    return {"purchase_category": segment.purchase_category, "category_min_orders": segment.category_min_orders,
            "category_period_days": segment.category_period_days}


def average_order_criteria(segment):
    return {"avg_order_min_minor": segment.avg_order_min_minor, "avg_order_period_days": segment.avg_order_period_days}


def promo_order_criteria(segment):
    return {"promo_min_orders": segment.promo_min_orders, "promo_period_days": segment.promo_period_days}


def frequency_criteria(segment):
    return {"frequency_min_orders": segment.frequency_min_orders, "frequency_period_days": segment.frequency_period_days}


def segment_view(row):
    return {"id": str(row.pk), "name": row.name, "language": row.language,
            "purchase_history": row.purchase_history, "version": row.version,
            "registration_period_days": row.registration_period_days, "inactivity_period_days": row.inactivity_period_days,
            **category_criteria(row),
            **average_order_criteria(row), **promo_order_criteria(row), **frequency_criteria(row)}


def update_category_criteria(row, data):
    if not category_criteria(row).keys() & data.keys():
        return
    if "purchase_category" not in data:
        raise bad_input("purchase_category")
    category = text_field(data, "purchase_category", 120, required=False)
    if not category:
        if data.get("category_min_orders") is not None or data.get("category_period_days") is not None:
            raise bad_input("purchase_category")
        row.purchase_category = ""
        row.category_min_orders = row.category_period_days = None
        return
    if category != row.purchase_category and not Product.objects.filter(category=category).exists():
        raise bad_input("purchase_category")
    row.purchase_category = category
    row.category_min_orders = natural(data, "category_min_orders", maximum=100)
    row.category_period_days = natural(data, "category_period_days", maximum=365)


def update_period_rule(row, data, threshold_field, period_field, *, maximum):
    if threshold_field not in data and period_field not in data:
        return
    for field in (threshold_field, period_field):
        if field not in data:
            raise bad_input(field)
    if data[threshold_field] is None and data[period_field] is None:
        setattr(row, threshold_field, None)
        setattr(row, period_field, None)
        return
    setattr(row, threshold_field, natural(data, threshold_field, maximum=maximum))
    setattr(row, period_field, natural(data, period_field, maximum=365))


@transaction.atomic
def save_segment(user, data, pk=None):
    require(user)
    row = AudienceSegment()
    if pk:
        row = AudienceSegment.objects.select_for_update().filter(pk=pk).first()
        if row is None:
            raise missing()
        check_version(row, data)
        row.version += 1
    language = text_field(data, "language", 3)
    if language not in LANGUAGES:
        raise bad_input("language")
    if "purchase_history" in data:
        purchase_history = text_field(data, "purchase_history", 9)
        if purchase_history not in AudienceSegment.PurchaseHistory.values:
            raise bad_input("purchase_history")
        row.purchase_history = purchase_history
    for field in ("registration_period_days", "inactivity_period_days"):
        if field in data:
            setattr(row, field, None if data[field] is None else natural(data, field, maximum=365))
    update_category_criteria(row, data)
    update_period_rule(row, data, "avg_order_min_minor", "avg_order_period_days", maximum=AVERAGE_ORDER_MAX_MINOR)
    update_period_rule(row, data, "promo_min_orders", "promo_period_days", maximum=100)
    update_period_rule(row, data, "frequency_min_orders", "frequency_period_days", maximum=100)
    row.name, row.language = text_field(data, "name", 120), language
    row.save()
    return segment_view(row), 200 if pk else 201


def drafts(user):
    require(user)
    return CampaignDraft.objects.select_related("segment").order_by("-updated_at", "pk")


def campaign_view(row):
    return {"id": str(row.pk), "name": row.name, "segment_id": str(row.segment_id), "segment": row.launch_report["segment_name"] if row.launched_at else row.segment.name,
            "channel": row.channel, "message": row.message, "planned_at": row.planned_at,
            "budget_minor": row.budget_minor, "version": row.version,
            "status": row.status, "launched_at": row.launched_at,
            "scheduled_segment_version": row.scheduled_segment_version, "schedule_error": row.schedule_error or None,
            "report": row.launch_report if row.launched_at else None}


def planned_time(data, local):
    raw = text_field(data, "planned_at", 40, required=False)
    if not raw:
        return None
    try:
        value = parse_datetime(raw)
        if local and value is not None and timezone.is_naive(value):
            value = timezone.make_aware(value)
    except ValueError:
        raise bad_input("planned_at") from None
    if value is None or timezone.is_naive(value):
        raise bad_input("planned_at")
    return value


@transaction.atomic
def save_campaign(user, data, pk=None, *, local=False):
    require(user)
    row = CampaignDraft(actor=user)
    if pk:
        row = CampaignDraft.objects.select_for_update().filter(pk=pk).first()
        if row is None:
            raise missing()
        check_version(row, data)
        require_editable_campaign(row)
        row.version += 1
    segment = AudienceSegment.objects.filter(pk=identity(data.get("segment_id"))).first()
    if segment is None:
        raise missing()
    channel = text_field(data, "channel", 12)
    if channel not in LAUNCH_CHANNELS | LEGACY_CHANNELS:
        raise bad_input("channel")
    row.segment, row.channel = segment, channel
    row.name = text_field(data, "name", 120)
    row.message = text_field(data, "message", 2000)
    row.planned_at = planned_time(data, local)
    row.budget_minor = None if data.get("budget_minor") is None else natural(data, "budget_minor", 0, 10**12)
    row.save()
    return campaign_view(row), 200 if pk else 201


def consenting_retail_profiles():
    opt_in = MarketingConsent.objects.filter(profile_id=OuterRef("pk")).order_by("-created_at", "-pk")
    organization = Membership.objects.filter(user_id=OuterRef("user_id"), active=True)
    profiles = CustomerProfile.objects.filter(user__is_active=True, user__is_staff=False,
                                               user__staff_profile__isnull=True, marketing_opt_in=True)
    return (profiles.annotate(latest_consent=Subquery(opt_in.values("allowed")[:1]))
            .filter(~Exists(organization), latest_consent=True))


def audience_profiles(segment, *, now=None):
    profiles = consenting_retail_profiles()
    if segment.language != "all":
        profiles = profiles.filter(language=segment.language)
    history = AudienceSegment.PurchaseHistory
    rule = segment.purchase_history
    retail_orders = Order.objects.filter(user_id=OuterRef("user_id"), site__isnull=True)
    delivered = retail_orders.filter(status__in=("delivered", "fulfilled"))
    if rule != history.ALL:
        if rule == history.REPEAT:
            profiles = profiles.filter(Exists(delivered[1:2]))
        elif rule == history.PURCHASED:
            profiles = profiles.filter(Exists(delivered))
        else:
            profiles = profiles.filter(~Exists(delivered))
    now = now or timezone.now()
    if segment.registration_period_days is not None:
        profiles = profiles.filter(user__date_joined__range=(now - timedelta(days=segment.registration_period_days), now))
    if segment.inactivity_period_days is not None:
        cutoff = now - timedelta(days=segment.inactivity_period_days)
        valid_orders = retail_orders.filter(created_at__lte=now).exclude(status="cancelled")
        profiles = profiles.filter(Exists(valid_orders.filter(created_at__lte=cutoff)),
                                   ~Exists(valid_orders.filter(created_at__gt=cutoff)))
    if segment.purchase_category:
        category_lines = OrderLine.objects.filter(order_id=OuterRef("pk"), product__category=segment.purchase_category)
        purchases = delivered.filter(Exists(category_lines),
                                     created_at__range=(now - timedelta(days=segment.category_period_days), now))
        offset = segment.category_min_orders - 1
        profiles = profiles.filter(Exists(purchases[offset:offset + 1]))
    if segment.avg_order_min_minor is not None:
        recent = delivered.filter(created_at__range=(now - timedelta(days=segment.avg_order_period_days), now))
        # Compare the sum with count times the threshold to avoid rounding fractional tyiyn.
        qualifying_spend = recent.order_by().values("user_id").annotate(spend=Sum("total_minor")).filter(
            spend__gte=Count("pk") * segment.avg_order_min_minor,
        )
        profiles = profiles.filter(Exists(qualifying_spend))
    if segment.promo_min_orders is not None:
        discounted = delivered.filter(created_at__range=(now - timedelta(days=segment.promo_period_days), now),
                                      promoredemption__discount_minor__gt=0)
        offset = segment.promo_min_orders - 1
        profiles = profiles.filter(Exists(discounted[offset:offset + 1]))
    if segment.frequency_min_orders is not None:
        recent = delivered.filter(created_at__range=(now - timedelta(days=segment.frequency_period_days), now))
        offset = segment.frequency_min_orders - 1
        profiles = profiles.filter(Exists(recent[offset:offset + 1]))
    return profiles


def segment_criteria(segment):
    return {"customer_type": "b2c", "language": segment.language,
            "marketing_opt_in": True, "purchase_history": segment.purchase_history,
            "registration_period_days": segment.registration_period_days,
            "inactivity_period_days": segment.inactivity_period_days, **category_criteria(segment),
            **average_order_criteria(segment), **promo_order_criteria(segment), **frequency_criteria(segment)}


def preview_view(row):
    return {"campaign_version": row.campaign_version, "segment_version": row.segment_version, "criteria": row.criteria,
            "audience_count": row.audience_count, "calculated_at": row.calculated_at}


def previews(user, campaign_id):
    row = drafts(user).filter(pk=campaign_id).first()
    if row is None:
        raise missing()
    return row.previews.order_by("-calculated_at", "-pk")


@transaction.atomic
def preview(user, campaign_id, data):
    require(user)
    row = CampaignDraft.objects.select_for_update().filter(pk=campaign_id).first()
    if row is None:
        raise missing()
    check_version(row, data)
    segment = row.segment
    return preview_view(row.previews.create(
        campaign_version=row.version, segment_version=segment.version, actor=user,
        criteria=segment_criteria(segment),
        audience_count=audience_profiles(segment).count(),
    ))


def push_report(user, campaign_id):
    row = drafts(user).filter(pk=campaign_id, channel="push", launched_at__isnull=False).first()
    if row is None:
        raise missing()
    return push.report(row.pk)


def lock_campaign(campaign_id):
    row = CampaignDraft.objects.select_for_update().filter(pk=campaign_id).first()
    if row is None:
        raise missing()
    return row


def require_editable_campaign(row):
    if row.launched_at:
        raise Problem("campaign_launched", "Запущенную кампанию нельзя изменить.", 409)
    if row.scheduled_by_id:
        raise Problem("campaign_scheduled", "Сначала снимите кампанию с расписания.", 409)


def check_launch_channel(row):
    if row.channel not in LAUNCH_CHANNELS:
        raise Problem("campaign_channel_unavailable", "Выберите внутреннее уведомление или push.", 409)


def lock_segment(row, data):
    segment = AudienceSegment.objects.select_for_update().get(pk=row.segment_id)
    check_version(segment, {"version": natural(data, "segment_version")})
    return segment


@transaction.atomic
def schedule(user, campaign_id, data):
    require_launch(user)
    row = lock_campaign(campaign_id)
    check_version(row, data)
    require_editable_campaign(row)
    check_launch_channel(row)
    if not row.planned_at or row.planned_at <= timezone.now():
        raise Problem("campaign_future_time_required", "Укажите будущее время запуска.", 409)
    segment = lock_segment(row, data)
    row.scheduled_by, row.scheduled_segment_version = user, segment.version
    row.version += 1
    row.save(update_fields=("scheduled_by", "scheduled_segment_version", "version", "updated_at"))
    return campaign_view(row)


@transaction.atomic
def cancel_schedule(user, campaign_id, data):
    require_launch(user)
    row = lock_campaign(campaign_id)
    check_version(row, data)
    if row.launched_at or not row.scheduled_by_id:
        raise Problem("campaign_not_scheduled", "Кампания отсутствует в расписании.", 409)
    row.scheduled_by, row.scheduled_segment_version, row.schedule_error = None, None, ""
    row.version += 1
    row.save(update_fields=("scheduled_by", "scheduled_segment_version", "schedule_error", "version", "updated_at"))
    return campaign_view(row)


@transaction.atomic
def launch(user, campaign_id, data):
    require_launch(user)
    row = lock_campaign(campaign_id)
    check_version(row, data)
    if row.launched_at:
        return campaign_view(row)
    require_editable_campaign(row)
    check_launch_channel(row)
    segment = lock_segment(row, data)
    if row.planned_at and row.planned_at > timezone.now():
        raise Problem("campaign_scheduled", "Кампания ещё не достигла запланированного времени.", 409)
    return deliver_campaign(row, segment, user, mode="manual")


def due_campaigns(now):
    return CampaignDraft.objects.filter(scheduled_by__isnull=False, launched_at__isnull=True,
                                        schedule_error="", planned_at__lte=now)


@transaction.atomic
def launch_scheduled(campaign_id, now):
    row = due_campaigns(now).select_for_update().filter(pk=campaign_id).first()
    if row is None:
        return None
    operator = row.scheduled_by
    if not operator.is_active or not operator.has_perms((PERMISSION, LAUNCH_PERMISSION)):
        row.schedule_error = "permission_revoked"
    else:
        segment = AudienceSegment.objects.select_for_update().get(pk=row.segment_id)
        if segment.version == row.scheduled_segment_version:
            deliver_campaign(row, segment, operator, mode="scheduled")
            return "launched"
        row.schedule_error = "segment_changed"
    row.version += 1
    row.save(update_fields=("schedule_error", "version", "updated_at"))
    return "blocked"


def launch_due(limit):
    now = timezone.now()
    campaign_ids = list(due_campaigns(now).order_by("planned_at", "pk").values_list("pk", flat=True)[:limit])
    counts = {"launched": 0, "blocked": 0}
    for campaign_id in campaign_ids:
        result = launch_scheduled(campaign_id, now)
        if result:
            counts[result] += 1
    return counts


def deliver_campaign(row, segment, user, *, mode):
    audience = audience_profiles(segment)
    # Consent updates also lock this user row. Sorted locks serialize overlapping launches.
    candidate_ids = list(get_user_model().objects.filter(pk__in=audience.values("user_id"))
                         .order_by("pk").select_for_update().values_list("pk", flat=True))
    now = timezone.now()
    eligible_count, delivered_count, push_queued_count = 0, 0, 0
    for start in range(0, len(candidate_ids), 500):
        eligible = list(audience.filter(user_id__in=candidate_ids[start:start + 500])
                        .values_list("user_id", flat=True))
        recent = set(CampaignNotice.objects.filter(user_id__in=eligible, sent_at__gt=now - CAMPAIGN_INTERVAL)
                     .values_list("user_id", flat=True))
        notices = [CampaignNotice(campaign=row, user_id=user_id, sent_at=now)
                   for user_id in eligible if user_id not in recent]
        CampaignNotice.objects.bulk_create(notices)
        if row.channel == "push":
            push_queued_count += push.queue(notices, now)
        eligible_count += len(eligible)
        delivered_count += len(notices)
    row.launched_at, row.launched_by = now, user
    row.launch_report = {"launch_mode": mode, "criteria": segment_criteria(segment), "segment_version": segment.version,
                         "segment_name": segment.name, "audience_count": eligible_count, "delivered_count": delivered_count,
                         "frequency_skipped_count": eligible_count - delivered_count}
    if row.channel == "push":
        row.launch_report["push_queued_count"] = push_queued_count
    row.save(update_fields=("launched_at", "launched_by", "launch_report", "updated_at"))
    return campaign_view(row)
