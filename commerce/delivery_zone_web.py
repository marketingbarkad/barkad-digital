from django.contrib.auth.decorators import login_required, permission_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import delivery_zones
from .contracts import Problem, bad_input, identity, missing


@never_cache
@login_required
@permission_required(delivery_zones.PERMISSION, raise_exception=True)
@require_http_methods(["GET", "POST"])
def office(request):
    rows = delivery_zones.listing(request.user)
    selected, history = None, []
    error, status = "", 200
    try:
        if request.method == "POST":
            data = request.POST.dict()
            zone_id = identity(data["id"]) if data.get("id") else None
            if zone_id is not None:
                try:
                    data["version"] = int(data.get("version", ""))
                except ValueError:
                    raise bad_input("version") from None
            saved = delivery_zones.save(request.user, data, zone_id)
            return redirect(reverse("delivery_zone_office") + "?zone=" + str(saved.pk))
        if request.GET.get("zone"):
            selected = rows.filter(pk=identity(request.GET["zone"])).first()
            if selected is None:
                raise missing()
            history = selected.history.select_related("actor").order_by("-version")[:20]
    except Problem as problem:
        error, status = str(problem), problem.status
    return render(request, "commerce/delivery_zones.html", {
        "rows": rows[:100], "selected": selected, "history": history, "error": error,
    }, status=status)
