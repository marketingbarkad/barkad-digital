from django.conf import settings
from django.db import IntegrityError, transaction

from .contracts import Problem, forbidden, missing, text_field
from .models import Order, Outbox, RetailReceipt


CONFIRM_RECEIPT = "commerce.confirm_word_purchase"


def eligible_order(order):
    return (order.site_id is None and order.status == "fulfilled" and order.exchange_status == "acknowledged"
            and Outbox.objects.filter(order=order).exists())


def confirmed_payment(order):
    return order.payment_status == "paid" or (
        settings.BARKAD_DEMO and order.payment_status == "test_paid" and order.payment_method == "gopay"
    )


def merchandise_minor(order):
    return max(0, order.total_minor + order.pricing.get("bonus_minor", 0) - order.pricing.get("delivery_fee_minor", 0))


def apply_rewards(order):
    from . import referrals, word_campaign

    award = word_campaign.award(order)
    credit = referrals.credit_first_purchase(order)
    return award, credit


def after_delivery(order):
    if eligible_order(order) and confirmed_payment(order):
        return apply_rewards(order)
    return None, None


@transaction.atomic
def confirm_cash(actor, order_id, data):
    if not actor.has_perm(CONFIRM_RECEIPT):
        raise forbidden()
    order = Order.objects.select_for_update().filter(pk=order_id, payment_method="cash_on_delivery").first()
    if order is None:
        raise missing()
    if not eligible_order(order):
        raise Problem("receipt_ineligible", "Подтверждение доступно для доставленного розничного онлайн-заказа.", 409)
    reference = text_field(data, "receipt", 100)
    try:
        with transaction.atomic():
            saved, _ = RetailReceipt.objects.get_or_create(order=order, defaults={"reference": reference, "actor": actor})
    except IntegrityError:
        raise Problem("duplicate_receipt", "Номер чека уже использован.", 409) from None
    if saved.reference != reference:
        raise Problem("duplicate_receipt", "По заказу уже записан другой чек.", 409)
    award, credit = apply_rewards(order)
    if award is None and credit is None:
        raise Problem("rewards_ineligible", "По этому заказу нет начислений по условиям действующих программ.", 409)
    return award, credit
