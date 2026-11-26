from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Prefetch
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import claim_photos, claims, exchange, operations
from .access import staff_role
from .contracts import Problem, bad_input, identity, missing
from .models import Audit
from .fulfillment import require_role
from .redelivery import REDISPATCH_DECISION, may_release


def submission(request):
    data = request.POST.dict()
    row_id = identity(data.get("id"))
    try:
        data["version"] = int(data.get("version", ""))
    except ValueError:
        raise bad_input("version") from None
    return row_id, data


def submit_return(request, rows, role):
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
    operations.receive_return(request.user, row_id, data)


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
    if request.method == "POST":
        try:
            submit_return(request, rows, role)
            return redirect("return_office")
        except Problem as problem:
            error, status = str(problem), problem.status
    history = Audit.objects.filter(action__in=("warehouse_receive", "warehouse_quality"))
    history = history.select_related("actor").order_by("happened_at", "pk")
    tasks = list(rows.prefetch_related("identified_entries__identified_by", "identified_entries__registered_by",
                                      Prefetch("delivery__audit_set", queryset=history,
                                               to_attr="return_history"))[:60])
    unidentified = Paginator(operations.unidentified_returns(request.user), 30).get_page(request.GET.get("queue"))
    for task in tasks:
        task.expected = sorted(task.expected_lines.items())
        task.decision_label = operations.RETURN_DECISIONS.get(task.decision, task.decision)
        task.received = [(sku, qty, operations.RETURN_CONDITIONS.get((task.conditions or {}).get(sku, "unknown")))
                         for sku, qty in sorted(task.actual_lines.items())]
        task.decisions = {key: label for key, label in operations.RETURN_DECISIONS.items()
                          if key != REDISPATCH_DECISION or may_release(task)}
        for event in task.delivery.return_history:
            event.label = ("Принят на склад" if event.action == "warehouse_receive" else
                           operations.RETURN_DECISIONS.get(event.current, event.current))
    return render(request, "commerce/returns.html", {
        "error": error, "tasks": tasks, "role": role, "unidentified": unidentified,
        "conditions": operations.RETURN_CONDITIONS,
    }, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def support(request):
    claim_rows, cancellation_rows = [], []
    error, status = "", 200
    try:
        require_role(request.user, "manager")
        if request.method == "POST":
            row_id, data = submission(request)
            flow = data.get("flow")
            if flow == "claim":
                claims.decide_claim(request.user, row_id, data)
            elif flow == "cancellation":
                operations.decide_cancellation(request.user, row_id, data)
            else:
                raise bad_input("flow")
            return redirect("support_office")
        claim_rows = list(claim_photos.with_photos(claims.visible_claims(request.user), request.user)[:60])
        cancellation_rows = list(operations.support_cancellations(request.user)[:60])
        for row in cancellation_rows:
            task = getattr(row.order, "picking", None)
            row.can_confirm_external = (row.status == "external_pending" and row.assigned_stop
                                        and task is not None and task.status == "pending"
                                        and operations.externally_cancellable(row.order))
    except Problem as problem:
        error, status = str(problem), problem.status
    return render(request, "commerce/support.html", {
        "error": error, "claims": claim_rows, "cancellations": cancellation_rows,
    }, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def exchange_queue(request):
    rows, error, status = [], "", 200
    state = request.GET.get("state", "")
    try:
        events = exchange.operator_queue(request.user, state)
        if request.method == "POST":
            event_id, fields = submission(request)
            exchange.retry(request.user, event_id, fields)
            return redirect("exchange_office")
        rows = [exchange.queue_view(event) for event in events[:100]]
    except Problem as problem:
        error, status = str(problem), problem.status
    return render(request, "commerce/exchange_queue.html", {
        "rows": rows, "error": error, "state": state, "states": sorted(exchange.QUEUE_STATES),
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
