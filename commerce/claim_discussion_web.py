from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import claim_discussion
from .access import staff_role
from .contracts import Problem


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def discussion(request, claim_id):
    template = "commerce/claim_discussion.html"
    try:
        claim = claim_discussion.claim_for(request.user, claim_id)
    except Problem as problem:
        return render(request, template, {"error": str(problem)}, status=problem.status)
    key = uuid4().hex
    error, status, body, body_invalid = "", 200, "", False
    if request.method == "POST":
        key = request.POST.get("key", "")
        body = request.POST.get("body", "")
        try:
            claim_discussion.add_comment(request.user, claim_id, request.POST, key)
            return redirect("claim_discussion", claim_id=claim_id)
        except Problem as problem:
            error, status = str(problem), problem.status
            if problem.status == 404:
                return render(request, template, {"error": error}, status=status)
            body_invalid = "body" in problem.details.get("field_errors", {})
            if body_invalid:
                error = "Введите комментарий длиной до 1000 символов."
            key = uuid4().hex
    is_manager = staff_role(request.user) == "manager"
    back = (reverse("support_office", fragment="support-claims") if is_manager
            else reverse("partner_order", args=[claim.line.order_id],
                         query={"claim": claim_id}, fragment=f"claim-{claim_id}"))
    page = Paginator(claim.comments.all(), 30).get_page(request.GET.get("page"))
    return render(request, template, {
        "claim": claim, "comments": page, "back": back, "is_manager": is_manager,
        "key": key, "body": body, "error": error, "body_invalid": body_invalid,
    }, status=status)
