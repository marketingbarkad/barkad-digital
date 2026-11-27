from heapq import merge
from itertools import islice

from django.utils import timezone

from . import operations
from .contracts import missing
from .models import CampaignNotice


CAMPAIGN_PREFIX = "campaign-"


def campaign_view(notice):
    campaign = notice.campaign
    result = {"id": f"{CAMPAIGN_PREFIX}{notice.pk}", "order_id": None, "event": "marketing",
              "label": campaign.name if campaign else notice.scenario_label,
              "message": campaign.message if campaign else notice.scenario_message,
              "read": notice.read_at is not None, "created_at": notice.sent_at}
    if notice.cart_version is not None:
        result["destination"] = "cart"
    return result


def listing(user, offset, limit):
    stop = offset + limit + 1
    events = operations.notifications(user)[:stop]
    notices = CampaignNotice.objects.filter(user=user).select_related("campaign").order_by("-sent_at", "-pk")[:stop]
    event_items = (operations.notification_view(event) | {"created_at": event.happened_at} for event in events)
    notice_items = map(campaign_view, notices)
    rows = merge(event_items, notice_items, key=lambda row: row["created_at"], reverse=True)
    window = list(islice(rows, offset, stop))
    return {"items": window[:limit], "next_offset": offset + limit if len(window) > limit else None}


def mark_campaign(user, notice_id):
    notices = CampaignNotice.objects.filter(pk=notice_id, user=user)
    updated = notices.filter(read_at__isnull=True).update(read_at=timezone.now())
    if not updated and not notices.exists():
        raise missing()
    return {"id": f"{CAMPAIGN_PREFIX}{notice_id}", "read": True}
