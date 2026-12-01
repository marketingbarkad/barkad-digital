from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from . import marketing
from .contracts import check_version, missing
from .models import AudienceSegment, AudienceSnapshot


def with_latest_counts(segments):
    latest = AudienceSnapshot.objects.filter(segment_id=OuterRef("pk"), segment_version=OuterRef("version"))
    latest = latest.order_by("-calculated_at", "-pk")
    return segments.annotate(latest_count=Subquery(latest.values("audience_count")[:1]),
                             latest_calculation=Subquery(latest.values("calculated_at")[:1]))


def record(segment, *, scheduled=False):
    now = timezone.now()
    day = timezone.localdate(now, timezone.get_default_timezone())
    if scheduled and segment.snapshots.filter(segment_version=segment.version, day=day, scheduled=True).exists():
        return False
    segment.snapshots.create(segment_version=segment.version, criteria=marketing.segment_criteria(segment),
                             audience_count=marketing.audience_profiles(segment, now=now).count(),
                             calculated_at=now, day=day, scheduled=scheduled)
    return True


@transaction.atomic
def refresh(user, segment_id, data):
    marketing.require(user)
    segment = AudienceSegment.objects.select_for_update().filter(pk=segment_id).first()
    if segment is None:
        raise missing()
    check_version(segment, data)
    record(segment)


def refresh_daily():
    created = 0
    for pk in AudienceSegment.objects.order_by("pk").values_list("pk", flat=True).iterator():
        with transaction.atomic():
            segment = AudienceSegment.objects.select_for_update().filter(pk=pk).first()
            if segment is not None:
                created += record(segment, scheduled=True)
    return created
