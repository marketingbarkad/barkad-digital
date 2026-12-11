import re
import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.utils import timezone

from .access import token_digest
from .contracts import Problem, bad_input, check_version, forbidden, missing, phone_number, text_field
from .models import ApiSession, StaffInvitation, StaffProfile


User = get_user_model()
PRIVILEGED_ROLES = {"director", "manager"}
DJANGO_STAFF_ROLES = {"manager", "warehouse", "logist", "quality"}
WAREHOUSE_PERMISSIONS = {
    "picking_dispatch": ("picking", "dispatch_picking"),
    "shipping_handoff": ("delivery", "confirm_warehouse_handoff"),
    "handoff_retry": ("deliveryhandoff", "approve_handoff_retry"),
}


def require_management(actor):
    if not actor or not actor.has_perm("commerce.manage_staffprofile"):
        raise forbidden()


def check_role(actor, role):
    if role not in StaffProfile.Role.values:
        raise bad_input("role")
    if role in PRIVILEGED_ROLES and not actor.is_superuser:
        raise forbidden()


def current_state(profile):
    if profile.user.is_active:
        return "active"
    return "invited" if profile.lifecycle == "invited" else "inactive"


def staff_view(profile):
    return {"id": profile.user_id, "username": profile.user.username, "name": profile.display_name,
            "role": profile.role, "status": current_state(profile), "version": profile.version}


def staff_list(actor):
    require_management(actor)
    return StaffProfile.objects.select_related("user").order_by("user__username", "user_id")


def staff_detail(actor, employee):
    row = staff_list(actor).filter(user_id=employee).first()
    if row is None:
        raise missing()
    contact = {"client_phone": row.client_phone, "client_email": row.client_email} if actor.is_superuser else {}
    access = {}
    if actor.is_superuser and row.role == StaffProfile.Role.WAREHOUSE and not row.user.is_superuser:
        access = {action: warehouse_permission_state(row.user, warehouse_permission(action))
                  for action in WAREHOUSE_PERMISSIONS}
    return staff_view(row) | contact | access | {"history": [
        {"action": event.action, "previous": event.previous, "current": event.current,
         "actor": event.actor.username, "reason": event.reason, "created_at": event.created_at.isoformat()}
        for event in row.changes.select_related("actor").order_by("created_at", "pk")
    ]}


def warehouse_permission(action):
    model, codename = WAREHOUSE_PERMISSIONS[action]
    return Permission.objects.filter(content_type__app_label="commerce", content_type__model=model, codename=codename)


def warehouse_permission_state(user, permission):
    if user.groups.filter(permissions__in=permission).exists():
        return 'group'
    return 'granted' if user.user_permissions.filter(pk__in=permission).exists() else 'not_granted'


def check_form_version(profile, data):
    try:
        version = int(data.get('version', ''))
    except (TypeError, ValueError):
        raise bad_input('version') from None
    check_version(profile, {'version': version})


@transaction.atomic
def change_warehouse_permission(actor, employee, data, permission_action):
    require_management(actor)
    if not actor.is_superuser or actor.pk == employee:
        raise forbidden()
    profile = StaffProfile.objects.select_related('user').select_for_update().filter(
        user_id=employee, role=StaffProfile.Role.WAREHOUSE,
    ).first()
    if profile is None:
        raise missing()
    if profile.user.is_superuser:
        raise forbidden()
    check_form_version(profile, data)
    reason = text_field(data, 'reason', 400)
    action = data.get('access')
    if action not in ('grant', 'revoke'):
        raise bad_input('access')
    if action == 'grant' and not profile.user.is_active:
        raise Problem('invalid_transition', 'Выдать право можно активному сотруднику склада.', 409)
    permissions = warehouse_permission(permission_action)
    previous = warehouse_permission_state(profile.user, permissions)
    if previous == 'group':
        raise Problem('invalid_transition', 'Право действует через группу. Измените членство в группе.', 409)
    current = 'granted' if action == 'grant' else 'not_granted'
    if current == previous:
        return
    permission = permissions.get()
    if action == 'grant':
        profile.user.user_permissions.add(permission)
    else:
        profile.user.user_permissions.remove(permission)
    profile.version += 1
    profile.save(update_fields=('version',))
    profile.changes.create(actor=actor, action=permission_action, previous=previous, current=current, reason=reason)


@transaction.atomic
def change_client_contacts(actor, employee, data):
    if not actor.is_superuser:
        raise forbidden()
    profile = StaffProfile.objects.select_for_update().filter(user_id=employee, role=StaffProfile.Role.MANAGER).first()
    if profile is None:
        raise missing()
    check_form_version(profile, data)
    reason = text_field(data, "reason", 400)
    phone = text_field(data, "client_phone", 32, required=False)
    if phone:
        phone = phone_number(data, "client_phone")
    email = text_field(data, "client_email", 254, required=False)
    if email:
        try:
            validate_email(email)
        except ValidationError:
            raise bad_input("client_email") from None
    if (phone, email) == (profile.client_phone, profile.client_email):
        return
    profile.client_phone, profile.client_email = phone, email
    profile.version += 1
    profile.save(update_fields=("client_phone", "client_email", "version"))
    profile.changes.create(actor=actor, action="client_contacts", reason=reason)


def issue(profile):
    code = secrets.token_urlsafe(32)
    expires = timezone.now() + timedelta(hours=24)
    StaffInvitation.objects.create(profile=profile, digest=token_digest(code), expires_at=expires)
    return staff_view(profile) | {"activation_code": code, "expires_at": expires.isoformat()}


@transaction.atomic
def invite(actor, data):
    require_management(actor)
    role = text_field(data, "role", 24)
    check_role(actor, role)
    name = text_field(data, "name", 160)
    username = text_field(data, "username", 150)
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,149}", username):
        raise bad_input("username")
    reason = text_field(data, "reason", 400)
    try:
        with transaction.atomic():
            employee = User.objects.create_user(username, is_active=False, is_staff=role in DJANGO_STAFF_ROLES)
    except IntegrityError:
        raise Problem("username_taken", "Логин уже используется.", 409) from None
    profile = StaffProfile.objects.create(user=employee, display_name=name, role=role, lifecycle="invited")
    profile.changes.create(actor=actor, action="invite", current="invited", reason=reason)
    return issue(profile), 201


@transaction.atomic
def activate(data):
    code = text_field(data, "code", 64)
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", code):
        raise bad_input("code")
    candidate = StaffInvitation.objects.filter(digest=token_digest(code)).first()
    if candidate is None:
        raise Problem("invitation_closed", "Приглашение недействительно.", 409)
    profile = StaffProfile.objects.select_related("user").select_for_update().get(pk=candidate.profile_id)
    invite_row = StaffInvitation.objects.select_for_update().get(pk=candidate.pk)
    now = timezone.now()
    if (invite_row.revoked or invite_row.used_at or invite_row.expires_at <= now or
            current_state(profile) != "invited"):
        raise Problem("invitation_closed", "Приглашение недействительно.", 409)
    password = data.get("password")
    if not isinstance(password, str) or not password or len(password) > 300:
        raise bad_input("password")
    try:
        validate_password(password, profile.user)
    except ValidationError:
        raise Problem("invalid_password", "Используйте пароль длиной от 12 символов, который сложно угадать.",
                      field_errors={"password": "invalid"}) from None
    employee = profile.user
    employee.set_password(password)
    employee.is_active = True
    employee.save(update_fields=("password", "is_active"))
    invite_row.used_at = now
    invite_row.save(update_fields=("used_at",))
    profile.lifecycle = "active"
    profile.version += 1
    profile.save(update_fields=("lifecycle", "version"))
    profile.changes.create(actor=employee, action="activate", previous="invited", current="active")
    return staff_view(profile)


@transaction.atomic
def change_access(actor, employee, data, *, reinvite=False):
    require_management(actor)
    profile = StaffProfile.objects.select_related("user").select_for_update().filter(user_id=employee).first()
    if profile is None:
        raise missing()
    if actor.pk == employee or profile.user.is_superuser:
        raise forbidden()
    check_role(actor, profile.role)
    if not actor.is_superuser and (profile.user.groups.exists() or profile.user.user_permissions.exists()):
        raise forbidden()
    check_version(profile, data)
    reason = text_field(data, "reason", 400)
    previous = current_state(profile)
    if (previous == "active" and reinvite) or (previous == "inactive" and not reinvite):
        raise Problem("invalid_transition", "Действие недоступно для текущего статуса сотрудника.", 409)
    profile.user.is_active = False
    profile.user.set_unusable_password()
    profile.user.save(update_fields=("is_active", "password"))
    ApiSession.objects.filter(user_id=employee).delete()
    profile.invitations.filter(used_at__isnull=True).update(revoked=True)
    profile.lifecycle = "invited" if reinvite else "inactive"
    profile.version += 1
    profile.save(update_fields=("lifecycle", "version"))
    profile.changes.create(actor=actor, action="reinvite" if reinvite else "deactivate", previous=previous,
                           current=profile.lifecycle, reason=reason)
    return issue(profile) if reinvite else staff_view(profile)
