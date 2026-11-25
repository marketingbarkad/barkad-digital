from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from . import retail_rewards, retail_ui, word_campaign
from .access import buyer_browser
from .contracts import Problem, bad_input, identity, missing
from .models import WordCampaign


def form_number(data, field):
    try:
        return int(data[field])
    except (KeyError, ValueError):
        raise bad_input(field) from None


def handle(request):
    data = request.POST.dict()
    mode = data.get("action")
    if mode == "confirm_cash":
        award, _ = retail_rewards.confirm_cash(request.user, identity(data.get("order_id")), data)
        messages.success(request, "Оплата по чеку подтверждена.")
        return award.campaign_id if award else None
    if mode in ("create", "save"):
        for field in ("rare_every", "rarest_every"):
            data[field] = form_number(data, field)
        data["prize_limit"] = form_number(data, "prize_limit") if data.get("prize_limit") else None
        if mode == "create":
            return word_campaign.save(request.user, data).pk
        data["version"] = form_number(data, "version")
        return word_campaign.save(request.user, data, identity(data.get("id"))).pk
    pk = identity(data.get("id"))
    if mode == "handoff":
        word_campaign.handoff(request.user, pk, identity(data.get("prize_id")))
    elif mode in ("activate", "close"):
        data["version"] = form_number(data, "version")
        operation = word_campaign.publish if mode == "activate" else word_campaign.close
        operation(request.user, pk, data)
    else:
        raise bad_input("action")
    return pk


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def office(request):
    can_manage = request.user.has_perm(word_campaign.MANAGE)
    can_confirm = request.user.has_perm(word_campaign.CONFIRM)
    if not (can_manage or can_confirm):
        return render(request, "commerce/word_campaign_office.html", {"error": "Недостаточно прав."}, status=403)
    rows, selected, prizes = [], None, []
    error, status = "", 200
    try:
        if request.method == "POST":
            pk = handle(request)
            destination = reverse("word_campaign_office")
            return redirect(destination + "?campaign=" + str(pk) if can_manage and pk else destination)
        if can_manage:
            rows = word_campaign.rounds()[:50]
            if request.GET.get("campaign"):
                selected = word_campaign.rounds().filter(pk=identity(request.GET["campaign"])).first()
                if selected is None:
                    raise missing()
                prizes = selected.prizes.select_related("user", "award__order").order_by("-created_at")[:100]
    except Problem as problem:
        error, status = str(problem), problem.status
    money = selected.minimum_minor if selected else 150000
    now = timezone.localtime().replace(second=0, microsecond=0)
    defaults = WordCampaign(starts_at=now, ends_at=now + timedelta(days=30))
    return render(request, "commerce/word_campaign_office.html", {
        "rows": rows, "selected": selected, "record": selected or defaults, "prizes": prizes, "error": error,
        "can_manage": can_manage, "can_confirm": can_confirm, "minimum_som": f"{money // 100}.{money % 100:02d}",
    }, status=status)


@never_cache
@require_GET
def storefront(request):
    buyer = buyer_browser(request.user)
    language = retail_ui.browser_language(request, buyer=buyer)
    context = {"language": language, "retail_ui": True}
    if not buyer:
        row = word_campaign.published()
        return render(request, "commerce/word_campaign_store.html",
                      context | {"campaign": word_campaign.round_view(row) if row else None})
    try:
        pk = request.GET.get("campaign")
        progress = word_campaign.progress(request.user, identity(pk) if pk else None)
    except Problem as problem:
        return render(request, "commerce/word_campaign_store.html",
                      context | {"error": retail_ui.error_text(language, str(problem))}, status=problem.status)
    collected = sum(slot["collected"] for slot in progress["slots"])
    return render(request, "commerce/word_campaign_store.html", context | progress | {"collected": collected})
