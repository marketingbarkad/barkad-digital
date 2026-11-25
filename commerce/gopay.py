import hashlib
import hmac
import json
import re
import uuid

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import provider_http
from .contracts import Problem, forbidden, missing
from .models import Audit, GoPayDiscrepancy, GoPayPayment, Order
from .sales import audit, visible_orders


MAX_MINOR = 99_999_999
EVENTS = {
    "payment.committed": "COMMITTED",
    "payment.failed": "FAILED",
    "payment.expired": "EXPIRED",
    "payment.cancelled": "CANCELLED",
}
STATUSES = set(EVENTS.values()) | {"CREATED"}
PAYMENT_ID = re.compile(r"[0-9a-f]{32}")
NONCE = re.compile(r"[A-Za-z0-9_-]{1,32}")


def enabled():
    return bool(settings.BARKAD_DEMO and settings.BARKAD_GOPAY_TEST_ENABLED and settings.BARKAD_GOPAY_TEST_API_KEY
                and settings.BARKAD_GOPAY_TEST_SECRET and settings.BARKAD_GOPAY_WEBHOOK_SECRET)


def require_enabled():
    if not enabled():
        raise Problem("gopay_unavailable", "Тестовая оплата GoPay недоступна.", 503)


def signature(secret, nonce, body):
    return hmac.new(secret.encode("utf-8"), nonce.encode("ascii") + b"\n" + body + b"\n",
                    hashlib.sha512).hexdigest().upper()


def request(path, data):
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    nonce = uuid.uuid4().hex
    raw = provider_http.post("api.gopay.kg", path, encoded, {
        "Content-Type": "application/json",
        "GoPay-Api-Key": settings.BARKAD_GOPAY_TEST_API_KEY,
        "GoPay-Nonce": nonce,
        "GoPay-Signature": signature(settings.BARKAD_GOPAY_TEST_SECRET, nonce, encoded),
    })
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise provider_http.ProviderUnavailable() from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict) or (
            payload.get("status"), payload.get("code")) != ("OK", "0000"):
        raise provider_http.ProviderUnavailable()
    return payload["data"]


def view(payment):
    return {
        "id": str(payment.pk), "order_id": str(payment.order_id), "provider": "gopay",
        "status": payment.status, "amount_minor": payment.amount_minor, "currency": "KGS",
        "test_mode": True, "checkout_url": payment.checkout_url if payment.status == "created" else None,
    }


def order_for(user, order_id):
    order = visible_orders(user).filter(pk=order_id).first()
    if order is None or order.payment_method != "gopay":
        raise missing()
    return order


def get_payment(user, order_id):
    order_for(user, order_id)
    payment = GoPayPayment.objects.filter(order_id=order_id).first()
    if payment is None:
        raise missing()
    return view(payment)


@transaction.atomic
def reserve(user, order_id):
    order_for(user, order_id)
    order = Order.objects.select_for_update().get(pk=order_id)
    existing = GoPayPayment.objects.filter(order=order).first()
    if existing:
        return existing, False
    if (order.exchange_status != "acknowledged" or order.status not in {"accepted", "confirmed"}
            or order.payment_status != "unpaid"
            or order.cancellations.filter(status__in=["pending_review", "external_pending"]).exists()):
        raise Problem("payment_ineligible", "Оплата доступна после подтверждения обмена по заказу.", 409)
    if not 1 <= order.total_minor <= MAX_MINOR:
        raise Problem("payment_amount", "Сумма вне диапазона GoPay.", 409)
    return GoPayPayment.objects.create(order=order, amount_minor=order.total_minor), True


def mismatch():
    return Problem("gopay_mismatch", "Реквизиты оповещения не совпали с платежом.", 409)


def amount_minor(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,2})?", value):
        return None
    whole, _, cents = value.partition(".")
    return int(whole) * 100 + int(cents.ljust(2, "0"))


@transaction.atomic
def apply(order_id, data, *, source):
    order = Order.objects.select_for_update().filter(pk=order_id, payment_method="gopay").first()
    if order is None:
        raise missing()
    payment = GoPayPayment.objects.select_for_update().filter(order_id=order_id).first()
    if payment is None:
        raise missing()
    amount = amount_minor(data.get("amount"))
    payment_id = data.get("payment_id")
    state = data.get("status")
    if (
        data.get("testing_mode") is not True or data.get("order_id") != order.pk.hex
        or not isinstance(payment_id, str) or not PAYMENT_ID.fullmatch(payment_id)
        or not isinstance(state, str) or state not in STATUSES
        or payment.provider_id not in (None, payment_id)
    ):
        raise mismatch()
    if amount != payment.amount_minor or payment.amount_minor != order.total_minor:
        raise mismatch()
    checkout_url = data.get("checkout_url") or ""
    expected = f"https://pay.gopay.kg/p/{payment_id}"
    if checkout_url and checkout_url not in (expected, expected + "/"):
        raise mismatch()
    if payment.status in {"committed", "failed", "expired", "cancelled"}:
        return view(payment)
    previous = payment.status
    try:
        with transaction.atomic():
            payment.provider_id = payment_id
            payment.checkout_url = checkout_url or payment.checkout_url
            payment.status = state.lower()
            payment.save(update_fields=("provider_id", "checkout_url", "status", "updated_at"))
    except IntegrityError:
        raise mismatch() from None
    if previous != payment.status:
        payment.status_changes.create(previous=previous, current=payment.status, source=source,
                                      happened_at=payment.updated_at)
    if state == "COMMITTED" and order.payment_status == "unpaid":
        order.payment_status = "test_paid"
        order.save(update_fields=("payment_status",))
        audit(order, None, "gopay_test_paid", "unpaid", "test_paid")
    return view(payment)


def start(user, order_id):
    require_enabled()
    payment, first = reserve(user, order_id)
    if not first:
        return view(payment), 200
    whole, minor = divmod(payment.amount_minor, 100)
    try:
        data = request("/v1/payments", {
            "order_id": order_id.hex, "amount": f"{whole}.{minor:02}",
            "description": "Barkad Digital. Test", "testing_mode": True,
        })
        result = apply(order_id, data, source="create")
        return result, 201
    except (provider_http.ProviderUnavailable, OSError, Problem):
        # A timeout does not prove that GoPay failed to create the invoice.
        at = timezone.now()
        with transaction.atomic():
            changed = GoPayPayment.objects.filter(pk=payment.pk, status="creating").update(status="unknown", updated_at=at)
            if changed:
                payment.status_changes.create(previous="creating", current="unknown", source="create", happened_at=at)
        payment.refresh_from_db()
        return view(payment), 202


def refresh(user, order_id):
    require_enabled()
    order_for(user, order_id)
    payment = GoPayPayment.objects.filter(order_id=order_id).first()
    if payment is None:
        raise missing()
    if payment.status in {"committed", "failed", "expired", "cancelled"}:
        return view(payment)
    if not cache.add("gopay-refresh:" + order_id.hex, True, timeout=5):
        return view(payment)
    try:
        data = request("/v1/payments/query", {"order_id": order_id.hex})
    except (OSError, provider_http.ProviderUnavailable):
        raise Problem("gopay_query_unavailable", "Статус пока недоступен. Проверьте позже.", 503) from None
    return apply(order_id, data, source="query")


def record_discrepancy(order_id, event_type, data, problem):
    if data.get("testing_mode") is not True or problem.code not in {"gopay_mismatch", "not_found"}:
        return
    expected = GoPayPayment.objects.filter(order_id=order_id).values_list("amount_minor", flat=True).first()
    amount = amount_minor(data.get("amount"))
    candidate = data.get("payment_id")
    provider_id = candidate if isinstance(candidate, str) and PAYMENT_ID.fullmatch(candidate) else ""
    if problem.code == "not_found":
        reason = "unknown_order"
    elif amount is not None and expected is not None and amount != expected:
        reason = "amount_mismatch"
    else:
        reason = "details_mismatch"
    values = {"order_ref": order_id.hex, "provider_id": provider_id, "event": event_type, "reason": reason,
              "amount_minor": amount, "expected_minor": expected}
    digest = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
    GoPayDiscrepancy.objects.get_or_create(fingerprint=digest, defaults=values)


def require_verification_access(user):
    if not user.has_perm("commerce.view_gopaypayment"):
        raise forbidden()


STATUS_LABELS = {
    "creating": "Создание платежа начато",
    "unknown": "Результат создания неизвестен",
    "created": "Платёж создан",
    "committed": "Платёж подтверждён",
    "failed": "Платёж отклонён",
    "expired": "Срок платежа истёк",
    "cancelled": "Платёж отменён",
}
SOURCE_LABELS = {"create": "Создание в GoPay", "query": "Запрос статуса GoPay", "webhook": "Уведомление GoPay"}
DISCREPANCY_LABELS = {"amount_mismatch": "Сумма расходится", "unknown_order": "Платёж не найден"}


def payment_history(user, payment_id):
    require_verification_access(user)
    payment = GoPayPayment.objects.defer("checkout_url").filter(pk=payment_id).first()
    if payment is None:
        raise missing()
    changes = list(payment.status_changes.order_by("happened_at", "pk"))
    timeline = [{"at": payment.created_at, "label": STATUS_LABELS["creating"]}]
    timeline.extend({
        "at": change.happened_at, "label": STATUS_LABELS[change.current],
        "previous": change.previous, "current": change.current, "source": SOURCE_LABELS[change.source],
    } for change in changes)
    if payment.status == "committed" and not any(change.current == "committed" for change in changes):
        confirmation = (Audit.objects.filter(order_id=payment.order_id, action="gopay_test_paid")
                        .order_by("happened_at", "pk").first())
        if confirmation:
            timeline.append({"at": confirmation.happened_at, "label": STATUS_LABELS["committed"], "source": "Аудит заказа"})
    discrepancies = GoPayDiscrepancy.objects.filter(order_ref=payment.order_id.hex).order_by("created_at", "pk")
    timeline.extend({
        "at": discrepancy.created_at, "label": DISCREPANCY_LABELS.get(discrepancy.reason, "Реквизиты расходятся"),
        "source": SOURCE_LABELS["webhook"], "discrepancy": discrepancy,
    } for discrepancy in discrepancies)
    return {"payment": payment, "timeline": sorted(timeline, key=lambda entry: entry["at"])}


def verification_register(user, offset, limit):
    require_verification_access(user)
    payments = list(GoPayPayment.objects.order_by("-created_at", "-pk")[offset:offset + limit + 1])
    discrepancies = list(GoPayDiscrepancy.objects.order_by("-created_at", "-pk")[offset:offset + limit + 1])
    return {
        "mode": "test",
        "payments": [{"id": str(row.pk), "order_id": str(row.order_id), "provider": "gopay", "provider_id": row.provider_id,
                      "amount_minor": row.amount_minor, "currency": "KGS", "status": row.status,
                      "updated_at": row.updated_at.isoformat()} for row in payments[:limit]],
        "discrepancies": [{"order_ref": row.order_ref, "provider_id": row.provider_id, "event": row.event,
                           "reason": row.reason, "amount_minor": row.amount_minor, "expected_minor": row.expected_minor,
                           "created_at": row.created_at.isoformat()} for row in discrepancies[:limit]],
        "next_offset": offset + limit if max(len(payments), len(discrepancies)) > limit else None,
    }


def handle_event(body, nonce, supplied):
    require_enabled()
    if not NONCE.fullmatch(nonce or "") or not re.fullmatch(r"[A-Fa-f0-9]{128}", supplied or ""):
        raise Problem("invalid_signature", "Подпись события недействительна.", 401)
    if not hmac.compare_digest(signature(settings.BARKAD_GOPAY_WEBHOOK_SECRET, nonce, body), supplied.upper()):
        raise Problem("invalid_signature", "Подпись события недействительна.", 401)
    try:
        event = json.loads(body)
        event_type = event["event"]
        if not isinstance(event_type, str):
            raise ValueError
        if event_type not in EVENTS:
            return {"acknowledged": True}
        data = event["data"]
        if not isinstance(data, dict) or data.get("status") != EVENTS[event_type]:
            raise ValueError
        external_order = data.get("order_id")
        if not isinstance(external_order, str) or not PAYMENT_ID.fullmatch(external_order):
            raise ValueError
        order_id = uuid.UUID(hex=external_order)
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise Problem("invalid_event", "Некорректное событие оплаты.", 400) from None
    try:
        apply(order_id, data, source="webhook")
    except Problem as problem:
        record_discrepancy(order_id, event_type, data, problem)
        raise
    return {"acknowledged": True}
