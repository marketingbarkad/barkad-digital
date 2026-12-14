from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate

from .marketing import require
from .models import BonusLedgerEntry, PromoRedemption, ReferralInvitation, WordAward, WordPrize
from .reporting import BISHKEK, Period


def summary(user, params):
    require(user)
    period = Period.read({field: params.get(field) for field in ("start", "end")})
    ranked_promos = list(promo_events(period).values("promo__code", "promo__name").annotate(
        **promo_metrics(),
    ).order_by("-uses", "promo__code")[:101])
    rows = ranked_promos[:100]
    for row in rows:
        row["code"] = row.pop("promo__code")
        row["name"] = row.pop("promo__name")
    referrals, word = activity_totals(period)
    return {
        "period": {"start": period.start.isoformat(), "end": period.end.isoformat()},
        "time_zone": str(BISHKEK), "currency": "KGS", "promos": rows, "more_promos": len(ranked_promos) > 100,
        "referrals": referrals, "word": word,
    }


def promo_events(period):
    return period.filter(PromoRedemption.objects.filter(order__site__isnull=True).exclude(order__status="cancelled"))


def promo_metrics():
    return {
        "uses": Count("pk"), "buyers": Count("user", distinct=True),
        "ordered_minor": Sum("order__total_minor", default=0), "discount_minor": Sum("discount_minor", default=0),
        "fulfilled": Count("pk", filter=Q(order__status="fulfilled")),
    }


def activity_totals(period):
    ledger = period.filter(BonusLedgerEntry.objects.all())
    referrals = ledger.aggregate(
        rewarded=Count("pk", filter=Q(kind="reward")),
        reward_minor=Sum("delta_minor", filter=Q(kind="reward"), default=0),
        spend_delta_minor=Sum("delta_minor", filter=Q(kind="spend"), default=0),
        restore_minor=Sum("delta_minor", filter=Q(kind="restore"), default=0),
    )
    referrals["spent_minor"] = -referrals.pop("spend_delta_minor")
    referrals["registered"] = period.filter(ReferralInvitation.objects.all()).count()
    awards = period.filter(WordAward.objects.all()).aggregate(
        letters=Count("pk"), buyers=Count("order__user_id", distinct=True),
    )
    awarded = period.filter(WordPrize.objects.all()).count()
    start, end = period.start, period.end
    handed = (WordPrize.objects.alias(handover_day=TruncDate("handed_at", tzinfo=BISHKEK))
              .filter(handover_day__range=(start, end)).count())
    return referrals, awards | {"prizes": awarded, "handed": handed}


def totals(period):
    # Marketing programs apply to retail. The period passed here only filters dates.
    promos = promo_events(period).aggregate(**promo_metrics())
    referrals, word = activity_totals(period)
    return {f"{prefix}_{key}": value for prefix, metrics in
            (("promo", promos), ("referral", referrals), ("word", word)) for key, value in metrics.items()}
