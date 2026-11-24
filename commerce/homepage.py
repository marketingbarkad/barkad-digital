from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.text import Truncator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import catalog_translations, content, media
from .contracts import Problem, bad_input, check_version, identity, missing, natural, text_field
from .models import ContentPage, HomeBlock, Product
from .sales import available_for, product_view


TARGETS = {
    "catalog": ("Каталог", "#catalog"),
    "rewards": ("Акция «Собери слово»", "word_campaign_store"),
}
CHANNELS = (("web", "Сайт"), ("mobile", "Flutter"))


def public_feed(channel, language, *, include_blocks=True):
    categories = list(Product.objects.filter(active=True).exclude(category="")
                      .order_by("category").values_list("category", flat=True).distinct())
    blocks = []
    data = {"categories": categories, "category_items": catalog_translations.category_items(categories, language),
            "blocks": blocks}
    if not include_blocks:
        return data
    now = timezone.now()
    rows = list(HomeBlock.objects.filter(
        Q(starts_at__isnull=True) | Q(starts_at__lte=now),
        Q(ends_at__isnull=True) | Q(ends_at__gt=now),
        language=language, enabled=True, **{"website" if channel == "web" else "mobile": True},
    ).order_by("rank", "pk"))
    banners = {revision.page_id: revision for revision in content.public_queryset(channel, language).filter(
        page_id__in=[row.banner_id for row in rows if row.kind == HomeBlock.Kind.BANNER],
    )}
    products = Product.objects.filter(active=True).select_related("image").defer("image__body").in_bulk(
        {product_id for row in rows if row.kind == HomeBlock.Kind.COLLECTION for product_id in row.product_ids},
    )
    available = available_for(list(products.values()))
    texts = catalog_translations.product_texts(list(products.values()), language)
    views = {str(pk): product_view(product, product.retail_price_minor, available[pk], text=texts.get(pk))
             for pk, product in products.items()}
    for row in rows:
        if row.kind == HomeBlock.Kind.BANNER:
            banner = banners.get(row.banner_id)
            if not banner:
                continue
            href = "#catalog" if row.target == "catalog" else reverse(TARGETS["rewards"][1])
            block = {"title": banner.title, "body": Truncator(banner.body).chars(280),
                     "image": media.describe(banner.image) if banner.image_id else None,
                     "target": row.target, "button_label": row.button_label, "href": href}
        else:
            included = [views[pk] for pk in row.product_ids if pk in views]
            if not included:
                continue
            block = {"title": row.title, "body": row.body, "products": included}
        blocks.append({"id": str(row.pk), "type": row.kind, **block})
    return data


def local_time(data, field):
    value = text_field(data, field, 45, required=False)
    if not value:
        return None
    try:
        parsed = parse_datetime(value) if "T" in value else None
    except ValueError:
        parsed = None
    if parsed is None:
        raise bad_input(field)
    return timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed


def form_number(data, field):
    try:
        return int(data.get(field, ""))
    except ValueError:
        raise bad_input(field) from None


def collection_products(data):
    values = text_field(data, "skus", 800).split()
    if len(values) > 12 or len(set(values)) != len(values):
        raise bad_input("skus")
    products = Product.objects.filter(sku__in=values).in_bulk(field_name="sku")
    if len(products) != len(values):
        raise bad_input("skus")
    return [str(products[sku].pk) for sku in values]


@transaction.atomic
def save(actor, data):
    content.require_permission(actor, "publish")
    kind = content.query_code(data, "kind", HomeBlock.Kind.values)
    language = content.query_code(data, "language", ContentPage.Language.values)
    channels = data.getlist("channels")
    if not channels or len(channels) != len(set(channels)) or set(channels) - content.CHANNELS:
        raise bad_input("channels")
    starts_at, ends_at = local_time(data, "starts_at"), local_time(data, "ends_at")
    if starts_at and ends_at and starts_at >= ends_at:
        raise bad_input("ends_at")
    rank = natural({"rank": form_number(data, "rank")}, "rank", minimum=0, maximum=9999)
    row = HomeBlock()
    if data.get("block"):
        row = HomeBlock.objects.select_for_update().filter(pk=identity(data["block"])).first()
        if row is None:
            raise missing()
        check_version(row, {"version": form_number(data, "version")})
        row.version += 1
    row.kind, row.language, row.rank = kind, language, rank
    row.starts_at, row.ends_at = starts_at, ends_at
    row.website, row.mobile = "web" in channels, "mobile" in channels
    row.enabled = data.get("enabled") == "on"
    row.banner, row.target, row.button_label = None, "", ""
    row.title, row.body, row.product_ids = "", "", []
    if kind == HomeBlock.Kind.BANNER:
        row.banner = ContentPage.objects.filter(
            pk=identity(data.get("banner")), kind=ContentPage.Kind.BANNER, language=language,
        ).first()
        if row.banner is None:
            raise bad_input("banner")
        row.target = content.query_code(data, "target", TARGETS)
        row.button_label = text_field(data, "button_label", 45)
    else:
        row.title = text_field(data, "title", 140)
        row.body = text_field(data, "body", 280, required=False)
        row.product_ids = collection_products(data)
    row.updated_by = actor
    row.save()


@never_cache
@login_required
@permission_required("commerce.publish_contentpage", raise_exception=True)
@require_http_methods(["GET", "POST"])
def office(request):
    status, error, language = 200, "", "ru"
    try:
        language = content.query_code(request.POST if request.method == "POST" else request.GET,
                                      "language", ContentPage.Language.values, "ru")
        if request.method == "POST":
            save(request.user, request.POST)
            messages.success(request, "Блок сохранён.")
            return redirect(reverse("homepage_office") + "?language=" + language)
    except Problem as problem:
        status, error = problem.status, str(problem)
    rows = list(HomeBlock.objects.filter(language=language).select_related("banner").order_by("rank", "pk"))
    product_ids = {pk for row in rows for pk in row.product_ids}
    skus = {str(pk): sku for pk, sku in Product.objects.filter(pk__in=product_ids).values_list("pk", "sku")}
    for row in rows:
        row.skus = "\n".join(skus[pk] for pk in row.product_ids if pk in skus)
    banners = ContentPage.objects.filter(kind=ContentPage.Kind.BANNER, language=language).only("title", "slug")
    previews = [(label, public_feed(channel, language)["blocks"]) for channel, label in CHANNELS]
    return render(request, "commerce/home_office.html", {
        "rows": rows, "banners": banners.order_by("title", "pk"), "previews": previews,
        "language": language, "languages": ContentPage.Language.choices, "targets": TARGETS.items(), "error": error,
    }, status=status)
