from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import account, business_web, operations, sales
from .access import buyer_browser


@never_cache
@login_required(login_url="storefront")
def cabinet(request):
    if not buyer_browser(request.user):
        return HttpResponseForbidden("Войдите с подтверждённым номером покупателя.")
    user = request.user
    return render(request, "commerce/buyer_account.html", {
        "profile": account.profile(user), "orders": sales.visible_orders(user).order_by("-created_at", "pk")[:30],
        "notifications": [operations.notification_view(row) for row in operations.notifications(user)[:15]],
        "addresses": account.address_queryset(user),
    })


@never_cache
@login_required(login_url="storefront")
@require_http_methods(["GET", "POST"])
def order_page(request, order_id):
    return business_web.customer_order(request, order_id, partner=False)


@never_cache
@require_POST
def logout_browser(request):
    logout(request)
    return redirect("storefront")
