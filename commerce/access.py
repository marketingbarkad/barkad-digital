import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from . import nikita, nikita_config
from .contracts import Problem, bad_input, forbidden, phone_number, identity, text_field
from .models import ApiSession, Company, CustomerProfile, Membership, PhoneChallenge, StaffProfile


User = get_user_model()


def staff_role(user):
    profile = getattr(user, "staff_profile", None)
    return profile.role if profile else None


def sales_companies(user):
    role = staff_role(user)
    if role == "director":
        return Company.objects.all()
    if role == "manager":
        return Company.objects.filter(Q(manager=user) | Q(manager__isnull=True))
    raise forbidden()


def sites_for(user):
    return Membership.objects.filter(
        user=user, active=True, site__active=True, site__company__active=True,
    ).select_related("site__company")


def financial_sites(user):
    if user.is_staff or staff_role(user) or not user.is_active:
        return Membership.objects.none()
    return (Membership.objects.filter(user=user, active=True, finance_access=True)
            .select_related("site__company").order_by("site__company__name", "site__name", "site_id"))


def has_partner_access(user):
    return sites_for(user).exists() or financial_sites(user).exists()


def site_context(rows):
    return [{"id": str(link.site_id), "name": link.site.name, "company": link.site.company.name} for link in rows]


def context(user):
    sites = list(sites_for(user))
    finance = list(financial_sites(user))
    role = staff_role(user) or ("partner" if sites or finance else "customer")
    result = {"role": role, "username": user.username, "sites": site_context(sites), "finance_sites": site_context(finance)}
    if role in {"customer", "partner", "courier", "expediter"}:
        result["account_id"] = user.pk
    if role == "customer":
        profile = getattr(user, "customer_profile", None)
        result["language"] = profile.language if profile else "ru"
        result["cart_sync"] = not user.is_staff
    return result


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def token_user(request):
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.casefold() != "bearer" or not token or len(token) > 128:
        return None
    session = ApiSession.objects.select_related("user__staff_profile").filter(
        digest=token_digest(token), expires_at__gt=timezone.now(), user__is_active=True,
    ).first()
    return session.user if session else None


def new_session(user):
    token = secrets.token_urlsafe(32)
    expires = timezone.now() + timedelta(hours=12)
    ApiSession.objects.create(digest=token_digest(token), user=user, expires_at=expires)
    return {**context(user), "token": token, "expires_at": expires.isoformat()}


def password_user(request, data):
    username = text_field(data, "username", 150)
    password = data.get("password")
    if not isinstance(password, str) or not password or len(password) > 300:
        raise bad_input("password")
    client_ip = request.META.get("REMOTE_ADDR", "")
    key = "login:" + token_digest(client_ip + "|" + username.casefold())
    cache.add(key, 0, timeout=300)
    try:
        attempts = cache.incr(key)
    except ValueError:
        cache.add(key, 1, timeout=300)
        attempts = 1
    if attempts > 10:
        raise Problem("rate_limited", "Повторите попытку через несколько минут.", 429)
    user = authenticate(request, username=username, password=password)
    if user is None:
        raise Problem("invalid_credentials", "Проверьте логин и пароль.", 401)
    cache.delete(key)
    return user


def password_login(request, data):
    return new_session(password_user(request, data))


def otp_digest(phone, code):
    return salted_hmac("barkad-phone", phone + ":" + code, algorithm="sha256").hexdigest()


def sms_unavailable():
    return Problem("sms_unavailable", "Отправка кода временно недоступна.", 503)


@transaction.atomic
def reserve_phone_code(phone, is_demo):
    now = timezone.now()
    challenge, created = PhoneChallenge.objects.select_for_update().get_or_create(
        phone=phone, defaults={"issued_at": now, "window_started_at": now},
    )
    if not created and (now < challenge.issued_at + timedelta(seconds=60) or
                        (challenge.attempts >= 5 and now < challenge.window_started_at + timedelta(minutes=15))):
        raise Problem("rate_limited", "Подождите перед повторной отправкой.", 429)
    if now >= challenge.window_started_at + timedelta(minutes=15):
        challenge.attempts = 0
        challenge.window_started_at = now
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge.issued_at = now
    challenge.digest = otp_digest(phone, code)
    challenge.used = False
    challenge.sms_state = "demo" if is_demo else "sending"
    challenge.sms_reference = secrets.token_hex(6)
    challenge.save()
    return challenge, code


def start_phone(data, client_ip=""):
    is_demo = settings.BARKAD_DEMO
    config = None if is_demo else nikita_config.for_delivery()
    if not is_demo and config is None:
        raise sms_unavailable()
    phone = phone_number(data)
    if not is_demo:
        key = "nikita-otp:" + token_digest(client_ip)
        cache.add(key, 0, timeout=900)
        try:
            attempts = cache.incr(key)
        except ValueError:
            attempts = 1
        if attempts > 20:
            raise Problem("rate_limited", "Подождите перед повторной отправкой.", 429)
    challenge, code = reserve_phone_code(phone, is_demo)
    result = {"id": str(challenge.pk), "expires_in": 300, "resend_in": 60}
    if is_demo:
        return result | {"demo_code": code}
    accepted = nikita.send_code(phone, challenge.sms_reference, code, config)
    renewed = PhoneChallenge.objects.filter(pk=challenge.pk, sms_reference=challenge.sms_reference).update(
        sms_state="sent" if accepted else "failed",
    )
    if not accepted or not renewed:
        raise sms_unavailable()
    return result


def verify_phone(data, establish_session=new_session, *, referral_code=None, language=None):
    is_demo = settings.BARKAD_DEMO
    if not is_demo and nikita_config.for_delivery() is None:
        raise sms_unavailable()
    challenge_id = identity(data.get("id"))
    code = text_field(data, "code", 6)
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        raise bad_input("code")
    with transaction.atomic():
        challenge = PhoneChallenge.objects.select_for_update().filter(pk=challenge_id).first()
        allowed = {"demo", "legacy"} if is_demo else {"sent"}
        if not challenge or challenge.used or challenge.sms_state not in allowed:
            raise Problem("challenge_closed", "Запросите новый код.", 409)
        if timezone.now() >= challenge.issued_at + timedelta(minutes=5):
            raise Problem("code_expired", "Срок действия кода истёк.", 400)
        if challenge.attempts >= 5:
            raise Problem("rate_limited", "Попробуйте позже.", 429)
        challenge.attempts += 1
        valid = constant_time_compare(challenge.digest, otp_digest(challenge.phone, code))
        challenge.used = valid
        challenge.save(update_fields=("attempts", "used"))
        if valid:
            user, created = User.objects.get_or_create(
                username="customer:" + challenge.phone,
                defaults={"password": "!phone-only"},
            )
            if user.is_active and not staff_role(user) and not has_partner_access(user) and not user.is_staff:
                if language in ("ru", "ky"):
                    CustomerProfile.objects.get_or_create(user=user, defaults={"language": language})
                if created and referral_code:
                    from .referrals import bind
                    bind(user, referral_code)
                return establish_session(user)
    raise Problem("invalid_code", "Неверный код.", 400)


def buyer_browser(user):
    return (user.is_authenticated and not user.is_staff and user.username.startswith("customer:")
            and not staff_role(user) and not has_partner_access(user))
