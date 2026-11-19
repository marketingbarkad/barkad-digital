from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate

from .marketing import require
from .models import BonusLedgerEntry, PromoRedemption, ReferralInvitation, WordAward, WordPrize
from .reporting import BISHKEK, Period


def summary(user, params):
    require(user)
    period = Period.read({field: params.get(field) for field in ("start", "end")})
    promo = period.filter(PromoRedemption.objects.filter(order__site__isnull=True)
                         .exclude(order__status="cancelled"))
    ranked_promos = list(promo.values("promo__code", "promo__name").annotate(
        uses=Count("pk"), buyers=Count("user", distinct=True), ordered_minor=Sum("order__total_minor"),
        discount_minor=Sum("discount_minor"), fulfilled=Count("pk", filter=Q(order__status="fulfilled")),
    ).order_by("-uses", "promo__code")[:101])
    rows = ranked_promos[:100]
    for row in rows:
        row["code"] = row.pop("promo__code")
        row["name"] = row.pop("promo__name")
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
    return {
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "time_zone": str(BISHKEK), "currency": "KGS", "promos": rows, "more_promos": len(ranked_promos) > 100,
        "referrals": referrals, "word": awards | {"prizes": awarded, "handed": handed},
    }
