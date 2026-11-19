import re

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import dispatch, fulfillment
from .access import staff_role
from .contracts import Problem, bad_input, identity
from .models import Order, Picking
from .operations_web import submission


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def plans(request):
    rows, selected, employees, candidates = [], None, [], []
    error, status = "", 200
    try:
        fulfillment.require_role(request.user, "logist")
        plan_id = request.GET.get("plan")
        if request.method == "POST":
            data = request.POST.dict()
            action = data.get("action")
            data["order_ids"] = [value for value in re.split(r"[,\s]+", data.get("sequence", "").strip()) if value]
            try:
                for field in ("version", "assignee_id", "capacity"):
                    if data.get(field):
                        data[field] = int(data[field])
            except ValueError:
                raise bad_input(field) from None
            if action == "create":
                result, _ = dispatch.create(request.user, data)
            elif action in {"reorder", "reassign"}:
                result = dispatch.change(request.user, identity(data.get("plan_id")), data,
                                         reassign=action == "reassign")
            else:
                raise bad_input("action")
            return redirect(reverse("delivery_plan_office") + "?plan=" + result["id"])
        rows = dispatch.visible_plans(request.user).select_related("assignee")[:60]
        if plan_id:
            selected = dispatch.plan_detail(request.user, identity(plan_id))
            selected["sequence"] = "\n".join(row["order_id"] for row in selected["stops"])
        candidates = Order.objects.filter(status="confirmed", delivery_attempts__isnull=True).order_by("-created_at", "pk")[:60]
        employees = get_user_model().objects.filter(
            is_active=True, staff_profile__role__in=["courier", "expediter"],
        ).select_related("staff_profile").order_by("username")
    except Problem as problem:
        error, status = str(problem), problem.status
    return render(request, "commerce/dispatch_plans.html", {
        "rows": rows, "selected": selected, "employees": employees, "candidates": candidates, "error": error,
        "can_view": status != 403, "today": timezone.localdate().isoformat(),
    }, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def picking(request):
    tasks, employees = [], []
    error, status = "", 200
    actor = request.user
    role = staff_role(actor)
    dispatcher = role == "warehouse" and actor.has_perm("commerce.dispatch_picking")
    try:
        fulfillment.require_role(actor, "warehouse", "quality")
        if role == "quality":
            rows = Picking.objects.filter(status="quality_pending")
        elif dispatcher:
            rows = Picking.objects.all()
        else:
            rows = fulfillment.visible_picking(actor)
        if dispatcher:
            employees = get_user_model().objects.filter(is_active=True, staff_profile__role="warehouse").order_by("username")
        if request.method == "POST":
            order_id, data = submission(request)
            if data.get("action") == "assign":
                try:
                    data["assignee_id"] = int(data.get("assignee_id", actor.pk))
                except ValueError:
                    raise bad_input("assignee_id") from None
                data["quality_required"] = request.POST.get("quality_required") == "on"
                fulfillment.assign_picking(actor, order_id, data)
            elif role == "quality":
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
                fulfillment.picking_action(actor, order_id, data)
            return redirect("picking_office")
        tasks = list(rows.select_related("order", "assignee").order_by("order__created_at", "pk")[:60])
        for task in tasks:
            task.items = task.order.lines.order_by("sku")
            task.label = fulfillment.PICKING_LABELS[task.status]
    except Problem as problem:
        error, status = str(problem), problem.status
    return render(request, "commerce/dispatch_picking.html", {
        "error": error, "role": role, "tasks": tasks, "employees": employees,
        "dispatcher": dispatcher, "can_view": status != 403,
    }, status=status)
