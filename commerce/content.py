from django.db import IntegrityError, transaction
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .contracts import Problem, bad_input, check_version, forbidden, identity, missing, text_field
from .models import ContentPage, ContentRevision


CHANNELS = {"web", "mobile"}


def require_permission(user, action):
    if not user or not user.has_perm(f"commerce.{action}_contentpage"):
        raise forbidden()


def query_code(data, field, options, default=None):
    value = data.get(field, default)
    if not isinstance(value, str) or value not in options:
        raise bad_input(field)
    return value


def schedule_value(data, field, default=None):
    value = text_field(data, field, 45, required=False)
    if not value:
        return default
    try:
        result = parse_datetime(value)
    except ValueError:
        raise bad_input(field) from None
    if result is None or timezone.is_naive(result):
        raise bad_input(field)
    return result


def draft_view(page):
    return {field: getattr(page, field) for field in ("slug", "language", "kind", "title", "body",
                                                       "seo_description", "indexable", "version")} | {"id": str(page.pk)}


@transaction.atomic
def save_draft(user, data, page_id=None):
    require_permission(user, "change")
    language = query_code(data, "language", ContentPage.Language.values)
    kind = query_code(data, "kind", ContentPage.Kind.values)
    slug = text_field(data, "slug", 80)
    import re
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        raise bad_input("slug")
    fields = {"title": text_field(data, "title", 160), "body": text_field(data, "body", 10000),
              "seo_description": text_field(data, "seo_description", 300, required=False)}
    indexable = data.get("indexable", True)
    if type(indexable) is not bool:
        raise bad_input("indexable")
    if page_id is None:
        try:
            with transaction.atomic():
                return draft_view(ContentPage.objects.create(slug=slug, language=language, kind=kind,
                                                             indexable=indexable, **fields)), 201
        except IntegrityError:
            raise Problem("slug_taken", "Этот адрес уже существует для выбранного языка.", 409) from None
    page = ContentPage.objects.select_for_update().filter(pk=identity(page_id)).first()
    if not page:
        raise missing()
    check_version(page, data)
    if (slug, language, kind) != (page.slug, page.language, page.kind):
        raise Problem("identity_fixed", "У существующей страницы закреплены адрес, язык и тип.", 409)
    for field, value in fields.items():
        setattr(page, field, value)
    page.indexable = indexable
    page.version += 1
    page.save(update_fields=(*fields, "version", "indexable", "updated_at"))
    return draft_view(page), 200


@transaction.atomic
def publish(user, page_id, data, *, withdraw=False):
    require_permission(user, "publish")
    page = ContentPage.objects.select_for_update().filter(pk=identity(page_id)).first()
    if not page:
        raise missing()
    check_version(page, data)
    now = timezone.now()
    if withdraw:
        action = "withdraw"
        channels = []
        starts_at, ends_at = now, None
        reason = text_field(data, "reason", 400)
    else:
        action = "publish"
        channels = data.get("channels")
        if (not isinstance(channels, list) or not channels or len(channels) > 2 or
                any(not isinstance(channel, str) or channel not in CHANNELS for channel in channels) or
                len(set(channels)) != len(channels)):
            raise bad_input("channels")
        starts_at = schedule_value(data, "starts_at", now)
        ends_at = schedule_value(data, "ends_at")
        if ends_at and (ends_at <= starts_at or ends_at <= now):
            raise bad_input("ends_at")
        if starts_at < now:
            starts_at = now
        reason = text_field(data, "reason", 400, required=False)
    page.version += 1
    page.save(update_fields=("version", "updated_at"))
    snapshot = {key: getattr(page, key) for key in ("title", "body", "seo_description", "indexable")}
    release = ContentRevision.objects.create(
        page=page, actor=user, version=page.version, action=action, reason=reason,
        starts_at=starts_at, ends_at=ends_at, website="web" in channels, mobile="mobile" in channels, **snapshot,
    )
    return revision_view(release)


def revision_view(row):
    return {"id": str(row.pk), "version": row.version, "action": row.action, "actor": row.actor.username,
            "reason": row.reason, "starts_at": row.starts_at.isoformat(),
            "ends_at": row.ends_at.isoformat() if row.ends_at else None,
            "channels": [channel for channel, selected in (("web", row.website), ("mobile", row.mobile)) if selected]}


def public_queryset(channel, language=None, *, indexable=False):
    now = timezone.now()
    eligible = ContentRevision.objects.filter(page_id=OuterRef("page_id"), starts_at__lte=now).order_by("-version")
    queryset = ContentRevision.objects.filter(
        pk=Subquery(eligible.values("pk")[:1]),
        action="publish",
        **{"website" if channel == "web" else "mobile": True},
    ).filter(Q(ends_at__isnull=True) | Q(ends_at__gt=now)).select_related("page")
    if language is not None:
        queryset = queryset.filter(page__language=language)
    if indexable:
        queryset = queryset.filter(indexable=True)
    return queryset.order_by("page__slug", "page__language", "pk")


def public_view(row):
    return {"slug": row.page.slug, "language": row.page.language, "kind": row.page.kind,
            "title": row.title, "body": row.body, "seo_description": row.seo_description}
