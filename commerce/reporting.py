import csv
import logging
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from io import BytesIO, StringIO
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo

from django.db import InterfaceError, OperationalError, transaction
from django.db.models import BigIntegerField, Case, CharField, Count, Exists, F, Max, OuterRef, Q, Subquery, Sum, Value, When
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast, Coalesce, TruncDate
from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook

from .access import sales_companies, staff_role
from .claims import ACTIVE_CLAIM_STATUSES
from .contracts import Problem, bad_input, forbidden, missing, text_field
from .fulfillment import require_role, visible_picking
from .marketing import PERMISSION as MARKETING_PERMISSION
from .models import (
    Audit, Claim, ClaimCause, Delivery, OrderLine, PartnerApplication, PartnerDecision, ReportActivity, ReportPreset, Site,
    WarehouseReturn,
)
from .order_tracking import PAYMENT_STATUS_LABELS, STAGE_LABELS
from .partner_price_list import literal_text
from .partners import visible_applications
from .sales import office_orders, require_user


logger = logging.getLogger(__name__)
BISHKEK = ZoneInfo("Asia/Bishkek")
ORDER_KPI = {
    "orders": {"label": "Заказов за период", "unit": "заказы",
               "formula": "Количество заказов по выбранным фильтрам."},
    "ordered_total_minor": {"label": "Сумма заказов", "unit": "тыйын",
                            "formula": "Сумма итоговых значений цифровых заказов по выбранным фильтрам."},
}
ORDER_OUTCOME_KPI = {
    "fulfilled_orders": {"label": "Доставленные заказы", "unit": "заказы",
                         "formula": "Заказы выбранного периода со статусом «Доставлен» на момент расчёта."},
    "cancelled_orders": {"label": "Отменённые заказы", "unit": "заказы",
                         "formula": "Заказы выбранного периода со статусом «Отменён» на момент расчёта."},
    "cancelled_share_percent": {"label": "Доля отмен", "unit": "%",
                                "formula": "Отменённые заказы / все заказы выбранного периода и канала × 100."
                                           " При отсутствии заказов показатель не рассчитывается."},
}
REPORT_ROLES = {"manager", "warehouse", "logist", "director"}
STATUS_LABELS = {
    "accepted": "Принят", "confirmed": "Подтверждён", "in_progress": "В работе",
    "fulfilled": "Доставлен", "exception": "С отклонением", "cancelled": "Отменён",
}
WORKFLOW_STATES = frozenset(STATUS_LABELS)
ASSORTMENT_RANKINGS = {"quantity": "По количеству", "value": "По стоимости", "orders": "По числу заказов"}
ASSORTMENT_FIELDS = ("sku", "name", "category", "unit", "orders", "quantity", "line_value_minor")


def date_field(params, key, default):
    value = params.get(key)
    if not value:
        return default
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise bad_input(key) from None
    if parsed.isoformat() != value or not 2000 <= parsed.year <= 2100:
        raise bad_input(key)
    return parsed


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    channel: str

    @classmethod
    def read(cls, params, *, default_today=True):
        today = timezone.localdate(timezone=BISHKEK)
        start = date_field(params, "start", today if default_today else None)
        end = date_field(params, "end", today if default_today else None)
        if (start is None) != (end is None) or start and (start > end or (end - start).days > 365):
            raise bad_input("end")
        channel = params.get("channel", "all")
        if channel not in {"all", "b2c", "b2b"}:
            raise bad_input("channel")
        return cls(start, end, channel)

    def filter_dates(self, queryset, prefix=""):
        if self.start is None:
            return queryset
        start_at = datetime.combine(self.start, time.min, BISHKEK)
        end_at = datetime.combine(self.end + timedelta(days=1), time.min, BISHKEK)
        return queryset.filter(**{prefix + "created_at__gte": start_at, prefix + "created_at__lt": end_at})

    def filter(self, queryset, prefix=""):
        queryset = self.filter_dates(queryset, prefix)
        if self.channel != "all":
            queryset = queryset.filter(**{prefix + "site__isnull": self.channel == "b2c"})
        return queryset

    def params(self):
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "channel": self.channel}


def order_status(params):
    status = params.get("status") or ""
    if status and status not in WORKFLOW_STATES:
        raise bad_input("status")
    return status


def registry_filter(queryset, params):
    queryset = Period.read(params, default_today=False).filter(queryset)
    status = order_status(params)
    return queryset.filter(status=status) if status else queryset


@contextmanager
def report_source(source):
    try:
        yield
    except (OperationalError, InterfaceError):
        logger.exception("Could not read report source %s", source)
        raise Problem("report_source_unavailable", "Источник данных отчёта временно недоступен.", 503,
                      source=source) from None


def daily_order_series(rows, period):
    retail = Q(site__isnull=True)
    grouped = rows.order_by().annotate(day=TruncDate("created_at", tzinfo=BISHKEK)).values("day").annotate(
        b2c_orders=Count("pk", filter=retail), b2b_orders=Count("pk", filter=~retail),
        b2c_minor=Sum("total_minor", filter=retail, default=0),
        b2b_minor=Sum("total_minor", filter=~retail, default=0),
    )
    by_day = {row["day"]: row for row in grouped}
    peak = max((max(row["b2c_minor"], row["b2b_minor"]) for row in by_day.values()), default=0)
    series = []
    for offset in range((period.end - period.start).days + 1):
        day = period.start + timedelta(days=offset)
        totals = by_day.get(day, {})
        point = {"day": day}
        for channel in ("b2c", "b2b"):
            amount = totals.get(f"{channel}_minor", 0)
            point[channel] = {
                "orders": totals.get(f"{channel}_orders", 0), "ordered_total_minor": amount,
                "height_percent": (100 * amount + peak - 1) // peak if peak else 0,
            }
        series.append(point)
    return series, peak


def dashboard(user, params, *, include_director_details=False):
    require_role(user, *REPORT_ROLES)
    role = staff_role(user)
    period = Period.read(params)
    filters = period.params()
    result = {"period": filters.copy(), "time_zone": str(BISHKEK)}
    if role in {"manager", "director"}:
        status = order_status(params)
        if status:
            filters["status"] = status
        rows = registry_filter(office_orders(user), filters)
        source = "digital_orders"
        breakdown = rows.order_by().values("status")
        if role == "director":
            breakdown = breakdown.annotate(channel=Case(
                When(site__isnull=True, then=Value("b2c")), default=Value("b2b"),
            )).values("status", "channel")
        with report_source(source):
            grouped = list(breakdown.annotate(orders=Count("pk"), ordered_total_minor=Sum("total_minor", default=0)))
            if include_director_details and role == "director":
                recent = rows.select_related("site__company").order_by("-created_at", "-pk")[:5]
                result["recent_orders"] = [{"order": row, "status": STATUS_LABELS.get(row.status, row.status)}
                                           for row in recent]
                result["daily_orders"], result["daily_peak_minor"] = daily_order_series(rows, period)
                lines = OrderLine.objects.filter(order__in=rows)
                result["top_products"] = list(rank_order_lines(lines, "value")[:5])
                result["assortment_query"] = urlencode(filters | {"status": status or "all", "ranking": "value"})
        states = {}
        for row in grouped:
            states[row["status"]] = states.get(row["status"], 0) + row["orders"]
        metrics = {key: sum(row[key] for row in grouped) for key in ORDER_KPI}
        if role == "director":
            result["channels"] = {
                channel: {key: sum(row[key] for row in grouped if row["channel"] == channel) for key in ORDER_KPI}
                for channel in ("b2c", "b2b") if period.channel in ("all", channel)
            }
        result.update(kpi=ORDER_KPI, order_status=status, accounting_revenue_minor=None, export_query=urlencode(filters))
        if role == "director" and not status:
            cancelled = states.get("cancelled", 0)
            count = metrics["orders"]
            result["operational_kpi"] = metrics | {
                "fulfilled_orders": states.get("fulfilled", 0),
                "cancelled_orders": cancelled,
                "cancelled_share_percent": round(100 * cancelled / count, 2) if count else None,
            }
            result["kpi"] = ORDER_KPI | ORDER_OUTCOME_KPI
        if role == "manager":
            result["registry_url"] = "/api/v1/orders?" + result["export_query"]
    else:
        if role == "warehouse":
            rows = period.filter(visible_picking(user), "order__")
            source = "picking_tasks"
        else:
            rows = period.filter(Delivery.objects.all(), "order__")
            source = "deliveries"
        with report_source(source):
            states = dict(rows.order_by().values_list("status").annotate(total=Count("pk")))
        metrics = {source: sum(states.values())}
    observed_at = timezone.now()
    return result | {"source": source, "as_of": observed_at.isoformat(),
                     "as_of_bishkek": observed_at.astimezone(BISHKEK).strftime("%d.%m.%Y %H:%M"),
                     "metrics": metrics, "states": states}


DIRECTOR_EVENT_LABELS = {
    "accept": "Новый заказ",
    "picking_discrepancy": "Расхождение при комплектации",
    "delivery_fail": STAGE_LABELS["failed"],
    "delivery_partial": STAGE_LABELS["partial"],
    "delivery_retry": STAGE_LABELS["retry"],
    "claim_open": "По заказу подана претензия",
    "cancel_request": "Запрошена отмена заказа",
    "gopay_test_paid": PAYMENT_STATUS_LABELS["test_paid"],
}


def director_recent_events(user, channel):
    require_role(user, "director")
    events = Audit.objects.filter(action__in=DIRECTOR_EVENT_LABELS, order__in=office_orders(user))
    if channel != "all":
        events = events.filter(order__site_id__isnull=channel == "b2c")
    with report_source("order_audit"):
        rows = list(events.order_by("-happened_at", "-pk").values_list(
            "order_id", "order__site_id", "action", "happened_at",
        )[:6])
    return [{"order_id": order_id, "channel": "B2B" if site_id else "B2C",
             "label": DIRECTOR_EVENT_LABELS[action], "happened_at": happened_at.astimezone(BISHKEK)}
            for order_id, site_id, action, happened_at in rows]


def export_orders(user, params, *, preset=None):
    require_role(user, "manager", "director")
    filters = Period.read(params).params() | {"status": order_status(params)}
    rows = registry_filter(office_orders(user), filters)
    with report_source("digital_orders"):
        dataset = list(rows.order_by("created_at", "pk").values_list(
            "pk", "created_at", "site_id", "status", "total_minor")[:10001])
    if len(dataset) > 10000:
        raise Problem("export_too_large", "Сузьте период выгрузки.", 422)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="barkad-orders.csv"'
    response["Cache-Control"] = "no-store"
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(["order_id", "created_at", "channel", "state", "ordered_minor", "currency"])
    for order_id, created_at, site_id, status, total in dataset:
        writer.writerow([order_id, created_at.astimezone(BISHKEK).isoformat(), "b2b" if site_id else "b2c",
                         status if status in WORKFLOW_STATES else "unknown", total, "KGS"])
    record_report_activity(user, "orders", filters, preset=preset, file_format=ReportPreset.FileFormat.CSV)
    return response


def b2b_periods(params):
    period = Period.read({"start": params.get("start"), "end": params.get("end"), "channel": "b2b"})
    status = params.get("status", "fulfilled")
    if status not in WORKFLOW_STATES | {"all"}:
        raise bad_input("status")
    day = timedelta(days=1)
    span = period.end - period.start + day
    if period.start.toordinal() <= span.days or period.end == date.max:
        raise bad_input("start/end")
    previous = Period(period.start - span, period.start - day, "b2b")
    combined = Period(previous.start, period.end, "b2b")
    metadata = {"period": period.params(), "previous_period": previous.params(), "status": status}
    return metadata, combined, datetime.combine(period.start, time.min, BISHKEK)


B2B_PURCHASE_TRENDS = {
    "all": ("Все компании", Q()),
    "growth": ("Рост закупок", Q(orders__gt=0, previous_orders__gt=0, ordered_minor__gt=F("previous_ordered_minor"))),
    "decline": ("Снижение закупок", Q(orders__gt=0, previous_orders__gt=0, ordered_minor__lt=F("previous_ordered_minor"))),
    "stopped": ("Прекращение закупок", Q(orders=0, previous_orders__gt=0)),
    "first": ("Первая закупка", Q(orders__gt=F("repeat_orders"))),
}


def b2b_purchases(user, params):
    require_role(user, "manager", "director")
    metadata, combined, start_at = b2b_periods(params)
    status = metadata["status"]
    trend = params.get("trend", "all")
    if trend not in B2B_PURCHASE_TRENDS:
        raise bad_input("trend")
    _, trend_filter = B2B_PURCHASE_TRENDS[trend]
    max_categories = None
    if params.get("max_categories"):
        try:
            max_categories = int(params["max_categories"])
        except ValueError:
            raise bad_input("max_categories") from None
        if not 1 <= max_categories <= 2_147_483_647:
            raise bad_input("max_categories")
    qualifying = office_orders(user).filter(site__isnull=False)
    if status != "all":
        qualifying = qualifying.filter(status=status)
    earlier = qualifying.filter(site__company_id=OuterRef("site__company_id")).filter(
        Q(created_at__lt=OuterRef("created_at")) |
        Q(created_at=OuterRef("created_at"), pk__lt=OuterRef("pk"))
    )
    current = Q(created_at__gte=start_at)
    order_units = OrderLine.objects.filter(order_id=OuterRef("pk")).order_by().values("order_id").annotate(
        units=Sum("quantity", output_field=BigIntegerField()),
    ).values("units")
    category_lines = OrderLine.objects.filter(
        order__site__company_id=OuterRef("company_id"), order__created_at__gte=start_at,
        order__created_at__lt=datetime.combine(combined.end + timedelta(days=1), time.min, BISHKEK),
    ).exclude(product__category="")
    if status != "all":
        category_lines = category_lines.filter(order__status=status)
    categories = category_lines.order_by().values("order__site__company_id").annotate(
        total=Count("product__category", distinct=True),
    ).values("total")
    companies = combined.filter(qualifying).values(
        company_id=F("site__company_id"), company_name=F("site__company__name"),
    ).annotate(
        orders=Count("pk", filter=current),
        ordering_sites=Count("site_id", distinct=True, filter=current),
        ordered_minor=Sum("total_minor", filter=current, default=0),
        units=Sum(Subquery(order_units), filter=current, default=0),
        last_order_at=Max("created_at", filter=current),
        previous_orders=Count("pk", filter=~current),
        previous_ordered_minor=Sum("total_minor", filter=~current, default=0),
        repeat_orders=Count("pk", filter=current & Q(Exists(earlier))),
    ).annotate(category_count=Coalesce(Subquery(categories), 0)).filter(trend_filter)
    if max_categories is not None:
        companies = companies.filter(category_count__range=(1, max_categories))
    companies = companies.order_by("-ordered_minor", "-previous_ordered_minor", "company_name", "company_id")
    metadata |= {"trend": trend, "period_days": (combined.end - start_at.date()).days + 1,
                 "max_categories": max_categories}
    return metadata, companies


def b2b_category_trends(user, params):
    require_role(user, "manager", "director")
    metadata, combined, start_at = b2b_periods(params)
    status = metadata["status"]
    company_id = None
    companies = sales_companies(user).order_by("name", "pk").values("id", "name")
    lines = combined.filter(OrderLine.objects.filter(order__in=office_orders(user)), "order__")
    if params.get("company"):
        try:
            company_id = UUID(params["company"])
        except ValueError:
            raise bad_input("company") from None
        if not companies.filter(pk=company_id).exists():
            raise missing()
        lines = lines.filter(order__site__company_id=company_id)
    if status != "all":
        lines = lines.filter(order__status=status)
    current = Q(order__created_at__gte=start_at)
    line_value = Cast("unit_price_minor", BigIntegerField()) * F("quantity")
    categories = lines.values(category=F("product__category")).annotate(
        orders=Count("order_id", distinct=True, filter=current),
        previous_orders=Count("order_id", distinct=True, filter=~current),
        line_value_minor=Sum(line_value, filter=current, default=0),
        previous_line_value_minor=Sum(line_value, filter=~current, default=0),
    ).order_by("-line_value_minor", "-previous_line_value_minor", "category")
    return metadata | {"companies": companies, "company_id": company_id}, categories


PARTNER_ACTIVITY_FILTERS = {
    "all": "Все компании",
    "with_orders": "С заказами за период",
    "no_orders": "Без заказов за период",
    "inactive": "Давно без заказов",
}
DEFAULT_INACTIVE_DAYS = 30
MAX_INACTIVE_DAYS = 3650


def b2b_partner_activity(user, params):
    require_role(user, "manager", "director")
    period = Period.read({"start": params.get("start"), "end": params.get("end"), "channel": "b2b"})
    activity = params.get("activity", "all")
    if activity not in PARTNER_ACTIVITY_FILTERS:
        raise bad_input("activity")
    try:
        inactive_days = int(params.get("inactive_days") or DEFAULT_INACTIVE_DAYS)
    except ValueError:
        raise bad_input("inactive_days") from None
    if not 1 <= inactive_days <= MAX_INACTIVE_DAYS:
        raise bad_input("inactive_days")
    start_at = datetime.combine(period.start, time.min, BISHKEK)
    end_at = datetime.combine(period.end + timedelta(days=1), time.min, BISHKEK)
    approvals = PartnerDecision.objects.filter(
        application__site__company_id=OuterRef("pk"),
        after=PartnerApplication.Status.APPROVED, created_at__lt=end_at,
    ).order_by("created_at").values("created_at")
    visible_companies = sales_companies(user)
    companies = visible_companies.annotate(first_approved_at=Subquery(approvals[:1]))
    metrics = companies.aggregate(
        registered_companies=Count("pk"),
        approved_companies=Count("pk", filter=Q(first_approved_at__isnull=False)),
        new_partners=Count("pk", filter=Q(first_approved_at__gte=start_at)),
    )
    metrics["submitted_applications"] = visible_applications(user).filter(
        created_at__gte=start_at, created_at__lt=end_at,
    ).count()
    metrics["active_sites"] = Site.objects.filter(company__in=visible_companies, active=True, company__active=True).count()

    delivered = Q(site__order__status="fulfilled", site__order__created_at__lt=end_at)
    in_period = delivered & Q(site__order__created_at__gte=start_at)
    claims = Claim.objects.filter(
        line__order__site__company_id=OuterRef("pk"), created_at__gte=start_at, created_at__lt=end_at,
    ).order_by().values("line__order__site__company_id").annotate(total=Count("pk")).values("total")
    returns = WarehouseReturn.objects.filter(
        delivery__order__site__company_id=OuterRef("pk"), received_at__gte=start_at, received_at__lt=end_at,
    ).order_by().values("delivery__order__site__company_id").annotate(total=Count("pk")).values("total")
    rows = companies.annotate(
        claims_opened=Coalesce(Subquery(claims), 0),
        returns_received=Coalesce(Subquery(returns), 0),
        sites=Count("site", distinct=True),
        orders=Count("site__order", distinct=True, filter=in_period),
        ordering_sites=Count("site", distinct=True, filter=in_period),
        last_order_at=Max("site__order__created_at", filter=delivered),
    ).order_by("-orders", "name", "pk")
    if activity == "with_orders":
        rows = rows.filter(orders__gt=0)
    elif activity == "no_orders":
        rows = rows.filter(orders=0)
    elif activity == "inactive":
        cutoff = end_at - timedelta(days=inactive_days)
        rows = rows.filter(last_order_at__lt=cutoff).order_by("last_order_at", "name", "pk")
    rows = rows.values(
        "id", "name", "active", "sites", "first_approved_at", "orders", "ordering_sites", "last_order_at",
        "claims_opened", "returns_received",
    )
    metadata = {
        "period": period.params(), "activity": activity, "metrics": metrics,
        "inactive_days": inactive_days, "as_of": period.end,
    }
    return metadata, rows


CLAIM_REPORT_GROUPS = {
    "product": "По товарам", "site": "По торговым точкам", "cause": "По причинам",
    "zone": "По зонам доставки", "lot": "По партиям",
}
CLAIM_REPORT_CAUSES = {"": "Все категории", "unclassified": "Без категории", **dict(ClaimCause.choices)}
CLAIM_ZONE_PATH = "line__order__pricing__delivery_window__zone"
CLAIM_GROUP_KEYS = {"product": "sku", "site": "site", "cause": "cause", "zone": "zone_id", "lot": "lot_code"}
CLAIM_REPORT_SELECTION_FIELDS = ("start", "end", "channel", "cause", "group", "key", "sku", "metric")
CLAIM_REPORT_METRICS = {
    "active": ("В работе", Q(status__in=ACTIVE_CLAIM_STATUSES)),
    "accepted": ("Одобрено", Q(status="accepted")),
    "rejected": ("Отклонено", Q(status="rejected")),
    "repeats": ("Из них повторные", Q(repeat_link__isnull=False)),
}


def filter_claim_report(rows, period, cause):
    if cause not in CLAIM_REPORT_CAUSES:
        raise bad_input("cause")
    rows = period.filter_dates(rows)
    if period.channel != "all":
        rows = rows.filter(line__order__site__isnull=period.channel == "b2c")
    if cause:
        rows = rows.filter(cause="" if cause == "unclassified" else cause)
    return rows


def claim_report_selection(metadata, row):
    group = metadata["group"]
    values = metadata["period"] | {"cause": metadata["cause"], "group": group}
    key = row[CLAIM_GROUP_KEYS[group]]
    if key is not None:
        values["key"] = key
    if group == "lot":
        values["sku"] = row["sku"]
    return {f"report_{name}": value for name, value in values.items()}


def filter_claim_report_selection(rows, selection):
    group = selection.get("group")
    if group not in CLAIM_REPORT_GROUPS:
        raise bad_input("report_group")
    period = Period.read(selection, default_today=False)
    if period.start is None:
        raise bad_input("report_start")
    rows = filter_claim_report(rows, period, selection.get("cause", ""))
    if metric := selection.get("metric"):
        if metric not in CLAIM_REPORT_METRICS:
            raise bad_input("report_metric")
        rows = rows.filter(CLAIM_REPORT_METRICS[metric][1])
    key = selection.get("key")
    if group == "product":
        return rows.filter(line__sku=text_field(selection, "key", 64))
    if group == "cause":
        if key not in CLAIM_REPORT_CAUSES or key == "unclassified":
            raise bad_input("report_key")
        return rows.filter(cause=key)
    if group == "site":
        if key is None:
            return rows.filter(line__order__site__isnull=True)
        try:
            site_id = UUID(key)
        except ValueError:
            raise bad_input("report_key") from None
        return rows.filter(line__order__site_id=site_id)
    if group == "zone":
        zone = Cast(KeyTextTransform("id", CLAIM_ZONE_PATH), output_field=CharField())
        return rows.alias(report_zone=zone).filter(report_zone=key)
    return rows.filter(line__sku=text_field(selection, "sku", 64), lot_links__code=key)


def claim_report(user, params):
    require_role(user, "manager", "director")
    period = Period.read(params)
    group = params.get("group", "product")
    if group not in CLAIM_REPORT_GROUPS:
        raise bad_input("group")
    cause = params.get("cause", "")
    rows = filter_claim_report(Claim.objects.filter(line__order__in=office_orders(user)), period, cause)
    if group == "cause":
        rows = rows.values("cause")
        ordering = ("-total", "cause")
    elif group == "zone":
        rows = rows.values(zone_id=KeyTextTransform("id", CLAIM_ZONE_PATH)).annotate(
            recorded_name=Max(KeyTextTransform("name", CLAIM_ZONE_PATH)),
        )
        ordering = ("-total", F("zone_id").asc(nulls_last=True))
    elif group == "lot":
        rows = rows.values(sku=F("line__sku"), lot_code=F("lot_links__code")).annotate(label=Max("line__name"))
        ordering = ("-total", "sku", F("lot_code").asc(nulls_last=True))
    elif group == "product":
        rows = rows.values(sku=F("line__sku")).annotate(label=Max("line__name"))
        ordering = ("-total", "sku")
    else:
        rows = rows.values(site=F("line__order__site_id"), label=F("line__order__site__name"),
                           company=F("line__order__site__company__name"))
        ordering = ("-total", "site")
    rows = rows.annotate(total=Count("pk"), **{
        name: Count("pk", filter=condition) for name, (_, condition) in CLAIM_REPORT_METRICS.items()
    }).order_by(*ordering)
    return {
        "period": period.params(), "group": group, "groups": CLAIM_REPORT_GROUPS,
        "cause": cause, "causes": CLAIM_REPORT_CAUSES,
    }, rows


def assortment(user, params):
    require_role(user, "manager", "director")
    period = Period.read(params)
    status = params.get("status", "fulfilled")
    if status not in WORKFLOW_STATES | {"all"}:
        raise bad_input("status")
    ranking = params.get("ranking", "quantity")
    if ranking not in ASSORTMENT_RANKINGS:
        raise bad_input("ranking")
    category = text_field(params, "category", 120, required=False)
    rows = period.filter(OrderLine.objects.filter(order__in=office_orders(user)), "order__")
    if status != "all":
        rows = rows.filter(order__status=status)
    if category:
        rows = rows.filter(product__category__iexact=category)
    return {"source": "digital_order_lines", "time_zone": str(BISHKEK), "period": period.params(),
            "status": status, "ranking": ranking, "category": category, "currency": "KGS"}, rank_order_lines(rows, ranking)


def rank_order_lines(rows, ranking):
    sort = {"quantity": "-quantity", "value": "-line_value_minor", "orders": "-orders"}[ranking]
    line_value = Cast("unit_price_minor", BigIntegerField()) * F("quantity")
    return rows.values("sku", "name", "unit", category=F("product__category")).annotate(
        orders=Count("order_id", distinct=True), line_value_minor=Sum(line_value), quantity=Sum("quantity"),
    ).order_by(sort, "sku", "name", "unit", "category")


def csv_text(value):
    if isinstance(value, str) and (value.startswith(("\t", "\r", "\n")) or
                                  value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


def export_assortment(user, params, *, preset=None):
    selection, rows = assortment(user, params)
    dataset = assortment_export_rows(rows)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="barkad-assortment.csv"'
    response["Cache-Control"] = "no-store"
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow((*ASSORTMENT_FIELDS, "currency"))
    writer.writerows((*map(csv_text, row), "KGS") for row in dataset)
    filters = selection["period"] | {field: selection[field] for field in ("status", "ranking", "category")}
    record_report_activity(user, "assortment", filters, preset=preset, file_format=ReportPreset.FileFormat.CSV)
    return response


def assortment_export_rows(rows):
    with report_source("digital_order_lines"):
        dataset = list(rows.values_list(*ASSORTMENT_FIELDS)[:10001])
    if len(dataset) > 10000:
        raise Problem("export_too_large", "Сузьте период или фильтры отчёта.", 422)
    return dataset


REPORT_DATASETS = {
    "orders": "Цифровые заказы",
    "assortment": "Сводка по товарам",
    "delivery": "Эффективность доставки",
    "warehouse": "Сводка склада",
    "marketing": "Результаты маркетинга",
    "company_kpi": "Операционные KPI компании",
}


def report_datasets(user, *, scheduled=False):
    from .warehouse_analytics import can_view

    if not user.is_authenticated or not user.is_active:
        return set()
    role = staff_role(user)
    if role == "director":
        return set(REPORT_DATASETS)
    datasets = set()
    if role == "manager" and not scheduled:
        datasets.update(("orders", "assortment"))
    if role == "logist":
        datasets.add("delivery")
    if can_view(user):
        datasets.add("warehouse")
    if user.has_perm(MARKETING_PERMISSION):
        datasets.add("marketing")
    return datasets


def saved_reports(user, *, scheduled=False):
    require_user(user)
    datasets = report_datasets(user, scheduled=scheduled)
    if not datasets:
        raise forbidden()
    allowed = Q(parameters__dataset__in=sorted(datasets))
    if "orders" in datasets:
        allowed |= Q(parameters__dataset__isnull=True)
    return ReportPreset.objects.filter(allowed, user=user).order_by("name", "pk")


def preset_view(row):
    return {"id": str(row.pk), "name": row.name, "parameters": row.parameters,
            "export_url": f"/api/v1/office/saved-reports/{row.pk}/export"}


def save_report(user, data):
    require_user(user)
    datasets = report_datasets(user)
    if not datasets:
        raise forbidden()
    name = text_field(data, "name", 120)
    period = Period.read(data)
    params = period.params()
    status = text_field(data, "status", 24, required=False)
    order_status({"status": status})
    if status:
        params["status"] = status
    dataset = text_field(data, "dataset", 16, required=False) or "orders"
    if dataset not in REPORT_DATASETS:
        raise bad_input("dataset")
    if dataset not in datasets:
        raise forbidden()
    defaults = {"parameters": params}
    if dataset == "marketing":
        if period.channel == "b2b":
            raise bad_input("channel")
        if status:
            raise bad_input("status")
        params.update(dataset=dataset, channel="b2c")
        defaults["report_cadence"] = ReportPreset.Cadence.MONTHLY
    elif dataset == "assortment":
        params["dataset"] = dataset
    elif dataset in {"delivery", "warehouse", "company_kpi"}:
        if status:
            raise bad_input("status")
        params["dataset"] = dataset
        defaults["report_cadence"] = (ReportPreset.Cadence.WEEKLY if dataset in {"delivery", "warehouse"}
                                      else ReportPreset.Cadence.MONTHLY)
    row, created = ReportPreset.objects.get_or_create(user=user, name=name, defaults=defaults)
    if not created and row.parameters != params:
        raise Problem("preset_name_used", "Используйте другое название отчёта.", 409)
    return preset_view(row), 201 if created else 200


def report_preset(rows, preset_id):
    row = rows.filter(pk=preset_id).first()
    if row is None:
        raise missing()
    return row


def scheduled_preset(user, preset_id, *, lock=False):
    rows = saved_reports(user, scheduled=True)
    return report_preset(rows.select_for_update() if lock else rows, preset_id)


def can_run_scheduled_report(preset):
    return preset.parameters.get("dataset", "orders") in report_datasets(preset.user, scheduled=True)


def assortment_preset_filters(params):
    return Period.read(params).params() | {"status": params.get("status", "all")}


def delivery_report(user, params):
    from .delivery_overview import period_totals

    require_role(user, "director", "logist")
    period = Period.read(params)
    with report_source("delivery_plans"):
        return period_totals(period.start, period.end, period.channel, timezone.now())


def marketing_report(user, params):
    from .marketing_metrics import totals

    require_user(user)
    if "marketing" not in report_datasets(user):
        raise forbidden()
    period = Period.read({field: params.get(field) for field in ("start", "end")})
    with report_source("marketing_activity"):
        return totals(period)


def company_kpi_report(user, params):
    require_role(user, "director")
    return dashboard(user, Period.read(params).params())


def record_report_activity(user, dataset, filters, *, preset=None, file_format=""):
    action = ReportActivity.Action.EXPORT if file_format else ReportActivity.Action.GENERATE
    with report_source("report_activity"):
        ReportActivity.objects.create(actor=user, dataset=dataset, filters=filters, preset=preset,
                                      file_format=file_format, action=action)


def snapshot_filters(preset, start, end):
    params = preset.parameters
    dataset = params.get("dataset", "orders")
    filters = {"start": start, "end": end, "channel": params["channel"]}
    if dataset == "orders":
        filters["status"] = params.get("status", "")
    elif dataset == "assortment":
        filters.update(status=params.get("status", "all"), ranking="quantity", category="")
    return filters


def export_preset(user, preset_id):
    row = report_preset(saved_reports(user), preset_id)
    params = row.parameters
    dataset = params.get("dataset", "orders")
    if dataset == "orders":
        return export_orders(user, params, preset=row)
    if dataset == "assortment":
        return export_assortment(user, assortment_preset_filters(params), preset=row)

    if dataset == "warehouse":
        from .warehouse_analytics import export_summary

        return export_summary(user, params, ReportPreset.FileFormat.CSV, preset=row, language=row.report_language)

    start, end, channel = params["start"], params["end"], params["channel"]
    file_format = ReportPreset.FileFormat.CSV
    if dataset == "company_kpi":
        totals = company_kpi_report(user, params)["operational_kpi"]
        report_file = company_kpi_file(start, end, channel, totals, row.report_language, file_format)
    elif dataset == "marketing":
        totals = marketing_report(user, params)
        report_file = marketing_summary_file(start, end, totals, row.report_language, file_format)
    else:
        totals = delivery_report(user, params)
        report_file = delivery_summary_file(start, end, channel, totals, row.report_language, file_format)
    response = summary_download(*report_file)
    record_report_activity(user, dataset, snapshot_filters(row, start, end), preset=row, file_format=file_format)
    return response


def export_daily_report(user, preset_id, file_format, expected_date=None):
    row = scheduled_preset(user, preset_id)
    if not row.daily_result or (expected_date is not None and row.daily_result.get("date") != expected_date):
        raise missing()
    response = summary_download(*daily_report_file(row, file_format))
    end = row.daily_result["date"]
    filters = snapshot_filters(row, row.daily_result.get("period_start", end), end)
    record_report_activity(user, row.parameters.get("dataset", "orders"), filters, preset=row, file_format=file_format)
    return response


def summary_download(filename, content, mime):
    content_type = f"{mime}; charset=utf-8" if isinstance(content, str) else mime
    response = HttpResponse(content, content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "no-store"
    return response


SUMMARY_HEADERS = {
    "ru": ("Начало периода", "Дата", "Канал", "Статус заказа", "Заказы", "Сумма заказов, тыйын",
           "Валюта", "Часовой пояс"),
    "ky": ("Мезгилдин башталышы", "Күнү", "Канал", "Буйрутманын абалы", "Буйрутмалар",
           "Буйрутмалардын суммасы, тыйын", "Валюта", "Убакыт алкагы"),
}


ASSORTMENT_HEADERS = {
    "ru": ("Начало периода", "Дата", "Канал", "Статус заказа", "Артикул", "Товар", "Категория",
           "Единица", "Заказы", "Количество", "Сумма по строкам, тыйын", "Валюта", "Часовой пояс"),
    "ky": ("Мезгилдин башталышы", "Күнү", "Канал", "Буйрутманын абалы", "Артикул", "Товар", "Категория",
           "Өлчөм бирдиги", "Буйрутмалар", "Саны", "Саптардын суммасы, тыйын", "Валюта", "Убакыт алкагы"),
}


DELIVERY_REPORT_FIELDS = ("route_count", "total", "completed", "failed", "overdue", "capacity")
DELIVERY_HEADERS = {
    "ru": ("Начало периода", "Конец периода", "Канал", "Маршруты", "Попытки доставки", "Завершённые попытки",
           "Неудачные попытки", "Просроченные текущие попытки", "Вместимость маршрутов", "Часовой пояс"),
    "ky": ("Мезгилдин башталышы", "Мезгилдин аягы", "Канал", "Каттамдар", "Жеткирүү аракеттери",
           "Аяктаган аракеттер", "Ийгиликсиз аракеттер", "Мөөнөтү өткөн учурдагы аракеттер",
           "Каттамдардын сыйымдуулугу", "Убакыт алкагы"),
}


def delivery_summary_file(start, end, channel, totals, language, file_format):
    columns = ("period_start", "date", "channel", *DELIVERY_REPORT_FIELDS, "timezone")
    values = (start, end, channel, *(totals[field] for field in DELIVERY_REPORT_FIELDS), str(BISHKEK))
    period = end if start == end else f"{start}-{end}"
    return build_summary_file(f"barkad-delivery-{period}", DELIVERY_HEADERS.get(language, columns), (values,), file_format)


MARKETING_METRICS = {
    "promo_uses": ("Применения промокодов", "Промокоддордун колдонулушу"),
    "promo_buyers": ("Покупатели с промокодом", "Промокод колдонгон сатып алуучулар"),
    "promo_fulfilled": ("Доставленные заказы с промокодом", "Промокод менен жеткирилген буйрутмалар"),
    "promo_ordered_minor": ("К оплате по заказам с промокодом, тыйын", "Промокод колдонулган буйрутмалардын суммасы, тыйын"),
    "promo_discount_minor": ("Скидки по промокодам, тыйын", "Промокод боюнча арзандатуулар, тыйын"),
    "referral_registered": ("Регистрации по приглашениям", "Чакыруу аркылуу катталуулар"),
    "referral_rewarded": ("Начисления бонусов за покупки", "Сатып алуулар үчүн кошулган бонустар"),
    "referral_reward_minor": ("Начислено бонусов, тыйын", "Кошулган бонустар, тыйын"),
    "referral_spent_minor": ("Списано бонусов, тыйын", "Сарпталган бонустар, тыйын"),
    "referral_restore_minor": ("Возвращено бонусов, тыйын", "Кайтарылган бонустар, тыйын"),
    "word_buyers": ("Покупатели с буквами", "Тамга чогулткан сатып алуучулар"),
    "word_letters": ("Выдано букв", "Берилген тамгалар"),
    "word_prizes": ("Присуждено призов", "Ыйгарылган байгелер"),
    "word_handed": ("Вручено призов", "Тапшырылган байгелер"),
}


MARKETING_EXPORT_HEADERS = {
    "ru": ("Начало периода", "Конец периода", "Канал", "Валюта", "Часовой пояс"),
    "ky": ("Мезгилдин башталышы", "Мезгилдин аягы", "Канал", "Валюта", "Убакыт алкагы"),
}


def marketing_summary_file(start, end, totals, language, file_format):
    if language in MARKETING_EXPORT_HEADERS:
        period_start, period_end, channel, currency, tz = MARKETING_EXPORT_HEADERS[language]
        label_index = 1 if language == "ky" else 0
        metrics = (labels[label_index] for labels in MARKETING_METRICS.values())
        columns = (period_start, period_end, channel, *metrics, currency, tz)
    else:
        columns = ("period_start", "date", "channel", *MARKETING_METRICS, "currency", "timezone")
    values = (start, end, "b2c", *(totals[key] for key in MARKETING_METRICS), "KGS", str(BISHKEK))
    period = end if start == end else f"{start}-{end}"
    return build_summary_file(f"barkad-marketing-{period}", columns, (values,), file_format)


COMPANY_KPI_HEADERS = {
    "ru": ("Начало периода", "Конец периода", "Канал", "Заказы", "Сумма заказов, тыйын", "Доставленные заказы",
           "Отменённые заказы", "Доля отмен, %", "Валюта", "Часовой пояс"),
    "ky": ("Мезгилдин башталышы", "Мезгилдин аягы", "Канал", "Буйрутмалар", "Буйрутмалардын суммасы, тыйын",
           "Жеткирилген буйрутмалар", "Жокко чыгарылган буйрутмалар", "Жокко чыгарылгандардын үлүшү, %",
           "Валюта", "Убакыт алкагы"),
}


def company_kpi_file(start, end, channel, totals, language, file_format):
    fields = (*ORDER_KPI, *ORDER_OUTCOME_KPI)
    columns = ("period_start", "date", "channel", *fields, "currency", "timezone")
    values = (start, end, channel, *(totals[key] for key in fields), "KGS", str(BISHKEK))
    period = end if start == end else f"{start}-{end}"
    return build_summary_file(f"barkad-company-kpi-{period}", COMPANY_KPI_HEADERS.get(language, columns),
                              (values,), file_format)


def daily_report_file(row, file_format):
    if "warehouse_summary" in row.daily_result:
        from .warehouse_analytics import summary_file

        snapshot = row.daily_result
        end = snapshot["date"]
        period = {"start": snapshot.get("period_start", end), "end": end, "channel": row.parameters["channel"]}
        return summary_file(period, snapshot["warehouse_summary"], file_format, language=row.report_language)
    if "company_kpi" in row.daily_result:
        snapshot = row.daily_result
        end = snapshot["date"]
        return company_kpi_file(snapshot.get("period_start", end), end, row.parameters["channel"],
                                snapshot["company_kpi"], row.report_language, file_format)
    if "marketing_totals" in row.daily_result:
        snapshot = row.daily_result
        end = snapshot["date"]
        return marketing_summary_file(snapshot.get("period_start", end), end, snapshot["marketing_totals"],
                                      row.report_language, file_format)
    if "delivery_totals" in row.daily_result:
        snapshot = row.daily_result
        end = snapshot["date"]
        return delivery_summary_file(snapshot.get("period_start", end), end, row.parameters["channel"],
                                     snapshot["delivery_totals"], row.report_language, file_format)
    if "assortment_rows" in row.daily_result:
        snapshot = row.daily_result
        day = snapshot["date"]
        start = snapshot.get("period_start", day)
        cadence = snapshot.get("cadence", ReportPreset.Cadence.WEEKLY if start != day else ReportPreset.Cadence.DAILY)
        period = day if start == day else f"{start}-{day}"
        columns = ("period_start", "date", "channel", "order_status", *ASSORTMENT_FIELDS, "currency", "timezone")
        columns = ASSORTMENT_HEADERS.get(row.report_language, columns)
        prefix = (start, day, row.parameters["channel"], row.parameters.get("status", "all"))
        values = ((*prefix, *item, "KGS", str(BISHKEK)) for item in snapshot["assortment_rows"])
        return build_summary_file(f"barkad-{cadence}-assortment-{period}", columns, values, file_format)

    return order_summary_file(row, file_format)


def order_summary_file(row, file_format):
    snapshot = row.daily_result
    day = date.fromisoformat(snapshot["date"]).isoformat()
    columns = ("date", "channel", "order_status", "orders", "ordered_total_minor", "currency", "timezone")
    values = (day, row.parameters["channel"], row.parameters.get("status") or "all",
              snapshot["orders"], snapshot["ordered_total_minor"], "KGS", str(BISHKEK))
    basename = f"barkad-daily-orders-{day}"
    if snapshot.get("period_start"):
        start = date.fromisoformat(snapshot["period_start"]).isoformat()
        columns = ("period_start", *columns)
        values = (start, *values)
        cadence = snapshot.get("cadence", ReportPreset.Cadence.WEEKLY)
        basename = f"barkad-{cadence}-orders-{start}-{day}"
    if row.report_language in SUMMARY_HEADERS:
        columns = SUMMARY_HEADERS[row.report_language][-len(columns):]
    return build_summary_file(basename, columns, (values,), file_format)


def build_summary_file(basename, columns, rows, file_format):
    if file_format == ReportPreset.FileFormat.XLSX:
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(columns)
        for row_number, values in enumerate(rows, start=2):
            for column_number, value in enumerate(values, start=1):
                cell = sheet.cell(row_number, column_number)
                if isinstance(value, str):
                    literal_text(cell, value)
                else:
                    cell.value = value
        buffer = BytesIO()
        workbook.save(buffer)
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return f"{basename}.xlsx", buffer.getvalue(), mime
    output = StringIO()
    output.write("\ufeff")
    writer = csv.writer(output)
    writer.writerow(columns)
    writer.writerows(map(csv_text, values) for values in rows)
    return f"{basename}.csv", output.getvalue(), "text/csv"


@transaction.atomic
def set_daily_report(user, preset_id, enabled, cadence=None):
    row = scheduled_preset(user, preset_id, lock=True)
    if enabled not in {"1", "0"}:
        raise bad_input("enabled")
    if cadence is not None and cadence not in ReportPreset.Cadence.values:
        raise bad_input("cadence")
    cadence = cadence or row.report_cadence
    if enabled == "0":
        row.daily_from = None
    elif row.daily_from is None or row.report_cadence != cadence:
        row.daily_from = timezone.localdate(timezone=BISHKEK)
        row.report_cadence = cadence
    row.save(update_fields=("daily_from", "report_cadence"))


def closed_report_period(row, today):
    end = today - timedelta(days=1)
    start = end
    if row.report_cadence == ReportPreset.Cadence.WEEKLY:
        end -= timedelta(days=today.weekday())
        start = end - timedelta(days=6)
    elif row.report_cadence == ReportPreset.Cadence.MONTHLY:
        end = today.replace(day=1) - timedelta(days=1)
        start = end.replace(day=1)
    if row.daily_from is None or row.daily_from > start:
        return None
    return start.isoformat(), end.isoformat()


def pending_report_period(row, today):
    period = closed_report_period(row, today)
    if period and row.daily_result.get("date", "") < period[1]:
        return period
    return None


def generate_daily_reports():
    today = timezone.localdate(timezone=BISHKEK)
    due = ReportPreset.objects.filter(daily_from__lt=today, user__is_active=True).filter(
        Q(user__staff_profile__role="director") | Q(user__staff_profile__role="logist", parameters__dataset="delivery")
        | Q(parameters__dataset="marketing") | Q(user__staff_profile__role="warehouse", parameters__dataset="warehouse"),
    )
    preset_ids = list(due.order_by("pk").values_list("pk", flat=True))
    generated = failed = 0
    for preset_id in preset_ids:
        try:
            generated += generate_daily_report(preset_id, today)
        except Problem as problem:
            failed += 1
            logger.error("Scheduled report %s failed (%s)", preset_id, problem.code)
    if failed:
        raise Problem("scheduled_reports_failed", f"Сформировано сводок: {generated}. Ошибок: {failed}.", 503)
    return generated


@transaction.atomic
def generate_daily_report(preset_id, today):
    row = ReportPreset.objects.select_for_update().filter(pk=preset_id, daily_from__lt=today).first()
    period = pending_report_period(row, today) if row else None
    if period is None:
        return False
    start, end = period
    if not can_run_scheduled_report(row):
        return False
    user = row.user
    params = row.parameters | {"start": start, "end": end}
    if params.get("dataset") == "assortment":
        _, rows = assortment(user, assortment_preset_filters(params))
        dataset = assortment_export_rows(rows)
        row.daily_result = {"date": end, "assortment_rows": dataset, "assortment_count": len(dataset)}
    elif params.get("dataset") == "company_kpi":
        row.daily_result = {"date": end, "company_kpi": company_kpi_report(user, params)["operational_kpi"]}
    elif params.get("dataset") == "marketing":
        row.daily_result = {"date": end, "marketing_totals": marketing_report(user, params)}
    elif params.get("dataset") == "warehouse":
        from .warehouse_analytics import summary_report

        _, summary = summary_report(user, params)
        row.daily_result = {"date": end, "warehouse_summary": summary}
    elif params.get("dataset") == "delivery":
        row.daily_result = {"date": end, "delivery_totals": delivery_report(user, params)}
    else:
        metrics = dashboard(user, params)["metrics"]
        row.daily_result = {"date": end, **metrics}
    if start != end:
        row.daily_result["period_start"] = start
        if row.report_cadence == ReportPreset.Cadence.MONTHLY:
            row.daily_result["cadence"] = row.report_cadence
    row.save(update_fields=("daily_result",))
    filters = snapshot_filters(row, start, end)
    record_report_activity(user, params.get("dataset", "orders"), filters, preset=row)
    return True
