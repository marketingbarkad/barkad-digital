import re

from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Q, Subquery
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import marketing, seo
from .access import sites_for, staff_role
from .contracts import Problem, bad_input, check_version, forbidden, identity, missing, text_field
from .models import AudienceSegment, ContentImage, ContentPage, ContentRevision, ContentRoute, Product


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
    draft = {field: getattr(page, field) for field in ("slug", "language", "kind", "title", "body",
                                                       "seo_description", "indexable", "version")} | {
        "id": str(page.pk), "image_id": str(page.image_id) if page.image_id else None,
        "translation_of": str(page.translation_of_id) if page.translation_of_id else None,
    } | page.seo_fields
    if page.kind == ContentPage.Kind.RECIPE:
        skus = {str(pk): sku for pk, sku in Product.objects.filter(pk__in=page.recipe_product_ids).values_list("pk", "sku")}
        draft["product_skus"] = " ".join(skus[pk] for pk in page.recipe_product_ids if pk in skus)
    return draft


def product_ids_by_sku(data, field, *, required=True):
    skus = text_field(data, field, 800, required=required).split()
    if len(skus) > 12 or len(set(skus)) != len(skus):
        raise bad_input(field)
    products = Product.objects.filter(sku__in=skus).in_bulk(field_name="sku")
    if len(products) != len(skus):
        raise bad_input(field)
    return [str(products[sku].pk) for sku in skus]


def slug_field(data, field="slug"):
    slug = text_field(data, field, 80)
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        raise bad_input(field)
    return slug


def translation_source(data, language, kind, page_id):
    target_id = data.get("translation_of")
    if target_id in ("", None):
        return None
    if language != ContentPage.Language.KYRGYZ:
        raise bad_input("translation_of")
    source = ContentPage.objects.select_for_update().filter(
        pk=identity(target_id), language=ContentPage.Language.RUSSIAN, kind=kind,
    ).first()
    if source is None:
        raise bad_input("translation_of")
    if ContentPage.objects.filter(translation_of=source).exclude(pk=page_id).exists():
        raise Problem("translation_taken", "У этой страницы уже есть связанная кыргызская версия.", 409)
    return source


@transaction.atomic
def save_draft(user, data, page_id=None):
    require_permission(user, "change")
    language = query_code(data, "language", ContentPage.Language.values)
    kind = query_code(data, "kind", ContentPage.Kind.values)
    slug = slug_field(data)
    fields = {"title": text_field(data, "title", 160), "body": text_field(data, "body", 10000),
              "seo_description": text_field(data, "seo_description", 300, required=False)}
    if "product_skus" in data:
        if kind == ContentPage.Kind.RECIPE:
            fields["recipe_product_ids"] = product_ids_by_sku(data, "product_skus", required=False)
        elif text_field(data, "product_skus", 800, required=False):
            raise bad_input("product_skus")
    indexable = data.get("indexable", True)
    if type(indexable) is not bool:
        raise bad_input("indexable")
    if kind == ContentPage.Kind.B2B_OFFER:
        indexable = False
    if "image_id" in data:
        value = data["image_id"]
        asset = None if value in ("", None) else ContentImage.objects.filter(pk=identity(value)).only("pk").first()
        if value not in ("", None) and asset is None:
            raise bad_input("image_id")
        fields["image"] = asset
    if "translation_of" in data:
        fields["translation_of"] = translation_source(data, language, kind, page_id)
    meta_keys = ("seo_title", "og_title", "og_description")
    if page_id is None:
        fields["seo_fields"] = seo.draft_meta(data, {}, fields=meta_keys)
        try:
            with transaction.atomic():
                page = ContentPage.objects.create(slug=slug, language=language, kind=kind, indexable=indexable, **fields)
                ContentRoute.objects.create(page=page, slug=slug, language=language, actor=user)
                return draft_view(page), 201
        except IntegrityError:
            raise Problem("slug_taken", "Этот адрес уже существует для выбранного языка.", 409) from None
    page = ContentPage.objects.select_for_update().filter(pk=identity(page_id)).first()
    if not page:
        raise missing()
    check_version(page, data)
    if (slug, language, kind) != (page.slug, page.language, page.kind):
        raise Problem("identity_fixed", "У существующей страницы закреплены адрес, язык и тип.", 409)
    fields["seo_fields"] = seo.draft_meta(data, page.seo_fields, fields=meta_keys)
    for field, value in fields.items():
        setattr(page, field, value)
    page.indexable = indexable
    page.version += 1
    page.save(update_fields=(*fields, "version", "indexable", "updated_at"))
    return draft_view(page), 200


@transaction.atomic
def rename(user, page_id, data):
    require_permission(user, "publish")
    page = ContentPage.objects.select_for_update().filter(pk=page_id).first()
    if page is None:
        raise missing()
    check_version(page, data)
    slug = slug_field(data)
    reason = text_field(data, "reason", 400)
    try:
        with transaction.atomic():
            ContentRoute.objects.create(page=page, slug=slug, language=page.language, actor=user, reason=reason)
            page.slug = slug
            page.version += 1
            page.save(update_fields=("slug", "version", "updated_at"))
    except IntegrityError:
        raise Problem("slug_taken", "Этот адрес уже использован для выбранного языка.", 409) from None
    return draft_view(page)


def latest_audience_id(page):
    return page.revisions.filter(action="publish").order_by("-version").values_list(
        "audience_segment_id", flat=True,
    ).first()


@transaction.atomic
def publish(user, page_id, data, *, withdraw=False):
    require_permission(user, "publish")
    page = ContentPage.objects.select_for_update().filter(pk=identity(page_id)).first()
    if not page:
        raise missing()
    check_version(page, data)
    now = timezone.now()
    audience = None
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
        audience_id = data.get("audience_segment_id")
        if "audience_segment_id" not in data and page.kind == ContentPage.Kind.BANNER:
            audience_id = latest_audience_id(page)
        if audience_id not in (None, ""):
            if page.kind != ContentPage.Kind.BANNER:
                raise bad_input("audience_segment_id")
            try:
                segment_id = identity(audience_id)
            except Problem:
                raise bad_input("audience_segment_id") from None
            audience = AudienceSegment.objects.select_for_update().filter(pk=segment_id).first()
            if audience is None:
                raise bad_input("audience_segment_id")
    page.version += 1
    page.save(update_fields=("version", "updated_at"))
    snapshot = {key: getattr(page, key) for key in
                ("title", "body", "seo_description", "indexable", "image_id", "recipe_product_ids",
                 "seo_fields", "translation_of_id")}
    release = ContentRevision.objects.create(
        page=page, actor=user, version=page.version, action=action, reason=reason,
        starts_at=starts_at, ends_at=ends_at, website="web" in channels, mobile="mobile" in channels,
        audience_segment=audience, **snapshot,
    )
    return revision_view(release)


def revision_view(row):
    return {"id": str(row.pk), "version": row.version, "action": row.action, "actor": row.actor.username,
            "reason": row.reason, "starts_at": row.starts_at.isoformat(),
            "audience_segment_id": str(row.audience_segment_id) if row.audience_segment_id else None,
            "ends_at": row.ends_at.isoformat() if row.ends_at else None,
            "channels": [channel for channel, selected in (("web", row.website), ("mobile", row.mobile)) if selected]}


def _active_publications(channel, *, now=None):
    if now is None:
        now = timezone.now()
    eligible = ContentRevision.objects.filter(page_id=OuterRef("page_id"), starts_at__lte=now).order_by("-version")
    return ContentRevision.objects.filter(
        pk=Subquery(eligible.values("pk")[:1]),
        action="publish",
        **{"website" if channel == "web" else "mobile": True},
    ).filter(Q(ends_at__isnull=True) | Q(ends_at__gt=now)).select_related("page", "image").defer("image__body")


def publication_statistics():
    now = timezone.now()
    return ContentPage.objects.values("language", "kind").annotate(
        total=Count("pk"),
        web=Count("pk", filter=Q(pk__in=_active_publications("web", now=now).values("page_id"))),
        mobile=Count("pk", filter=Q(pk__in=_active_publications("mobile", now=now).values("page_id"))),
    ).order_by("language", "kind")


def public_queryset(channel, language=None, *, indexable=False, include_targeted=False):
    queryset = _active_publications(channel).exclude(page__kind=ContentPage.Kind.B2B_OFFER)
    if language is not None:
        queryset = queryset.filter(page__language=language)
    if indexable:
        queryset = queryset.filter(indexable=True)
    if not include_targeted:
        queryset = queryset.filter(audience_segment__isnull=True)
    return queryset.order_by("page__slug", "page__language", "pk")


def partner_offers(channel):
    return _active_publications(channel).filter(
        page__kind=ContentPage.Kind.B2B_OFFER, audience_segment__isnull=True,
    ).order_by("-starts_at", "page__slug", "page__language", "pk")


def can_view_partner_offers(user):
    return bool(user and user.is_authenticated and user.is_active and not user.is_staff
                and not staff_role(user) and sites_for(user).exists())


def visible_banners(channel, user, **filters):
    banners = public_queryset(channel, include_targeted=True).filter(page__kind=ContentPage.Kind.BANNER, **filters)
    audience = Q(audience_segment__isnull=True)
    if user and user.is_authenticated and user.is_active and not user.is_staff:
        segment_ids = banners.exclude(audience_segment__isnull=True).order_by().values("audience_segment_id")
        eligible = [segment.pk for segment in AudienceSegment.objects.filter(pk__in=segment_ids)
                    if marketing.audience_profiles(segment).filter(user=user).exists()]
        audience |= Q(audience_segment_id__in=eligible)
    return banners.filter(audience)


def public_view(row):
    return {"slug": row.page.slug, "language": row.page.language, "kind": row.page.kind,
            "title": row.title, "body": row.body, "seo_description": row.seo_description,
            "image_url": reverse("content_image", args=(row.image_id,)) if row.image_id else None,
            "image_alt": row.image.alt if row.image_id else None}


def indexable_alternates(row):
    if not row.indexable:
        return {}
    source_id = row.page_id if row.page.language == ContentPage.Language.RUSSIAN else row.translation_of_id
    if not source_id:
        return {}
    public = public_queryset("web", indexable=True)
    kyrgyz = public.filter(translation_of_id=source_id, page__language=ContentPage.Language.KYRGYZ,
                           page__kind=row.page.kind).order_by("-starts_at", "-created_at", "-pk").first()
    if kyrgyz is None or (row.page.language == ContentPage.Language.KYRGYZ and kyrgyz.pk != row.pk):
        return {}
    russian = row if row.page.language == ContentPage.Language.RUSSIAN else public.filter(page_id=source_id).first()
    return {"ru": seo.page_path(russian), "ky": seo.page_path(kyrgyz)} if russian else {}
