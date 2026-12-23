import uuid
from decimal import Decimal
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, OuterRef, Q, Subquery
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import (
    bulk_crm, cold_chain, crm, daily_report_email, delivery_monitor, delivery_overview, gopay, operations, order_corrections, redelivery, refunds, reporting, site_options,
    office_documents, order_tracking, partner_finance, payment_register, receivables, retail_ui, stock_monitor, warehouse_analytics,
)
from .access import staff_role
from .api import listing, paging
from .contracts import Problem, bad_input, identity, missing
from .fulfillment import PICKING_LABELS, order_action, require_role
from .models import Audit, Claim, Delivery, DeliveryPlan, DeliveryZone, Order, Picking, PublicSettings, ReportPreset, WarehouseReturn
from .operations_web import filter_returns
from .sales import office_orders


def status_metrics(query, rows, statuses):
    counts = dict(rows.order_by().values("status").annotate(total=Count("pk")).values_list("status", "total"))
    filters = query.copy()
    for key in ("status", "offset", "task"):
        filters.pop(key, None)
    return [{"code": code, "label": label, "count": counts.get(code, 0),
             "query": urlencode([*filters.items(), ("status", code)])}
            for code, label in statuses.items()]


def register_page(request, template, load_rows, *, transient=(), response_status=200):
    try:
        rows = load_rows()
        offset, limit = paging(request)
    except Problem as problem:
        return render(request, template, {"error": str(problem)}, status=problem.status)
    query = request.GET.copy()
    for key in transient:
        query.pop(key, None)
    if offset:
        query["offset"] = max(0, offset - limit)
        rows["prev_query"] = query.urlencode()
    if rows["next_offset"] is not None:
        query["offset"] = rows["next_offset"]
        rows["next_query"] = query.urlencode()
    return render(request, template, rows, status=response_status)


@never_cache
@login_required
@require_http_methods(['GET'])
def warehouse_report(request, file_format=None):
    template = 'commerce/warehouse_analytics.html'
    try:
        if file_format:
            return warehouse_analytics.export_summary(request.user, request.GET, file_format)
        context = warehouse_analytics.report(request.user, request.GET)
    except Problem as problem:
        return render(request, template, {'error': str(problem)}, status=problem.status)
    context['export_query'] = urlencode(context['period'])
    return render(request, template, context)


@never_cache
@login_required
@require_http_methods(["GET"])
def stock(request):
    def load_rows():
        rows = listing(request, stock_monitor.products(request.user, request.GET), stock_monitor.view)
        picking_counts = stock_monitor.picking_summary(request.user)
        return {**rows, "fresh_for": stock_monitor.FRESH_FOR_MINUTES, "picking_counts": picking_counts,
                "picking_cards": stock_monitor.picking_cards(picking_counts),
                "last_applied_at": stock_monitor.last_applied_at(), "role": staff_role(request.user)}
    return register_page(request, "commerce/stock_monitor.html", load_rows)


@never_cache
@login_required
@require_http_methods(["GET"])
def finance_documents(request):
    def load_rows():
        revisions = office_documents.register(request.user, request.GET)
        return listing(request, revisions, office_documents.row) | {
            "kinds": partner_finance.DOCUMENT_KINDS, "states": partner_finance.DOCUMENT_STATES,
        }

    return register_page(request, "commerce/finance_documents.html", load_rows)


@never_cache
@login_required
@require_http_methods(["GET"])
def finance_document(request, document_id):
    def load_rows():
        current, history = office_documents.history(request.user, document_id)
        partner_url = None
        can_open_order = False
        if staff_role(request.user) in {"manager", "director"}:
            if crm.companies(request.user).filter(pk=current["company_id"]).exists():
                partner_url = reverse("crm_office", query={"company": current["company_id"]})
            if current["order_id"]:
                can_open_order = office_orders(request.user).filter(pk=current["order_id"]).exists()
        return listing(request, history, partner_finance.document_metadata) | {
            "document": current, "partner_url": partner_url, "can_open_order": can_open_order,
        }

    return register_page(request, "commerce/finance_document.html", load_rows)


@never_cache
@login_required
@require_http_methods(["GET"])
def finance_document_file(request, document_id, *, inline=False):
    try:
        return office_documents.download(request.user, document_id, inline=inline)
    except Problem as problem:
        return HttpResponse(str(problem), status=problem.status, content_type="text/plain; charset=utf-8")


@never_cache
@login_required
@require_http_methods(["GET"])
def finance_receivables(request):
    return register_page(request, "commerce/receivables.html",
                         lambda: listing(request, receivables.sites(request.user, request.GET), receivables.row))


def finance_return_row(row):
    order = row.delivery.order
    return {
        "order_id": order.pk, "delivery_id": row.delivery_id, "attempt": row.delivery.attempt,
        "company": order.site.company.name if order.site_id else "", "site": order.site.name if order.site_id else "",
        "assessed_at": row.assessed_at, "reason": row.review_reason, "reviewer": row.reviewer,
        "lines": list(row.quantities()),
    }

@never_cache
@login_required
@require_http_methods(["GET"])
def finance_warehouse_returns(request):
    def load_rows():
        office_documents.require_document_access(request.user)
        query = request.GET.get("q", "").strip()[:160]
        decision = Audit.objects.filter(delivery_id=OuterRef("delivery_id"), action="warehouse_quality",
                                        current="accounting_review").order_by("-happened_at", "-pk")
        rows = (WarehouseReturn.objects.filter(status="assessed", decision="accounting_review")
                .select_related("delivery__order__site__company")
                .annotate(review_reason=Subquery(decision.values("reason")[:1]),
                          reviewer=Subquery(decision.values("actor__username")[:1]))
                .order_by("-assessed_at", "-pk"))
        return listing(request, filter_returns(rows, query, ""), finance_return_row) | {"query": query}

    return register_page(request, "commerce/finance_warehouse_returns.html", load_rows)


def payment_review_filters(params):
    fields = {"review", "provider", "channel", "method", "status", "q", "from", "to", "limit"}
    return {key: value for key, value in params.items() if key in fields and value}


@never_cache
@login_required
@require_http_methods(["GET"])
def finance_verification(request, file_format=None):
    if file_format:
        try:
            return payment_register.export_summary(request.user, request.GET, file_format)
        except Problem as problem:
            return render(request, "commerce/payment_verification.html", {"error": str(problem)}, status=problem.status)

    def load_rows():
        rows = payment_register.register(request.user, request.GET, *paging(request))
        filters = payment_review_filters(request.GET)
        review_query = urlencode(filters)
        filters.pop("limit", None)
        return rows | {"review_query": review_query, "export_query": urlencode(filters)}

    return register_page(request, "commerce/payment_verification.html", load_rows)


@never_cache
@login_required
@require_http_methods(["POST"])
def finance_discrepancy_review(request, discrepancy_id):
    try:
        payment_register.review_discrepancy(request.user, discrepancy_id, request.POST)
    except Problem as problem:
        return HttpResponse(str(problem), status=problem.status, content_type="text/plain; charset=utf-8")
    return redirect(reverse("finance_verification", query=payment_review_filters(request.GET)))


@never_cache
@login_required
@require_http_methods(["GET"])
def finance_payment_history(request, payment_id):
    template = "commerce/payment_history.html"
    try:
        context = gopay.payment_history(request.user, payment_id)
        if refunds.can_view(request.user):
            cases = refunds.registry(request.user).filter(payment_id=payment_id)
            context["payment_refunds"] = [
                {**row, "status_label": refunds.STATES[row["status"]],
                 "execution_label": refunds.EXECUTION_LABELS[row["execution_status"]]}
                for row in cases.values("id", "amount_minor", "status", "execution_status")
            ]
    except Problem as problem:
        return render(request, template, {"error": str(problem)}, status=problem.status)
    return render(request, template, context)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def refund_cases(request):
    selected_payment = request.GET.get("payment")
    if request.method == "POST":
        data = request.POST.dict()
        try:
            if data.get("flow") == "propose":
                try:
                    data["amount_minor"] = int(data.get("amount_minor", ""))
                except ValueError:
                    raise bad_input("amount_minor") from None
                case, _ = refunds.propose(request.user, data, data.get("key", ""))
            elif data.get("flow") == "execute":
                case, _ = refunds.execute(request.user, identity(data.get("id")), data)
            else:
                from .operations_web import submission
                case_id, data = submission(request)
                case = refunds.decide(request.user, case_id, data)
        except Problem as problem:
            return render(request, "commerce/refund_cases.html", {"error": str(problem)}, status=problem.status)
        selection = {"payment": case["payment_id"]} if selected_payment else None
        return redirect(reverse("refund_cases", query=selection))

    def load_rows():
        cases = refunds.registry(request.user)
        payment_id = identity(selected_payment) if selected_payment else None
        if payment_id:
            cases = cases.filter(payment_id=payment_id)
        rows = listing(request, cases, refunds.view)
        return {**rows, "selected_payment": payment_id, "propose": settings.BARKAD_DEMO and request.user.has_perm(refunds.PROPOSE),
                "review": settings.BARKAD_DEMO and request.user.has_perm(refunds.REVIEW),
                "execute": settings.BARKAD_DEMO and request.user.has_perm(refunds.EXECUTE), "key": uuid.uuid4().hex}

    return register_page(request, "commerce/refund_cases.html", load_rows)


@never_cache
@login_required
@require_http_methods(["GET"])
def delivery_summary(request):
    template = "commerce/delivery_overview.html"
    try:
        context = delivery_overview.overview(request.user, request.GET)
    except Problem as problem:
        return render(request, template, {"error": str(problem)}, status=problem.status)
    return render(request, template, {**context, "can_dispatch": staff_role(request.user) == "logist"})


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def delivery_control(request):
    template = "commerce/delivery_monitor.html"
    retry_draft = {}
    error, response_status = "", 200
    can_dispatch = staff_role(request.user) == "logist"
    if request.method == "POST":
        delivery_id = None
        try:
            data = request.POST.dict()
            delivery_id = identity(data.get("delivery_id"))
            for field in ("version", "assignee_id"):
                try:
                    data[field] = int(data.get(field, ""))
                except ValueError:
                    raise bad_input(field) from None
            delivery, _ = redelivery.retry(request.user, delivery_id, data, local=True)
        except Problem as problem:
            error, response_status = str(problem), problem.status
            if response_status != 400 or not can_dispatch or delivery_id is None:
                return render(request, template, {"error": error}, status=response_status)
            retry_draft = {"delivery_id": str(delivery_id), "version": data["version"],
                           **{field: request.POST.get(field, "")
                              for field in ("assignee_id", "starts_at", "ends_at", "reason")}}
            fields = problem.details.get("field_errors", {})
            if "starts_at/ends_at" in fields:
                error = "Начало интервала должно быть в будущем, окончание — позже начала."
            elif "starts_at" in fields or "ends_at" in fields:
                error = "Укажите корректные дату и время начала и окончания по Бишкеку."
        else:
            return redirect(reverse("delivery_control", query={"delivery_id": delivery["id"]}))

    def load_rows():
        now = timezone.now()
        filters = request.GET.copy()
        status = filters.pop("status", [""])[-1]
        deliveries = delivery_monitor.deliveries(request.user, filters)
        if status and status not in delivery_monitor.STATUSES:
            raise bad_input("status")
        selected = deliveries.filter(status=status) if status else deliveries
        rows = listing(request, selected, lambda row: delivery_monitor.view(row, now))
        metrics = status_metrics(filters, deliveries, delivery_monitor.STATUSES)
        employees = (get_user_model().objects.filter(delivery__isnull=False).order_by("username")
                     .values_list("pk", "username").distinct())
        dispatchers = (get_user_model().objects.filter(is_active=True, staff_profile__role__in=("courier", "expediter"))
                       .values_list("pk", "username", "staff_profile__role").order_by("username"))
        plan_id = filters.get("plan_id", "")
        plan = DeliveryPlan.objects.filter(pk=plan_id).first() if plan_id else None
        draft_visible = retry_draft and any(
            row["can_retry"] and row["id"] == retry_draft["delivery_id"] and row["version"] == retry_draft["version"]
            for row in rows["items"]
        )
        return {**rows, "metrics": metrics, "statuses": delivery_monitor.STATUSES, "employees": employees,
                "can_dispatch": can_dispatch, "dispatchers": dispatchers, "plan": plan, "plan_id": plan_id,
                "error": error, "retry_draft": retry_draft if draft_visible else {}}
    return register_page(request, template, load_rows, response_status=response_status)


@never_cache
@login_required
@require_http_methods(["GET"])
def order_cold_chain(request, order_id):
    user = request.user
    template = "commerce/order_cold_chain.html"
    attempt = None
    try:
        require_role(user, "logist", "quality", "director")
        quality = staff_role(user) == "quality"
        if quality:
            visible = Delivery.objects.filter(warehouse_return__in=operations.return_tasks(user))
            back_url, back_label = reverse("return_office"), "К возвратам на склад"
        else:
            visible = delivery_monitor.delivery_rows(user, {})
            back_url, back_label = reverse("delivery_control"), "К реестру доставок"
        visible = visible.filter(order_id=order_id)
        if delivery_id := request.GET.get("delivery_id"):
            delivery = visible.filter(pk=identity(delivery_id)).only("attempt", "plan_id").first()
            if delivery is None:
                raise missing()
            attempt = delivery.attempt
            filters = {"return_q": delivery.pk} if quality else {"delivery_id": delivery.pk}
            if not quality and delivery.plan_id:
                filters["plan_id"] = delivery.plan_id
            back_url += "?" + urlencode(filters)
        elif not visible.exists():
            raise missing()
    except Problem as problem:
        return render(request, template, {"error": str(problem)}, status=problem.status)
    groups = cold_chain.history(order_id)
    if attempt is not None:
        groups = [group for group in groups if group["attempt"] == attempt]
    return render(request, template, {"cold_chain": groups, "order_id": order_id, "attempt": attempt,
                                      "back_url": back_url, "back_label": back_label})


def order_return_results(user, order_id):
    claims = Claim.objects.filter(line__order_id=order_id).select_related("line").order_by("created_at", "pk")
    warehouse = WarehouseReturn.objects.filter(delivery__order_id=order_id).select_related("delivery")
    financial = refunds.registry(user).filter(payment__order_id=order_id) if refunds.can_view(user) else ()
    return {
        "claim_results": [{"sku": row.line.sku, "quantity": row.quantity,
                           "label": retail_ui.CLAIM_STATES.get(row.status, "Статус уточняется")} for row in claims],
        "warehouse_results": [
            {"attempt": row.delivery.attempt, "received_at": row.received_at, "assessed_at": row.assessed_at,
             "quality_label": operations.RETURN_DECISIONS.get(row.decision),
             "lines": [(sku, qty, row.actual_lines.get(sku, 0)) for sku, qty in sorted(row.expected_lines.items())]}
            for row in warehouse.order_by("delivery__attempt")
        ],
        "financial_results": [refunds.view(row) for row in financial],
    }


@never_cache
@login_required
@require_http_methods(["GET"])
def sales_registry(request):
    def load_rows():
        require_role(request.user, "manager", "director")
        period = reporting.Period.read(request.GET)
        status = reporting.order_status(request.GET)
        query = request.GET.get("q", "").strip()
        if len(query) > 100:
            raise bad_input("q")
        orders = reporting.registry_filter(office_orders(request.user), period.params() | {"status": status})
        if query:
            orders = orders.filter(Q(pk__icontains=query) | Q(site__company__name__icontains=query))
        orders = orders.select_related("site__company").order_by("-created_at", "-pk")
        with reporting.report_source("digital_orders"):
            page = listing(request, orders, lambda order: {
                "order": order, "status": reporting.STATUS_LABELS.get(order.status, order.status),
            })
        return page | {"period": period.params(), "q": query, "order_status": status,
                       "order_states": reporting.STATUS_LABELS}

    return register_page(request, "commerce/sales_registry.html", load_rows)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def sales_order(request, order_id):
    try:
        if request.method == "POST":
            require_role(request.user, "manager")
            data = request.POST.dict()
            data.pop("csrfmiddlewaretoken", None)
            try:
                data["version"] = int(data.get("version", ""))
            except ValueError:
                raise bad_input("version") from None
            if data.get("flow") == "confirm":
                order_action(request.user, order_id, {"version": data["version"], "action": "confirm"})
                return redirect("sales_order", order_id=order_id)
            if data.get("flow") == "composition":
                skus = request.POST.getlist("sku")
                amounts = request.POST.getlist("quantity")
                if len(skus) != len(amounts) or len(skus) > 50:
                    raise bad_input("lines")
                new_sku = data.get("new_sku", "").strip()
                if new_sku or data.get("new_quantity"):
                    skus.append(new_sku)
                    amounts.append(data.get("new_quantity", ""))
                try:
                    counts = [int(value) for value in amounts]
                except ValueError:
                    raise bad_input("lines") from None
                data = {"version": data["version"], "reason": data.get("reason"),
                        "lines": [{"sku": sku, "quantity": count} for sku, count in zip(skus, counts) if count != 0]}
            order_corrections.amend(request.user, order_id, data)
            return redirect("sales_order", order_id=order_id)
        record = order_corrections.details(request.user, order_id)
    except Problem as problem:
        return render(request, "commerce/sales_order.html", {"error": str(problem)}, status=problem.status)
    picking_status = Picking.objects.filter(order_id=order_id).values_list("status", flat=True).first()
    exchange_labels = {
        "pending": "Ожидает отправки",
        "acknowledged": "В 1С",
        "transport_error": "Ошибка связи",
        "data_error": "Ошибка данных",
        "unknown": "Требуется сверка",
        "cancelled": "Отменён",
    }
    return render(request, "commerce/sales_order.html", {
        **order_return_results(request.user, order_id),
        "cold_chain": cold_chain.history(order_id),
        "record": record,
        "source_channel": dict(Order.SourceChannel.choices).get(record["source_channel"], Order.SourceChannel.UNKNOWN.label),
        "order_status": retail_ui.ORDER_STATES.get(record["status"], "Статус уточняется"),
        "payment_status": order_tracking.PAYMENT_STATUS_LABELS.get(record["payment_status"], "Статус уточняется"),
        "exchange_status": exchange_labels.get(record["exchange_status"], "Статус уточняется"),
        "picking_status": picking_status,
        "picking_status_label": PICKING_LABELS.get(picking_status, "Статус уточняется"),
        "can_open_picking": staff_role(request.user) == "director",
    })


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def reports(request):
    specs, period, overview, preset = [], {}, None, None
    delivery_totals, marketing_rows = None, []
    order_status, error, status = "", "", 200
    datasets = reporting.report_datasets(request.user)
    scheduled_datasets = reporting.report_datasets(request.user, scheduled=True)
    has_order_reports = "orders" in datasets
    try:
        rows = reporting.saved_reports(request.user)
        if request.method == "POST":
            reporting.save_report(request.user, request.POST)
            return redirect("report_office")
        params = request.GET
        if "preset" in params:
            try:
                preset_id = uuid.UUID(params["preset"])
            except ValueError:
                raise bad_input("preset") from None
            preset = reporting.report_preset(rows, preset_id)
            params = preset.parameters
            if params.get("dataset") == "warehouse":
                query = urlencode(reporting.Period.read(params).params())
                return redirect(f"{reverse('warehouse_analytics')}?{query}")
            if params.get("dataset") == "assortment":
                query = urlencode(reporting.assortment_preset_filters(params))
                return redirect(f"{reverse('assortment_office')}?{query}")
        period = reporting.Period.read(params).params()
        order_status = reporting.order_status(params)
        today = timezone.localdate(timezone=reporting.BISHKEK)
        for row in rows[:100]:
            spec = reporting.preset_view(row)
            if row.parameters.get("dataset", "orders") in scheduled_datasets:
                spec.update(can_schedule=True, pending_period=reporting.pending_report_period(row, today),
                            daily_from=row.daily_from, daily_result=row.daily_result, daily_email_to=row.daily_email_to,
                            daily_email_delivery=row.daily_email_delivery, report_cadence=row.report_cadence,
                            daily_email_send_time=row.daily_email_send_time, daily_email_format=row.daily_email_format,
                            report_language=row.report_language, daily_email_mode=row.daily_email_mode)
            specs.append(spec)
        if preset and params.get("dataset") == "delivery":
            delivery_totals = reporting.delivery_report(request.user, params)
        elif preset and params.get("dataset") == "marketing":
            totals = reporting.marketing_report(request.user, params)
            marketing_rows = [(labels[0], totals[key]) for key, labels in reporting.MARKETING_METRICS.items()]
        elif preset and params.get("dataset") == "company_kpi":
            overview = reporting.company_kpi_report(request.user, params)
        elif has_order_reports:
            overview = reporting.dashboard(request.user, params)
    except Problem as problem:
        error, status = str(problem), problem.status
    return render(request, "commerce/reports.html", {
        "error": error, "specs": specs, "period": period, "overview": overview, "preset": preset,
        "report_datasets": [(key, label) for key, label in reporting.REPORT_DATASETS.items() if key in datasets],
        "has_order_reports": has_order_reports, "has_delivery_reports": "delivery" in datasets,
        "has_marketing_reports": "marketing" in datasets, "has_warehouse_reports": "warehouse" in datasets,
        "order_status": order_status,
        "order_states": reporting.STATUS_LABELS if has_order_reports else {},
        "delivery_totals": delivery_totals,
        "marketing_rows": marketing_rows, "report_cadences": ReportPreset.Cadence.choices, "report_file_formats": ReportPreset.FileFormat.choices,
        "report_languages": ReportPreset.ReportLanguage.choices, "report_delivery_modes": ReportPreset.DeliveryMode.choices,
    }, status=status)


@never_cache
@login_required
@require_http_methods(["POST"])
def report_daily_schedule(request, preset_id):
    try:
        reporting.set_daily_report(request.user, preset_id, request.POST.get("enabled"), request.POST.get("cadence"))
    except Problem as problem:
        return HttpResponse(str(problem), status=problem.status, content_type="text/plain; charset=utf-8")
    return redirect("report_office")


@never_cache
@login_required
@require_http_methods(["POST"])
def report_daily_email(request, preset_id):
    try:
        daily_report_email.set_recipient(request.user, preset_id, request.POST.get("enabled"),
                                         request.POST.get("send_time"), request.POST.get("file_format"),
                                         request.POST.get("language"), request.POST.get("delivery_mode"))
    except Problem as problem:
        return HttpResponse(str(problem), status=problem.status, content_type="text/plain; charset=utf-8")
    return redirect("report_office")


@never_cache
@login_required
@require_http_methods(["GET"])
def report_daily_download(request, preset_id, file_format):
    try:
        return reporting.export_daily_report(request.user, preset_id, file_format, request.GET.get("date"))
    except Problem as problem:
        return HttpResponse(str(problem), status=problem.status, content_type="text/plain; charset=utf-8")


@never_cache
@login_required
@require_http_methods(["GET"])
def b2b_purchases(request):
    def load_rows():
        metadata, rows = reporting.b2b_purchases(request.user, request.GET)

        def display(row):
            total, count = row["ordered_minor"], row["orders"]
            average = (total + count // 2) // count if count else None
            previous_total = row["previous_ordered_minor"]
            change = total - previous_total
            return row | {
                "average_minor": average,
                "average_som": Decimal(average) / 100 if average is not None else None,
                "ordered_som": Decimal(total) / 100,
                "previous_ordered_som": Decimal(previous_total) / 100,
                "change_minor": change,
                "change_som": Decimal(change) / 100,
                "repeat_percent": Decimal(row["repeat_orders"] * 100) / count if count else None,
                "weekly_orders": Decimal(count * 7) / metadata["period_days"],
                "average_units": Decimal(row["units"]) / count if count else None,
            }

        return metadata | listing(request, rows, display) | {
            "statuses": [("all", "Все"), *reporting.STATUS_LABELS.items()],
            "trends": [(value, label) for value, (label, _) in reporting.B2B_PURCHASE_TRENDS.items()],
        }

    return register_page(request, "commerce/b2b_purchases.html", load_rows)


@never_cache
@login_required
@require_http_methods(["GET"])
def b2b_category_trends(request):
    def load_rows():
        metadata, rows = reporting.b2b_category_trends(request.user, request.GET)

        def display(row):
            current = row["line_value_minor"]
            previous = row["previous_line_value_minor"]
            return row | {
                "line_value_som": Decimal(current) / 100,
                "previous_line_value_som": Decimal(previous) / 100,
                "change_minor": current - previous,
                "change_som": Decimal(current - previous) / 100,
            }

        return metadata | listing(request, rows, display) | {
            "statuses": [("all", "Все"), *reporting.STATUS_LABELS.items()],
        }

    return register_page(request, "commerce/b2b_category_trends.html", load_rows)


@never_cache
@login_required
@require_http_methods(["GET"])
def b2b_partner_activity(request):
    def load_rows():
        metadata, rows = reporting.b2b_partner_activity(request.user, request.GET)

        def display(row):
            last_order_at = row["last_order_at"]
            last_order_day = timezone.localdate(last_order_at, reporting.BISHKEK) if last_order_at else None
            days = (metadata["as_of"] - last_order_day).days if last_order_day else None
            return row | {"days_since_order": days}

        return metadata | listing(request, rows, display) | {
            "activity_filters": reporting.PARTNER_ACTIVITY_FILTERS.items(),
            "max_inactive_days": reporting.MAX_INACTIVE_DAYS,
        }

    return register_page(request, "commerce/b2b_partner_activity.html", load_rows)


@never_cache
@login_required
@require_http_methods(["GET"])
def claim_report(request):
    def load_rows():
        metadata, rows = reporting.claim_report(request.user, request.GET)

        def present(row):
            if metadata["group"] == "cause":
                code = row["cause"] or "unclassified"
                return row | {"label": metadata["causes"][code]}
            return row

        page = listing(request, rows, present)
        if metadata["group"] == "zone":
            zone_ids = [row["zone_id"] for row in page["items"] if row["zone_id"]]
            names = {str(pk): zone.name for pk, zone in DeliveryZone.objects.in_bulk(zone_ids).items()}
            for row in page["items"]:
                row["label"] = names.get(row["zone_id"]) or row["recorded_name"] or "Зона не указана"
        metric_labels = {name: label for name, (label, _) in reporting.CLAIM_REPORT_METRICS.items()}
        for row in page["items"]:
            selection = reporting.claim_report_selection(metadata, row)
            row["claims_url"] = reverse("support_office", query=selection, fragment="support-claims")
            row["metric_cells"] = {
                name: {"label": label, "count": row[name],
                       "url": reverse("support_office", query=selection | {"report_metric": name},
                                      fragment="support-claims") if row[name] else ""}
                for name, label in metric_labels.items()
            }
        return metadata | page | {"metric_labels": metric_labels.values()}

    return register_page(request, "commerce/claim_report.html", load_rows)


@never_cache
@login_required
@require_http_methods(["GET"])
def assortment(request):
    def load_rows():
        metadata, rows = reporting.assortment(request.user, request.GET)
        filters = metadata["period"] | {name: metadata[name] for name in ("status", "ranking", "category")}
        items = listing(request, rows, lambda row: row | {"line_value_som": Decimal(row["line_value_minor"]) / 100})
        return metadata | items | {
            "channels": (("all", "Все"), ("b2c", "Розница"), ("b2b", "Опт")),
            "statuses": [("all", "Все"), *reporting.STATUS_LABELS.items()],
            "rankings": reporting.ASSORTMENT_RANKINGS.items(), "export_query": urlencode(filters),
        }

    return register_page(request, "commerce/assortment.html", load_rows)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def clients(request):
    error, status = "", 200
    selected = None
    companies, individuals, managers = [], [], []
    query = request.GET.get("q", "").strip()[:100]
    filters = {"q": query} if query else {}
    for key in ("companies_page", "customers_page"):
        value = request.GET.get(key, "")
        if value.isascii() and value.isdecimal() and len(value) <= 9 and int(value) > 0:
            filters[key] = value
    list_query = urlencode(filters)
    pager = {}
    url = reverse("crm_office")
    try:
        rows = crm.companies(request.user)
        if request.method == "POST":
            data = request.POST.dict()
            cid = identity(data.get("company"))
            if data.get("action") == "note":
                crm.note(request.user, cid, data)
                return redirect(f"{url}?{urlencode(filters | {'company': str(cid)})}")
            if data.get("action") == "save_terms":
                try:
                    data["version"] = int(data.get("version", ""))
                except ValueError:
                    raise bad_input("version") from None
                crm.save_terms(request.user, cid, data)
                return redirect(f"{url}?{urlencode(filters | {'company': str(cid)})}#company-terms")
            if data.get("action") != "transfer":
                raise bad_input("action")
            try:
                data["version"] = int(data.get("version", ""))
                data["manager_id"] = int(data.get("manager_id", ""))
            except ValueError:
                raise bad_input("manager_id") from None
            crm.transfer(request.user, cid, data)
            return redirect(f"{url}?{list_query}" if list_query else url)
        if company_id := request.GET.get("company"):
            selected = crm.company_detail(request.user, identity(company_id))
        customers = crm.customers(request.user)
        if query:
            rows = rows.filter(Q(name__icontains=query) | Q(tax_id__icontains=query) | Q(phone__contains=query))
            customers = customers.filter(Q(customer_profile__name__icontains=query) | Q(username__icontains=query))
        company_page = Paginator(rows, 60).get_page(filters.get("companies_page"))
        customer_page = Paginator(customers, 60).get_page(filters.get("customers_page"))
        for key, page in (("companies", company_page), ("customers", customer_page)):
            page_param = f"{key}_page"
            pager[key] = {
                "page": page,
                "previous": urlencode(filters | {page_param: page.previous_page_number()}) if page.has_previous() else "",
                "next": urlencode(filters | {page_param: page.next_page_number()}) if page.has_next() else "",
            }
        companies = company_page.object_list
        individuals = [crm.customer_view(row) for row in customer_page]
        if selected and staff_role(request.user) == "manager":
            managers = get_user_model().objects.filter(
                is_active=True, staff_profile__role="manager",
            ).order_by("username")
    except Problem as problem:
        error, status = str(problem), problem.status
    return render(request, "commerce/crm.html", {
        "error": error, "selected": selected, "companies": companies, "individuals": individuals,
        "query": query, "managers": managers, "can_edit": staff_role(request.user) == "manager",
        "pager": pager, "list_query": list_query,
    }, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def settings_page(request):
    sections = ("commerce.manage_nikita", "commerce.manage_delivery_zones", "commerce.publish_contentpage")
    if (request.method == "GET" and not request.user.has_perm("commerce.manage_publicsettings")
            and any(request.user.has_perm(permission) for permission in sections)):
        return render(request, "commerce/settings_office.html")
    rows, options = [], {}
    version = 1
    error, status = "", 200
    try:
        history = site_options.history(request.user)
        if request.method == "POST":
            data = request.POST.dict()
            try:
                data["version"] = int(data.get("version", ""))
                if data.get("action") == "restore":
                    data["target_version"] = int(data.get("target_version", ""))
            except ValueError:
                raise bad_input("version") from None
            if data.get("action") not in {"restore", "change"}:
                raise bad_input("action")
            data["changes"] = {field: request.POST.get(field, "") for field in site_options.DEFAULTS}
            site_options.change(request.user, data, restore=data["action"] == "restore")
            return redirect("settings_office")
        current = PublicSettings.objects.filter(pk=1).first()
        version = current.version if current else 1
        options = current.values if current else site_options.DEFAULTS
        rows = [site_options.revision_view(row) for row in history[:50]]
    except Problem as problem:
        error, status = str(problem), problem.status
    return render(request, "commerce/settings_office.html", {
        "error": error, "options": options, "history": rows, "version": version,
    }, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def bulk_transfer(request):
    rows, employees, preview, result = [], [], None, None
    key = uuid.uuid4().hex
    error, status = "", 200
    try:
        records = bulk_crm.require_preview_access(request.user)
        if request.method == "POST":
            action = request.POST.get("action")
            if action == "preview":
                try:
                    manager_id = int(request.POST.get("manager_id", ""))
                except ValueError:
                    raise bad_input("manager_id") from None
                preview = bulk_crm.preview(request.user, {
                    "company_ids": request.POST.getlist("company_ids"), "manager_id": manager_id,
                })
            elif action == "execute":
                key = request.POST.get("key", "")
                result = bulk_crm.execute(request.user, request.POST, key)
            else:
                raise bad_input("action")
        rows = records[:100]
        employees = get_user_model().objects.filter(is_active=True, staff_profile__role="manager").order_by("username")
    except Problem as failure:
        error, status = str(failure), failure.status
    return render(request, "commerce/bulk_transfer.html", {
        "rows": rows, "employees": employees, "preview": preview, "result": result,
        "error": error, "key": key, "can_view": status != 403,
    }, status=status)
