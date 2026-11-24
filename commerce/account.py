from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F

from . import catalog_translations
from .access import has_partner_access, staff_role
from .contracts import Problem, bad_input, check_version, forbidden, missing, text_field
from .models import ContentPage, CustomerProfile, Favorite, Product, SavedAddress
from .sales import available_for, product_view


def customer_only(user):
    if staff_role(user) or has_partner_access(user):
        raise forbidden()


def bool_field(data, field, default=None):
    value = data.get(field, default)
    if type(value) is not bool:
        raise bad_input(field)
    return value


def lock_user(user):
    get_user_model().objects.select_for_update().get(pk=user.pk)


def profile(user, row=None):
    customer_only(user)
    row = row or CustomerProfile.objects.filter(user=user).first()
    events = [] if row is None else [
        {"allowed": event.allowed, "created_at": event.created_at.isoformat()}
        for event in row.consents.order_by("-created_at", "-pk")[:30]
    ]
    return {
        "phone": user.username.removeprefix("customer:") if user.username.startswith("customer:") else None,
        "name": row.name if row else "", "language": row.language if row else "ru",
        "marketing_opt_in": row.marketing_opt_in if row else False, "version": row.version if row else 1,
        "consent_history": events,
    }


@transaction.atomic
def update_profile(user, data):
    customer_only(user)
    name = text_field(data, "name", 120, required=False)
    language = text_field(data, "language", 2)
    if language not in ContentPage.Language.values:
        raise bad_input("language")
    lock_user(user)
    row, _ = CustomerProfile.objects.get_or_create(user=user)
    check_version(row, data)
    allowed = bool_field(data, "marketing_opt_in")
    if allowed != row.marketing_opt_in:
        row.consents.create(allowed=allowed)
    row.name, row.language, row.marketing_opt_in = name, language, allowed
    row.version += 1
    row.save(update_fields=("name", "language", "marketing_opt_in", "version"))
    return profile(user, row)


@transaction.atomic
def update_language(user, data):
    customer_only(user)
    language = data.get("language")
    if language not in ContentPage.Language.values:
        raise bad_input("language")
    lock_user(user)
    row, _ = CustomerProfile.objects.get_or_create(user=user)
    if row.language != language:
        row.language = language
        row.version += 1
        row.save(update_fields=("language", "version"))


def address_queryset(user):
    customer_only(user)
    return SavedAddress.objects.filter(user=user, active=True).order_by("-is_default", "label", "pk")


def address_view(row):
    return {"id": str(row.pk), "label": row.label, "address": row.address, "is_default": row.is_default,
            "version": row.version, "active": row.active}


@transaction.atomic
def address_write(user, data, address_id=None, *, archive=False):
    rows = address_queryset(user)
    lock_user(user)
    row = None
    if address_id is not None:
        row = rows.filter(pk=address_id).first()
        if row is None:
            raise missing()
        check_version(row, data)
    if archive:
        row.active = row.is_default = False
        row.version += 1
        row.save(update_fields=("active", "is_default", "version"))
        return address_view(row)
    label = text_field(data, "label", 80)
    address = text_field(data, "address", 400)
    preferred = bool_field(data, "is_default", False)
    if row is None and rows.count() >= 15:
        raise Problem("address_limit", "Сохранено максимальное число адресов.", 409)
    if preferred:
        rows.filter(is_default=True).exclude(pk=row.pk if row else None).update(is_default=False, version=F("version") + 1)
    if row is None:
        row = SavedAddress.objects.create(user=user, label=label, address=address, is_default=preferred)
        return address_view(row), 201
    row.label, row.address, row.is_default = label, address, preferred
    row.version += 1
    row.save(update_fields=("label", "address", "is_default", "version"))
    return address_view(row)


def favorite_feed(user, offset, limit, *, language=None):
    customer_only(user)
    queryset = (Product.objects.filter(favorite__user=user, active=True)
                .select_related("image").defer("image__body").order_by("sku"))
    rows = list(queryset[offset:offset + limit + 1])
    page = rows[:limit]
    available = available_for(page)
    texts = catalog_translations.product_texts(page, language)
    return {"items": [product_view(row, row.retail_price_minor, available[row.pk], text=texts.get(row.pk))
                      for row in page],
            "next_offset": offset + limit if len(rows) > limit else None}


def favorite_write(user, data):
    customer_only(user)
    sku = text_field(data, "sku", 64)
    selected = bool_field(data, "selected")
    product = Product.objects.filter(sku=sku).first()
    if product is None or (selected and not product.active):
        raise missing()
    if selected:
        Favorite.objects.get_or_create(user=user, product=product)
    else:
        Favorite.objects.filter(user=user, product=product).delete()
    return {"sku": sku, "selected": selected}
