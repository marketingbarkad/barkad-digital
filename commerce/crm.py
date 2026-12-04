from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Q

from .access import sales_companies, staff_role
from .contracts import Problem, bad_input, check_version, missing, natural, text_field
from .fulfillment import require_role
from .models import Site


def companies(actor):
    require_role(actor, "manager", "director")
    return sales_companies(actor).order_by("name", "pk")


def company_view(row):
    return {"id": str(row.pk), "name": row.name, "tax_id": row.tax_id, "business_type": row.business_type,
            "active": row.active, "version": row.version, "manager": row.manager.username if row.manager else None}


def note_view(row):
    return {"id": str(row.pk), "text": row.text, "author": row.author.username,
            "created_at": row.created_at.isoformat()}


def company_detail(actor, company_id):
    row = companies(actor).select_related("manager").filter(pk=company_id).first()
    if row is None:
        raise missing()
    sites = Site.objects.filter(company=row).annotate(members=Count("membership", filter=Q(membership__active=True)))
    return company_view(row) | {
        "legal_address": row.legal_address, "phone": row.phone, "email": row.email, "contact_name": row.contact_name,
        "cooperation_terms": row.cooperation_terms, "return_terms": row.return_terms,
        "sites": [{"id": str(site.pk), "name": site.name, "address": site.address, "active": site.active,
                   "members": site.members} for site in sites.order_by("name", "pk")[:100]],
        "notes": [note_view(item) for item in row.notes.select_related("author").order_by("-created_at", "-pk")[:60]],
        "transfers": [{"from": item.previous_manager.username if item.previous_manager else None,
                       "to": item.manager.username, "actor": item.actor.username, "reason": item.reason,
                       "created_at": item.created_at.isoformat()}
                      for item in row.transfers.select_related("actor", "manager", "previous_manager")
                      .order_by("-created_at", "-pk")[:60]],
    }


@transaction.atomic
def note(actor, company_id, data):
    require_role(actor, "manager")
    row = companies(actor).select_for_update().filter(pk=company_id).first()
    if row is None:
        raise missing()
    message = text_field(data, "text", 1000)
    return note_view(row.notes.create(author=actor, text=message)), 201


@transaction.atomic
def save_terms(actor, company_id, data):
    require_role(actor, "manager")
    row = companies(actor).select_for_update().filter(pk=company_id).first()
    if row is None:
        raise missing()
    check_version(row, data)
    fields = ("cooperation_terms", "return_terms")
    for field in fields:
        if field not in data:
            raise bad_input(field)
        setattr(row, field, text_field(data, field, 4000, required=False))
    row.version += 1
    row.save(update_fields=(*fields, "version"))


@transaction.atomic
def transfer(actor, company_id, data):
    require_role(actor, "manager")
    row = companies(actor).select_for_update().filter(pk=company_id).first()
    if row is None:
        raise missing()
    check_version(row, data)
    manager_id = natural(data, "manager_id")
    manager = get_user_model().objects.filter(pk=manager_id, is_active=True, staff_profile__role="manager").first()
    if manager is None:
        raise missing()
    if row.manager_id == manager.pk:
        raise Problem("already_assigned", "Этот менеджер уже отвечает за компанию.", 409)
    reason = text_field(data, "reason", 400)
    row.transfers.create(actor=actor, previous_manager_id=row.manager_id, manager=manager, reason=reason)
    row.manager = manager
    row.version += 1
    row.save(update_fields=("manager", "version"))
    return company_view(row)


def customers(actor):
    require_role(actor, "manager", "director")
    users = get_user_model()
    return users.objects.filter(staff_profile__isnull=True, is_staff=False).filter(
        Q(customer_profile__isnull=False) | Q(username__startswith="customer:") | Q(order__site__isnull=True, order__isnull=False)
    ).select_related("customer_profile").annotate(orders=Count("order", filter=Q(order__site__isnull=True), distinct=True)
                                                ).order_by("username", "pk")


def customer_view(row):
    saved = getattr(row, "customer_profile", None)
    return {"id": row.pk, "name": saved.name if saved else "",
            "phone": row.username.removeprefix("customer:") if row.username.startswith("customer:") else None,
            "active": row.is_active, "retail_orders": row.orders}
