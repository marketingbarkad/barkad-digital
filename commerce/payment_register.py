import uuid

from django.db.models import BooleanField, Case, CharField, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Cast, Coalesce, Replace
from django.utils.dateparse import parse_date

from . import gopay
from .contracts import Problem, bad_input, forbidden, missing, text_field
from .models import FreedomPayTestPayment, GoPayDiscrepancy, GoPayDiscrepancyReview, GoPayPayment, GoPayStatusChange


PROVIDERS = {"gopay": "GoPay", "freedompay": "Freedom Pay"}
CHANNELS = {"b2c": "B2C", "b2b": "B2B", "test": "Учебный"}
METHODS = {"gopay": "GoPay", "online": "Онлайн"}
STATUSES = gopay.STATUS_LABELS | {
    "new": "Новый", "waiting": "Ожидает оплаты", "process": "Обрабатывается", "authorized": "Авторизован",
    "success": "Сумма списана", "error": "Платёж отклонён",
}
REVIEW_STATES = {"pending": "Ожидает разбора", "reviewed": "Решение записано"}
SOURCES = {"create": "Создание у провайдера", "query": "Запрос статуса", "webhook": "Подписанное уведомление"}
COLUMNS = ("id", "provider", "provider_id", "order_ref", "customer", "channel", "method", "status", "source",
           "amount_minor", "created_at", "updated_at", "has_order")


def selected(params, field, choices):
    value = params.get(field, "")
    if value and value not in choices:
        raise bad_input(field)
    return value


def date_value(params, field):
    raw = params.get(field, "")
    if not raw:
        return None
    try:
        value = parse_date(raw)
    except ValueError:
        value = None
    if value is None:
        raise bad_input(field)
    return value


def date_range(rows, field, start, end):
    if start:
        rows = rows.filter(**{f"{field}__date__gte": start})
    if end:
        rows = rows.filter(**{f"{field}__date__lte": end})
    return rows


def payment_rows(provider, channel, method, status, query):
    sources = GoPayStatusChange.objects.filter(payment_id=OuterRef("pk")).order_by("-happened_at", "-pk")
    gopay_rows = GoPayPayment.objects.annotate(
        provider=Value("gopay"), order_ref=Cast("order_id", output_field=CharField()),
        customer=Coalesce("order__site__company__name", "order__user__customer_profile__name", Value("")),
        channel=Case(When(order__site__isnull=True, then=Value("b2c")), default=Value("b2b")), method=Value("gopay"),
        source=Subquery(sources.values("source")[:1]), has_order=Value(True, output_field=BooleanField()),
    )
    freedom_rows = FreedomPayTestPayment.objects.annotate(
        provider=Value("freedompay"), customer=Value(""), channel=Value("test"), method=Value("online"),
        has_order=Value(False, output_field=BooleanField()),
    )
    rows = []
    for code, queryset in (("gopay", gopay_rows), ("freedompay", freedom_rows)):
        if provider and code != provider:
            continue
        for field, value in (("channel", channel), ("method", method), ("status", status)):
            if value:
                queryset = queryset.filter(**{field: value})
        if query:
            conditions = (Q(id__icontains=query) | Q(order_ref__icontains=query) | Q(customer__icontains=query)
                          | Q(provider_id__icontains=query))
            normalized_query = query.replace("-", "")
            if code == "gopay" and normalized_query and all(c in "0123456789abcdef" for c in normalized_query.lower()):
                queryset = queryset.alias(compact_order_ref=Replace("order_ref", Value("-"), Value("")))
                conditions |= Q(compact_order_ref__icontains=normalized_query)
            queryset = queryset.filter(conditions)
        rows.append(queryset)
    return rows


def payment_view(row):
    provider, channel, method, status, source = (row[field] for field in ("provider", "channel", "method", "status", "source"))
    order_id = str(uuid.UUID(row["order_ref"])) if row["has_order"] else None
    return {**row, "id": str(row["id"]), "order_id": order_id, "order_ref": order_id or row["order_ref"],
            "created_at": row["created_at"].isoformat(), "updated_at": row["updated_at"].isoformat(), "currency": "KGS",
            "provider_label": PROVIDERS[provider], "channel_label": CHANNELS[channel], "method_label": METHODS[method],
            "status_label": STATUSES.get(status, status), "source_label": SOURCES.get(source, "—")}


def review_discrepancy(user, discrepancy_id, data):
    gopay.require_verification_access(user)
    if not user.has_perm("commerce.change_gopaydiscrepancy"):
        raise forbidden()
    note = text_field(data, "note", 400)
    discrepancy = GoPayDiscrepancy.objects.filter(pk=discrepancy_id).first()
    if discrepancy is None:
        raise missing()
    review, created = GoPayDiscrepancyReview.objects.get_or_create(
        discrepancy=discrepancy, defaults={"reviewer": user, "note": note},
    )
    if not created and (review.reviewer_id != user.pk or review.note != note):
        raise Problem("discrepancy_already_reviewed", "Решение по этому расхождению уже сохранено.", 409)


def discrepancy_view(row):
    review = getattr(row, "review", None)
    return {"id": row.pk, "order_ref": row.order_ref, "provider_id": row.provider_id, "event": row.event,
            "reason": row.reason, "amount_minor": row.amount_minor, "expected_minor": row.expected_minor,
            "created_at": row.created_at.isoformat(), "review": None if review is None else {
                "note": review.note, "reviewer": review.reviewer.get_username(),
                "reviewed_at": review.reviewed_at.isoformat(),
            }}


def register(user, params, offset, limit):
    gopay.require_verification_access(user)
    provider = selected(params, "provider", PROVIDERS)
    channel = selected(params, "channel", CHANNELS)
    method = selected(params, "method", METHODS)
    status = selected(params, "status", STATUSES)
    review = selected(params, "review", REVIEW_STATES)
    query = params.get("q", "").strip()
    if len(query) > 180:
        raise bad_input("q")
    start, end = date_value(params, "from"), date_value(params, "to")
    if start and end and start > end:
        raise bad_input("to")
    records = [date_range(rows, "created_at", start, end).values(*COLUMNS)
               for rows in payment_rows(provider, channel, method, status, query)]
    unified = records[0].union(*records[1:], all=True) if len(records) > 1 else records[0]
    payments = list(unified.order_by("-created_at", "-id")[offset:offset + limit + 1])
    discrepancies = GoPayDiscrepancy.objects.all() if provider != "freedompay" else GoPayDiscrepancy.objects.none()
    discrepancies = date_range(discrepancies, "created_at", start, end)
    if review:
        discrepancies = discrepancies.filter(review__isnull=review == "pending")
    if query:
        discrepancies = discrepancies.filter(Q(order_ref__icontains=query.replace("-", ""))
                                             | Q(provider_id__icontains=query))
    discrepancies = list(discrepancies.select_related("review__reviewer")
                         .order_by("-created_at", "-pk")[offset:offset + limit + 1])
    return {
        "mode": "test",
        "payments": [payment_view(row) for row in payments[:limit]],
        "discrepancies": [discrepancy_view(row) for row in discrepancies[:limit]],
        "next_offset": offset + limit if max(len(payments), len(discrepancies)) > limit else None,
        "filters": {"provider": PROVIDERS, "channel": CHANNELS, "method": METHODS, "status": STATUSES,
                    "review": REVIEW_STATES},
    }
