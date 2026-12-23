from uuid import UUID

from django import forms
from django.contrib.auth.decorators import login_required
from django.db.models import Exists, OuterRef, Prefetch, Q, Subquery
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import delivery_review, fulfillment, operations
from .access import staff_role
from .api import listing
from .contracts import Problem, bad_input, identity
from .models import Audit, Delivery, DeliveryHandoff, DeliveryPlan, Picking
from .operations_web import submission
from .registry_web import register_page


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def shipping(request):
    actor = request.user
    role = staff_role(actor)
    template = "commerce/shipping.html"
    def load_rows():
        fulfillment.require_role(actor, "warehouse", "logist", "director")
        state = request.GET.get("state", "ready")
        if state not in ("ready", "retry_pending", "handed_off"):
            raise bad_input("state")
        picking_status = "handed_off" if state == "handed_off" else "ready"
        can_approve_retry = role == "warehouse" and actor.has_perm("commerce.approve_handoff_retry")
        can_handle_handoffs = role == "warehouse" and fulfillment.can_handle_colleagues_handoffs(actor)
        if role in ("logist", "director") or can_handle_handoffs:
            rows = Picking.objects.all()
        elif can_approve_retry and picking_status == "ready":
            exceptions = DeliveryHandoff.objects.filter(
                delivery__order_id=OuterRef("order_id"), delivery__is_current=True,
                status="discrepancy", warehouse_at__isnull=False,
            )
            rows = Picking.objects.filter(Q(assignee__isnull=True) | Q(assignee=actor) | Exists(exceptions))
        else:
            rows = fulfillment.visible_picking(actor)
        rows = rows.filter(status=picking_status)
        if state == "retry_pending":
            latest_receipt = DeliveryHandoff.objects.filter(delivery_id=OuterRef("delivery_id")).order_by("-pk")
            awaiting_approval = DeliveryHandoff.objects.filter(
                pk=Subquery(latest_receipt.values("pk")[:1]), delivery__order_id=OuterRef("order_id"),
                delivery__is_current=True, delivery__status="assigned", status="discrepancy",
                warehouse_at__isnull=False, retry_approved_at__isnull=True,
            )
            rows = rows.filter(Exists(awaiting_approval), order__status="confirmed")
        order_filter = request.GET.get("order", "").strip()
        if order_filter:
            try:
                order_id = UUID(order_filter)
            except ValueError:
                raise bad_input("order") from None
            rows = rows.filter(order_id=order_id)
        channel = request.GET.get("channel", "")
        if channel:
            if channel not in ("b2b", "b2c"):
                raise bad_input("channel")
            rows = rows.filter(order__site__isnull=channel == "b2c")
        plan = request.GET.get("plan", "")
        selected_plan = None
        if plan:
            plan_id = identity(plan)
            rows = rows.filter(order__delivery_attempts__plan_id=plan_id, order__delivery_attempts__is_current=True)
            if role in ("logist", "director"):
                selected_plan = DeliveryPlan.objects.filter(pk=plan_id).only("name").first()
        ready_time = Audit.objects.filter(order_id=OuterRef("order_id"), current="ready",
                                          action__in=fulfillment.PICKING_READY_ACTIONS)
        deliveries = Delivery.objects.filter(is_current=True).select_related("plan", "assignee")
        rows = rows.select_related("order__site", "order__outbox").annotate(
            ready_at=Subquery(ready_time.order_by("-happened_at", "-pk").values("happened_at")[:1]),
        ).prefetch_related(Prefetch("order__delivery_attempts", queryset=deliveries, to_attr="shipping_deliveries"))
        page = listing(request, fulfillment.order_picking_queue(rows), lambda row: row)
        documents = delivery_review.revisions().filter(
            document__order_id__in=[row.order_id for row in page["items"]],
        ).select_related("document").defer("payload").order_by("kind", "number")
        documents_by_order = {}
        for doc in documents:
            documents_by_order.setdefault(doc.document.order_id, []).append(doc)
        for row in page["items"]:
            row.packed_count = sum(row.actual_lines.values()) if row.actual_lines else None
            row.documents = documents_by_order.get(row.order_id, [])
            row.delivery = next(iter(row.order.shipping_deliveries), None)
            row.history = []
            row.can_confirm = False
            row.can_schedule = False
            row.can_approve_retry = False
            if row.delivery:
                row.history = list(row.delivery.handoffs.select_related(
                    "collector", "warehouse_user", "retry_approved_by").order_by("-pk")[:5])
                waiting = (row.history and row.history[0].status == "waiting"
                           and row.history[0].collector_id == row.delivery.assignee_id
                           and row.history[0].delivery_version == row.delivery.version)
                can_confirm_task = can_handle_handoffs or row.assignee_id in (None, actor.pk)
                row.can_confirm = role == "warehouse" and picking_status == "ready" and waiting and can_confirm_task
                row.can_approve_retry = (can_approve_retry and picking_status == "ready" and row.delivery.status == "assigned"
                                         and row.order.status == "confirmed" and row.history
                                         and fulfillment.requires_handoff_retry_approval(row.history[0]))
                row.can_schedule = role == "logist" and picking_status == "ready" and row.delivery.status == "assigned" and not waiting
                for receipt in row.history:
                    receipt.quantities = [(sku, count, receipt.received_lines.get(sku))
                                          for sku, count in receipt.packed_lines.items()]
        notices = operations.notifications(actor).filter(already_read=False) if role == "logist" else None
        return {**page, "state": state, "channel": channel, "plan": plan, "order_filter": order_filter,
                "read_only": role == "director", "selected_plan": selected_plan,
                "notice_count": notices.count() if notices is not None else 0,
                "notices": list(notices[:5]) if notices is not None else []}

    if request.method == "POST":
        transferred_order = delivery_id = None
        try:
            decision = request.POST.get("decision")
            if decision == "read_notice":
                fulfillment.require_role(actor, "logist")
                try:
                    notice_id = int(request.POST.get("notice_id", ""))
                except ValueError:
                    raise bad_input("notice_id") from None
                operations.mark_notification(actor, notice_id)
            elif decision == "approve_retry":
                delivery_id, data = submission(request)
                fulfillment.approve_handoff_retry(actor, delivery_id, data)
            elif decision == "schedule":
                fulfillment.require_role(actor, "logist")
                delivery_id, data = submission(request)
                try:
                    data["scheduled_at"] = forms.DateTimeField(required=False).clean(data.get("scheduled_at"))
                except (forms.ValidationError, OverflowError):
                    raise bad_input("scheduled_at") from None
                fulfillment.schedule_handoff(actor, delivery_id, data)
            else:
                fulfillment.require_role(actor, "warehouse")
                delivery_id, data = submission(request)
                transferred_order = fulfillment.confirm_handoff(actor, delivery_id, data)
        except Problem as problem:
            context = {"error": str(problem)}
            form_permission = {"confirm": "can_confirm", "reject": "can_confirm",
                               "schedule": "can_schedule", "approve_retry": "can_approve_retry"}.get(decision)
            if problem.status == 400 and delivery_id and form_permission:
                try:
                    queue = load_rows()
                except Problem:
                    pass
                else:
                    for row in queue["items"]:
                        can_edit = getattr(row, form_permission)
                        if not can_edit or row.delivery.pk != delivery_id or row.delivery.version != data["version"]:
                            continue
                        context.update(queue)
                        if decision == "schedule":
                            context["schedule_input"] = {
                                "delivery": delivery_id, "scheduled_at": request.POST.get("scheduled_at", ""),
                                "transport_notes": data.get("transport_notes", ""),
                            }
                            if "scheduled_at" in problem.details.get("field_errors", {}):
                                context["error"] = "Укажите корректные дату и время передачи по Бишкеку."
                        elif decision == "approve_retry":
                            context["retry_input"] = {"delivery": delivery_id, "reason": data.get("reason", "")}
                            context["error"] = "Укажите основание для повторной передачи (до 400 символов)."
                        else:
                            context["handoff_input"] = {"delivery": delivery_id,
                                "temperature": data.get("temperature_c", ""), "reason": data.get("reason", "")}
                        break
            return render(request, template, context, status=problem.status)
        filters = request.GET.copy()
        filters.pop("offset", None)
        if transferred_order and filters.get("order"):
            filters["state"] = "handed_off"
            filters["order"] = str(transferred_order)
        query = filters.urlencode()
        return redirect(reverse("shipping_office") + ("?" + query if query else ""))

    return register_page(request, template, load_rows)
