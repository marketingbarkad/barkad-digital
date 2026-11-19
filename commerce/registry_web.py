from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import crm, reporting
from .contracts import Problem, bad_input, identity


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def reports(request):
    specs, period = [], {}
    error, status = "", 200
    try:
        rows = reporting.saved_reports(request.user)
        if request.method == "POST":
            reporting.save_report(request.user, request.POST)
            return redirect("report_office")
        period = reporting.Period.read(request.GET).params()
        specs = [reporting.preset_view(row) for row in rows[:100]]
    except Problem as problem:
        error, status = str(problem), problem.status
    return render(request, "commerce/reports.html", {"error": error, "specs": specs, "period": period,
                  "states": sorted(reporting.WORKFLOW_STATES)}, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def clients(request):
    error, status = "", 200
    selected = None
    companies, individuals, managers = [], [], []
    query = request.GET.get("q", "")[:100]
    try:
        rows = crm.companies(request.user)
        if request.method == "POST":
            data = request.POST.dict()
            cid = identity(data.get("company"))
            if data.get("action") == "note":
                crm.note(request.user, cid, data)
                return redirect(reverse("crm_office") + "?company=" + str(cid))
            if data.get("action") != "transfer":
                raise bad_input("action")
            try:
                data["version"] = int(data.get("version", ""))
                data["manager_id"] = int(data.get("manager_id", ""))
            except ValueError:
                raise bad_input("manager_id") from None
            crm.transfer(request.user, cid, data)
            return redirect("crm_office")
        if company_id := request.GET.get("company"):
            selected = crm.company_detail(request.user, identity(company_id))
        customers = crm.customers(request.user)
        if query:
            rows = rows.filter(Q(name__icontains=query) | Q(tax_id__icontains=query))
            customers = customers.filter(Q(customer_profile__name__icontains=query) | Q(username__icontains=query))
        companies = list(rows[:60])
        individuals = [crm.customer_view(row) for row in customers[:60]]
        if selected:
            managers = get_user_model().objects.filter(
                is_active=True, staff_profile__role="manager",
            ).order_by("username")
    except Problem as problem:
        error, status = str(problem), problem.status
    return render(request, "commerce/crm.html", {
        "error": error, "selected": selected, "companies": companies, "individuals": individuals,
        "query": query, "managers": managers,
    }, status=status)
