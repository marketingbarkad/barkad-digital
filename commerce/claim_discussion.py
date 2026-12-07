from django.db import transaction

from .access import staff_role
from .claims import visible_claims
from .contracts import Problem, missing, operation_key, text_field
from .models import Audit


COMMENT_EVENT = "claim_comment"


def allowed_claims(user):
    role = staff_role(user)
    if role != "manager" and (role or user.is_staff):
        raise missing()
    claims = visible_claims(user).filter(line__order__site__isnull=False)
    return claims if role == "manager" else claims.filter(user=user)


def claim_for(user, claim_id):
    claim = allowed_claims(user).filter(pk=claim_id).first()
    if claim is None:
        raise missing()
    return claim


def describe(comment):
    return {"id": str(comment.pk), "author": comment.author, "body": comment.body,
            "created_at": comment.created_at.isoformat()}


@transaction.atomic
def add_comment(user, claim_id, data, key):
    claim = allowed_claims(user).select_for_update(of=("self",)).filter(pk=claim_id).first()
    if claim is None:
        raise missing()
    operation_key(key)
    body = text_field(data, "body", 1000)
    comment = claim.comments.filter(actor=user, idempotency_key=key).first()
    if comment is not None:
        if comment.body != body:
            raise Problem("idempotency_conflict", "Ключ уже использован для другого комментария.", 409)
        return comment, 200
    role = "manager" if staff_role(user) == "manager" else "partner"
    comment = claim.comments.create(actor=user, author=role, body=body, idempotency_key=key)
    order = claim.line.order
    recipient = claim.user if role == "manager" else order.site.company.manager
    if recipient and recipient.is_active and recipient.pk != user.pk and staff_role(recipient) == (
        None if role == "manager" else "manager"
    ):
        Audit.objects.create(order=order, claim=claim, actor=user, recipient=recipient, action=COMMENT_EVENT)
    return comment, 201
