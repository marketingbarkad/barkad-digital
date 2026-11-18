from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie

from .access import staff_role
from .sales import catalog


@never_cache
@ensure_csrf_cookie
def storefront(request):
    result = catalog(request.user, query=request.GET.get("q", "")[:100])
    return render(request, "commerce/store.html", {"products": result["items"], "q": request.GET.get("q", "")[:100]})


@never_cache
@login_required
@ensure_csrf_cookie
def office(request):
    role = staff_role(request.user)
    if role not in {"manager", "warehouse", "logist"}:
        return HttpResponseForbidden("Рабочее место доступно только уполномоченным сотрудникам.")
    assignees = []
    if role == "logist":
        assignees = get_user_model().objects.filter(
            is_active=True, staff_profile__role__in=["courier", "expediter"],
        ).order_by("username")
    return render(request, "commerce/office.html", {"role": role, "assignees": assignees})
