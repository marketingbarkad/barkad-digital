import hashlib
import json

from .contracts import Problem
from .partner_finance import document_metadata, latest_document_revisions


DOCUMENT_KINDS = ("waybill", "invoice", "e_invoice", "act")
ACTIVE_STATUSES = ("assigned", "collected", "in_transit")


def revisions():
    return latest_document_revisions().filter(kind__in=DOCUMENT_KINDS)


def order_lines(order):
    return list(order.lines.order_by("sku").values("sku", "name", "quantity", "unit"))


def state(delivery, lines, documents):
    versions = sorted((doc["id"], doc["version"]) for doc in documents)
    payload = json.dumps([str(delivery.pk), lines, versions], sort_keys=True, ensure_ascii=False)
    fingerprint = hashlib.sha256(payload.encode()).hexdigest()
    return {"fingerprint": fingerprint, "required": delivery.reviewed_content_hash != fingerprint}


def current(delivery, order):
    documents = revisions().filter(document__order=order, document__site_id=order.site_id).defer("payload")
    return state(delivery, order_lines(order), [document_metadata(row) for row in documents])


def require_current(delivery, order):
    if current(delivery, order)["required"]:
        raise Problem("delivery_review_required",
                      "Откройте точку во вкладке «Маршрут» и подтвердите проверку состава и документов.", 409)
