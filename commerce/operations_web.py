from collections import defaultdict
from urllib.parse import urlencode
from uuid import UUID, uuid4

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Exists, F, OuterRef, Prefetch, Q, Subquery
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import claim_photos, claims, cold_chain, delivery_review, exchange, office_documents, operations, partner_finance, reporting
from .access import staff_role
from .contracts import Problem, bad_input, identity, missing, natural
from .models import Audit, Claim, ClaimAssignment, ClaimCause, ClaimLot, ClaimRepeatLink
from .fulfillment import require_role
from .redelivery import REDISPATCH_DECISION, may_release
from .sales import office_orders


def submission(request):
    data = request.POST.dict()
    row_id = identity(data.get("id"))
    try:
        data["version"] = int(data.get("version", ""))
    except ValueError:
        raise bad_input("version") from None
    return row_id, data


def submit_return(request, rows, role):
    require_role(request.user, "warehouse", "quality")
    flow = request.POST.get("flow")
    if flow == "register_unidentified":
        require_role(request.user, "warehouse")
        data = request.POST.dict()
        try:
            data["quantity"] = int(data.get("quantity", ""))
        except ValueError:
            raise bad_input("quantity") from None
        operations.register_unidentified_return(request.user, data)
        return
    if flow == "identify_return":
        operations.identify_return(request.user, request.POST)
        return
    row_id, data = submission(request)
    if role == "quality":
        operations.assess_return(request.user, row_id, data)
        return
    row = rows.filter(pk=row_id).first()
    if row is None:
        raise missing()
    try:
        quantities = list(map(int, request.POST.getlist("quantity")))
        conditions = request.POST.getlist("condition")
        data["actual_lines"] = [{"sku": sku, "quantity": qty, "condition": condition}
                                for sku, qty, condition in zip(sorted(row.expected_lines), quantities, conditions,
                                                               strict=True)]
    except ValueError:
        raise bad_input("actual_lines") from None
    minutes = data.get("minutes_outside_storage", "").strip()
    try:
        data["minutes_outside_storage"] = int(minutes) if minutes else None
    except ValueError:
        raise bad_input("minutes_outside_storage") from None
    operations.receive_return(request.user, row_id, data)


RETURN_STATUSES = {
    "expected": "Ожидаются", "received": "Приняты на склад", "assessed": "Оценка качества проведена",
}


def filter_returns(rows, query, state):
    if state:
        rows = rows.filter(status=state)
    if query:
        try:
            reference = UUID(query)
        except ValueError:
            return rows.none()
        rows = rows.filter(Q(delivery_id=reference) | Q(delivery__order_id=reference))
    return rows


def return_documents(tasks, can_view_finance):
    order_ids = {task.delivery.order_id for task in tasks if task.delivery.order.site_id}
    revisions = (delivery_review.revisions()
                 .filter(document__order_id__in=order_ids, document__site_id=F("document__order__site_id"))
                 .select_related("document").defer("payload").order_by("kind", "number", "document_id"))
    if not can_view_finance:
        revisions = revisions.filter(kind="waybill")
    documents = defaultdict(list)
    for revision in revisions:
        documents[revision.document.order_id].append(partner_finance.document_metadata(revision))
    return documents


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def returns(request):
    error, status = "", 200
    role = staff_role(request.user)
    try:
        rows = operations.return_tasks(request.user)
    except Problem as problem:
        return render(request, "commerce/returns.html", {"error": str(problem)}, status=problem.status)
    return_filters = list_filters(request.GET, "return", RETURN_STATUSES)
    return_query = return_filters.get("return_q", "")
    return_status = return_filters.get("return_status", "")
    pages = page_parameters(request.GET, "returns_page", "queue")
    filters = return_filters | pages
    if request.method == "POST":
        try:
            submit_return(request, rows, role)
            if filters:
                anchor = ("unknown-returns" if request.POST.get("flow") in ("register_unidentified", "identify_return")
                          else "warehouse-returns")
                return redirect(f"{reverse('return_office')}?{urlencode(filters)}#{anchor}")
            return redirect("return_office")
        except Problem as problem:
            error, status = str(problem), problem.status
    history = Audit.objects.filter(action__in=("warehouse_receive", "warehouse_quality"))
    history = history.select_related("actor", "return_measurement").order_by("happened_at", "pk")
    origin = Audit.objects.filter(delivery_id=OuterRef("delivery_id"), action__in=("delivery_partial", "delivery_fail"))
    origin = origin.order_by("happened_at", "pk")
    listing = (filter_returns(rows, return_query, return_status)
               .select_related("delivery__order__site__company", "delivery__order__user__customer_profile",
                               "delivery__assignee__staff_profile")
               .annotate(origin_actor=Subquery(origin.values("actor__username")[:1]),
                         origin_reason=Subquery(origin.values("reason")[:1]))
               .prefetch_related(
                   "identified_entries__identified_by", "identified_entries__registered_by",
                   Prefetch("delivery__audit_set", queryset=history, to_attr="return_history"),
               ))
    tasks = Paginator(listing, 60).get_page(pages.get("returns_page"))
    unidentified = Paginator(operations.unidentified_returns(request.user), 30).get_page(pages.get("queue"))
    prev_return, next_return = page_links(tasks, "returns_page", filters)
    prev_unknown, next_unknown = page_links(unidentified, "queue", filters)
    can_view_finance = office_documents.can_view_documents(request.user)
    documents = return_documents(tasks, can_view_finance)
    for task in tasks:
        task.documents = documents.get(task.delivery.order_id, ())
        task.expected = sorted(task.expected_lines.items())
        task.decision_label = operations.RETURN_DECISIONS.get(task.decision, task.decision)
        if task.status != "expected":
            conditions = task.conditions or {}
            task.receipt_lines = [
                (sku, expected, received, outstanding,
                 operations.RETURN_CONDITIONS.get(conditions.get(sku), operations.RETURN_CONDITIONS["unknown"])
                 if received else "—")
                for sku, expected, received, outstanding in task.quantities()
            ]
            if not any(task.actual_lines.values()):
                task.receipt_label = "Товар на склад не поступил"
            elif any(outstanding for _, _, _, outstanding, _ in task.receipt_lines):
                task.receipt_label = "Возврат принят частично"
            else:
                task.receipt_label = "Принят на склад"
        task.decisions = {key: label for key, label in operations.RETURN_DECISIONS.items()
                          if key != REDISPATCH_DECISION or may_release(task)}
        for event in task.delivery.return_history:
            event.label = ("Приёмка зафиксирована" if event.action == "warehouse_receive" else
                           operations.RETURN_DECISIONS.get(event.current, event.current))
    return render(request, "commerce/returns.html", {
        "error": error, "tasks": tasks, "role": role, "unidentified": unidentified, "can_view_finance": can_view_finance,
        "registration_id": uuid4() if role == "warehouse" else None,
        "conditions": operations.RETURN_CONDITIONS, "return_statuses": RETURN_STATUSES,
        "return_q": return_query, "return_status": return_status, "unknown_page": pages.get("queue"),
        "prev_return_query": prev_return, "next_return_query": next_return,
        "prev_unknown_query": prev_unknown, "next_unknown_query": next_unknown,
    }, status=status)


CLAIM_STATUSES = {
    "open": "Новые", "reviewing": "На рассмотрении", "accepted": "Одобренные", "rejected": "Отклонённые",
}

CLAIM_ASSIGNEES = {"mine": "Мои", "unassigned": "Без ответственного"}
CLAIM_DEADLINES = {"overdue": "Просроченные", "today": "На сегодня", "unset": "Без срока"}


CANCELLATION_STATUSES = {
    "pending_review": "На рассмотрении", "external_pending": "На сверке исполнения",
    "rejected": "Отклонённые", "cancelled": "Отменённые",
}


def order_search(query, relation):
    matches = Q(**{f"{relation}__site__name__icontains": query}) | Q(
        **{f"{relation}__site__company__name__icontains": query},
    )
    try:
        order_id = UUID(query)
    except ValueError:
        return matches
    return matches | Q(**{f"{relation}_id": order_id})


def support_claims(user, rows, filters, today):
    rows = rows.order_by("-created_at", "pk")
    if state := filters.get("claim_status"):
        rows = rows.filter(status=state)
    if query := filters.get("claim_q"):
        matches = (Q(line__sku__icontains=query) | Q(line__name__icontains=query)
                   | Q(reason__icontains=query) | order_search(query, "line__order"))
        try:
            matches |= Q(pk=UUID(query))
        except ValueError:
            pass
        rows = rows.filter(matches)
    assignee = filters.get("claim_assignee")
    if assignee == "mine":
        rows = rows.filter(assigned_to=user)
    elif assignee == "unassigned":
        rows = rows.filter(assigned_to__isnull=True)
    deadlines = {"overdue": Q(due_on__lt=today), "today": Q(due_on=today), "unset": Q(due_on__isnull=True)}
    if due := filters.get("claim_due"):
        rows = rows.filter(deadlines[due], status__in=claims.ACTIVE_CLAIM_STATUSES)
    history = ClaimAssignment.objects.select_related("actor", "assignee")
    rows = rows.select_related("line__order__site__company", "assigned_to", "repeat_link__actor").annotate(
        has_original=Exists(claims.eligible_originals(OuterRef("line_id"), OuterRef("user_id"), OuterRef("created_at"))),
    )
    if staff_role(user) == "manager":
        rows = claim_photos.with_photos(rows, user)
    return rows.prefetch_related(
        Prefetch("assignments", queryset=history),
        Prefetch("repeat_links", queryset=ClaimRepeatLink.objects.all()),
        Prefetch("lot_links", queryset=ClaimLot.objects.select_related("handoff__delivery")),
    )


def cancellation_queue(user, query, state):
    rows = operations.support_cancellations(user)
    if state:
        rows = rows.filter(status=state)
    if query:
        rows = rows.filter(Q(reason__icontains=query) | order_search(query, "order"))
    return rows


def list_filters(params, prefix, statuses):
    query = params.get(f"{prefix}_q", "").strip()[:160]
    state = params.get(f"{prefix}_status", "")
    return {key: value for key, value in ((f"{prefix}_q", query), (f"{prefix}_status", state if state in statuses else ""))
            if value}


def page_parameters(params, *keys):
    pages = {}
    for key in keys:
        value = params.get(key, "")
        if value.isascii() and value.isdecimal() and len(value) <= 9 and int(value) > 0:
            pages[key] = value
    return pages


def page_links(page, page_key, filters):
    previous = urlencode(filters | {page_key: page.previous_page_number()}) if page.has_previous() else ""
    following = urlencode(filters | {page_key: page.next_page_number()}) if page.has_next() else ""
    return previous, following


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def support(request):
    can_manage = staff_role(request.user) == "manager"
    try:
        if request.method == "POST":
            require_role(request.user, "manager")
        else:
            require_role(request.user, "manager", "director")
    except Problem as problem:
        return render(request, "commerce/support.html", {"error": str(problem)}, status=problem.status)

    claim_filters = list_filters(request.GET, "claim", CLAIM_STATUSES)
    for key, options in (("claim_assignee", CLAIM_ASSIGNEES), ("claim_due", CLAIM_DEADLINES)):
        value = request.GET.get(key)
        if value in options:
            claim_filters[key] = value
    selection = {name: request.GET[f"report_{name}"] for name in reporting.CLAIM_REPORT_SELECTION_FIELDS
                 if f"report_{name}" in request.GET}
    claim_rows = Claim.objects.filter(line__order__in=office_orders(request.user))
    if selection:
        try:
            claim_rows = reporting.filter_claim_report_selection(claim_rows, selection)
        except Problem as problem:
            return render(request, "commerce/support.html", {"error": str(problem)}, status=problem.status)
        claim_filters |= {f"report_{name}": value for name, value in selection.items()}
    cancel_filters = list_filters(request.GET, "cancel", CANCELLATION_STATUSES)
    claim_query, claim_status = claim_filters.get("claim_q", ""), claim_filters.get("claim_status", "")
    cancel_query, cancel_status = cancel_filters.get("cancel_q", ""), cancel_filters.get("cancel_status", "")
    filters = claim_filters | cancel_filters
    page_params = page_parameters(request.GET, "claims_page", "cancellations_page")
    filters |= page_params
    error, status = "", 200
    if request.method == "POST":
        try:
            flow = request.POST.get("flow")
            if flow == "claim_notification_read":
                try:
                    event_id = int(request.POST.get("event_id", ""))
                except ValueError:
                    raise bad_input("event_id") from None
                operations.mark_notification(
                    request.user, natural({"event_id": event_id}, "event_id", maximum=2**63 - 1),
                )
                anchor = "support-notifications"
            elif flow == "claim_link_original":
                row_id, data = submission(request)
                claims.link_original(request.user, row_id, data)
                anchor = "support-claims"
            elif flow == "claim_lots":
                row_id, data = submission(request)
                data["lot_codes"] = request.POST.getlist("lot_codes")
                claims.set_claim_lots(request.user, row_id, data)
                anchor = "support-claims"
            elif flow == "claim_assignment":
                row_id, data = submission(request)
                try:
                    data["assignee_id"] = int(data.get("assignee_id", ""))
                except ValueError:
                    raise bad_input("assignee_id") from None
                claims.assign_claim(request.user, row_id, data)
                anchor = "support-claims"
            elif flow == "claim":
                row_id, data = submission(request)
                claims.decide_claim(request.user, row_id, data)
                anchor = "support-claims"
            elif flow == "cancellation":
                row_id, data = submission(request)
                operations.decide_cancellation(request.user, row_id, data)
                anchor = "support-cancellations"
            else:
                raise bad_input("flow")
            if filters:
                return redirect(f"{reverse('support_office')}?{urlencode(filters)}#{anchor}")
            return redirect("support_office")
        except Problem as problem:
            error, status = str(problem), problem.status

    today = timezone.localdate(timezone=timezone.get_default_timezone())
    claims_page = Paginator(support_claims(request.user, claim_rows, claim_filters, today), 60).get_page(
        page_params.get("claims_page"),
    )
    cancellations_page = Paginator(cancellation_queue(request.user, cancel_query, cancel_status), 60).get_page(
        page_params.get("cancellations_page"),
    )
    managers = list(claims.active_managers()) if can_manage else []
    handoffs = {
        row.delivery.order_id: row.lots for row in claims.delivered_handoffs(
            {claim.line.order_id for claim in claims_page},
        ).select_related("delivery")
    } if can_manage else {}
    attempts = claims.delivery_attempts_for_claims(claims_page)
    histories = cold_chain.history_for_orders({row.line.order_id for row in claims_page if row.pk in attempts})
    for row in claims_page:
        row.delivery_attempt = attempts.get(row.pk)
        order_history = histories.get(row.line.order_id, [])
        row.has_cold_chain_history = bool(order_history)
        row.cold_chain_events = next((group["events"] for group in order_history
                                      if group["attempt"] == row.delivery_attempt), [])
        row.lot_choices = handoffs.get(row.line.order_id, {}).get(row.line.sku, [])
        row.linked_lot_codes = sorted(link.code for link in row.lot_links.all())
        if can_manage and row.has_original and str(row.pk) == claim_query and not hasattr(row, "repeat_link"):
            row.original_choices = claims.eligible_originals(row.line_id, row.user_id, row.created_at)
        manager_id = claims.company_manager_id(row.line.order)
        row.eligible_managers = [manager for manager in managers if manager_id is None or manager.pk == manager_id]
        row.can_decide = can_manage and row.assigned_to_id in (None, request.user.pk)
        row.active_claim = row.status in claims.ACTIVE_CLAIM_STATUSES
        if row.active_claim and row.due_on is not None:
            row.overdue = row.due_on < today
            row.due_today = row.due_on == today
    prev_claim, next_claim = page_links(claims_page, "claims_page", filters)
    prev_cancel, next_cancel = page_links(cancellations_page, "cancellations_page", filters)
    for row in cancellations_page:
        task = getattr(row.order, "picking", None)
        row.can_confirm_external = (can_manage and row.status == "external_pending" and row.assigned_stop
                                    and task is not None and task.status == "pending"
                                    and operations.externally_cancellable(row.order))
    claim_context = claim_filters | {key: value for key, value in page_params.items() if key == "claims_page"}
    cancel_context = cancel_filters | {key: value for key, value in page_params.items() if key == "cancellations_page"}
    return render(request, "commerce/support.html", {
        "error": error, "claims": claims_page, "cancellations": cancellations_page, "can_manage": can_manage,
        "claim_notices": [operations.notification_view(event) | {"created_at": event.happened_at}
                          for event in operations.notifications(request.user).filter(already_read=False)[:30]]
        if can_manage else [],
        "claim_query": claim_query, "claim_status": claim_status, "claim_statuses": CLAIM_STATUSES,
        "claim_causes": ClaimCause.choices,
        "claim_assignees": CLAIM_ASSIGNEES, "claim_deadlines": CLAIM_DEADLINES,
        "cancel_query": cancel_query, "cancel_status": cancel_status, "cancel_statuses": CANCELLATION_STATUSES,
        "prev_claim_query": prev_claim, "next_claim_query": next_claim,
        "prev_cancel_query": prev_cancel, "next_cancel_query": next_cancel,
        "claim_context": claim_context, "cancel_context": cancel_context,
        "report_filters": {key: value for key, value in claim_filters.items() if key.startswith("report_")},
        "report_group_label": reporting.CLAIM_REPORT_GROUPS.get(selection.get("group")),
        "report_metric_label": reporting.CLAIM_REPORT_METRICS.get(selection.get("metric"), ("",))[0],
        "report_url": reverse("claim_report_office", query={key: value for key, value in selection.items()
                                                           if key not in {"key", "sku", "metric"}}),
        "claim_context_query": urlencode(claim_context), "cancel_context_query": urlencode(cancel_context),
    }, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def exchange_queue(request):
    state = request.GET.get("state", "")
    query = request.GET.get("q", "").strip()[:160]
    try:
        events = exchange.operator_queue(request.user, state)
    except Problem as problem:
        return render(request, "commerce/exchange_queue.html", {"error": str(problem)}, status=problem.status)

    filters = {key: value for key, value in (("state", state), ("q", query)) if value}
    pages = page_parameters(request.GET, "page")
    error, status = "", 200
    if request.method == "POST":
        try:
            event_id, fields = submission(request)
            exchange.retry(request.user, event_id, fields)
            params = urlencode(filters | pages)
            if params:
                return redirect(f"{reverse('exchange_office')}?{params}")
            return redirect("exchange_office")
        except Problem as problem:
            error, status = str(problem), problem.status

    if query:
        matches = Q(error_code__icontains=query) | Q(external_id__icontains=query)
        try:
            reference = UUID(query)
        except ValueError:
            pass
        else:
            matches |= Q(pk=reference) | Q(order_id=reference)
        events = events.filter(matches)
    page = Paginator(events.defer("payload"), 100).get_page(pages.get("page"))
    previous, following = page_links(page, "page", filters)
    rows = []
    for event in page:
        row = exchange.queue_view(event)
        rows.append(row | {
            "state_label": exchange.QUEUE_STATES.get(row["state"], row["state"]),
            "external_id": event.external_id, "acknowledged_at": event.acknowledged_at,
        })
    return render(request, "commerce/exchange_queue.html", {
        "rows": rows, "page": page,
        "error": error, "state": state, "states": exchange.QUEUE_STATES, "query": query,
        "prev_query": previous, "next_query": following,
    }, status=status)


@never_cache
@login_required
@require_http_methods(["GET"])
def exchange_history(request, event_id):
    try:
        context = exchange.order_history(request.user, event_id)
    except Problem as problem:
        return render(request, "commerce/exchange_history.html", {"error": str(problem)}, status=problem.status)
    return render(request, "commerce/exchange_history.html", context)


@never_cache
@login_required
@require_http_methods(["GET"])
def stock_exchange_history(request):
    query = request.GET.get("q", "").strip()[:160]
    try:
        rows = exchange.stock_history(request.user, query)
    except Problem as problem:
        return render(request, "commerce/stock_exchange_history.html", {"error": str(problem)}, status=problem.status)
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    return render(request, "commerce/stock_exchange_history.html", {"page": page, "query": query})


@never_cache
@login_required
@require_http_methods(["GET"])
def stock_exchange_rejections(request):
    query = request.GET.get("q", "").strip()[:160]
    template = "commerce/stock_exchange_rejections.html"
    try:
        rows = exchange.stock_rejections(request.user, query)
    except Problem as problem:
        return render(request, template, {"error": str(problem)}, status=problem.status)
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    return render(request, template, {"page": page, "query": query})
