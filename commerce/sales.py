import hashlib
import json
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import IntegrityError, connection, transaction
from django.db.models import Count, Exists, FilteredRelation, OuterRef, Q, Subquery, Sum
from django.utils import timezone

from .access import has_partner_access, sales_companies, sites_for, staff_role
from . import catalog_browse, catalog_translations, media, pricing, referrals, shared_cart
from .contracts import Problem, bad_input, forbidden, identity, missing, natural, operation_key, phone_number, text_field
from .models import Audit, Favorite, Order, OrderLine, Outbox, Product, PromoRedemption, Site, SitePrice, StockUpdate


QUOTE_SALT = "barkad.quote.v1"
CURRENCY = "KGS"


def require_user(user):
    if user is None or not user.is_authenticated:
        raise Problem("authentication_required", "Войдите в аккаунт.", 401)


def scoped_site(user, value):
    if value is None:
        return None
    require_user(user)
    membership = sites_for(user).filter(site_id=identity(value)).first()
    if membership is None:
        raise missing()
    return membership.site


def available_for(products, *, current_order=None):
    reservations = OrderLine.objects.filter(product_id__in=[p.pk for p in products], held=True)
    if current_order is not None:
        reservations = reservations.exclude(order=current_order)
    holds = dict(reservations.values("product_id").annotate(total=Sum("quantity")).values_list("product_id", "total"))
    return {p.pk: max(0, p.available - holds.get(p.pk, 0)) for p in products}


def product_view(product, price, available, multiple=1, *, text=None):
    return {
        "id": str(product.pk), "sku": product.sku, "name": product.name, "category": product.category, "unit": product.unit,
        "description": product.description, "unit_price_minor": price, "currency": CURRENCY,
        "available": available, "multiple": multiple,
        "stock_at": product.stock_at.isoformat() if product.stock_at else None,
        "image": media.describe(product.image) if product.image_id else None,
    } | (text or {})


def product_detail(product, language, *, user=None, site=None):
    price = SitePrice.objects.filter(site=site, product=product).first() if site is not None else None
    if site is not None and price is None:
        raise missing()
    text = catalog_translations.product_texts([product], language)
    related = catalog(user, site_id=str(site.pk) if site is not None else None, category=product.category,
                      in_stock=True, limit=4, language=language,
                      exclude_product=product.pk)["items"] if product.category else []
    return product_view(product, price.amount_minor if price else product.retail_price_minor,
                        available_for([product])[product.pk], multiple=price.multiple if price else 1,
                        text=text.get(product.pk)) | {
        "characteristics": catalog_translations.characteristics(product.pk, language),
        "related_products": related,
    }


def search_products(products, query, language=None):
    if query:
        if language:
            products = catalog_translations.with_search_name(products, language)
        # SQLite's case-insensitive comparison does not casefold Cyrillic.
        if connection.vendor == "sqlite":
            needle = query.casefold()
            columns = ("sku", "name", "translated_name") if language else ("sku", "name")
            ids = [pk for pk, *names in products.values_list("pk", *columns).iterator()
                   if any(name and needle in name.casefold() for name in names)]
            products = products.filter(pk__in=ids)
        else:
            match = Q(name__icontains=query) | Q(sku__icontains=query)
            if language:
                match |= Q(translated_name__icontains=query)
            products = products.filter(match)
    return products


def catalog(user, site_id=None, query="", category="", offset=0, limit=30, *, language=None, skus=(),
            section="", sort="", in_stock=False, channel="web", exclude_product=None, categories=()):
    site = scoped_site(user, site_id)
    products = Product.objects.filter(active=True)
    if site is not None:
        products = products.alias(
            outlet_price=FilteredRelation("siteprice", condition=Q(siteprice__site=site)),
        ).filter(outlet_price__isnull=False)
    outlet_products = products if site is not None else None
    if category:
        products = products.filter(category=category)
    if categories:
        products = products.filter(category__in=categories)
    if skus:
        products = products.filter(sku__in=skus)
    if exclude_product is not None:
        products = products.exclude(pk=exclude_product)
    products = search_products(products, query, language).select_related("image").defer("image__body")
    products = catalog_browse.rank(products, section=section, sort=sort, in_stock=in_stock, channel=channel,
                                   language=language, site=site)
    page = list(products[offset:offset + limit + 1])
    page, has_next = page[:limit], len(page) > limit
    prices = {row.product_id: row for row in SitePrice.objects.filter(
        site=site, product_id__in=[p.pk for p in page],
    )} if site else {}
    stocks = available_for(page)
    texts = catalog_translations.product_texts(page, language)
    items = []
    for product in page:
        price = prices.get(product.pk)
        if site is not None and price is None:
            continue
        items.append(product_view(product, price.amount_minor if price else product.retail_price_minor,
                                  stocks[product.pk], price.multiple if price else 1, text=texts.get(product.pk)))
    result = {"items": items, "next_offset": offset + limit if has_next else None}
    if outlet_products is not None:
        result["categories"] = list(outlet_products.exclude(category="").order_by("category")
                                    .values_list("category", flat=True).distinct())
    return result


def requested_lines(data, *, allow_empty=False):
    rows = data.get("lines")
    minimum = 0 if allow_empty else 1
    if not isinstance(rows, list) or not minimum <= len(rows) <= shared_cart.MAX_LINES:
        raise bad_input("lines")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise bad_input("lines")
        sku = text_field(row, "sku", 64)
        if sku in result:
            raise bad_input("lines")
        result[sku] = natural(row, "quantity", maximum=shared_cart.MAX_QUANTITY)
    return result


def calculate(quantities, site, *, lock=False, current_order=None):
    requested = Q(active=True, sku__in=quantities)
    # Old and new reservations must be changed while holding the same product locks as checkout.
    if current_order is not None:
        requested |= Q(pk__in=current_order.lines.values("product_id"))
    products = Product.objects.filter(requested).order_by("pk")
    if lock:
        products = products.select_for_update()
    products = [product for product in products if product.active and product.sku in quantities]
    if len(products) != len(quantities):
        absent = sorted(set(quantities) - {p.sku for p in products})
        raise Problem("product_unavailable", "Товар снят с продажи.", 409, field_errors={"lines": absent})
    prices = SitePrice.objects.filter(site=site, product__in=products).order_by("product_id") if site else None
    if lock and prices is not None:
        prices = prices.select_for_update()
    price_map = {} if prices is None else {row.product_id: row for row in prices}
    stock = available_for(products, current_order=current_order)
    lines = []
    for product in products:
        quantity = quantities[product.sku]
        price = price_map.get(product.pk)
        if site and price is None:
            raise Problem("price_unavailable", "Для товара не назначена оптовая цена.", 409,
                          field_errors={"lines": [product.sku]})
        if price and quantity % price.multiple:
            raise Problem("invalid_multiple", "Количество должно соответствовать фасовке.",
                          field_errors={"lines": [product.sku]})
        if quantity > stock[product.pk]:
            raise Problem("insufficient_stock", "Доступное количество изменилось.", 409,
                          field_errors={"lines": [product.sku]})
        lines.append({
            "sku": product.sku, "name": product.name, "unit": product.unit, "quantity": quantity,
            "unit_price_minor": price.amount_minor if price else product.retail_price_minor,
        })
    return sorted(lines, key=lambda row: row["sku"]), {p.sku: p for p in products}


def amount(lines):
    return sum(line["unit_price_minor"] * line["quantity"] for line in lines)


def quote(user, data):
    require_user(user)
    if staff_role(user):
        raise forbidden()
    site = scoped_site(user, data.get("site_id"))
    if site is None and has_partner_access(user):
        raise bad_input("site_id")
    quantities = requested_lines(data)
    cart_version = None
    if "cart_version" in data:
        if site is not None:
            raise bad_input("cart_version")
        cart_version = natural(data, "cart_version", 0)
        shared_cart.verify(user, cart_version, quantities)
    lines, products = calculate(quantities, site)
    _, _, terms = pricing.terms_for(user, site, lines, products, amount(lines), pricing.code_from(data),
                                    data.get("delivery_window_id"),
                                    address=text_field(data, "address", 400, required=False) or None)
    bonus = natural(data, "bonus_minor", 0, 10**12) if "bonus_minor" in data else 0
    if bonus:
        referrals.wallet_for_spend(user, site, bonus, total(terms))
        terms["bonus_minor"] = bonus
    snapshot = {"user": user.pk, "site": str(site.pk) if site else None, "lines": lines, "pricing": terms}
    if cart_version is not None:
        snapshot["cart_version"] = cart_version
    signed = signing.dumps(snapshot, salt=QUOTE_SALT, compress=True)
    return {"quote": signed, "lines": lines, "total_minor": total(terms), "currency": CURRENCY,
            "expires_in": 600, **terms}


def total(terms):
    return terms["subtotal_minor"] - terms["discount_minor"] + terms["delivery_fee_minor"] - terms.get("bonus_minor", 0)


def audit(order, actor, action, previous, current, reason="", *, delivery=None):
    return Audit.objects.create(order=order, actor=actor, action=action, previous=previous, current=current,
                                reason=reason, delivery=delivery)


def order_view(order):
    return {
        "id": str(order.pk), "site_id": str(order.site_id) if order.site_id else None,
        "status": order.status, "payment_status": order.payment_status, "exchange_status": order.exchange_status,
        "source_channel": order.source_channel,
        "total_minor": order.total_minor, "currency": CURRENCY, "address": order.address, "pricing": order.pricing,
        "version": order.version, "created_at": order.created_at.isoformat(),
        "lines": list(order.lines.order_by("sku").values("sku", "name", "unit", "quantity", "unit_price_minor")),
    }


def office_orders(user):
    require_user(user)
    if staff_role(user) == "director":
        return Order.objects.all()
    sites = Site.objects.filter(company__in=sales_companies(user))
    return Order.objects.filter(Q(site__isnull=True) | Q(site_id__in=sites.values("pk")))


def visible_orders(user):
    require_user(user)
    if staff_role(user) == "manager":
        return office_orders(user)
    if staff_role(user):
        raise forbidden()
    if has_partner_access(user):
        return Order.objects.filter(site_id__in=sites_for(user).values("site_id"))
    return Order.objects.filter(user=user, site__isnull=True)


def partner_purchase_overview(user, site):
    until = timezone.localdate()
    since = until - timedelta(days=29)
    rows = visible_orders(user).filter(site=site, created_at__date__range=(since, until))
    metrics = rows.aggregate(
        orders=Count("pk"),
        ordered_total_minor=Sum("total_minor", filter=~Q(status="cancelled"), default=0),
        in_progress=Count("pk", filter=~Q(status__in=("fulfilled", "cancelled"))),
    )
    return {"since": since, "until": until, "metrics": metrics,
            "recent_orders": rows.order_by("-created_at", "pk")[:5]}


def search_orders(rows, query):
    if not query:
        return rows
    lines = OrderLine.objects.filter(order_id=OuterRef("pk")).filter(
        Q(sku__icontains=query) | Q(name__icontains=query),
    )
    try:
        order_id = uuid.UUID(query)
    except ValueError:
        return rows.filter(Exists(lines))
    return rows.filter(Q(pk=order_id) | Exists(lines))


def recommendations(user, language):
    options = {"language": language, "sort": "popular", "in_stock": True, "limit": 6}
    if user is not None and referrals.retail(user):
        purchased = OrderLine.objects.filter(order__user=user, order__site__isnull=True,
                                             order__status="fulfilled", quantity__gt=0)
        favorites = Favorite.objects.filter(user=user, product__active=True)
        categories = set(purchased.values_list("product__category", flat=True).distinct())
        categories.update(favorites.values_list("product__category", flat=True).distinct())
        categories.discard("")
        if categories:
            matched = catalog(None, categories=categories, **options)["items"]
            if matched:
                return matched
    return catalog(None, **options)["items"]


def buy_again(user, language):
    purchases = OrderLine.objects.filter(
        order__user=user, order__site__isnull=True, order__status="fulfilled",
    ).order_by("-order__created_at", "-pk")
    latest = purchases.filter(product_id=OuterRef("product_id")).values("pk")[:1]
    lines = list(purchases.filter(pk=Subquery(latest))
                 .select_related("product", "product__image").defer("product__image__body")[:6])
    active = [line.product for line in lines if line.product.active]
    stocks = available_for(active)
    texts = catalog_translations.product_texts(active, language)
    items = []
    for line in lines:
        product = line.product
        if product.active:
            item = product_view(product, product.retail_price_minor, stocks[product.pk], text=texts.get(product.pk))
        else:
            item = {"sku": line.sku, "name": line.name, "unit": line.unit, "unit_price_minor": None, "available": 0}
        items.append(item | {"withdrawn": not product.active, "previous_unit_price_minor": line.unit_price_minor})
    return items


def repeat_order(user, order_id):
    order = visible_orders(user).filter(pk=identity(order_id)).first()
    if order is None:
        raise missing()
    if staff_role(user):
        raise forbidden()
    lines = list(order.lines.order_by("sku"))
    products = Product.objects.filter(pk__in=[line.product_id for line in lines], active=True).in_bulk()
    available = available_for(list(products.values()))
    prices = {row.product_id: row for row in SitePrice.objects.filter(site_id=order.site_id, product_id__in=products)}
    result = []
    for line in lines:
        product = products.get(line.product_id)
        site_price = prices.get(line.product_id)
        item = {"sku": line.sku, "name": line.name, "quantity": line.quantity,
                "unit": line.unit, "unit_price_minor": None, "previous_unit_price_minor": line.unit_price_minor,
                "available": 0, "multiple": 1, "changes": []}
        if product is None:
            item["changes"].append("product_unavailable")
        elif order.site_id and site_price is None:
            item["changes"].append("price_unavailable")
        else:
            price = site_price.amount_minor if site_price else product.retail_price_minor
            multiple = site_price.multiple if site_price else 1
            stock = available[product.pk]
            item.update(name=product.name, sku=product.sku, unit=product.unit, unit_price_minor=price,
                        available=stock, multiple=multiple)
            if price != line.unit_price_minor:
                item["changes"].append("price_changed")
            if multiple > 1 and line.quantity % multiple:
                item["changes"].append("multiple_changed")
            if line.quantity > stock:
                item["changes"].append("insufficient_stock")
        result.append(item)
    return {"site_id": str(order.site_id) if order.site_id else None, "currency": CURRENCY, "items": result}


@transaction.atomic
def checkout(user, data, key, *, source_channel=Order.SourceChannel.UNKNOWN):
    from . import gopay

    require_user(user)
    if staff_role(user):
        raise forbidden()
    operation_key(key)
    normalized = {
        "quote": text_field(data, "quote", 32000), "contact": phone_number(data, "contact"),
        "address": text_field(data, "address", 400),
        "payment_method": text_field(data, "payment_method", 32),
        "comment": text_field(data, "comment", 500, required=False),
    }
    fingerprint = hashlib.sha256(json.dumps(normalized, sort_keys=True).encode()).hexdigest()
    get_user_model().objects.select_for_update().get(pk=user.pk)
    replay = Order.objects.filter(user=user, idempotency_key=key).first()
    if replay is not None:
        if replay.request_hash != fingerprint:
            raise Problem("idempotency_conflict", "Ключ уже использован для другого заказа.", 409)
        if replay.site_id:
            scoped_site(user, replay.site_id)
        return {**replay.initial_result, "source_channel": replay.source_channel}, 200
    if not settings.BARKAD_DEMO and not settings.BARKAD_ENABLE_CHECKOUT:
        raise Problem("checkout_unavailable", "Оформление временно недоступно.", 503)
    method = normalized["payment_method"]
    if method != "cash_on_delivery" and (method != "gopay" or not gopay.enabled()):
        raise bad_input("payment_method")
    try:
        snapshot = signing.loads(normalized["quote"], salt=QUOTE_SALT, max_age=600)
    except signing.BadSignature:
        raise Problem("quote_expired", "Пересчитайте корзину.", 409) from None
    if snapshot["user"] != user.pk:
        raise forbidden()
    site = scoped_site(user, snapshot["site"])
    if site is None and has_partner_access(user):
        raise bad_input("site_id")
    quantities = {line["sku"]: line["quantity"] for line in snapshot["lines"]}
    cart = None
    if "cart_version" in snapshot:
        cart = shared_cart.verify(user, snapshot["cart_version"], quantities)
    lines, products = calculate(quantities, site, lock=True)
    if snapshot["lines"] != lines:
        raise Problem("quote_changed", "Условия изменились. Пересчитайте корзину.", 409)
    quoted_terms = snapshot.get("pricing", {})
    quoted_window = quoted_terms.get("delivery_window") or {}
    window, promo, terms = pricing.terms_for(
        user, site, lines, products, amount(lines), quoted_terms.get("promo_code", ""),
        quoted_window.get("id"), address=normalized["address"], lock=True,
    )
    bonus = quoted_terms.get("bonus_minor", 0)
    wallet = referrals.wallet_for_spend(user, site, bonus, total(terms), lock=True)
    if bonus:
        terms["bonus_minor"] = bonus
    if quoted_terms and quoted_terms != terms:
        raise Problem("quote_changed", "Условия изменились. Пересчитайте корзину.", 409)
    payable = total(terms)
    if bonus and payable == 0:
        method = "bonuses"
    if method == "gopay" and not 1 <= payable <= gopay.MAX_MINOR:
        raise Problem("payment_amount", "Сумма вне диапазона GoPay.", 409)
    order = Order.objects.create(
        user=user, site=site, contact=normalized["contact"], address=normalized["address"],
        comment=normalized["comment"], total_minor=payable, pricing=terms,
        delivery_window=window, payment_method=method, payment_status="paid" if method == "bonuses" else "unpaid",
        idempotency_key=key, request_hash=fingerprint, source_channel=source_channel,
    )
    OrderLine.objects.bulk_create([
        OrderLine(order=order, product=products[line["sku"]], **line) for line in lines
    ])
    if promo:
        PromoRedemption.objects.create(promo=promo, order=order, user=user, discount_minor=terms["discount_minor"])
    if wallet is not None:
        referrals.post_entry(wallet, order, "spend", -bonus)
    result = order_view(order)
    order.initial_result = result
    order.save(update_fields=("initial_result",))
    Outbox.objects.create(order=order, payload={
        "order_id": str(order.pk), "site_id": result["site_id"], "currency": CURRENCY,
        "total_minor": order.total_minor, "pricing": terms, "lines": lines, "contact": order.contact,
        "address": order.address, "payment_method": order.payment_method,
        "comment": order.comment,
        "created_at": result["created_at"],
    })
    audit(order, user, "accept", "", order.status)
    if cart is not None:
        shared_cart.save(cart, {})
    return result, 201


class InvalidStockOrderReference(Problem):
    pass


@transaction.atomic
def apply_stock(data):
    external_id = text_field(data, "external_id", 160)
    available = natural(data, "available", minimum=0)
    version = natural(data, "version", maximum=9_223_372_036_854_775_807)
    product = Product.objects.select_for_update().filter(external_id=external_id).first()
    if product is None:
        raise missing()
    if version <= product.stock_version:
        if version == product.stock_version and available != product.available:
            raise Problem("external_version_conflict", "Версия остатка уже использована.", 409)
        return {"applied": False, "version": product.stock_version}
    order_ids = data.get("reflected_order_ids", [])
    if not isinstance(order_ids, list) or len(order_ids) > 300:
        raise bad_input("reflected_order_ids")
    try:
        ids = [identity(value) for value in order_ids]
    except Problem as error:
        raise InvalidStockOrderReference(error.code, str(error), error.status) from None
    released_lines = OrderLine.objects.filter(
        product=product, order_id__in=ids, held=True, order__exchange_status="acknowledged",
    ).update(held=False)
    applied_at = timezone.now()
    StockUpdate.objects.create(
        product_id=product.pk, external_id=external_id, sku=product.sku,
        previous_version=product.stock_version, version=version,
        previous_available=product.available, available=available,
        released_lines=released_lines, applied_at=applied_at,
    )
    product.available = available
    product.stock_version = version
    product.stock_at = applied_at
    product.save(update_fields=("available", "stock_version", "stock_at"))
    return {"applied": True, "version": version}


@transaction.atomic
def acknowledge(order_event, data):
    external_id = text_field(data, "external_id", 160)
    event = Outbox.objects.select_for_update().filter(pk=identity(order_event)).first()
    if event is None:
        raise missing()
    if event.state == "cancelled":
        raise Problem("exchange_conflict", "Сообщение отменено до отправки.", 409)
    if event.external_id == external_id:
        return {"acknowledged": True, "external_id": external_id}
    if event.external_id or Outbox.objects.filter(external_id=external_id).exists():
        raise Problem("exchange_conflict", "Сообщение уже связано с документом 1С.", 409)
    try:
        with transaction.atomic():
            event.external_id = external_id
            event.acknowledged_at = timezone.now()
            event.state = "acknowledged"
            event.error_code = ""
            event.version += 1
            event.updated_at = event.acknowledged_at
            event.save(update_fields=("external_id", "acknowledged_at", "state", "error_code", "version", "updated_at"))
    except IntegrityError:
        raise Problem("exchange_conflict", "Документ 1С уже связан с другим заказом.", 409) from None
    order = Order.objects.select_for_update().get(pk=event.order_id)
    previous = order.exchange_status
    order.exchange_status = "acknowledged"
    order.save(update_fields=("exchange_status",))
    audit(order, None, "1c_ack", previous, "acknowledged")
    return {"acknowledged": True, "external_id": external_id}
