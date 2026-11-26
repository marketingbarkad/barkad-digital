from collections import defaultdict

from django.db.models import Exists, OuterRef

from .contracts import Problem, missing
from .fulfillment import delivery_view, own_deliveries, require_role
from .partner_finance import document_metadata, latest_document_revisions, pdf_response


ROUTE_DOCUMENT_KINDS = ("waybill", "invoice", "e_invoice", "act")


def assigned_stops(user):
    require_role(user, "expediter")
    return own_deliveries(user).filter(plan__assignee=user, plan__channel="b2b")


def point(user, plan_id, site_id):
    stops = list(assigned_stops(user).filter(plan_id=plan_id, order__site_id=site_id)
                 .select_related("plan", "order__site", "order__retailreceipt").order_by("position", "pk"))
    if not stops:
        raise missing()
    documents = defaultdict(list)
    revisions = latest_document_revisions().filter(
        document__site_id=site_id, document__order_id__in=[stop.order_id for stop in stops],
        kind__in=ROUTE_DOCUMENT_KINDS,
    ).defer("payload")
    for revision in revisions:
        documents[revision.document.order_id].append(document_metadata(revision))
    return {"site_name": stops[0].order.site.name,
            "stops": [delivery_view(stop) | {"documents": documents[stop.order_id]} for stop in stops]}


def download(user, delivery_id, document_id, version):
    allowed = assigned_stops(user).filter(pk=delivery_id, order_id=OuterRef("document__order_id"),
                                          order__site_id=OuterRef("document__site_id"))
    row = latest_document_revisions().filter(Exists(allowed), document_id=document_id,
                                            kind__in=ROUTE_DOCUMENT_KINDS).first()
    if row is None or row.status != "available":
        raise missing()
    if row.version != version:
        raise Problem("document_changed", "Документ обновился. Проверьте новую версию.", 409)
    return pdf_response(row)
