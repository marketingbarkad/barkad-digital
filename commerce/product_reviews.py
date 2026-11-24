from decimal import Decimal, ROUND_HALF_UP

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone

from . import content
from .contracts import Problem, check_version, forbidden, identity, missing, natural, text_field
from .models import OrderLine, ProductReview
from .referrals import retail


PAGE_SIZE = 10
TEXT_LIMIT = 1000
MODERATE_PERMISSION = "commerce.publish_contentpage"
Status = ProductReview.Status


def eligible_purchase(user, product_id):
    return OrderLine.objects.filter(
        product_id=product_id, quantity__gt=0, order__user=user,
        order__site__isnull=True, order__status="fulfilled",
    ).order_by("-order__created_at", "-pk")


def private_view(review):
    return {
        "id": str(review.pk), "rating": review.rating, "text": review.text,
        "status": review.status, "reason": review.reason, "version": review.version,
    }


def snapshot(product_id, user=None, *, offset=0, limit=PAGE_SIZE):
    public = ProductReview.objects.filter(product_id=product_id, status=Status.PUBLISHED)
    totals = public.aggregate(count=Count("pk"), total=Sum("rating"))
    count = totals["count"]
    average = (Decimal(totals["total"]) / count).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP) if count else None
    page = public.order_by("-moderated_at", "-pk").values("rating", "text")[offset:offset + limit]
    own, can_submit = None, False
    if user is not None and retail(user):
        own = ProductReview.objects.filter(product_id=product_id, buyer=user).first()
        can_submit = (own is None or own.status == Status.REJECTED) and eligible_purchase(user, product_id).exists()
    return {
        "average": str(average) if average is not None else None,
        "count": count, "items": list(page),
        "next_offset": offset + limit if offset + limit < count else None,
        "own": private_view(own) if own else None, "can_submit": can_submit,
    }


@transaction.atomic
def submit(user, product_id, data):
    if not retail(user):
        raise forbidden()
    rating = natural(data, "rating", 1, 5)
    text = text_field(data, "text", TEXT_LIMIT, required=False)
    # Serialize first submissions and later revisions for this buyer.
    get_user_model().objects.select_for_update().get(pk=user.pk)
    row = ProductReview.objects.select_for_update().filter(product_id=product_id, buyer=user).first()
    if row is not None:
        if (rating, text) == (row.rating, row.text):
            return private_view(row), 200
        if row.status != Status.REJECTED:
            raise Problem("review_exists", "Вы уже оставили отзыв об этом товаре.", 409)
    purchase = eligible_purchase(user, product_id).first()
    if purchase is None:
        raise Problem("review_purchase_required", "Отзыв доступен после доставки заказа с этим товаром.", 403)
    if row is None:
        row = ProductReview(product_id=product_id, buyer=user, order_line=purchase)
    else:
        row.version += 1
    row.rating, row.text, row.status = rating, text, Status.PENDING
    row.moderator, row.moderated_at, row.reason = None, None, ""
    row.save()
    return private_view(row), 201


@transaction.atomic
def moderate(user, data):
    if not user.has_perm(MODERATE_PERMISSION):
        raise forbidden()
    action = content.query_code(data, "action", ("publish", "reject"))
    reason = text_field(data, "reason", 400, required=action == "reject")
    row = ProductReview.objects.select_for_update().filter(pk=identity(data.get("review_id"))).first()
    if row is None:
        raise missing()
    check_version(row, data)
    if row.status == Status.REJECTED or (row.status == Status.PUBLISHED and action == "publish"):
        raise Problem("invalid_review_state", "Это действие недоступно для текущего статуса отзыва.", 409)
    row.status = Status.PUBLISHED if action == "publish" else Status.REJECTED
    row.moderator, row.reason, row.moderated_at = user, reason, timezone.now()
    row.version += 1
    row.save(update_fields=("status", "moderator", "reason", "moderated_at", "version", "updated_at"))
