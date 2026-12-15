from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from . import catalog_translations
from .contracts import Problem, bad_input, forbidden, natural, text_field
from .models import Product, SharedCart
from .referrals import retail


MAX_LINES = 50
MAX_QUANTITY = 10000


def current(user):
    if not retail(user):
        raise forbidden()
    return SharedCart.objects.filter(user=user).first() or SharedCart(user=user)


def view(cart, language=None):
    products = list(Product.objects.filter(sku__in=cart.quantities).values_list(
        "pk", "sku", "name", "active", "retail_price_minor",
    ))
    texts = catalog_translations.published_products([product[0] for product in products], language)
    names = {sku: texts.get(pk, {}).get("name", name) for pk, sku, name, _, _ in products}
    prices = {sku: price for _, sku, _, active, price in products if active}
    lines = []
    for sku, quantity in cart.quantities.items():
        line = {"sku": sku, "name": names.get(sku, sku), "quantity": quantity}
        if sku in prices:
            line["unit_price_minor"] = prices[sku]
        lines.append(line)
    return {"version": cart.version, "lines": lines}


def read(user, language=None):
    return view(current(user), language)


def save(cart, quantities):
    if quantities != cart.quantities:
        cart.quantities = quantities
        cart.version += 1
        cart.changed_at = timezone.now()
        cart.save()


@transaction.atomic
def change(user, data, language=None):
    from .sales import available_for, requested_lines

    if not retail(user):
        raise forbidden()
    version = natural(data, "version", 0)
    action = text_field(data, "action", 12)
    # The same lock also protects checkout and the first write for an account.
    get_user_model().objects.select_for_update().get(pk=user.pk)
    cart = current(user)
    if version != cart.version:
        raise Problem("version_conflict", "Корзина изменилась. Данные обновлены.", 409, current_version=cart.version)
    if action in {"adjust", "add_product"}:
        sku = text_field(data, "sku", 64)
        adding = action == "add_product"
        delta = natural(data, "delta", 1 if adding else -MAX_QUANTITY, MAX_QUANTITY)
        if not delta:
            raise bad_input("delta")
        quantities = dict(cart.quantities)
        quantity = quantities.get(sku, 0) + delta
        if adding:
            product = Product.objects.filter(sku=sku, active=True).first()
            if product is None or quantity > available_for([product])[product.pk]:
                raise Problem("out_of_stock", "Недостаточно товара в наличии.", 409)
            if ("expected_unit_price_minor" in data and
                    natural(data, "expected_unit_price_minor", 0) != product.retail_price_minor):
                raise Problem("price_changed", "Цена изменилась. Обновите страницу и проверьте цену.", 409)
        if quantity > MAX_QUANTITY:
            raise bad_input("quantity")
        if quantity > 0:
            quantities[sku] = quantity
        else:
            quantities.pop(sku, None)
    elif action in {"replace", "merge", "import"}:
        lines = requested_lines(data, allow_empty=True)
        if action == "import" and cart.version != 0:
            return view(cart, language)
        quantities = cart.quantities | lines if action == "merge" else lines
    else:
        raise bad_input("action")
    if len(quantities) > MAX_LINES:
        raise Problem("cart_limit", "Корзина вмещает до 50 позиций. Уберите часть товаров.", 409)
    save(cart, quantities)
    return view(cart, language)


def verify(user, version, quantities):
    cart = current(user)
    if cart.version != version or cart.quantities != quantities:
        raise Problem("cart_changed", "Корзина изменилась. Проверьте товары и пересчитайте заказ.", 409,
                      current_version=cart.version)
    return cart
