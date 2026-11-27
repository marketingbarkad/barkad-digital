from django.db import transaction
from django.db.models import Exists, OuterRef, Subquery
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .contracts import bad_input, check_version, forbidden, identity, missing, natural, text_field
from .models import AudienceSegment, CampaignDraft, ContentPage, CustomerProfile, MarketingConsent, Membership, Order


PERMISSION = "commerce.manage_marketing_plans"
LANGUAGES = {"all": "Все", **dict(ContentPage.Language.choices)}
CHANNELS = {"in_app": "В приложении", "sms": "SMS", "email": "Email"}


def require(user):
    if not user.has_perm(PERMISSION):
        raise forbidden()


def segments(user):
    require(user)
    return AudienceSegment.objects.order_by("name", "pk")


def segment_view(row):
    return {"id": str(row.pk), "name": row.name, "language": row.language,
            "purchase_history": row.purchase_history, "version": row.version}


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
    row.name, row.language = text_field(data, "name", 120), language
    row.save()
    return segment_view(row), 200 if pk else 201


def drafts(user):
    require(user)
    return CampaignDraft.objects.select_related("segment").order_by("-updated_at", "pk")


def campaign_view(row):
    return {"id": str(row.pk), "name": row.name, "segment_id": str(row.segment_id), "segment": row.segment.name,
            "channel": row.channel, "message": row.message, "planned_at": row.planned_at,
            "budget_minor": row.budget_minor, "version": row.version, "status": "draft"}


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
        row.version += 1
    segment = AudienceSegment.objects.filter(pk=identity(data.get("segment_id"))).first()
    if segment is None:
        raise missing()
    channel = text_field(data, "channel", 12)
    if channel not in CHANNELS:
        raise bad_input("channel")
    row.segment, row.channel = segment, channel
    row.name = text_field(data, "name", 120)
    row.message = text_field(data, "message", 2000)
    row.planned_at = planned_time(data, local)
    row.budget_minor = None if data.get("budget_minor") is None else natural(data, "budget_minor", 0, 10**12)
    row.save()
    return campaign_view(row), 200 if pk else 201


def audience_profiles(segment):
    opt_in = MarketingConsent.objects.filter(profile_id=OuterRef("pk")).order_by("-created_at", "-pk")
    organization = Membership.objects.filter(user_id=OuterRef("user_id"), active=True)
    profiles = CustomerProfile.objects.filter(user__is_active=True, user__is_staff=False,
                                               user__staff_profile__isnull=True, marketing_opt_in=True)
    profiles = (
        profiles.annotate(latest_consent=Subquery(opt_in.values("allowed")[:1]))
        .filter(~Exists(organization), latest_consent=True)
    )
    if segment.language != "all":
        profiles = profiles.filter(language=segment.language)
    history = AudienceSegment.PurchaseHistory
    rule = segment.purchase_history
    if rule != history.ALL:
        delivered = Order.objects.filter(user_id=OuterRef("user_id"), site__isnull=True, status="delivered")
        if rule == history.REPEAT:
            profiles = profiles.filter(Exists(delivered[1:2]))
        elif rule == history.PURCHASED:
            profiles = profiles.filter(Exists(delivered))
        else:
            profiles = profiles.filter(~Exists(delivered))
    return profiles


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
    row = drafts(user).select_for_update().filter(pk=campaign_id).first()
    if row is None:
        raise missing()
    check_version(row, data)
    segment = row.segment
    return preview_view(row.previews.create(
        campaign_version=row.version, segment_version=segment.version, actor=user,
        criteria={"customer_type": "b2c", "language": segment.language,
                  "marketing_opt_in": True, "purchase_history": segment.purchase_history},
        audience_count=audience_profiles(segment).count(),
    ))
