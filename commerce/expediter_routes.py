from collections import defaultdict

from django.db import transaction
from django.db.models import Exists, OuterRef

from . import delivery_review
from .contracts import Problem, bad_input, missing, text_field
from .fulfillment import conflict, delivery_view, own_deliveries, require_role
from .models import Order
from .partner_finance import document_metadata, pdf_response
from .sales import audit


def assigned_stops(user):
    require_role(user, "expediter")
    return own_deliveries(user).filter(plan__assignee=user, plan__channel="b2b")


def point(user, plan_id, site_id):
    stops = list(assigned_stops(user).filter(plan_id=plan_id, order__site_id=site_id)
                 .select_related("plan", "order__site", "order__retailreceipt").order_by("position", "pk"))
    if not stops:
        raise missing()
    documents = defaultdict(list)
    revisions = delivery_review.revisions().filter(
        document__site_id=site_id, document__order_id__in=[stop.order_id for stop in stops],
    ).defer("payload")
    for revision in revisions:
        documents[revision.document.order_id].append(document_metadata(revision))
    results = []
    for stop in stops:
        view = delivery_view(stop)
        view["documents"] = documents[stop.order_id]
        if stop.status in delivery_review.ACTIVE_STATUSES:
            view["review"] = delivery_review.state(stop, view["lines"], view["documents"])
        results.append(view)
    return {"site_name": stops[0].order.site.name, "stops": results}


@transaction.atomic
def confirm_review(user, delivery_id, data):
    # Restrict FOR UPDATE to the delivery row. The route may be nullable for other deliveries.
    stop = assigned_stops(user).select_for_update(of=("self",)).filter(pk=delivery_id).first()
    if stop is None:
        raise missing()
    if stop.status not in delivery_review.ACTIVE_STATUSES:
        raise conflict("Поставка уже завершена.")
    submitted = text_field(data, "fingerprint", 64)
    if len(submitted) != 64 or any(char not in "0123456789abcdef" for char in submitted):
        raise bad_input("fingerprint")
    order = Order.objects.select_for_update().get(pk=stop.order_id)
    review = delivery_review.current(stop, order)
    if submitted != review["fingerprint"]:
        raise Problem("delivery_review_changed", "Состав или документы изменились. Проверьте поставку ещё раз.", 409)
    if review["required"]:
        stop.reviewed_content_hash = submitted
        stop.save(update_fields=("reviewed_content_hash",))
        audit(order, user, "delivery_review_confirmed", "required", "confirmed", submitted, delivery=stop)
    return review | {"required": False}


def download(user, delivery_id, document_id, version):
    allowed = assigned_stops(user).filter(pk=delivery_id, order_id=OuterRef("document__order_id"),
                                          order__site_id=OuterRef("document__site_id"))
    row = delivery_review.revisions().filter(Exists(allowed), document_id=document_id).first()
    if row is None or row.status != "available":
        raise missing()
    if row.version != version:
        raise Problem("document_changed", "Документ обновился. Проверьте новую версию.", 409)
    return pdf_response(row)
