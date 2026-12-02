import hashlib
import json
import re

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q

from .access import sales_companies, staff_role
from .contracts import Problem, bad_input, check_version, forbidden, missing, operation_key, phone_number, text_field
from .fulfillment import require_role
from .models import Company, Membership, PartnerApplication, Site


Status = PartnerApplication.Status
BusinessType = PartnerApplication.BusinessType
TRANSITIONS = {
    "start": ({Status.NEW}, Status.REVIEWING),
    "clarify": ({Status.NEW, Status.REVIEWING}, Status.CLARIFICATION),
    "reject": ({Status.NEW, Status.REVIEWING, Status.CLARIFICATION}, Status.REJECTED),
    "reopen": ({Status.REJECTED, Status.CLARIFICATION}, Status.REVIEWING),
    "approve": ({Status.REVIEWING}, Status.APPROVED),
}


def application_payload(data):
    tax_id = text_field(data, "tax_id", 14)
    if not re.fullmatch(r"[0-9]{14}", tax_id):
        raise bad_input("tax_id")
    kind = text_field(data, "kind", 16)
    if kind not in BusinessType.values:
        raise bad_input("kind")
    email = text_field(data, "email", 254, required=False)
    if email:
        try:
            validate_email(email)
        except ValidationError:
            raise bad_input("email") from None
    return {
        "tax_id": tax_id, "kind": kind, "email": email, "phone": phone_number(data),
        "company_name": text_field(data, "company_name", 180),
        "contact_name": text_field(data, "contact_name", 160),
        "site_name": text_field(data, "site_name", 180), "delivery_address": text_field(data, "delivery_address", 400),
        "legal_address": text_field(data, "legal_address", 400, required=False),
        "expected_volume": text_field(data, "expected_volume", 180, required=False),
        "comment": text_field(data, "comment", 1000, required=False),
    }


def submit(data, key, ip):
    operation_key(key)
    fields = application_payload(data)
    digest = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
    existing = PartnerApplication.objects.filter(idempotency_key=key).first()
    if existing is None:
        throttle = "partner-form:" + hashlib.sha256(ip.encode()).hexdigest()
        cache.add(throttle, 0, 3600)
        try:
            count = cache.incr(throttle)
        except ValueError:
            count = 1
        if count > 25:
            raise Problem("rate_limited", "Повторите отправку позже.", 429)
        row, created = PartnerApplication.objects.get_or_create(
            idempotency_key=key, defaults={**fields, "request_hash": digest},
        )
    else:
        row, created = existing, False
    if row.request_hash != digest:
        raise Problem("idempotency_conflict", "Ключ уже использован для другой заявки.", 409)
    return {"id": str(row.pk), "status": Status.NEW}, 201 if created else 200


def visible_applications(user):
    require_role(user, "manager", "director")
    rows = PartnerApplication.objects.all()
    if staff_role(user) == "director":
        return rows
    sites = Site.objects.filter(company__in=sales_companies(user))
    unlinked = Q(site__isnull=True) & (Q(reviewer=user) | Q(reviewer__isnull=True))
    return rows.filter(unlinked | Q(site_id__in=sites.values("pk")))


def applications(user):
    duplicates = PartnerApplication.objects.filter(
        Q(tax_id=OuterRef("tax_id")) | Q(phone=OuterRef("phone")),
    ).exclude(pk=OuterRef("pk"))
    companies = Company.objects.filter(tax_id=OuterRef("tax_id"))
    return (visible_applications(user).annotate(duplicate=Exists(duplicates) | Exists(companies))
            .select_related("reviewer").order_by("-created_at", "pk"))


def application_view(row):
    fields = ("company_name", "tax_id", "kind", "contact_name", "phone", "email", "legal_address",
              "site_name", "delivery_address", "expected_volume", "comment", "status", "version")
    return {name: getattr(row, name) for name in fields} | {
        "id": str(row.pk), "created_at": row.created_at.isoformat(),
        "duplicate": getattr(row, "duplicate", False),
        "site_id": str(row.site_id) if row.site_id else None,
        "reviewer": row.reviewer.username if row.reviewer else None,
    }


def application_detail(user, application_id):
    row = applications(user).filter(pk=application_id).first()
    if row is None:
        raise missing()
    return application_view(row) | {"history": [
        {"action": event.action, "before": event.before, "after": event.after, "actor": event.actor.username,
         "reason": event.reason, "created_at": event.created_at.isoformat()}
        for event in row.decisions.select_related("actor").order_by("version")
    ]}


def approve(row, user, data):
    username = text_field(data, "username", 150)
    account = get_user_model().objects.select_for_update().filter(username=username, is_active=True).first()
    if (account is None or account.is_staff or account.is_superuser or staff_role(account) or
            account.username.startswith("customer:")):
        raise bad_input("username")
    if Membership.objects.filter(user=account).exists():
        raise Problem("account_linked", "Для привязанной учётной записи используйте проверку существующей компании.", 409)
    if Company.objects.filter(tax_id=row.tax_id).exists():
        raise Problem("duplicate_company", "Компания с таким ИНН уже существует. Проверьте заявку вручную.", 409)
    try:
        with transaction.atomic():
            company = Company.objects.create(
                name=row.company_name, tax_id=row.tax_id, business_type=row.kind, manager=user,
                contact_name=row.contact_name, phone=row.phone, email=row.email, legal_address=row.legal_address,
            )
    except IntegrityError:
        raise Problem("duplicate_company", "Компания с таким ИНН уже существует.", 409) from None
    site = Site.objects.create(company=company, name=row.site_name, address=row.delivery_address)
    Membership.objects.create(user=account, site=site)
    return site


@transaction.atomic
def review(user, application_id, data):
    require_role(user, "manager")
    row = visible_applications(user).select_for_update().filter(pk=application_id).first()
    if row is None:
        raise missing()
    check_version(row, data)
    action = text_field(data, "action", 16)
    transition = TRANSITIONS.get(action)
    if transition is None or row.status not in transition[0]:
        raise Problem("invalid_transition", "Действие недоступно на этом этапе.", 409)
    reason = text_field(data, "reason", 400)
    if action == "approve":
        row.site = approve(row, user, data)
    previous = row.status
    row.status = transition[1]
    row.reviewer = user
    row.version += 1
    row.save(update_fields=("status", "reviewer", "site", "version"))
    row.decisions.create(actor=user, version=row.version, before=previous, after=row.status, action=action, reason=reason)
    return application_detail(user, row.pk)


def site_view(site):
    company = site.company
    return {"id": str(site.pk), "name": site.name, "address": site.address,
            "company": {"id": str(company.pk), "name": company.name, "tax_id": company.tax_id,
                        "business_type": company.business_type, "legal_address": company.legal_address}}
