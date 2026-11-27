import re
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from . import access, referrals
from .contracts import Problem, bad_input, forbidden
from .models import (ApiSession, CampaignPush, CartReminderScenario, CustomerProfile, MarketingConsent, Order,
                     PushDevice, SharedCart)


RETRY_DELAY = timedelta(minutes=15)
NOTICE_LIFETIME = timedelta(hours=24)
DEVICE_LIFETIME = timedelta(days=60)
MAX_ATTEMPTS = 3
STATUS = CampaignPush.Status


class RetryablePush(Exception):
    pass


class UnregisteredPush(Exception):
    pass


class RejectedPush(Exception):
    pass


@transaction.atomic
def register(request, user, data):
    authorization = request.headers.get("Authorization", "")
    scheme, _, supplied = authorization.partition(" ")
    session = None
    if scheme.casefold() == "bearer" and supplied:
        session = ApiSession.objects.select_for_update().filter(
            pk=access.token_digest(supplied), user=user, expires_at__gt=timezone.now(),
        ).first()
    if session is None:
        raise Problem("authentication_required", "Требуется мобильная сессия.", 401)
    if not referrals.retail(user):
        raise forbidden()
    if "fid" not in data:
        raise bad_input("fid")
    installation_id = data["fid"]
    if installation_id is None:
        PushDevice.objects.filter(session=session).delete()
        return {"registered": False}
    if not isinstance(installation_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", installation_id):
        raise bad_input("fid")
    PushDevice.objects.filter(session=session).exclude(installation_id=installation_id).delete()
    PushDevice.objects.update_or_create(installation_id=installation_id, defaults={"session": session})
    return {"registered": True}


def queue(notices, now):
    by_user = {notice.user_id: notice for notice in notices}
    devices = PushDevice.objects.filter(session__user_id__in=by_user, updated_at__gte=now - DEVICE_LIFETIME)
    pending = [CampaignPush(notice=by_user[user_id], device_id=device_id, next_attempt_at=now)
               for device_id, user_id in devices.values_list("pk", "session__user_id")]
    CampaignPush.objects.bulk_create(pending)
    return len(pending)


def report(campaign_id):
    grouped = CampaignPush.objects.filter(notice__campaign_id=campaign_id).values("status").annotate(total=Count("pk"))
    return dict.fromkeys(STATUS.values, 0) | {row["status"]: row["total"] for row in grouped}


def send_firebase(installation_id, language, *, screen="inbox"):
    import firebase_admin
    from firebase_admin import exceptions, messaging
    from google.auth import exceptions as auth_errors

    try:
        app = firebase_admin.get_app("barkad-push")
    except ValueError:
        app = firebase_admin.initialize_app(options={"projectId": settings.BARKAD_FIREBASE_PROJECT_ID,
                                                   "httpTimeout": 10}, name="barkad-push")
    body = ("BARKAD колдонмосунда жаңы сунуш бар" if language == "ky" else "В приложении BARKAD новое предложение")
    if screen == "cart":
        body = "Себетте товарлар калды" if language == "ky" else "В корзине остались товары"
    try:
        return messaging.send(messaging.Message(
            fid=installation_id,
            notification=messaging.Notification(title="BARKAD", body=body),
            data={"screen": screen},
            android=messaging.AndroidConfig(ttl=NOTICE_LIFETIME,
                                            notification=messaging.AndroidNotification(tag="barkad-marketing")),
            apns=messaging.APNSConfig(headers={"apns-collapse-id": "barkad-marketing",
                                               "apns-expiration": str(int((timezone.now() + NOTICE_LIFETIME).timestamp()))}),
        ), app=app)
    except messaging.UnregisteredError:
        raise UnregisteredPush from None
    except (exceptions.InvalidArgumentError, messaging.SenderIdMismatchError):
        raise RejectedPush from None
    except (exceptions.FirebaseError, auth_errors.GoogleAuthError):
        raise RetryablePush from None


def eligible_language(user):
    if not referrals.retail(user):
        return None
    profile = CustomerProfile.objects.filter(user=user, marketing_opt_in=True).first()
    if profile is None:
        return None
    allowed = (MarketingConsent.objects.filter(profile=profile).order_by("-created_at", "-pk")
               .values_list("allowed", flat=True).first())
    return profile.language if allowed else None


def notice_still_relevant(notice, now):
    if notice.campaign_id is not None:
        return True
    if notice.reactivation_order_id is not None:
        from .reactivation import still_relevant

        return still_relevant(notice, now)
    orders = Order.objects.filter(user_id=notice.user_id, site__isnull=True)
    if notice.cart_version is None:
        return not orders.exists()
    scenario = CartReminderScenario.objects.filter(pk=1, enabled_since__lte=notice.sent_at, channel="push").first()
    if scenario is None:
        return False
    from .marketing import authorized_scenario

    if not authorized_scenario(scenario):
        return False
    cart = SharedCart.objects.filter(user_id=notice.user_id, version=notice.cart_version, changed_at__isnull=False).exclude(quantities={}).first()
    return cart is not None and not orders.filter(created_at__gte=cart.changed_at).exists()


@transaction.atomic
def deliver_one():
    now = timezone.now()
    item = (CampaignPush.objects.select_for_update().filter(status=STATUS.QUEUED, next_attempt_at__lte=now)
            .order_by("next_attempt_at", "pk").first())
    if item is None:
        return None
    notice = item.notice
    user = get_user_model().objects.select_for_update().get(pk=notice.user_id)
    device = (PushDevice.objects.select_for_update(of=("self",)).filter(
        pk=item.device_id, session__user=user, updated_at__gte=now - DEVICE_LIFETIME,
    ).first())
    language = eligible_language(user) if device and now - notice.sent_at < NOTICE_LIFETIME else None
    result = STATUS.SKIPPED
    if language and notice_still_relevant(notice, now):
        item.attempts += 1
        try:
            if notice.cart_version is None:
                send_firebase(device.installation_id, language)
            else:
                send_firebase(device.installation_id, language, screen="cart")
        except UnregisteredPush:
            device.delete()
            result = STATUS.FAILED
        except RejectedPush:
            result = STATUS.FAILED
        except RetryablePush:
            if item.attempts < MAX_ATTEMPTS:
                item.next_attempt_at = now + RETRY_DELAY
                result = "retry"
            else:
                result = STATUS.FAILED
        else:
            result = STATUS.SENT
    item.status = STATUS.QUEUED if result == "retry" else result
    item.save(update_fields=("status", "attempts", "next_attempt_at"))
    return result


def deliver_pending(limit=100):
    counts = {"sent": 0, "skipped": 0, "retry": 0, "failed": 0}
    for _ in range(limit):
        status = deliver_one()
        if status is None:
            break
        counts[status] += 1
    return counts
