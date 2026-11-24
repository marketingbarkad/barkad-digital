from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import catalog_translations
from .contracts import Problem
from .models import CatalogTranslation, ContentPage, Product
from .sales import search_products


def state(row):
    if row is None:
        return "Нет перевода"
    if not row.published:
        return "Черновик"
    return "Опубликован · есть черновик" if row.draft != row.published else "Опубликован"


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def office(request):
    can_edit = request.user.has_perm("commerce.change_contentpage")
    can_publish = request.user.has_perm("commerce.publish_contentpage")
    if not (can_edit or can_publish):
        return HttpResponseForbidden("Недостаточно прав.")
    data = request.POST if request.method == "POST" else request.GET
    kind = "category" if data.get("kind") == "category" else "product"
    languages = ContentPage.Language.choices if kind == "category" else CatalogTranslation.PRODUCT_LANGUAGES
    language = data.get("language", "ky")
    if language not in [code for code, _ in languages]:
        language = "ky"
    filters = {"kind": kind, "language": language, "q": data.get("q", "").strip()[:100],
               "page": data.get("page", "1")}
    target = "category" if kind == "category" else "product_id"
    selected_key = data.get(target, "")
    url = reverse("catalog_translations")
    error, status, selected, row = "", 200, None, None

    try:
        if request.method == "POST":
            catalog_translations.save(request.user, data)
            return redirect(url + "?" + urlencode(filters | {target: selected_key}))
        if selected_key:
            catalog_translations.source(data)
    except Problem as problem:
        if problem.status == 403:
            return HttpResponseForbidden(str(problem))
        error, status = str(problem), problem.status

    translations = CatalogTranslation.objects.filter(language=language)
    if kind == "product":
        products = Product.objects.order_by("sku")
        page = Paginator(search_products(products, filters["q"]), 40).get_page(filters["page"])
        rows = {str(entry.product_id): entry for entry in
                translations.filter(product_id__in=[product.pk for product in page])}
        items = [(str(product.pk), f"{product.sku} · {product.name}") for product in page]
        if selected_key and status != 404:
            try:
                selection = catalog_translations.source({"product_id": selected_key})
                selected = products.filter(pk=selection["product_id"]).first()
                row = translations.filter(product=selected).first() if selected else None
            except Problem:
                pass
    else:
        keys = Product.objects.exclude(category="").order_by("category").values_list("category", flat=True).distinct()
        page = Paginator([key for key in keys if filters["q"].casefold() in key.casefold()], 40).get_page(filters["page"])
        rows = {entry.category: entry for entry in
                translations.filter(product__isnull=True, category__in=page.object_list)}
        items = [(key, key) for key in page]
        if selected_key and Product.objects.filter(category=selected_key).exists():
            selected = {"name": selected_key}
            row = translations.filter(product__isnull=True, category=selected_key).first()

    links = [(label, state(rows.get(key)), url + "?" + urlencode(filters | {target: key}))
             for key, label in items]
    paging = [(label, url + "?" + urlencode(filters | {"page": number})) for label, number in (
        ("Назад", page.number - 1) if page.has_previous() else ("", None),
        ("Дальше", page.number + 1) if page.has_next() else ("", None),
    ) if number is not None]
    draft = row.draft if row else {}
    return render(request, "commerce/catalog_translations.html", {
        "filters": filters, "links": links, "paging": paging, "target": target,
        "selected_key": selected_key, "selected": selected, "row": row, "state": state(row),
        "draft": draft, "can_edit": can_edit, "can_publish": can_publish,
        "error": error, "languages": languages, "source": language == CatalogTranslation.SOURCE,
        "characteristic_fields": [(key, label, draft.get(key, "")) for key, label in
                                  catalog_translations.CHARACTERISTIC_FIELDS.items()],
        "characteristic_limit": catalog_translations.CHARACTERISTIC_LIMIT,
        "history": row.revisions.select_related("actor").order_by("-version")[:25] if row else [],
    }, status=status)
