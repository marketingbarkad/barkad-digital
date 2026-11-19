from django.contrib.auth import get_user_model
from django.core import signing
from django.db import transaction

from . import crm
from .access import token_digest
from .contracts import Problem, bad_input, forbidden, identity, natural, operation_key, text_field
from .models import BulkTransfer


SALT = "barkad.crm.bulk-transfer.v1"


def require_preview_access(actor):
    rows = crm.companies(actor)
    if not actor.has_perm("commerce.bulk_transfer_company"):
        raise forbidden()
    return rows


def preview(actor, data):
    companies = require_preview_access(actor)
    selection = data.get("company_ids")
    if not isinstance(selection, list) or not 1 <= len(selection) <= 100:
        raise bad_input("company_ids")
    ids = [identity(value) for value in selection]
    if len(set(ids)) != len(ids):
        raise bad_input("company_ids")
    target = natural(data, "manager_id")
    if not get_user_model().objects.filter(pk=target, is_active=True, staff_profile__role="manager").exists():
        raise bad_input("manager_id")
    found = companies.in_bulk(ids)
    items, versions = [], []
    for company_id in ids:
        row = found.get(company_id)
        if row is None:
            items.append({"id": str(company_id), "status": "not_found"})
            versions.append((str(company_id), None))
        else:
            status = "eligible" if row.manager_id != target else "already_assigned"
            items.append({"id": str(company_id), "name": row.name, "status": status})
            versions.append((str(company_id), row.version))
    token = signing.dumps({"actor": actor.pk, "manager_id": target, "selection": versions}, salt=SALT, compress=True)
    return {"preview": token, "items": items}


def result(row):
    return {"id": str(row.pk), "items": row.items}


@transaction.atomic
def execute(actor, data, key):
    require_preview_access(actor)
    operation_key(key)
    token = text_field(data, "preview", 32000)
    reason = text_field(data, "reason", 400)
    digest = token_digest(token + "|" + reason)
    get_user_model().objects.select_for_update().get(pk=actor.pk)
    previous = BulkTransfer.objects.filter(actor=actor, idempotency_key=key).first()
    if previous:
        if previous.request_hash != digest:
            raise Problem("idempotency_conflict", "Ключ уже использован для другой операции.", 409)
        return result(previous)
    try:
        selected = signing.loads(token, salt=SALT, max_age=900)
    except signing.BadSignature:
        raise Problem("preview_expired", "Обновите предварительный просмотр.", 409) from None
    if selected["actor"] != actor.pk:
        raise forbidden()
    results = {}
    for company_id, version in sorted(selected["selection"]):
        if version is None:
            results[company_id] = "not_found"
            continue
        try:
            crm.transfer(actor, identity(company_id),
                         {"version": version, "manager_id": selected["manager_id"], "reason": reason})
        except Problem as error:
            results[company_id] = error.code
        else:
            results[company_id] = "applied"
    row = BulkTransfer.objects.create(actor=actor, idempotency_key=key, request_hash=digest,
                                      items=[{"id": cid, "status": results[cid]} for cid, _ in selected["selection"]])
    return result(row)
