from django.contrib.auth import login, logout
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from .access import password_user
from .contracts import Problem
from .office_access import destination


@never_cache
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("password")
def sign_in(request):
    target = request.POST.get("next", request.GET.get("next", ""))
    office_path = reverse("office")
    if not (target.startswith(office_path) and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ) and target.split("?", 1)[0] not in (reverse("office_login"), reverse("office_logout"))):
        target = ""
    if request.method == "GET" and (landing := destination(request.user)):
        return redirect(target or landing)
    error, username, status = "", "", 200
    if request.method == "POST":
        username = request.POST.get("username", "").strip()[:150]
        try:
            user = password_user(request, request.POST)
            landing = destination(user)
            if landing is None:
                raise Problem("invalid_credentials", "Проверьте логин и пароль сотрудника.", 401)
        except Problem as problem:
            error, status = str(problem), problem.status
        else:
            login(request, user)
            return redirect(target or landing)
    return render(request, "commerce/office_login.html", {
        "error": error, "username": username, "next": target,
    }, status=status)


@never_cache
@require_POST
def sign_out(request):
    logout(request)
    return redirect("office_login")
