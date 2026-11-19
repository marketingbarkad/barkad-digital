from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction

from .contracts import bad_input, check_version, forbidden, missing, natural, phone_number, text_field
from .models import PublicSettings, SettingsRevision


DEFAULTS = {"display_name": "Barkad Digital", "support_email": "", "support_phone": ""}


def public_view():
    row = PublicSettings.objects.filter(pk=1).first()
    return dict(DEFAULTS if row is None else row.values)


def public_context(request):
    return {"site_options": public_view()}


def manage(user):
    if not user or not user.has_perm("commerce.manage_publicsettings"):
        raise forbidden()


def history(user):
    manage(user)
    return SettingsRevision.objects.select_related("actor").order_by("-version")


def revision_view(row):
    return {"version": row.version, "action": row.action, "actor": row.actor.username,
            "reason": row.reason, "before": row.before, "after": row.after, "created_at": row.created_at.isoformat()}


def validated(data):
    raw = data.get("changes")
    if not isinstance(raw, dict) or not raw or raw.keys() - DEFAULTS.keys():
        raise bad_input("changes")
    changes = {}
    for field in raw:
        limit = {"display_name": 100, "support_phone": 32, "support_email": 254}[field]
        value = text_field(raw, field, limit, required=field == "display_name")
        if field == "support_phone" and value:
            value = phone_number(raw, field)
        if field == "support_email" and value:
            try:
                validate_email(value)
            except ValidationError:
                raise bad_input(field) from None
        changes[field] = value
    return changes


@transaction.atomic
def change(user, data, *, restore=False):
    manage(user)
    row, _ = PublicSettings.objects.select_for_update().get_or_create(pk=1, defaults={"values": DEFAULTS})
    check_version(row, data)
    before = row.values
    reason = text_field(data, "reason", 400)
    if restore:
        version = natural(data, "target_version", maximum=row.version - 1)
        if version == 1:
            first = SettingsRevision.objects.order_by("version").first()
            after = first.before if first else DEFAULTS
        else:
            prior = SettingsRevision.objects.filter(version=version).first()
            if prior is None:
                raise missing()
            after = prior.after
    else:
        after = before | validated(data)
    row.values = after
    row.version += 1
    row.save(update_fields=("values", "version"))
    SettingsRevision.objects.create(version=row.version, action="restore" if restore else "change",
                                    actor=user, before=before, after=after, reason=reason)
    return {"version": row.version, "values": row.values}
