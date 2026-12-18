from hashlib import sha256

from django.db import transaction
from django.db.models import Prefetch
from django.http import HttpResponse
from django.urls import reverse

from .access import staff_role
from .contracts import Problem, missing
from .media import normalize_image
from .models import Claim, ClaimPhoto
from .sales import visible_orders


MAX_PHOTOS = 3


def with_photos(claims, user):
    photos = ClaimPhoto.objects.defer("body")
    if staff_role(user) != "manager":
        photos = photos.filter(claim__user=user)
    return claims.prefetch_related(Prefetch("photos", queryset=photos, to_attr="visible_photos"))


def photo_claim(user, claim_id, *, owner_only=False, order_id=None):
    role = staff_role(user)
    claims = Claim.objects.filter(pk=claim_id)
    if role == "manager" and not owner_only:
        return claims.filter(line__order__in=visible_orders(user))
    if role or user.is_staff:
        raise missing()
    claims = claims.filter(user=user, line__order__in=visible_orders(user))
    if order_id is not None:
        claims = claims.filter(line__order_id=order_id)
    return claims


def describe(photo):
    return {"id": str(photo.pk), "url": reverse("claim_photo_file", args=(photo.claim_id, photo.pk))}


def list_photos(user, claim_id):
    claim = photo_claim(user, claim_id).first()
    if claim is None:
        raise missing()
    return {"items": [describe(photo) for photo in claim.photos.only("id", "claim_id")]}


def add_photo(user, claim_id, file, *, order_id=None):
    allowed = photo_claim(user, claim_id, owner_only=True, order_id=order_id)
    if not allowed.exists():
        raise missing()
    body, _, _ = normalize_image(file, allow_octet_stream=True)
    digest = sha256(body).hexdigest()
    with transaction.atomic():
        claim = allowed.select_for_update(of=("self",)).first()
        if claim is None:
            raise missing()
        saved = claim.photos.only("id", "claim_id").filter(digest=digest).first()
        if saved is not None:
            return describe(saved), 200
        if claim.photos.count() >= MAX_PHOTOS:
            raise Problem("claim_photo_limit", "К претензии можно прикрепить до трёх фото.", 409)
        saved = claim.photos.create(body=body, digest=digest)
    return describe(saved), 201


def file_response(user, claim_id, photo_id):
    photo = ClaimPhoto.objects.filter(
        pk=photo_id, claim__in=photo_claim(user, claim_id),
    ).only("body").first()
    if photo is None:
        raise missing()
    response = HttpResponse(bytes(photo.body), content_type="image/png")
    response["Content-Disposition"] = f'inline; filename="claim-photo-{photo.pk}.png"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response
