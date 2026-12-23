import re

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import dispatch, dispatch_history, expediter_reports, fulfillment
from .access import staff_role
from .api import listing
from .contracts import Problem, bad_input, identity, missing, text_field
from .models import DeliveryPlan, Order, Picking
from .operations_web import submission
from .registry_web import register_page, status_metrics


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def plans(request):
    rows, selected, employees, candidates, history = [], None, [], [], None
    replacements = []
    draft, create_draft = {}, {}
    error, status = "", 200
    read_only = staff_role(request.user) == "director"
    try:
        if read_only and request.method == "GET":
            plan_id = request.GET.get("plan")
            if not plan_id:
                return redirect("director_overview", section="routes")
            plan = DeliveryPlan.objects.filter(pk=identity(plan_id)).first()
            if plan is None:
                raise missing()
            return render(request, "commerce/dispatch_plans.html", {
                "selected": dispatch.plan_view(plan), "can_view": True, "read_only": True,
                "history": dispatch_history.timeline(request.user, plan.pk, request.GET.get("history_page")),
            })
        fulfillment.require_role(request.user, "logist")
        plan_id = request.GET.get("plan")
        if request.method == "POST":
            data = request.POST.dict()
            action = data.get("action")
            data["order_ids"] = [value for value in re.split(r"[,\s]+", data.get("sequence", "").strip()) if value]
            target_id = None
            try:
                try:
                    for field in ("version", "assignee_id", "capacity"):
                        if data.get(field):
                            data[field] = int(data[field])
                except ValueError:
                    raise bad_input(field) from None
                if action == "create":
                    result, _ = dispatch.create(request.user, data)
                elif action in {"reorder", "reassign"}:
                    target_id = identity(data.get("plan_id"))
                    result = dispatch.change(request.user, target_id, data, reassign=action == "reassign")
                else:
                    raise bad_input("action")
            except Problem as problem:
                error, status = str(problem), problem.status
                fields = problem.details.get("field_errors", {})
                if action == "create" and status in (400, 409):
                    create_draft = request.POST.dict()
                    if "capacity" in fields:
                        error = "Укажите допустимое число остановок от 1 до 100."
                elif target_id is not None and status == 400:
                    plan_id = str(target_id)
                    if "reason" in fields:
                        error = "Укажите причину изменения маршрута (до 400 символов)."
                    elif "order_ids" in fields:
                        error = "Укажите все остановки маршрута по одному разу."
                    draft = {"action": action, "reason": data.get("reason", ""),
                             "sequence": data.get("sequence", ""), "assignee_id": data.get("assignee_id")}
                else:
                    raise
            if not draft and not create_draft:
                return redirect(reverse("delivery_plan_office") + "?plan=" + result["id"])
        rows = dispatch.visible_plans(request.user).select_related("assignee")[:60]
        if plan_id:
            plan_id = identity(plan_id)
            selected = dispatch.plan_detail(request.user, plan_id)
            if draft and selected["version"] != data.get("version"):
                draft = {}
                error, status = "Маршрут изменился. Проверьте актуальные остановки и повторите действие.", 409
            replacements = (fulfillment.delivery_assignees(wholesale=selected["channel"] == "b2b")
                            .exclude(pk=selected["assignee_id"]).select_related("staff_profile").order_by("username"))
            if selected["channel"] == "b2b":
                selected["report"] = expediter_reports.report(request.user, plan_id)
            history = dispatch_history.timeline(request.user, plan_id, request.GET.get("history_page"))
            selected["sequence"] = "\n".join(row["order_id"] for row in selected["stops"])
        candidates = Order.objects.filter(status="confirmed", delivery_attempts__isnull=True).order_by("-created_at", "pk")[:60]
        employees = get_user_model().objects.filter(
            is_active=True, staff_profile__role__in=["courier", "expediter"],
        ).select_related("staff_profile").order_by("username")
    except Problem as problem:
        error, status = str(problem), problem.status
    return render(request, "commerce/dispatch_plans.html", {
        "rows": rows, "selected": selected, "employees": employees, "candidates": candidates, "error": error,
        "can_view": status != 403, "today": timezone.localdate().isoformat(), "history": history,
        "replacements": replacements, "read_only": read_only, "draft": draft, "create_draft": create_draft,
    }, status=status)


def submitted_lots(raw):
    lots = []
    for line in text_field({"lots": raw}, "lots", 8192, required=False).splitlines():
        if not line.strip():
            continue
        code, separator, details = line.rpartition(":")
        quantity, expiration_separator, expiration = details.partition("|")
        quantity = quantity.strip()
        if not separator or not quantity.isascii() or not quantity.isdigit():
            raise Problem("invalid_input", "Укажите каждую партию в формате «номер: количество» или «номер: количество | ГГГГ-ММ-ДД».",
                          field_errors={"lots": "invalid"})
        try:
            lot = {"code": code, "quantity": int(quantity)}
        except ValueError:
            raise bad_input("lots") from None
        if expiration_separator:
            lot["expires_on"] = expiration.strip()
        lots.append(lot)
    return lots


def restored_picking_form(values, task, role):
    form = {"reason": values.get("reason", "")}
    if role == "quality":
        return {**form, "decision": values.get("decision"), "temperature": values.get("temperature_c", ""),
                "checked_quality": {field for field in fulfillment.QUALITY_CHECKS if values.get(field) == "on"}}

    skus = values.getlist("sku")
    quantities = dict(zip(skus, values.getlist("quantity")))
    lots = dict(zip(skus, values.getlist("lot_details")))
    for item in task.items:
        item.submitted_quantity = quantities.get(item.sku, "")
        item.submitted_lots = lots.get(item.sku, "")
    return {**form, "packaging_yes": {field for field in fulfillment.PACKAGING_CHECKS if values.get(field) == "yes"},
            "packaging_no": {field for field in fulfillment.PACKAGING_CHECKS if values.get(field) == "no"}}


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def picking(request):
    actor = request.user
    role = staff_role(actor)
    dispatcher = role == "warehouse" and actor.has_perm("commerce.dispatch_picking")
    template = "commerce/dispatch_picking.html"

    def load_rows(order_id=None):
        fulfillment.require_role(actor, "warehouse", "quality", "director")
        statuses = fulfillment.PICKING_LABELS
        if role == "quality":
            statuses = {"quality_pending": statuses["quality_pending"]}
            rows = Picking.objects.filter(status="quality_pending")
        elif role == "director":
            rows = Picking.objects.all()
        elif dispatcher:
            rows = Picking.objects.exclude(status="cancelled")
        else:
            rows = fulfillment.visible_picking(actor)

        channel, status = (request.GET.get(key, "") for key in ("channel", "status"))
        if channel:
            if channel not in ("b2c", "b2b"):
                raise bad_input("channel")
            rows = rows.filter(order__site_id__isnull=channel == "b2c")
        if status and status not in statuses:
            raise bad_input("status")

        zone = text_field(request.GET, "zone", Picking._meta.get_field("warehouse").max_length, required=False)
        zones = rows.exclude(warehouse="").order_by("warehouse").values_list("warehouse", flat=True).distinct()
        if zone:
            rows = rows.filter(warehouse=zone)
        rows = fulfillment.filter_picking_priority(rows, request.GET.get("priority"))
        metrics = status_metrics(request.GET, rows, statuses)
        if status:
            rows = rows.filter(status=status)
        rows = fulfillment.order_picking_queue(rows.select_related("order__site", "assignee"))
        page = listing(request, rows, lambda row: row)
        if selected_id := order_id or request.GET.get("task"):
            selected = rows.filter(order_id=identity(selected_id)).first()
            if selected is None:
                raise missing()
        else:
            selected = next(iter(page["items"]), None)
        if selected:
            selected.items = selected.order.lines.order_by("sku")
            selected.label = statuses[selected.status]
            selected.check_history = list(selected.checks.select_related("audit__actor").order_by("-pk")[:10])
            for entry in selected.check_history:
                entry.check_items = [(fulfillment.QUALITY_CHECKS[field], passed) for field, passed in entry.checks.items()]
        filters = request.GET.copy()
        filters.pop("task", None)
        for task in page["items"]:
            filters["task"] = str(task.order_id)
            task.query = filters.urlencode()
            task.label = statuses[task.status]
        employees = []
        if dispatcher:
            employees = get_user_model().objects.filter(is_active=True, staff_profile__role="warehouse").order_by("username")
        return {**page, "selected": selected, "statuses": statuses, "metrics": metrics, "role": role,
                "employees": employees, "dispatcher": dispatcher, "can_work": role == "warehouse",
                "priorities": Picking.Priority.choices, "zones": zones, "selected_zone": zone,
                "packaging_checks": fulfillment.PACKAGING_CHECKS, "quality_checks": fulfillment.QUALITY_CHECKS}

    if request.method == "POST":
        order_id, data = None, {}
        try:
            fulfillment.require_role(actor, "warehouse", "quality")
            order_id, data = submission(request)
            if data.get("action") == "assign":
                try:
                    data["assignee_id"] = int(data.get("assignee_id", actor.pk))
                except ValueError:
                    raise bad_input("assignee_id") from None
                data["quality_required"] = request.POST.get("quality_required") == "on"
                if dispatcher and "due_at" in data:
                    try:
                        due_at = forms.DateTimeField(required=False).clean(data["due_at"])
                        data["due_at"] = due_at.isoformat() if due_at else None
                    except (forms.ValidationError, OverflowError):
                        raise bad_input("due_at") from None
                fulfillment.assign_picking(actor, order_id, data)
            elif role == "quality":
                data["inspection"] = {field: request.POST.get(field) == "on" for field in fulfillment.QUALITY_CHECKS}
                fulfillment.inspect_picking(actor, order_id, data)
            else:
                if data.get("action") == "submit":
                    try:
                        data["actual_lines"] = [
                            {"sku": sku, "quantity": int(qty)} for sku, qty in zip(
                                request.POST.getlist("sku"), request.POST.getlist("quantity"), strict=True)
                        ]
                    except ValueError:
                        raise bad_input("actual_lines") from None
                    if "lot_details" in request.POST:
                        lots = request.POST.getlist("lot_details")
                        if len(lots) != len(data["actual_lines"]):
                            raise bad_input("lots")
                        for row, raw in zip(data["actual_lines"], lots, strict=True):
                            row["lots"] = submitted_lots(raw)
                    choices = {"yes": True, "no": False}
                    data["packaging"] = {field: choices.get(data.get(field)) for field in fulfillment.PACKAGING_CHECKS}
                fulfillment.picking_action(actor, order_id, data)
        except Problem as problem:
            context = {"error": str(problem), "role": role}
            action = data.get("action")
            editable = (role, action) in {("warehouse", "submit"), ("quality", "inspect")}
            if problem.status == 400 and order_id and editable:
                try:
                    rows = load_rows(order_id)
                except Problem:
                    pass
                else:
                    selected = rows["selected"]
                    if selected.version == data["version"]:
                        context.update(rows)
                        context.update(restored_picking_form(request.POST, selected, role))
            return render(request, template, context, status=problem.status)
        filters = request.GET.copy()
        for key in ("task", "offset"):
            filters.pop(key, None)
        query = filters.urlencode()
        return redirect(reverse("picking_office") + ("?" + query if query else ""))

    return register_page(request, template, load_rows, transient=("task",))
