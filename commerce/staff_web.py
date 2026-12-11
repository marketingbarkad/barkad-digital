from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import staff
from .contracts import Problem, bad_input
from .models import StaffProfile


@never_cache
@require_http_methods(["GET", "POST"])
def activation(request):
    error, status, activated = "", 200, None
    if request.method == "POST":
        try:
            activated = staff.activate(request.POST)
        except Problem as problem:
            error, status = str(problem), problem.status
    return render(request, "commerce/staff_activate.html", {"activated": activated, "error": error}, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def office(request):
    error, status, invitation, rows = "", 200, None, []
    try:
        rows = staff.staff_list(request.user)
        if request.method == "POST":
            data = request.POST.dict()
            action = data.get("action")
            if action == "invite":
                invitation, _ = staff.invite(request.user, data)
            elif action in {"reinvite", "deactivate"}:
                try:
                    data["version"] = int(data.get("version", ""))
                    employee = int(data.get("employee", ""))
                except ValueError:
                    raise bad_input("version") from None
                result = staff.change_access(request.user, employee, data, reinvite=action == "reinvite")
                if action == "deactivate":
                    return redirect("staff_history", employee=employee)
                invitation = result
            else:
                raise bad_input("action")
        rows = [staff.staff_view(row) for row in rows[:100]]
    except Problem as problem:
        error, status = str(problem), problem.status
        rows = []
    roles = [choice for choice in StaffProfile.Role.choices
             if request.user.is_superuser or choice[0] not in staff.PRIVILEGED_ROLES]
    return render(request, "commerce/staff_office.html", {
        "error": error, "rows": rows, "invitation": invitation, "roles": roles, "can_manage": status != 403,
    }, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def history(request, employee):
    template = "commerce/staff_history.html"
    try:
        if request.method == "POST":
            action = request.POST.get('action', 'client_contacts')
            if action in staff.WAREHOUSE_PERMISSIONS:
                staff.change_warehouse_permission(request.user, employee, request.POST, action)
            elif action == 'client_contacts':
                staff.change_client_contacts(request.user, employee, request.POST)
            else:
                raise bad_input('action')
            return redirect("staff_history", employee=employee)
        record = staff.staff_detail(request.user, employee)
    except Problem as problem:
        return render(request, template, {"error": str(problem)}, status=problem.status)
    states = {"invited": "Приглашён", "active": "Активен", "inactive": "Отключён",
              "granted": "Право выдано", "not_granted": "Право отсутствует"}
    actions = {"invite": "Приглашение создано", "activate": "Доступ активирован",
               "deactivate": "Доступ отключён", "reinvite": "Выдан новый код",
               "client_contacts": "Рабочие контакты изменены",
               "picking_dispatch": "Полномочия старшего смены изменены",
               "shipping_handoff": "Полномочия сотрудника отгрузки изменены",
               "handoff_retry": "Право согласования повторной передачи изменено"}
    events = [
        {**event, "action_label": actions.get(event["action"], event["action"]),
         "previous_label": states.get(event["previous"], "—"), "current_label": states.get(event["current"], "—"),
         "warehouse_permission": event["action"] in staff.WAREHOUSE_PERMISSIONS,
         "timestamp": parse_datetime(event["created_at"])}
        for event in record["history"]
    ]
    return render(request, template, {
        "record": record, "events": events, "status_label": states.get(record["status"], "—"),
        "role_label": dict(StaffProfile.Role.choices).get(record["role"], record["role"]),
    })
