from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .contracts import Problem, bad_input, check_version, forbidden, identity, missing, natural, operation_key, text_field
from .gopay import MAX_MINOR
from .models import GoPayPayment, RefundCase
from .sales import audit


PROPOSE = "commerce.add_refundcase"
REVIEW = "commerce.review_refundcase"
STATES = {"pending_review": "Ожидает согласования", "approved": "Согласован", "rejected": "Отклонён"}


def view(row):
    return {
        "id": str(row.pk), "order_id": str(row.payment.order_id), "payment_id": str(row.payment_id),
        "amount_minor": row.amount_minor, "currency": "KGS", "status": row.status,
        "status_label": STATES[row.status], "execution_status": "not_submitted", "test_mode": True,
        "reason": row.reason, "proposed_by": row.proposed_by.username, "proposed_by_id": row.proposed_by_id,
        "reviewed_by": row.reviewed_by.username if row.reviewed_by_id else None,
        "review_reason": row.review_reason, "version": row.version, "created_at": row.created_at,
    }


def registry(user):
    if not (user.has_perm(PROPOSE) or user.has_perm(REVIEW) or user.has_perm("commerce.view_refundcase")):
        raise forbidden()
    return RefundCase.objects.select_related("payment", "proposed_by", "reviewed_by").order_by("-created_at", "-pk")


def demo_only():
    if not settings.BARKAD_DEMO:
        raise Problem("refunds_not_enabled", "Согласование тестовых возвратов доступно на учебном стенде.", 409)


def eligible(payment):
    if (payment.status != "committed" or not payment.provider_id or payment.order.payment_status != "test_paid"
            or payment.order.payment_method != "gopay" or payment.amount_minor != payment.order.total_minor):
        raise Problem("payment_ineligible", "Платёж не подтверждён для учебного возврата.", 409)


def reserved(payment):
    return payment.refund_cases.exclude(status="rejected").aggregate(amount=Sum("amount_minor", default=0))["amount"]


@transaction.atomic
def propose(user, data, key):
    if not user.has_perm(PROPOSE):
        raise forbidden()
    demo_only()
    key = operation_key(key)
    payment_id = identity(data.get("payment_id"))
    amount = natural(data, "amount_minor", maximum=MAX_MINOR)
    reason = text_field(data, "reason", 400)
    get_user_model().objects.select_for_update().get(pk=user.pk)
    previous = RefundCase.objects.filter(proposed_by=user, idempotency_key=key).first()
    if previous is not None:
        if (previous.payment_id, previous.amount_minor, previous.reason) != (payment_id, amount, reason):
            raise Problem("idempotency_conflict", "Ключ уже использован для другой операции.", 409)
        return view(previous), 200
    payment = GoPayPayment.objects.select_for_update().filter(pk=payment_id).first()
    if payment is None:
        raise missing()
    eligible(payment)
    if amount + reserved(payment) > payment.amount_minor:
        raise Problem("refund_amount", "Сумма превышает остаток подтверждённого платежа.", 409)
    row = payment.refund_cases.create(proposed_by=user, amount_minor=amount, reason=reason, idempotency_key=key)
    audit(payment.order, user, "refund_review_request", "", row.status, f"refund_case={row.pk}")
    return view(row), 201


@transaction.atomic
def decide(user, case_id, data):
    if not user.has_perm(REVIEW):
        raise forbidden()
    demo_only()
    payment_id = RefundCase.objects.filter(pk=case_id).values_list("payment_id", flat=True).first()
    if payment_id is None:
        raise missing()
    payment = GoPayPayment.objects.select_for_update().get(pk=payment_id)
    row = RefundCase.objects.select_for_update().get(pk=case_id)
    if row.proposed_by_id == user.pk:
        raise forbidden()
    check_version(row, data)
    if row.status != "pending_review":
        raise Problem("invalid_transition", "Запрос уже рассмотрен.", 409)
    decision = text_field(data, "decision", 12)
    reason = text_field(data, "reason", 400)
    if decision == "approve":
        eligible(payment)
        if reserved(payment) > payment.amount_minor:
            raise Problem("refund_amount", "Запросы превышают подтверждённую сумму.", 409)
        row.status = "approved"
    elif decision == "reject":
        row.status = "rejected"
    else:
        raise bad_input("decision")
    row.reviewed_by, row.review_reason, row.reviewed_at = user, reason, timezone.now()
    row.version += 1
    row.save(update_fields=("status", "reviewed_by", "review_reason", "reviewed_at", "version"))
    audit(payment.order, user, "refund_review_" + decision, "pending_review", row.status, f"refund_case={row.pk}")
    return view(row)
