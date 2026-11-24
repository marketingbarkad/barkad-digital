from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import product_reviews
from .contracts import Problem, bad_input
from .models import ProductReview


def form_integer(data, field):
    try:
        return int(data.get(field, ""))
    except (TypeError, ValueError):
        raise bad_input(field) from None


@never_cache
@login_required
@permission_required(product_reviews.MODERATE_PERMISSION, raise_exception=True)
@require_http_methods(["GET", "POST"])
def office(request):
    states = [*ProductReview.Status.choices, ("all", "Все")]
    state = request.GET.get("state", ProductReview.Status.PENDING)
    if state not in dict(states):
        state = ProductReview.Status.PENDING
    search = request.GET.get("q", "").strip()[:100]
    query = urlencode({"state": state, "q": search})
    status, error = 200, ""
    if request.method == "POST":
        try:
            product_reviews.moderate(request.user, {
                "review_id": request.POST.get("review_id"), "action": request.POST.get("action"),
                "reason": request.POST.get("reason", ""), "version": form_integer(request.POST, "version"),
            })
            return redirect(reverse("review_office") + "?" + query)
        except Problem as problem:
            status, error = problem.status, str(problem)
    rows = ProductReview.objects.select_related("product", "order_line", "moderator").order_by("-updated_at", "-pk")
    if state != "all":
        rows = rows.filter(status=state)
    if search:
        rows = rows.filter(Q(product__sku__icontains=search) | Q(product__name__icontains=search))
    page = Paginator(rows, 30).get_page(request.GET.get("page"))
    return render(request, "commerce/review_office.html", {
        "reviews": page, "query": query, "state": state, "states": states, "search": search, "error": error,
    }, status=status)
