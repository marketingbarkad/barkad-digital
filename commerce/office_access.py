from . import refunds, reporting
from .access import staff_role


SETTINGS_PERMISSIONS = ("manage_publicsettings", "manage_nikita", "manage_delivery_zones")
CONTENT_PERMISSIONS = ("change_contentpage", "publish_contentpage")


def has_any(user, *permissions):
    return any(user.has_perm(f"commerce.{permission}") for permission in permissions)


def destination(user):
    role = staff_role(user)
    if role in reporting.REPORT_ROLES:
        return "office"
    if role == "quality":
        return "picking_office"
    for route, permissions in (
        ("staff_office", ("manage_staffprofile",)),
        ("exchange_office", ("operate_exchange",)),
        ("settings_office", SETTINGS_PERMISSIONS),
        ("finance_receivables", ("view_accountsnapshot",)),
        ("finance_documents", ("view_accountingdocument",)),
        ("finance_verification", ("view_gopaypayment",)),
        ("marketing_office", ("manage_marketing_plans",)),
        ("referral_office", ("manage_referrals", "confirm_word_purchase")),
        ("word_campaign_office", ("manage_word_campaign",)),
    ):
        if has_any(user, *permissions):
            return route
    if refunds.can_view(user):
        return "refund_cases"
    if has_any(user, *CONTENT_PERMISSIONS):
        return "content_office"
    return None
