from urllib.parse import urlencode

from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import account, business_web, inbox, operations, retail_ui, sales
from .access import buyer_browser
from .api import paging
from .contracts import Problem, bad_input, identity, natural
from .models import ContentPage


NOTIFICATION_LIMIT = 15


def save_preferences(user, values):
    flow = values.get("flow")
    if flow not in {"profile", "address_create", "address_edit", "address_archive"}:
        raise bad_input("flow")
    data = values.dict()
    if flow != "address_create":
        try:
            data["version"] = int(values.get("version", ""))
        except ValueError:
            raise bad_input("version") from None
    if flow == "profile":
        data["marketing_opt_in"] = values.get("marketing_opt_in") == "on"
        account.update_profile(user, data)
        return
    data["is_default"] = values.get("is_default") == "on"
    address_id = None if flow == "address_create" else identity(values.get("address_id"))
    account.address_write(user, data, address_id, archive=flow == "address_archive")


@never_cache
@login_required(login_url="storefront")
@require_http_methods(["GET", "POST"])
def cabinet(request):
    if not buyer_browser(request.user):
        return HttpResponseForbidden("Войдите с подтверждённым номером покупателя.")
    user = request.user
    language = retail_ui.browser_language(request, buyer=True)
    error, status = "", 200
    try:
        if request.method == "POST":
            if request.POST.get("flow") == "notification_read":
                token = request.POST.get("event_id", "")
                if token.startswith(inbox.CAMPAIGN_PREFIX):
                    marked = inbox.mark_campaign(user, identity(token.removeprefix(inbox.CAMPAIGN_PREFIX)))
                else:
                    try:
                        event_id = int(token)
                    except ValueError:
                        raise bad_input("event_id") from None
                    event_id = natural({"event_id": event_id}, "event_id", maximum=2**63 - 1)
                    marked = operations.mark_notification(user, event_id)
                recent = inbox.listing(user, 0, NOTIFICATION_LIMIT)["items"]
                target = "notifications"
                if any(row["id"] == marked["id"] for row in recent):
                    target = f"notification-{marked['id']}"
                return redirect(reverse("buyer_account") + f"#{target}")
            if request.POST.get("flow") == "language":
                account.update_language(user, request.POST)
                target = request.POST.get("next", "")
                if target.startswith("/") and url_has_allowed_host_and_scheme(target, allowed_hosts=set()):
                    return redirect(target)
                return redirect("buyer_account")
            save_preferences(user, request.POST)
            return redirect("buyer_account")
        offset, limit = paging(request)
    except Problem as problem:
        error, status = retail_ui.error_text(language, str(problem)), problem.status
        offset, limit = 0, 30
    favorites = account.favorite_feed(user, offset, limit, language=language)
    next_offset = favorites["next_offset"]
    return render(request, "commerce/buyer_account.html", {
        "language": language, "retail_ui": True,
        "profile": account.profile(user), "orders": sales.visible_orders(user).order_by("-created_at", "pk")[:30],
        "notifications": inbox.listing(user, 0, NOTIFICATION_LIMIT)["items"],
        "addresses": account.address_queryset(user), "languages": ContentPage.Language.choices,
        "favorites": favorites["items"],
        "previous_favorites": urlencode({"offset": max(0, offset - limit), "limit": limit}) if offset else "",
        "next_favorites": urlencode({"offset": next_offset, "limit": limit}) if next_offset is not None else "",
        "error": error,
    }, status=status)


@never_cache
@login_required(login_url="storefront")
@require_http_methods(["GET", "POST"])
def order_page(request, order_id):
    return business_web.customer_order(request, order_id, partner=False)


@never_cache
@require_POST
def logout_browser(request):
    language = retail_ui.browser_language(request)
    logout(request)
    if language == "ky":
        request.session[retail_ui.SESSION_LANGUAGE] = language
    return redirect("storefront")
