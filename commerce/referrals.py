import re
from urllib.parse import urlsplit

from django.db import transaction

from .access import has_partner_access, staff_role
from .contracts import Problem, bad_input, check_version, forbidden, som_minor, text_field
from .models import BonusLedgerEntry, ReferralInvitation, ReferralProgram, ReferralWallet


MANAGE = "commerce.manage_referrals"
SESSION_INVITATION = "pending_referral"


def program():
    return ReferralProgram.objects.filter(pk=1).first() or ReferralProgram()


def retail(user):
    return bool(user.is_authenticated and user.is_active and not user.is_staff and
                not staff_role(user) and not has_partner_access(user))


def wallet_for_code(code):
    if not isinstance(code, str) or not re.fullmatch(r"[0-9a-f]{32}", code):
        return None
    return ReferralWallet.objects.select_related("user").filter(code=code, user__is_active=True).first()


def app_url(data, field, host, path_prefix):
    raw = text_field(data, field, 350, required=False)
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        if (parts.scheme == "https" and parts.netloc == host and parts.path.startswith(path_prefix)
                and not parts.fragment and not any(char.isspace() for char in raw)):
            return raw
    except ValueError:
        pass
    raise bad_input(field)


@transaction.atomic
def configure(user, data):
    if not user.has_perm(MANAGE):
        raise forbidden()
    row, _ = ReferralProgram.objects.select_for_update().get_or_create(pk=1)
    check_version(row, data)
    row.reward_minor = som_minor(data, "reward_som") if data.get("reward_som") else None
    row.minimum_minor = som_minor(data, "minimum_som", allow_zero=True) if data.get("minimum_som") else None
    row.enabled = data.get("enabled") == "on"
    row.spend_enabled = data.get("spend_enabled") == "on"
    if row.enabled and (row.reward_minor is None or row.minimum_minor is None):
        raise bad_input("reward_som/minimum_som")
    row.android_url = app_url(data, "android_url", "play.google.com", "/store/apps/details")
    row.ios_url = app_url(data, "ios_url", "apps.apple.com", "/")
    row.version += 1
    row.updated_by = user
    row.save()
    return row


def bind(invitee, code):
    if not code:
        return
    row = program()
    if not row.enabled or row.reward_minor is None or row.minimum_minor is None:
        return
    owner = wallet_for_code(code)
    if owner is None or owner.user_id == invitee.pk or not retail(owner.user):
        return
    ReferralInvitation.objects.get_or_create(invitee=invitee, defaults={
        "wallet": owner, "reward_minor": row.reward_minor, "minimum_minor": row.minimum_minor,
        "program_version": row.version,
    })


def wallet_status(user):
    row = program()
    if not row.spend_enabled or not retail(user):
        return {"bonus_balance_minor": 0, "bonus_spend_enabled": False}
    balance = ReferralWallet.objects.filter(user=user).values_list("balance_minor", flat=True).first()
    return {"bonus_balance_minor": balance or 0, "bonus_spend_enabled": True}


def details(user):
    if not retail(user):
        raise forbidden()
    row = program()
    wallet = ReferralWallet.objects.filter(user=user).first()
    if wallet is None and row.enabled:
        wallet, _ = ReferralWallet.objects.get_or_create(user=user)
    entries = [] if wallet is None else list(wallet.entries.order_by("-created_at", "-pk")
                                            .values("kind", "delta_minor", "created_at")[:30])
    return {
        "enabled": row.enabled, "spend_enabled": row.spend_enabled, "reward_minor": row.reward_minor,
        "minimum_minor": row.minimum_minor, "balance_minor": wallet.balance_minor if wallet else 0,
        "code": wallet.code if wallet and row.enabled else None, "currency": "KGS", "entries": entries,
        "rewarded_count": wallet.invitations.filter(awarded_order__isnull=False).count() if wallet else 0,
    }


def post_entry(wallet, order, kind, delta):
    wallet.entries.create(order=order, kind=kind, delta_minor=delta)
    wallet.balance_minor += delta
    wallet.save(update_fields=("balance_minor",))


@transaction.atomic
def credit_first_purchase(order):
    if order.total_minor <= 0 or order.payment_method == "bonuses":
        return None
    invitation = ReferralInvitation.objects.select_for_update().filter(invitee_id=order.user_id).first()
    if invitation is None or order.created_at < invitation.created_at:
        return None
    if invitation.awarded_order_id:
        return invitation if invitation.awarded_order_id == order.pk else None
    # Bonus payments and delivery charges do not increase the monetary amount qualifying a referral.
    eligible_minor = max(0, order.total_minor - order.pricing.get("delivery_fee_minor", 0))
    if eligible_minor <= 0 or eligible_minor < invitation.minimum_minor:
        return None
    wallet = ReferralWallet.objects.select_for_update().get(pk=invitation.wallet_id)
    if not retail(wallet.user):
        return None
    post_entry(wallet, order, "reward", invitation.reward_minor)
    invitation.awarded_order = order
    invitation.save(update_fields=("awarded_order",))
    return invitation


def wallet_for_spend(user, site, requested, total_minor, *, lock=False):
    if not requested:
        return None
    if site is not None or not retail(user) or not program().spend_enabled:
        raise Problem("bonus_unavailable", "Списание бонусов для этого заказа недоступно.", 409)
    if requested > total_minor:
        raise bad_input("bonus_minor")
    wallets = ReferralWallet.objects.filter(user=user)
    if lock:
        wallets = wallets.select_for_update()
    wallet = wallets.first()
    if wallet is None or wallet.balance_minor < requested:
        raise Problem("insufficient_bonus", "Недостаточно бонусов. Пересчитайте корзину.", 409)
    return wallet


def order_payment(order):
    amounts = dict(order.bonus_entries.filter(wallet__user_id=order.user_id, kind__in=("spend", "restore"))
                   .values_list("kind", "delta_minor"))
    if "spend" not in amounts:
        return None
    return {"spent_minor": -amounts["spend"], "restored_minor": amounts.get("restore", 0)}


def restore(order):
    spent = BonusLedgerEntry.objects.filter(order=order, kind="spend").first()
    if spent is None or order.bonus_entries.filter(kind="restore").exists():
        return
    wallet = ReferralWallet.objects.select_for_update().get(pk=spent.wallet_id)
    post_entry(wallet, order, "restore", -spent.delta_minor)
