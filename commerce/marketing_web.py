from decimal import Decimal

from django.contrib.auth.decorators import login_required, permission_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import audience_history, cart_reminders, first_purchase, marketing, marketing_metrics, reactivation
from .contracts import Problem, bad_input, identity, missing, som_minor
from .models import AudienceSegment, CartReminderScenario, FirstPurchaseScenario, Product, ReactivationScenario


def number(data, field):
    try:
        return int(data[field])
    except (KeyError, ValueError):
        raise bad_input(field) from None


def write(request):
    data = request.POST.dict()
    target = identity(data["target"]) if data.get("target") else None
    if target:
        data["version"] = number(data, "version")
    action = data.get("action")
    scenarios = {"first_purchase": (first_purchase, "delay_hours"), "cart_reminder": (cart_reminders, "delay_hours"),
                 "reactivation": (reactivation, "delay_days")}
    if action in scenarios:
        marketing.require_launch(request.user)
        scenario, delay_field = scenarios[action]
        data["version"] = number(data, "version")
        data[delay_field] = number(data, delay_field)
        scenario.configure(request.user, data)
        return redirect("marketing_office")
    if action == "refresh_segment" and target:
        audience_history.refresh(request.user, target, data)
        return redirect(reverse("marketing_office") + "?segment=" + str(target))
    if action == "segment":
        for field in ("category_min_orders", "category_period_days", "avg_order_period_days",
                      "promo_min_orders", "promo_period_days", "registration_period_days", "inactivity_period_days",
                      "frequency_min_orders", "frequency_period_days"):
            if field in data:
                data[field] = number(data, field) if data[field] else None
        if "avg_order_min_som" in data:
            data["avg_order_min_minor"] = som_minor(data, "avg_order_min_som") if data["avg_order_min_som"] else None
        marketing.save_segment(request.user, data, target)
        return redirect("marketing_office")
    if action == "campaign":
        data["budget_minor"] = number(data, "budget_minor") if data.get("budget_minor") else None
        campaign, _ = marketing.save_campaign(request.user, data, target, local=True)
        target = campaign["id"]
    elif action == "preview" and target:
        marketing.preview(request.user, target, data)
    elif action in {"launch", "schedule"} and target:
        data["segment_version"] = number(data, "segment_version")
        command = marketing.schedule if action == "schedule" else marketing.launch
        command(request.user, target, data)
    elif action == "cancel_schedule" and target:
        marketing.cancel_schedule(request.user, target, data)
    else:
        raise bad_input("action")
    return redirect(reverse("marketing_office") + "?campaign=" + str(target))


@never_cache
@login_required
@permission_required(marketing.PERMISSION, raise_exception=True)
@require_http_methods(["GET", "POST"])
def office(request):
    error, status = "", 200
    group = marketing.segments(request.user)
    drafts = marketing.drafts(request.user)
    selected, history = None, []
    selected_segment, snapshots = None, []
    try:
        if request.GET.get("segment"):
            selected_segment = group.filter(pk=identity(request.GET["segment"])).first()
            if selected_segment is None:
                raise missing()
            snapshots = selected_segment.snapshots.order_by("-calculated_at", "-pk")[:30]
        if request.GET.get("campaign"):
            selected = drafts.filter(pk=identity(request.GET["campaign"])).first()
            if selected is None:
                raise missing()
            history = selected.previews.order_by("-calculated_at", "-pk")[:20]
        if request.method == "POST":
            return write(request)
    except Problem as problem:
        error, status = str(problem), problem.status
    return render(request, "commerce/marketing_office.html", {
        "segments": audience_history.with_latest_counts(group), "selected_segment": selected_segment,
        "snapshots": snapshots, "drafts": drafts[:50], "selected": selected, "history": history,
        "languages": marketing.LANGUAGES.items(), "channels": marketing.CHANNELS.items(),
        "purchase_history_options": AudienceSegment.PurchaseHistory.choices, "error": error,
        "purchase_categories": Product.objects.exclude(category="").order_by("category")
                              .values_list("category", flat=True).distinct(),
        "can_launch": bool(selected and selected.channel in marketing.LAUNCH_CHANNELS
                           and request.user.has_perm(marketing.LAUNCH_PERMISSION)),
        "first_purchase": FirstPurchaseScenario.objects.select_related("promo").filter(pk=1).first()
                          or FirstPurchaseScenario(),
        "cart_reminder": CartReminderScenario.objects.filter(pk=1).first() or CartReminderScenario(),
        "reactivation": ReactivationScenario.objects.select_related("promo").filter(pk=1).first()
                        or ReactivationScenario(),
        "launch_in_future": bool(selected and selected.planned_at and selected.planned_at > timezone.now()),
        "schedule_error": marketing.SCHEDULE_ERRORS.get(selected.schedule_error) if selected else None,
        "push_report": (marketing.push_report(request.user, selected.pk)
                        if selected and selected.launched_at and selected.channel == "push" else None),
    }, status=status)


@never_cache
@login_required
@permission_required(marketing.PERMISSION, raise_exception=True)
@require_http_methods(["GET"])
def results(request):
    try:
        record = marketing_metrics.summary(request.user, request.GET)
    except Problem as problem:
        return render(request, "commerce/marketing_results.html", {"error": str(problem)}, status=problem.status)
    for entry in [*record["promos"], record["referrals"]]:
        for name, amount in list(entry.items()):
            if name.endswith("_minor"):
                entry[name.removesuffix("_minor") + "_som"] = Decimal(amount) / 100
    return render(request, "commerce/marketing_results.html", record)
