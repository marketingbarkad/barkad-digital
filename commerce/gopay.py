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
from .contracts import Problem, missing
from .models import GoPayPayment, Order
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


@transaction.atomic
def apply(order_id, data):
    order = Order.objects.select_for_update().filter(pk=order_id, payment_method="gopay").first()
    if order is None:
        raise missing()
    payment = GoPayPayment.objects.select_for_update().filter(order_id=order_id).first()
    if payment is None:
        raise missing()
    amount = data.get("amount")
    payment_id = data.get("payment_id")
    state = data.get("status")
    if (
        data.get("testing_mode") is not True or data.get("order_id") != order.pk.hex
        or not isinstance(payment_id, str) or not PAYMENT_ID.fullmatch(payment_id)
        or not isinstance(amount, str) or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,2})?", amount)
        or not isinstance(state, str) or state not in STATUSES
        or payment.provider_id not in (None, payment_id)
    ):
        raise mismatch()
    whole, _, cents = amount.partition(".")
    if int(whole) * 100 + int(cents.ljust(2, "0")) != payment.amount_minor or payment.amount_minor != order.total_minor:
        raise mismatch()
    checkout_url = data.get("checkout_url") or ""
    expected = f"https://pay.gopay.kg/p/{payment_id}"
    if checkout_url and checkout_url not in (expected, expected + "/"):
        raise mismatch()
    if payment.status in {"committed", "failed", "expired", "cancelled"}:
        return view(payment)
    try:
        with transaction.atomic():
            payment.provider_id = payment_id
            payment.checkout_url = checkout_url or payment.checkout_url
            payment.status = state.lower()
            payment.save(update_fields=("provider_id", "checkout_url", "status", "updated_at"))
    except IntegrityError:
        raise mismatch() from None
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
        result = apply(order_id, data)
        return result, 201
    except (provider_http.ProviderUnavailable, OSError, Problem):
        # A timeout does not prove that GoPay failed to create the invoice.
        GoPayPayment.objects.filter(pk=payment.pk, status="creating").update(status="unknown", updated_at=timezone.now())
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
    return apply(order_id, data)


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
    apply(order_id, data)
    return {"acknowledged": True}
