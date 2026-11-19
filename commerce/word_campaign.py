import re
import unicodedata
from collections import Counter
from decimal import Decimal
from secrets import choice

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .access import has_partner_access, staff_role
from .contracts import Problem, bad_input, check_version, forbidden, missing, natural, text_field
from .models import Order, Outbox, Product, WordAward, WordCampaign, WordPrize


MANAGE = "commerce.manage_word_campaign"
CONFIRM = "commerce.confirm_word_purchase"


def conflict(message):
    return Problem("word_campaign_conflict", message, 409)


def require(user, permission):
    if not user.has_perm(permission):
        raise forbidden()


def som_minor(data, key):
    value = text_field(data, key, 12).replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", value):
        raise bad_input(key)
    minor = int(Decimal(value) * 100)
    if minor <= 0:
        raise bad_input(key)
    return minor


def local_date(data, key):
    try:
        value = parse_datetime(text_field(data, key, 40))
    except ValueError:
        raise bad_input(key) from None
    if value is None:
        raise bad_input(key)
    return timezone.make_aware(value) if timezone.is_naive(value) else value


def round_values(data):
    word = unicodedata.normalize("NFC", text_field(data, "word", 12).upper())
    rare = unicodedata.normalize("NFC", text_field(data, "rare_letter", 2).upper())
    rarest = unicodedata.normalize("NFC", text_field(data, "rarest_letter", 2).upper())
    if (not word.isalpha() or not 3 <= len(word) <= 12 or len(rare) != 1 or len(rarest) != 1
            or rare == rarest or word.count(rare) != 1 or word.count(rarest) != 1):
        raise bad_input("word/rare_letter/rarest_letter")
    rare_every = natural(data, "rare_every", 2)
    rarest_every = natural(data, "rarest_every", 3)
    if rarest_every <= rare_every:
        raise bad_input("rarest_every")
    starts, ends = local_date(data, "starts_at"), local_date(data, "ends_at")
    if starts >= ends:
        raise bad_input("ends_at")
    return {
        "title": text_field(data, "title", 120), "word": word, "rare_letter": rare, "rarest_letter": rarest,
        "minimum_minor": som_minor(data, "minimum_som"), "rare_every": rare_every, "rarest_every": rarest_every,
        "starts_at": starts, "ends_at": ends, "prize_title": text_field(data, "prize_title", 120),
        "prize_details": text_field(data, "prize_details", 400, required=False),
        "prize_limit": natural(data, "prize_limit") if data.get("prize_limit") is not None else None,
    }


def rounds():
    return WordCampaign.objects.order_by("-starts_at", "-pk")


def locked_round(pk, data):
    row = WordCampaign.objects.select_for_update().filter(pk=pk).first()
    if row is None:
        raise missing()
    check_version(row, data)
    return row


@transaction.atomic
def save(user, data, pk=None):
    require(user, MANAGE)
    if pk is None:
        return WordCampaign.objects.create(**round_values(data))
    row = locked_round(pk, data)
    if row.status != WordCampaign.Status.DRAFT:
        raise conflict("Опубликованные условия зафиксированы. Создайте новый раунд.")
    for field, value in round_values(data).items():
        setattr(row, field, value)
    row.version += 1
    row.save()
    return row


@transaction.atomic
def publish(user, pk, data):
    require(user, MANAGE)
    row = locked_round(pk, data)
    now = timezone.now()
    if row.status != WordCampaign.Status.DRAFT or row.ends_at <= now:
        raise conflict("Публикация доступна для черновика с действующим сроком.")
    items = Product.objects.filter(active=True).order_by("sku").values("sku", "name")
    row.prize_items = [{**item, "quantity": 1} for item in items]
    if not row.prize_items:
        raise conflict("Добавьте в каталог продукцию для призовой корзины.")
    row.status = WordCampaign.Status.ACTIVE
    row.published_by = user
    row.published_at = now
    row.version += 1
    try:
        with transaction.atomic():
            row.save(update_fields=("status", "published_by", "published_at", "prize_items", "version"))
    except IntegrityError:
        raise conflict("Сначала завершите предыдущий раунд.") from None
    return row


@transaction.atomic
def close(user, pk, data):
    require(user, MANAGE)
    row = locked_round(pk, data)
    if row.status != WordCampaign.Status.ACTIVE:
        raise conflict("Завершить можно опубликованный раунд.")
    row.status = WordCampaign.Status.CLOSED
    row.version += 1
    row.save(update_fields=("status", "version"))
    return row


def published():
    return WordCampaign.objects.filter(status=WordCampaign.Status.ACTIVE).first()


def round_view(row):
    now = timezone.now()
    available = row.status == WordCampaign.Status.ACTIVE and row.starts_at <= now < row.ends_at
    return {
        "id": str(row.pk), "title": row.title, "word": row.word, "minimum_minor": row.minimum_minor,
        "currency": "KGS", "rare_letter": row.rare_letter, "rare_every": row.rare_every,
        "rarest_letter": row.rarest_letter, "rarest_every": row.rarest_every, "starts_at": row.starts_at,
        "ends_at": row.ends_at, "accepting_orders": available and prize_available(row),
        "prize": {"name": row.prize_title, "details": row.prize_details, "items": row.prize_items,
                  "limit": row.prize_limit},
    }


def prize_view(prize):
    return {"id": str(prize.pk), "status": "handed_over" if prize.handed_at else "pending",
            "awarded_at": prize.created_at, "handed_at": prize.handed_at}


def collected_slots(word, counts):
    remaining = Counter(counts)
    slots = []
    for letter in word:
        slots.append({"letter": letter, "collected": remaining[letter] > 0})
        remaining[letter] -= 1
    return slots


def progress(user, campaign_id=None):
    if user.is_staff or staff_role(user) or has_partner_access(user):
        raise forbidden()
    participated = rounds().filter(awards__order__user=user).distinct()
    if campaign_id is None:
        row = published() or participated.first()
    else:
        row = participated.filter(pk=campaign_id).first()
        if row is None:
            raise missing()
    if row is None:
        return {"campaign": None, "slots": [], "awards": [], "prize": None, "past_rounds": []}
    awards = row.awards.filter(order__user=user)
    prize = row.prizes.filter(user=user).first()
    return {
        "campaign": round_view(row), "slots": collected_slots(row.word, letter_counts(awards)),
        "awards": list(awards.order_by("-ordinal").values("letter", "order_id", "created_at")[:60]),
        "prize": prize_view(prize) if prize else None,
        "past_rounds": list(participated.exclude(pk=row.pk).values("id", "title")[:20]),
    }


def prize_available(row):
    return row.prize_limit is None or row.prizes.count() < row.prize_limit


def letter_counts(awards):
    return dict(awards.order_by().values("letter").annotate(total=Count("pk")).values_list("letter", "total"))


def next_letter(row):
    # Each counter accrues against the same sequence. A collision delays the less rare letter by one slot.
    if row.orders_counted // row.rarest_every > row.rarest_issued:
        row.rarest_issued += 1
        return row.rarest_letter
    if row.orders_counted // row.rare_every > row.rare_issued:
        row.rare_issued += 1
        return row.rare_letter
    ordinary_slots = [letter for letter in row.word if letter not in (row.rare_letter, row.rarest_letter)]
    return choice(ordinary_slots)


def eligible_order(order):
    return (order.site_id is None and order.status == "fulfilled" and order.exchange_status == "acknowledged"
            and Outbox.objects.filter(order=order).exists())


def confirmed_online(order):
    return order.payment_status == "paid" or (
        settings.BARKAD_DEMO and order.payment_status == "test_paid" and order.payment_method == "gopay"
    )


def merchandise_minor(order):
    return max(0, order.total_minor - order.pricing.get("delivery_fee_minor", 0))


@transaction.atomic
def award(order, *, actor=None, receipt=""):
    if not eligible_order(order) or (actor is None and not confirmed_online(order)):
        return None
    existing = WordAward.objects.filter(order=order).first()
    if existing is not None:
        if receipt and existing.receipt != receipt:
            raise conflict("По заказу уже записано другое подтверждение.")
        return existing
    now = timezone.now()
    row = WordCampaign.objects.select_for_update().filter(
        status=WordCampaign.Status.ACTIVE, starts_at__lte=order.created_at, ends_at__gt=now,
        minimum_minor__lte=merchandise_minor(order),
    ).first()
    if row is None or not prize_available(row):
        return None
    if receipt and WordAward.objects.filter(receipt=receipt).exists():
        raise conflict("Это подтверждение уже использовано для другого заказа.")
    row.orders_counted += 1
    letter = next_letter(row)
    row.save(update_fields=("orders_counted", "rare_issued", "rarest_issued"))
    earned = row.awards.create(order=order, ordinal=row.orders_counted, letter=letter, receipt=receipt, confirmed_by=actor)
    counts = letter_counts(row.awards.filter(order__user_id=order.user_id))
    if all(counts.get(letter, 0) >= needed for letter, needed in Counter(row.word).items()):
        row.prizes.get_or_create(user_id=order.user_id, defaults={"award": earned})
    return earned


@transaction.atomic
def confirm_cash(actor, order_id, data):
    require(actor, CONFIRM)
    order = Order.objects.select_for_update().filter(pk=order_id, payment_method="cash_on_delivery").first()
    if order is None:
        raise missing()
    receipt = text_field(data, "receipt", 100)
    result = award(order, actor=actor, receipt=receipt)
    if result is None:
        raise conflict("Для этого заказа сейчас нет доступного начисления по условиям акции.")
    return result


@transaction.atomic
def handoff(user, campaign_id, prize_id):
    require(user, MANAGE)
    prize = WordPrize.objects.select_for_update().filter(campaign_id=campaign_id, pk=prize_id).first()
    if prize is None:
        raise missing()
    if prize.handed_at is None:
        prize.handed_at = timezone.now()
        prize.handed_by = user
        prize.save(update_fields=("handed_at", "handed_by"))
