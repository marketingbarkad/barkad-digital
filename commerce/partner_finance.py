import hashlib
from datetime import timedelta

from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from .access import staff_role
from .contracts import Problem, bad_input, identity, missing, natural, text_field
from .models import AccountSnapshot, AccountingDocument, AccountingDocumentRevision, Membership, Order, Site


DOCUMENT_KINDS = {"invoice": "Счёт", "waybill": "Накладная", "receipt": "Чек",
                  "act": "Акт", "e_invoice": "ЭСФ", "statement": "Акт сверки"}
DOCUMENT_STATES = {"available": "Копия доступна", "failed": "Ошибка формирования", "withdrawn": "Отозван"}
MAX_PDF_BYTES = 2 * 1024 * 1024


def memberships(user):
    if user.is_staff or staff_role(user) or not user.is_active:
        return Membership.objects.none()
    return (Membership.objects.filter(user=user, active=True, finance_access=True)
            .select_related("site__company").order_by("site__company__name", "site__name", "site_id"))


def site_for(user, site_id):
    link = memberships(user).filter(site_id=site_id).first()
    if link is None:
        raise missing()
    return link.site


def balance_view(row):
    return {"version": row.version, "as_of": row.as_of, "received_at": row.received_at,
            "currency": "KGS", "source": "1c", **row.amounts}


def latest_documents(site):
    newest = AccountingDocumentRevision.objects.filter(document_id=OuterRef("document_id")).order_by("-version")
    return (AccountingDocumentRevision.objects.filter(document__site=site, version=Subquery(newest.values("version")[:1]))
            .select_related("document").order_by("-received_at", "-pk"))


def document_view(row):
    return {
        "id": str(row.document_id), "version": row.version, "kind": row.kind, "kind_label": DOCUMENT_KINDS[row.kind],
        "number": row.number, "status": row.status, "status_label": DOCUMENT_STATES[row.status],
        "issued_on": row.issued_on, "order_id": str(row.document.order_id) if row.document.order_id else None,
        "download_path": reverse("partner_document_download", args=(row.document.site_id, row.document_id))
        if row.status == "available" else None,
    }


def overview(user, site_id, offset, limit):
    site = site_for(user, site_id)
    balance = site.account_snapshots.order_by("-version").first()
    revisions = list(latest_documents(site).defer("payload")[offset:offset + limit + 1])
    return {
        "site_id": str(site.pk), "site_name": site.name,
        "balance_status": "last_synced" if balance else "unavailable",
        "balance": balance_view(balance) if balance else None,
        "documents": [document_view(row) for row in revisions[:limit]],
        "next_offset": offset + limit if len(revisions) > limit else None,
    }


def download(user, site_id, document_id):
    site = site_for(user, site_id)
    row = latest_documents(site).filter(document_id=document_id, status="available").first()
    if row is None or not row.payload:
        raise missing()
    response = HttpResponse(bytes(row.payload), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="barkad-{row.document_id}.pdf"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store"
    return response


def source_site(site_id):
    site = Site.objects.select_for_update().filter(pk=site_id).first()
    if site is None:
        raise missing()
    return site


def source_conflict():
    return Problem("source_version_conflict", "Версия уже получена с другими данными.", 409)


@transaction.atomic
def import_balance(site_id, data):
    site = source_site(site_id)
    version = natural(data, "version", maximum=2**63 - 1)
    amounts = {}
    for key in ("debt_minor", "overdue_minor", "credit_limit_minor", "available_credit_minor"):
        if key.startswith(("credit_", "available_")) and data.get(key) is None:
            amounts[key] = None
        else:
            amounts[key] = natural(data, key, minimum=0, maximum=10**12)
    if amounts["overdue_minor"] > amounts["debt_minor"]:
        raise bad_input("overdue_minor")
    try:
        as_of = parse_datetime(text_field(data, "as_of", 40))
    except (ValueError, OverflowError):
        raise bad_input("as_of") from None
    if as_of is None or timezone.is_naive(as_of) or as_of > timezone.now() + timedelta(minutes=5):
        raise bad_input("as_of")
    current = site.account_snapshots.order_by("-version").first()
    if current and version <= current.version:
        if version == current.version and (current.as_of, current.amounts) != (as_of, amounts):
            raise source_conflict()
        return balance_view(current)
    if current and as_of < current.as_of:
        raise source_conflict()
    return balance_view(site.account_snapshots.create(version=version, as_of=as_of, amounts=amounts))


def document_data(data, file):
    kind = text_field(data, "kind", 20)
    status = text_field(data, "status", 16)
    if kind not in DOCUMENT_KINDS or status not in DOCUMENT_STATES:
        raise bad_input("kind/status")
    try:
        version = int(text_field(data, "version", 19))
        raw_date = text_field(data, "issued_on", 10, required=False)
        issued_on = parse_date(raw_date) if raw_date else None
    except ValueError:
        raise bad_input("version/issued_on") from None
    if not 1 <= version < 2**63 or (raw_date and issued_on is None) or (status == "available" and issued_on is None):
        raise bad_input("version/issued_on")
    if status == "available":
        if file is None or file.content_type != "application/pdf" or not 0 < file.size <= MAX_PDF_BYTES:
            raise bad_input("file")
        payload = file.read(MAX_PDF_BYTES + 1)
        if len(payload) > MAX_PDF_BYTES or not payload.startswith(b"%PDF-") or not payload.rstrip().endswith(b"%%EOF"):
            raise bad_input("file")
    elif file is not None:
        raise bad_input("file")
    else:
        payload = None
    return version, {"kind": kind, "status": status, "number": text_field(data, "number", 100),
                     "issued_on": issued_on, "file_sha256": hashlib.sha256(payload).hexdigest() if payload else "",
                     "payload": payload}


@transaction.atomic
def import_document(site_id, data, file):
    version, values = document_data(data, file)
    site = source_site(site_id)
    reference = text_field(data, "external_id", 100)
    order_value = text_field(data, "order_id", 36, required=False)
    order_id = identity(order_value) if order_value else None
    if order_id and not Order.objects.filter(pk=order_id, site=site).exists():
        raise missing()
    document, _ = AccountingDocument.objects.get_or_create(site=site, external_id=reference,
                                                           defaults={"order_id": order_id})
    if document.order_id != order_id:
        raise source_conflict()
    current = document.revisions.defer("payload").order_by("-version").first()
    if current and version <= current.version:
        if version == current.version and any(getattr(current, key) != value
                                              for key, value in values.items() if key != "payload"):
            raise source_conflict()
        return document_view(current)
    return document_view(document.revisions.create(version=version, **values))
