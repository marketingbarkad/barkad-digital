from collections import defaultdict
from urllib.parse import urlsplit

from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.functional import SimpleLazyObject
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import content
from .contracts import Problem, bad_input, check_version, identity, missing, natural, text_field
from .models import ContentPage, WebsiteMenuItem


HTTPS_URL = URLValidator(schemes=["https"])


DESTINATIONS = {
    "catalog": ("Каталог", "storefront", "#catalog"),
    "business": ("Для бизнеса", "partner_apply", ""),
    "promotions": ("Акция «Собери слово»", "word_campaign_store", ""),
}


def menu_rows():
    return WebsiteMenuItem.objects.select_related("page").order_by("language", "area", "rank", "pk")


def visible_links(language):
    rows = list(menu_rows().filter(language=language).defer("page__body"))
    publication_ids = set(content.public_queryset("web", language)
                          .filter(page_id__in=[row.page_id for row in rows if row.page_id])
                          .values_list("page_id", flat=True))
    tree = defaultdict(list)
    for row in rows:
        if not row.enabled or (row.page_id and row.page_id not in publication_ids):
            continue
        if row.page_id:
            url = reverse("company_page", args=(row.page.language, row.page.slug))
        elif row.external_url:
            url = row.external_url
        else:
            _, name, suffix = DESTINATIONS[row.route]
            url = reverse(name) + suffix
        tree[(row.area, row.parent_id)].append({"id": row.pk, "title": row.title, "url": url})
    for area in WebsiteMenuItem.Area.values:
        for link in tree[(area, None)]:
            link["children"] = tree[(area, link["id"])]
    return {**{area: tree[(area, None)] for area in WebsiteMenuItem.Area.values},
            "custom_main": any(row.area == WebsiteMenuItem.Area.MAIN for row in rows)}


def public_context(request):
    from . import retail_ui

    match = request.resolver_match
    if match is None or request.path.startswith(("/office/", "/admin/", "/staff/")):
        return {}
    if match.url_name == "recipe_index":
        selected = request.GET.get("language")
        language = selected if selected in ContentPage.Language.values else retail_ui.browser_language(request)
    else:
        language = (retail_ui.browser_language(request) if match.url_name in retail_ui.BROWSER_ROUTES
                    else match.kwargs.get("language", "ru"))
    if language not in ContentPage.Language.values:
        language = "ru"
    return {"website_menu": SimpleLazyObject(lambda: visible_links(language))}


def form_number(data, name, default=""):
    try:
        return int(data.get(name, default))
    except (ValueError, TypeError):
        raise bad_input(name) from None


def external_destination(data):
    try:
        url = text_field(data, "external_url", 2048)
        HTTPS_URL(url)
        parts = urlsplit(url)
        if parts.username is not None or "\\" in url or any(char.isspace() or ord(char) < 32 for char in url):
            raise ValueError
    except (Problem, ValidationError, ValueError):
        raise Problem("invalid_input", "Введите полный адрес ссылки, начиная с https://.",
                      field_errors={"external_url": "invalid"}) from None
    return url


@transaction.atomic
def save(user, data):
    content.require_permission(user, "publish")
    language = content.query_code(data, "language", ContentPage.Language.values)
    area = content.query_code(data, "area", WebsiteMenuItem.Area.values)
    title = text_field(data, "title", 80)
    rank = natural({"rank": form_number(data, "rank")}, "rank", minimum=0, maximum=9999)
    target = text_field(data, "target", 42)
    external_url = external_destination(data) if target == "external" else ""
    parent_id = identity(data["parent"]) if data.get("parent") else None
    item_id = identity(data["item_id"]) if data.get("item_id") else None

    # The stable lock order serializes moves and prevents cycles from concurrent edits.
    locked = {row.pk: row for row in WebsiteMenuItem.objects.select_for_update().order_by("pk")}
    row = locked.get(item_id) if item_id else WebsiteMenuItem()
    if row is None:
        raise missing()
    if item_id:
        check_version(row, {"version": form_number(data, "version")})
        row.version += 1
    if parent_id:
        parent = locked.get(parent_id)
        if (parent is None or parent.pk == item_id or parent.parent_id is not None or
                (parent.language, parent.area) != (language, area)):
            raise bad_input("parent")
    if item_id and any(item.parent_id == item_id for item in locked.values()):
        if parent_id or (row.language, row.area) != (language, area):
            raise bad_input("parent")

    page = None
    route = ""
    if target.startswith("page:"):
        page = ContentPage.objects.filter(pk=identity(target[5:]), language=language).first()
        if page is None:
            raise bad_input("target")
    elif target in DESTINATIONS:
        route = target
    elif target != "external":
        raise bad_input("target")

    row.title, row.language, row.area, row.rank = title, language, area, rank
    row.parent_id, row.page, row.route = parent_id, page, route
    row.external_url = external_url
    row.enabled, row.updated_by = data.get("enabled") == "on", user
    row.save()


@never_cache
@login_required
@permission_required("commerce.publish_contentpage", raise_exception=True)
@require_http_methods(["GET", "POST"])
def office(request):
    status, error = 200, ""
    languages = ContentPage.Language.choices
    language = request.GET.get("language", "ru")
    try:
        if request.method == "POST":
            save(request.user, request.POST)
            return redirect(reverse("website_navigation") + "?language=" + request.POST["language"])
        language = content.query_code(request.GET, "language", ContentPage.Language.values, "ru")
    except Problem as problem:
        error, status = str(problem), problem.status
        if request.POST.get("language") in ContentPage.Language.values:
            language = request.POST["language"]
    rows = list(menu_rows().filter(language=language))
    return render(request, "commerce/navigation_office.html", {
        "error": error, "language": language, "languages": languages,
        "areas": WebsiteMenuItem.Area.choices, "destinations": DESTINATIONS.items(),
        "pages": ContentPage.objects.filter(language=language).only("title", "language").order_by("slug"),
        "items": rows, "parents": [row for row in rows if row.parent_id is None],
        "preview": visible_links(language),
    }, status=status)
