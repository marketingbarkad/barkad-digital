from django.db.models import BigIntegerField, OuterRef, Subquery
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast

from .access import staff_role
from .contracts import bad_input, forbidden, text_field
from .models import AccountSnapshot, Site


def sites(user, filters):
    if staff_role(user) != "director" and not user.has_perm("commerce.view_accountsnapshot"):
        raise forbidden()

    company = text_field(filters, "company", 180, required=False)
    site = text_field(filters, "site", 180, required=False)
    overdue = filters.get("overdue", "")
    if overdue not in ("", "yes", "no", "unknown"):
        raise bad_input("overdue")

    latest = AccountSnapshot.objects.filter(site_id=OuterRef("pk")).order_by("-version")
    rows = (Site.objects.filter(company__name__icontains=company, name__icontains=site)
            .select_related("company__manager")
            .annotate(balance_amounts=Subquery(latest.values("amounts")[:1]),
                      balance_as_of=Subquery(latest.values("as_of")[:1]))
            .order_by("company__name", "company_id", "name", "pk"))
    if overdue == "unknown":
        return rows.filter(balance_as_of__isnull=True)
    if overdue:
        rows = rows.alias(overdue_minor=Cast(KeyTextTransform("overdue_minor", "balance_amounts"), BigIntegerField()))
        return rows.filter(overdue_minor__gt=0) if overdue == "yes" else rows.filter(overdue_minor=0)
    return rows


def row(site):
    amounts = site.balance_amounts or {}
    debt = amounts.get("debt_minor")
    overdue = amounts.get("overdue_minor")
    manager = site.company.manager
    return {"site_id": site.pk, "site": site.name, "company": site.company.name,
            "active": site.active and site.company.active, "as_of": site.balance_as_of,
            "amounts": site.balance_amounts, "manager": manager.username if manager else None,
            "current_debt_minor": debt - overdue if debt is not None and overdue is not None else None}
