from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from . import referrals, retail_rewards, retail_ui
from .access import buyer_browser
from .contracts import Problem, bad_input, identity


def money(amount):
    return "" if amount is None else f"{amount // 100}.{amount % 100:02d}"


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def office(request):
    can_edit = request.user.has_perm(referrals.MANAGE)
    can_confirm = request.user.has_perm(retail_rewards.CONFIRM_RECEIPT)
    if not (can_edit or can_confirm):
        return render(request, "commerce/referral_office.html", {"error": "Недостаточно прав."}, status=403)
    status, error = 200, ""
    try:
        if request.method == "POST":
            data = request.POST.dict()
            if data.get("action") == "confirm_cash":
                retail_rewards.confirm_cash(request.user, identity(data.get("order_id")), data)
                messages.success(request, "Оплата по чеку подтверждена.")
            else:
                try:
                    data["version"] = int(data.get("version", ""))
                except ValueError:
                    raise bad_input("version") from None
                referrals.configure(request.user, data)
                messages.success(request, "Настройки сохранены.")
            return redirect("referral_office")
    except Problem as problem:
        status, error = problem.status, str(problem)
    current = referrals.program()
    return render(request, "commerce/referral_office.html", {
        "can_edit": can_edit, "can_confirm": can_confirm, "program": current, "error": error,
        "reward_som": money(current.reward_minor), "minimum_som": money(current.minimum_minor),
    }, status=status)


@never_cache
@require_http_methods(["GET", "POST"])
def invitation(request, code):
    program = referrals.program()
    wallet = referrals.wallet_for_code(code) if program.enabled else None
    enabled = bool(wallet and referrals.retail(wallet.user))
    if request.method == "POST" and enabled and not request.user.is_authenticated:
        request.session.setdefault(referrals.SESSION_INVITATION, code)
        return redirect("storefront")
    return render(request, "commerce/referral_invite.html", {"enabled": enabled, "code": code, "program": program},
                  status=200 if enabled else 404)


@never_cache
@login_required
@require_GET
def account(request):
    buyer = buyer_browser(request.user)
    context = {"language": retail_ui.browser_language(request, buyer=buyer), "retail_ui": True}
    if not buyer:
        return render(request, "commerce/referral_account.html", context | {"error": "Войдите как розничный покупатель."},
                      status=403)
    result = referrals.details(request.user)
    if result["code"]:
        result["invite_url"] = request.build_absolute_uri(reverse("referral_invite", args=(result["code"],)))
    return render(request, "commerce/referral_account.html", context | result)
