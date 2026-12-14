from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST, require_http_methods

from . import account, catalog_browse, catalog_seo, catalog_translations, content, delivery_monitor, homepage, media, product_review_web, product_reviews, recipes, reporting, retail_ui, seo, shared_cart, word_campaign
from .access import buyer_browser, staff_role, token_user
from .contracts import Problem, bad_input
from .office_access import destination
from .models import AudienceSegment, ContentImage, ContentPage, ContentRoute, Favorite, MediaFolder, MediaTag, Product
from .pricing import personal_offers
from .sales import buy_again, catalog, product_detail, recommendations, repeat_order


def catalog_parameters(data):
    controls = catalog_browse.controls(data)
    try:
        offset = int(data.get("offset", "0"))
    except ValueError:
        raise bad_input("offset") from None
    if not 0 <= offset <= 50000:
        raise bad_input("offset")
    return {key: value for key, value in (
        ("q", data.get("q", "").strip()[:100]), ("category", data.get("category", "")[:120]),
        ("section", controls["section"]), ("sort", controls["sort"]),
        ("in_stock", "1" if controls["in_stock"] else ""), ("offset", offset),
    ) if value}


def catalog_link(filters, anchor="#catalog", *, path=None):
    return (path or reverse("storefront")) + ("?" + urlencode(filters) if filters else "") + anchor


def canonical_redirect(request, path):
    params = request.GET.copy()
    params.pop("language", None)
    return redirect(path + ("?" + params.urlencode() if params else ""), permanent=True)


@never_cache
@ensure_csrf_cookie
def storefront(request, category_landing=None):
    draft = None
    buyer = buyer_browser(request.user)
    if "repeat" in request.GET:
        if not buyer:
            raise Http404
        try:
            draft = repeat_order(request.user, request.GET["repeat"])
        except Problem as problem:
            raise Http404 from problem
        if draft["site_id"] is not None:
            raise Http404
    try:
        filters = catalog_parameters(request.GET)
    except Problem as problem:
        return HttpResponseBadRequest(str(problem))
    if category_landing:
        filters["category"] = category_landing.category
    query, category = filters.get("q", ""), filters.get("category", "")
    section, sort = filters.get("section", ""), filters.get("sort", "")
    offset, in_stock = filters.get("offset", 0), "in_stock" in filters
    browse = bool(filters or draft)
    selected = request.GET.get("language")
    if not category_landing and not buyer and selected in ContentPage.Language.values:
        request.session[retail_ui.SESSION_LANGUAGE] = selected
    language = category_landing.language if category_landing else retail_ui.browser_language(request, buyer=buyer)
    result = catalog(request.user, query=query, category=category, language=language, offset=offset,
                     section=section, sort=sort, in_stock=in_stock)
    options = homepage.public_feed("web", language, user=request.user, include_blocks=not browse)
    blocks = options["blocks"]
    featured = blocks[0] if blocks and blocks[0]["type"] == "banner" else None
    navigation = content.public_queryset("web", language).filter(page__kind="page")
    languages = [(code, label, catalog_link(filters | {"language": code}, anchor="#catalog" if browse else ""))
                 for code, label in ContentPage.Language.choices]
    page_filters = filters | {"language": language}
    catalog_query = urlencode({"from_catalog": "1"} | page_filters)
    category_filters = {key: value for key, value in page_filters.items() if key not in {"category", "offset"}}
    category_paths = catalog_seo.category_links([row["key"] for row in options["category_items"]], language)
    stable_filters = {key: value for key, value in category_filters.items() if key != "language"}
    categories = [row | {"url": catalog_link(stable_filters, path=category_paths[row["key"]])
                         if row["key"] in category_paths else catalog_link(category_filters | {"category": row["key"]})}
                  for row in options["category_items"]]
    category_label = next((row["label"] for row in categories if row["key"] == category), category)
    seo_meta, category_path = None, category_paths.get(category)
    if category_landing:
        variants = catalog_seo.category_variants(category)
        variant = variants.get(language)
        if variant is None:
            raise Http404
        languages = [(code, label, catalog_link(stable_filters, path=variants[code].path)
                      if code in variants else href) for code, label, href in languages]
        unfiltered = not (filters.keys() - {"category"})
        seo_meta = seo.metadata(
            request, variant.path, title=category_label, fields=variant.fields,
            indexable=variant.indexable and unfiltered, variants=catalog_seo.indexable_paths(variants),
            structured={"@type": "CollectionPage", "name": category_label, "inLanguage": language},
        )
        page_filters = {key: value for key, value in page_filters.items() if key not in {"category", "language"}}
    elif browse:
        seo_meta = seo.metadata(request, category_path or reverse("storefront"), title=category_label or "Barkad Digital",
                                indexable=False)
    buy_again_items = buy_again(request.user, language) if buyer and not browse else []
    recommended = recommendations(request.user if buyer else None, language) if not browse else []
    all_items = [*result["items"], *buy_again_items, *recommended,
                 *(item for block in blocks for item in block.get("products", []))]
    paths = catalog_seo.product_links({item["id"] for item in all_items if "id" in item}, language)
    for item in all_items:
        item["web_path"] = paths.get(item.get("id"))
    next_offset = result["next_offset"]
    return render(request, "commerce/store.html", {
        "language": language, "store_languages": languages,
        "retail_ui": True, "retail_translations": retail_ui.browser_messages(language),
        "just_signed_in": buyer and request.session.pop("retail_just_signed_in", False),
        "store_language_return": catalog_link(filters, anchor="#catalog" if browse else ""),
        "products": result["items"], "q": query, "category": category, "navigation": navigation[:12],
        "categories": categories, "all_categories_url": catalog_link(category_filters),
        "category_label": category_label, "category_landing": bool(category_landing),
        "catalog_action": category_path if category_landing else reverse("storefront"), "seo": seo_meta,
        "section": section, "section_options": catalog_browse.SECTIONS.items(),
        "sort": sort, "sort_options": catalog_browse.SORTS.items(), "in_stock": in_stock,
        "catalog_query": catalog_query,
        "catalog_prev": catalog_link(page_filters | {"offset": max(0, offset - 30)}, path=category_path if category_landing else None) if offset else "",
        "catalog_next": catalog_link(page_filters | {"offset": next_offset}, path=category_path if category_landing else None) if next_offset and next_offset <= 50000 else "",
        "featured_banner": featured, "home_blocks": blocks[1:] if featured else blocks,
        "buy_again": buy_again_items,
        "recommendations": recommended,
        "personal_offers": personal_offers(request.user, language) if buyer and not browse else [],
        "browse": browse,
        "buyer_phone": request.user.username.removeprefix("customer:") if buyer else "",
        "buyer_addresses": account.address_queryset(request.user) if buyer else [],
        "published_word_campaign": word_campaign.published(), "repeat_draft": draft,
    })


@require_http_methods(["GET", "HEAD"])
def catalog_category(request, language, slug):
    try:
        translation = catalog_seo.match_path("category", language, slug)
    except Problem as problem:
        raise Http404 from problem
    if not Product.objects.filter(category=translation.category, active=True).exists():
        raise Http404
    canonical = translation.published["seo_slug"]
    if canonical != slug:
        return canonical_redirect(request, catalog_seo.route_path("category", language, canonical))
    return storefront(request, category_landing=translation)


@never_cache
@login_required
@ensure_csrf_cookie
def office(request):
    role = staff_role(request.user)
    landing = destination(request.user)
    if landing is None:
        return HttpResponseForbidden("Рабочее место доступно только уполномоченным сотрудникам.")
    if landing != "office":
        return redirect(landing)
    source_error = ""
    try:
        overview = reporting.dashboard(request.user, request.GET, include_director_details=True)
    except Problem as problem:
        if problem.code != "report_source_unavailable":
            return HttpResponseBadRequest(str(problem))
        source_error = str(problem)
        period = reporting.Period.read(request.GET).params()
        status = reporting.order_status(request.GET)
        filters = period | {"status": status} if status else period
        overview = {"period": period, "order_status": status, "export_query": urlencode(filters)}
    delivery_today = None
    director_events = None
    if role == "director":
        channel = overview["period"]["channel"]
        try:
            with reporting.report_source("deliveries"):
                delivery_today = delivery_monitor.today(request.user, channel)
        except Problem as problem:
            if problem.code != "report_source_unavailable":
                raise
        try:
            director_events = reporting.director_recent_events(request.user, channel)
        except Problem as problem:
            if problem.code != "report_source_unavailable":
                raise
    assignees = []
    if role == "logist":
        assignees = get_user_model().objects.filter(
            is_active=True, staff_profile__role__in=["courier", "expediter"],
        ).order_by("username")
    states = [
        {"code": code, "label": reporting.STATUS_LABELS.get(code, code), "count": count}
        for code, count in overview.get("states", {}).items()
    ]
    return render(request, "commerce/office.html", {
        "states": states, "role": role, "assignees": assignees, "overview": overview,
        "export_query": overview.get("export_query", ""), "source_error": source_error,
        "delivery_today": delivery_today, "director_events": director_events,
        "order_states": reporting.STATUS_LABELS if role in {"manager", "director"} else {},
    }, status=503 if source_error else 200)


@never_cache
def recipe_index(request):
    selected_language = request.GET.get("language")
    language = selected_language if selected_language in ContentPage.Language.values else retail_ui.browser_language(request)
    published = content.public_queryset("web", language).filter(page__kind=ContentPage.Kind.RECIPE)
    rows = Paginator(published.order_by("-starts_at", "page__slug"), 24).get_page(request.GET.get("page"))
    variants = recipe_index_paths()
    return render(request, "commerce/recipe_index.html", {
        "recipes": rows, "language": language, "languages": ContentPage.Language.choices, "retail_ui": True,
        "seo": seo.metadata(request, recipe_path(language), title=retail_ui.translate(language, "Рецепты"),
                            indexable=language in variants and rows.number == 1, variants=variants),
    })


@never_cache
def company_page(request, language, slug):
    route = get_object_or_404(ContentRoute, language=language, slug=slug)
    page = get_object_or_404(content.public_queryset("web", language), page_id=route.page_id)
    if page.page.slug != slug:
        return redirect("company_page", language=language, slug=page.page.slug, permanent=True)
    navigation = content.public_queryset("web", language).filter(page__kind="page")
    recipe = page.page.kind == ContentPage.Kind.RECIPE
    products = recipes.products_by_revision([page], language).get(page.pk, []) if recipe else []
    paths = catalog_seo.product_links({item["id"] for item in products}, language)
    return render(request, "commerce/company_page.html", {
        "page": page, "navigation": navigation[:12], "language": language,
        "recipe": recipe, "retail_ui": recipe,
        "recipe_products": [item | {"price": retail_ui.som(item["unit_price_minor"]),
                                    "web_path": paths.get(item["id"])} for item in products],
        "seo": seo.metadata(
            request, seo.page_path(page), title=f"{page.title} · Barkad Digital",
            description=page.seo_description or page.body, fields=page.seo_fields,
            image=reverse("content_image", args=(page.image_id,)) if page.image_id else None,
            indexable=page.indexable, variants=content.indexable_alternates(page),
            structured={"@type": "Recipe", "name": page.title, "inLanguage": language,
                        "recipeInstructions": page.body} if recipe else None,
        ),
    })


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def product_page(request, product_id=None, language=None, slug=None):
    buyer = buyer_browser(request.user)
    if request.method == "POST" and not buyer:
        return HttpResponseForbidden("Войдите с подтверждённым номером покупателя.")
    route = None
    if language is not None:
        try:
            route = catalog_seo.match_path("product", language, slug)
        except Problem as problem:
            raise Http404 from problem
        product_id = route.product_id
    product = get_object_or_404(Product.objects.select_related("image").defer("image__body"),
                                pk=product_id, active=True)
    selected_language = request.GET.get("language")
    if route is None and request.method == "GET" and not buyer and selected_language in ContentPage.Language.values:
        request.session[retail_ui.SESSION_LANGUAGE] = selected_language
    language = language or (selected_language if selected_language in ContentPage.Language.values else
                            retail_ui.browser_language(request, buyer=buyer))
    legacy_path = reverse("product_page", args=(product.pk,))
    variants = catalog_seo.product_variants(product.pk)
    if route is not None and (language not in variants or variants[language].path == legacy_path):
        raise Http404
    variant = variants.get(language, variants["ru"])
    if (route is not None and slug != route.published["seo_slug"] or
            route is None and request.method in ("GET", "HEAD") and language in variants and variant.path != legacy_path):
        return canonical_redirect(request, variant.path)
    return_filters = {"q": product.sku}
    catalog_query = ""
    if request.GET.get("from_catalog") == "1":
        try:
            return_filters = catalog_parameters(request.GET) | {"language": language}
            catalog_query = urlencode({"from_catalog": "1"} | return_filters)
        except Problem:
            pass
    path = variant.path if route is not None else legacy_path
    card_url = path + ("?" + catalog_query if catalog_query else "")
    error, review_error = None, None
    if request.method == "POST":
        if request.POST.get("action") == "add_to_cart":
            try:
                if request.POST.get("cart_account") != str(request.user.pk):
                    raise Problem("cart_account_changed", "Аккаунт изменился. Обновите страницу.", 409)
                try:
                    version = int(request.POST.get("cart_version", ""))
                    quantity = int(request.POST.get("quantity", ""))
                except ValueError:
                    raise bad_input("quantity") from None
                shared_cart.change(request.user, {
                    "action": "add_product", "version": version, "sku": product.sku, "delta": quantity,
                })
                return redirect(card_url + "#product-cart")
            except Problem as problem:
                error = problem
        elif request.POST.get("action") == "review":
            try:
                product_reviews.submit(request.user, product.pk, {
                    "rating": product_review_web.form_integer(request.POST, "rating"),
                    "text": request.POST.get("text", ""),
                })
                return redirect(card_url + "#product-reviews")
            except Problem as problem:
                review_error = problem
        else:
            mode = request.POST.get("favorite")
            if mode not in {"add", "remove"}:
                return HttpResponseBadRequest("Выберите действие для избранного.")
            account.favorite_write(request.user, {"sku": product.sku, "selected": mode == "add"})
            return redirect(card_url)
    detail = product_detail(product, language)
    cart = shared_cart.current(request.user) if buyer else None
    quantity = cart.quantities.get(product.sku, 0) if cart else 0
    try:
        review_offset = min(50000, max(0, int(request.GET.get("reviews_offset", "0"))))
    except ValueError:
        review_offset = 0
    reviews = product_reviews.snapshot(product.pk, request.user if buyer else None, offset=review_offset)
    review_link = card_url + ("&" if catalog_query else "?") + "reviews_offset="
    schema = {
        "@type": "Product", "name": detail["name"], "sku": product.sku,
        "description": detail["description"],
        "offers": {
            "@type": "Offer", "priceCurrency": "KGS",
            "price": f"{detail['unit_price_minor'] // 100}.{detail['unit_price_minor'] % 100:02}",
            "availability": "https://schema.org/" + ("InStock" if detail["available"] else "OutOfStock"),
            "url": request.build_absolute_uri(variant.path),
        },
    }
    if reviews["count"]:
        schema["aggregateRating"] = {"@type": "AggregateRating", "ratingValue": reviews["average"],
                                     "ratingCount": reviews["count"]}
    return render(request, "commerce/product_page.html", {
        "language": language, "retail_ui": True, "text": detail,
        "can_favorite": buyer, "favorite": buyer and Favorite.objects.filter(user=request.user, product=product).exists(),
        "product": product, "price": retail_ui.som(detail["unit_price_minor"]),
        "image": detail["image"], "available": detail["available"],
        "characteristics": [(label, detail["characteristics"][key]) for key, label in
                            catalog_translations.CHARACTERISTIC_FIELDS.items() if key in detail["characteristics"]],
        "cart_version": cart.version if cart else None,
        "cart_quantity": quantity,
        "cart_remaining": max(0, min(detail["available"], shared_cart.MAX_QUANTITY) - quantity),
        "cart_error": retail_ui.error_text(language, str(error)) if error else "",
        "seo": seo.metadata(
            request, variant.path, title=f"{detail['name']} · Barkad Digital",
            description=detail["description"] or detail["name"], fields=variant.fields if language in variants else {},
            image=detail["image"]["url"] if detail["image"] else None,
            indexable=variant.indexable and language in variants and not review_offset,
            variants=catalog_seo.indexable_paths(variants),
            structured=schema,
        ),
        "catalog_url": catalog_link(return_filters), "catalog_query": catalog_query,
        "related_products": detail["related_products"],
        "reviews": reviews,
        "review_error": retail_ui.error_text(language, str(review_error)) if review_error else "",
        "review_draft": request.POST if review_error else reviews["own"],
        "review_prev": f"{review_link}{max(0, review_offset - product_reviews.PAGE_SIZE)}#product-reviews" if review_offset else "",
        "review_next": f"{review_link}{reviews['next_offset']}#product-reviews" if reviews["next_offset"] else "",
    }, status=(error or review_error).status if (error or review_error) else 200)


@never_cache
def sitemap(request):
    from collections import defaultdict

    paths = [reverse("storefront"), *recipe_index_paths().values()]
    paths.extend(seo.page_path(row) for row in content.public_queryset("web", indexable=True)[:50000])
    products = Product.objects.filter(active=True)
    active_categories = set(products.exclude(category="").values_list("category", flat=True).distinct())
    versions = defaultdict(list)
    for row in catalog_seo.published_translations().only("language", "published", "product", "category").iterator():
        if row.product_id:
            versions[row.product_id].append(row)
        elif row.category in active_categories and (slug := row.published.get("seo_slug")) and not row.published.get("seo_noindex"):
            paths.append(catalog_seo.route_path("category", row.language, slug))
    for product_id in products.order_by("pk").values_list("pk", flat=True).iterator():
        paths.extend(catalog_seo.indexable_paths(catalog_seo.product_variants(product_id, versions[product_id])).values())
        if len(paths) >= 50000:
            break
    return render(request, "commerce/sitemap.xml", {"urls": [request.build_absolute_uri(path) for path in paths[:50000]]},
                  content_type="application/xml")


def recipe_path(language):
    return reverse("recipe_index") + "?" + urlencode({"language": language})


def recipe_index_paths():
    languages = content.public_queryset("web", indexable=True).filter(page__kind=ContentPage.Kind.RECIPE)
    return {language: recipe_path(language) for language in
            languages.order_by("page__language").values_list("page__language", flat=True).distinct()}


def robots(request):
    sitemap_url = request.build_absolute_uri(reverse("sitemap"))
    return HttpResponse(
        "User-agent: *\n" + "".join(f"Disallow: {prefix}\n" for prefix in seo.PRIVATE_PREFIXES) +
        f"Sitemap: {sitemap_url}\n",
        content_type="text/plain; charset=utf-8",
    )


@never_cache
@require_POST
def content_asset_upload(request):
    try:
        result = media.upload(request.user, request.POST, request.FILES.get("file"))
    except Problem as problem:
        return JsonResponse({"code": problem.code, "message": str(problem), **problem.details}, status=problem.status)
    return JsonResponse(result, status=201)


def content_image(request, image_id, size=None):
    channel = "mobile" if request.GET.get("channel") == "mobile" else "web"
    user = token_user(request) if channel == "mobile" else request.user
    try:
        return media.image_response(image_id, size=size, user=user, channel=channel)
    except Problem as error:
        raise Http404 from error


@login_required
def content_preview_image(request, image_id):
    try:
        return media.image_response(image_id, preview_user=request.user)
    except Problem as error:
        raise Http404 from error


@login_required
def content_original_image(request, image_id):
    try:
        return media.original_response(request.user, image_id)
    except Problem as error:
        raise Http404 from error


@never_cache
@login_required
def content_analytics(request):
    user = request.user
    if not (staff_role(user) == "director" or user.has_perm("commerce.change_contentpage")
            or user.has_perm("commerce.publish_contentpage")):
        return HttpResponseForbidden("Недостаточно прав.")
    languages = dict(ContentPage.Language.choices)
    kinds = dict(ContentPage.Kind.choices)
    rows = [dict(row, language_label=languages[row["language"]], kind_label=kinds[row["kind"]])
            for row in content.publication_statistics()]
    return render(request, "commerce/content_analytics.html", {"rows": rows})


@never_cache
@login_required
def content_office(request):
    can_edit = request.user.has_perm("commerce.change_contentpage")
    can_publish = request.user.has_perm("commerce.publish_contentpage")
    if not can_edit and not can_publish:
        return HttpResponseForbidden("Недостаточно прав.")
    pages = ContentPage.objects.order_by("language", "slug")
    page_id = request.POST.get("id") if request.method == "POST" else request.GET.get("page")
    selected = None
    status = 200
    errors = ""
    dependencies = []
    asset_query = request.GET.get("asset_q", "").strip()[:100]
    asset_folder = request.GET.get("asset_folder", "")[:100]
    asset_tag = request.GET.get("asset_tag", "")[:100]
    asset_usage = request.GET.get("asset_usage", "")
    if asset_usage not in {"used", "unused"}:
        asset_usage = ""
    assets = ContentImage.objects.select_related("folder").only(
        "alt", "width", "height", "folder__name",
    ).order_by("-created_at", "pk")
    library = assets.filter(alt__icontains=asset_query).prefetch_related("tags")
    draft = None
    try:
        if page_id:
            selected = get_object_or_404(pages, pk=content.identity(page_id))
        if can_edit and asset_folder:
            folder = None if asset_folder == "unfiled" else media.find_folder(asset_folder)
            library = library.filter(folder=folder)
        if can_edit and asset_tag:
            library = library.filter(tags__pk=content.identity(asset_tag))
        if request.method == "POST":
            data = request.POST.dict()
            action = data.get("action")
            if action == "upload_asset_batch":
                folder, results = media.upload_batch(request.user, data, request.FILES.getlist("files"))
                for filename, error in results:
                    if error:
                        messages.error(request, f"{filename} — {error}")
                    else:
                        messages.success(request, f"{filename} — загружен")
                target = {"asset_folder": folder.pk if folder else "unfiled"}
                if selected:
                    target["page"] = selected.pk
                return redirect(reverse("content_office") + "?" + urlencode(target))
            if action in {"asset", "remove_asset", "create_asset_folder", "move_asset", "edit_asset"}:
                if action == "asset":
                    media.upload(request.user, data, request.FILES.get("file"))
                elif action == "remove_asset":
                    media.remove(request.user, content.identity(data.get("asset_id")))
                elif action == "create_asset_folder":
                    media.create_folder(request.user, data)
                elif action == "move_asset":
                    media.move_image(request.user, data)
                else:
                    media.edit_image(request.user, data)
                filters = {key: value for key, value in (
                    ("page", selected.pk if selected else None),
                    ("asset_q", asset_query), ("asset_folder", asset_folder), ("asset_tag", asset_tag),
                    ("asset_usage", asset_usage),
                ) if value}
                target = "?" + urlencode(filters) if filters else ""
                return redirect(reverse("content_office") + target)
            try:
                data["version"] = int(data.get("version") or 0)
            except ValueError:
                raise bad_input("version") from None
            if action == "draft":
                data["indexable"] = request.POST.get("indexable") == "on"
                draft = data
                saved, _ = content.save_draft(request.user, data, page_id or None)
                page_id = saved["id"]
            elif action in {"publish", "withdraw"} and selected:
                data["channels"] = request.POST.getlist("channels")
                content.publish(request.user, selected.pk, data, withdraw=action == "withdraw")
            elif action == "rename" and selected:
                content.rename(request.user, selected.pk, data)
            else:
                raise bad_input("action")
            return redirect(reverse("content_office") + "?page=" + str(page_id))
    except Problem as problem:
        errors = str(problem)
        dependencies = problem.details.get("dependencies", [])
        status = problem.status
    if draft is None:
        draft = content.draft_view(selected) if selected else {"indexable": True, "language": "ru", "kind": "page"}
    translation_sources = pages.filter(language=ContentPage.Language.RUSSIAN)
    if selected:
        translation_sources = translation_sources.filter(kind=selected.kind)
    can_target_banner = can_publish and selected and selected.kind == ContentPage.Kind.BANNER
    offer_channels = ["web"]
    if can_publish and selected and selected.kind == ContentPage.Kind.B2B_OFFER:
        latest = selected.revisions.filter(action="publish").order_by("-version").first()
        if latest:
            offer_channels = content.revision_view(latest)["channels"]
        if request.method == "POST" and request.POST.get("action") == "publish":
            offer_channels = request.POST.getlist("channels")
    return render(request, "commerce/content_office.html", {
        "selected": selected, "draft": draft, "pages": pages[:200], "can_edit": can_edit,
        "can_publish": can_publish, "errors": errors, "languages": ContentPage.Language.choices,
        "kinds": ContentPage.Kind.choices, "offer_on_web": "web" in offer_channels,
        "offer_on_mobile": "mobile" in offer_channels,
        "translation_sources": translation_sources.only("title", "kind", "language", "slug"),
        "audience_segments": AudienceSegment.objects.order_by("name", "pk") if can_target_banner else [],
        "latest_audience_id": content.latest_audience_id(selected) if can_target_banner else None,
        "history": selected.revisions.select_related("actor", "audience_segment").order_by("-version")[:12]
        if selected else [],
        "assets": assets[:100] if can_edit else [],
        "library": media.library_rows(library, asset_usage) if can_edit else [],
        "asset_folders": list(MediaFolder.objects.all()) if can_edit else [], "asset_folder": asset_folder,
        "asset_tag": asset_tag, "asset_tags": MediaTag.objects.filter(images__isnull=False).distinct() if can_edit else [],
        "asset_query": asset_query, "asset_usage": asset_usage, "dependencies": dependencies,
        "max_batch_files": media.MAX_BATCH_FILES, "max_image_mib": media.MAX_INPUT_MIB,
        "can_remove_asset": can_edit and request.user.has_perm("commerce.delete_contentimage"),
        "selected_image_id": str(selected.image_id) if selected and selected.image_id else "",
        "addresses": ContentRoute.objects.filter(page=selected).select_related("actor").order_by("-created_at")[:30]
        if selected else [],
    }, status=status)
