from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db.models import F, Q

from .dispatch import CANCEL_STOP
from .fulfillment import require_role
from .models import Audit


ASSIGN = "delivery_plan_assign"
REASSIGN = "delivery_plan_reassign"
REORDER = "delivery_plan_reorder"
LABELS = {ASSIGN: "Точка добавлена", REASSIGN: "Смена исполнителя", REORDER: "Изменение порядка",
          CANCEL_STOP: "Точка отменена"}


def timeline(actor, plan_id, page_number):
    require_role(actor, "logist", "director")
    # Older events have only the order reference. Its original "assign" event identifies the route.
    legacy_assignment = Q(action=ASSIGN, reason=str(plan_id), delivery__isnull=True)
    original_orders = Audit.objects.filter(legacy_assignment).values("order_id")
    legacy_change = Q(delivery__isnull=True, order_id__in=original_orders, action__in=(REASSIGN, REORDER))
    entries = (Audit.objects.filter(Q(delivery__plan_id=plan_id) | legacy_assignment | legacy_change,
                                     action__in=LABELS)
               .exclude(action=REORDER, previous=F("current"))
               .select_related("actor").order_by("-happened_at", "-pk"))
    page = Paginator(entries, 30).get_page(page_number)
    events = list(page.object_list)
    assignees = get_user_model().objects.in_bulk({
        int(value) for event in events if event.action == REASSIGN
        for value in (event.previous, event.current)
        if value.isascii() and value.isdecimal() and int(value) < 2**63
    })
    names = {str(pk): user.get_username() for pk, user in assignees.items()}
    for event in events:
        event.label = LABELS[event.action]
        if event.action == REASSIGN:
            event.previous = names.get(event.previous, f"Сотрудник №{event.previous}")
            event.current = names.get(event.current, f"Сотрудник №{event.current}")
    page.object_list = events
    return page
