from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST, require_http_methods

from . import account, catalog_browse, catalog_translations, content, homepage, media, product_review_web, product_reviews, recipes, reporting, retail_ui, shared_cart, word_campaign
from .access import buyer_browser, staff_role
from .contracts import Problem, bad_input
from .models import ContentImage, ContentPage, ContentRoute, Favorite, Product
from .sales import buy_again, catalog, product_detail, repeat_order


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


def catalog_link(filters, anchor="#catalog"):
    return reverse("storefront") + ("?" + urlencode(filters) if filters else "") + anchor


def retail_price(minor):
    whole, fraction = divmod(minor, 100)
    return f"{whole},{fraction:02} сом"


@never_cache
@ensure_csrf_cookie
def storefront(request):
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
    query, category = filters.get("q", ""), filters.get("category", "")
    section, sort = filters.get("section", ""), filters.get("sort", "")
    offset, in_stock = filters.get("offset", 0), "in_stock" in filters
    browse = bool(filters or draft)
    selected = request.GET.get("language")
    if not buyer and selected in ContentPage.Language.values:
        request.session[retail_ui.SESSION_LANGUAGE] = selected
    language = retail_ui.browser_language(request, buyer=buyer)
    result = catalog(request.user, query=query, category=category, language=language, offset=offset,
                     section=section, sort=sort, in_stock=in_stock)
    options = homepage.public_feed("web", language, include_blocks=not browse)
    blocks = options["blocks"]
    featured = blocks[0] if blocks and blocks[0]["type"] == "banner" else None
    navigation = content.public_queryset("web", language).filter(page__kind="page")
    languages = [(code, label, catalog_link(filters | {"language": code}, anchor="#catalog" if browse else ""))
                 for code, label in ContentPage.Language.choices]
    page_filters = filters | {"language": language}
    category_filters = {key: value for key, value in page_filters.items() if key not in {"category", "offset"}}
    categories = [row | {"url": catalog_link(category_filters | {"category": row["key"]})}
                  for row in options["category_items"]]
    next_offset = result["next_offset"]
    return render(request, "commerce/store.html", {
        "language": language, "store_languages": languages,
        "retail_ui": True, "retail_translations": retail_ui.browser_messages(language),
        "just_signed_in": buyer and request.session.pop("retail_just_signed_in", False),
        "store_language_return": catalog_link(filters, anchor="#catalog" if browse else ""),
        "products": result["items"], "q": query, "category": category, "navigation": navigation[:12],
        "categories": categories, "all_categories_url": catalog_link(category_filters),
        "category_label": next((row["label"] for row in categories if row["key"] == category), category),
        "section": section, "section_options": catalog_browse.SECTIONS.items(),
        "sort": sort, "sort_options": catalog_browse.SORTS.items(), "in_stock": in_stock,
        "catalog_query": urlencode({"from_catalog": "1"} | page_filters),
        "catalog_prev": catalog_link(page_filters | {"offset": max(0, offset - 30)}) if offset else "",
        "catalog_next": catalog_link(page_filters | {"offset": next_offset}) if next_offset and next_offset <= 50000 else "",
        "featured_banner": featured, "home_blocks": blocks[1:] if featured else blocks,
        "buy_again": buy_again(request.user, language) if buyer and not browse else [],
        "browse": browse,
        "buyer_phone": request.user.username.removeprefix("customer:") if buyer else "",
        "buyer_addresses": account.address_queryset(request.user) if buyer else [],
        "published_word_campaign": word_campaign.published(), "repeat_draft": draft,
    })


@never_cache
@login_required
@ensure_csrf_cookie
def office(request):
    role = staff_role(request.user)
    if role == "quality":
        return redirect("picking_office")
    if role not in reporting.REPORT_ROLES:
        if request.user.has_perm("commerce.manage_staffprofile"):
            return redirect("staff_office")
        if request.user.has_perm("commerce.operate_exchange"):
            return redirect("exchange_office")
        if any(request.user.has_perm(permission) for permission in (
            "commerce.manage_publicsettings", "commerce.manage_nikita", "commerce.manage_delivery_zones",
        )):
            return redirect("settings_office")
        if request.user.has_perm("commerce.view_gopaypayment"):
            return redirect("finance_verification")
        if request.user.has_perm("commerce.manage_marketing_plans"):
            return redirect("marketing_office")
        if request.user.has_perm("commerce.manage_referrals") or request.user.has_perm("commerce.confirm_word_purchase"):
            return redirect("referral_office")
        if request.user.has_perm("commerce.manage_word_campaign"):
            return redirect("word_campaign_office")
        if any(request.user.has_perm(permission) for permission in (
            "commerce.add_refundcase", "commerce.review_refundcase", "commerce.view_refundcase",
        )):
            return redirect("refund_cases")
        if request.user.has_perm("commerce.change_contentpage") or request.user.has_perm("commerce.publish_contentpage"):
            return redirect("content_office")
        return HttpResponseForbidden("Рабочее место доступно только уполномоченным сотрудникам.")
    try:
        overview = reporting.dashboard(request.user, request.GET)
    except Problem as problem:
        return HttpResponseBadRequest(str(problem))
    assignees = []
    if role == "logist":
        assignees = get_user_model().objects.filter(
            is_active=True, staff_profile__role__in=["courier", "expediter"],
        ).order_by("username")
    return render(request, "commerce/office.html", {
        "role": role, "assignees": assignees, "overview": overview,
        "export_query": overview.get("export_query", ""),
    })


@never_cache
def recipe_index(request):
    selected_language = request.GET.get("language")
    language = selected_language if selected_language in ContentPage.Language.values else retail_ui.browser_language(request)
    published = content.public_queryset("web", language).filter(page__kind=ContentPage.Kind.RECIPE)
    rows = Paginator(published.order_by("-starts_at", "page__slug"), 24).get_page(request.GET.get("page"))
    return render(request, "commerce/recipe_index.html", {
        "recipes": rows, "language": language, "languages": ContentPage.Language.choices, "retail_ui": True,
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
    return render(request, "commerce/company_page.html", {
        "page": page, "navigation": navigation[:12], "language": language,
        "recipe": recipe, "retail_ui": recipe,
        "recipe_products": [item | {"price": retail_price(item["unit_price_minor"])} for item in products],
    })


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def product_page(request, product_id):
    buyer = buyer_browser(request.user)
    if request.method == "POST" and not buyer:
        return HttpResponseForbidden("Войдите с подтверждённым номером покупателя.")
    product = get_object_or_404(Product.objects.select_related("image").defer("image__body"),
                                pk=product_id, active=True)
    selected_language = request.GET.get("language")
    if request.method == "GET" and not buyer and selected_language in ContentPage.Language.values:
        request.session[retail_ui.SESSION_LANGUAGE] = selected_language
    language = retail_ui.browser_language(request, buyer=buyer)
    return_filters = {"q": product.sku}
    catalog_query = ""
    if request.GET.get("from_catalog") == "1":
        try:
            return_filters = catalog_parameters(request.GET) | {"language": language}
            catalog_query = urlencode({"from_catalog": "1"} | return_filters)
        except Problem:
            pass
    path = reverse("product_page", args=(product.pk,))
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
    return render(request, "commerce/product_page.html", {
        "language": language, "retail_ui": True, "text": detail,
        "can_favorite": buyer, "favorite": buyer and Favorite.objects.filter(user=request.user, product=product).exists(),
        "product": product, "price": retail_price(detail["unit_price_minor"]),
        "image": detail["image"], "available": detail["available"],
        "characteristics": [(label, detail["characteristics"][key]) for key, label in
                            catalog_translations.CHARACTERISTIC_FIELDS.items() if key in detail["characteristics"]],
        "cart_version": cart.version if cart else None,
        "cart_quantity": quantity,
        "cart_remaining": max(0, min(detail["available"], shared_cart.MAX_QUANTITY) - quantity),
        "cart_error": retail_ui.error_text(language, str(error)) if error else "",
        "canonical": request.build_absolute_uri(path),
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
    urls = [request.build_absolute_uri(reverse("storefront"))]
    urls.extend(request.build_absolute_uri(reverse("company_page", args=(row.page.language, row.page.slug)))
                for row in content.public_queryset("web", indexable=True)[:49999])
    product_ids = Product.objects.filter(active=True).order_by("pk").values_list("pk", flat=True)
    urls.extend(request.build_absolute_uri(reverse("product_page", args=(product_id,)))
                for product_id in product_ids[:50000 - len(urls)])
    return render(request, "commerce/sitemap.xml", {"urls": urls}, content_type="application/xml")


def robots(request):
    sitemap_url = request.build_absolute_uri(reverse("sitemap"))
    return HttpResponse(
        "User-agent: *\nDisallow: /admin/\nDisallow: /office/\nDisallow: /api/\n"
        f"Disallow: /business/account/\nDisallow: /account/\nSitemap: {sitemap_url}\n",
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


def content_image(request, image_id):
    try:
        return media.image_response(image_id)
    except Problem as error:
        raise Http404 from error


@login_required
def content_preview_image(request, image_id):
    try:
        return media.image_response(image_id, preview_user=request.user)
    except Problem as error:
        raise Http404 from error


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
    assets = ContentImage.objects.only("alt", "width", "height").order_by("-created_at", "pk")
    draft = None
    try:
        if page_id:
            selected = get_object_or_404(pages, pk=content.identity(page_id))
        if request.method == "POST":
            data = request.POST.dict()
            action = data.get("action")
            if action == "asset":
                media.upload(request.user, request.POST, request.FILES.get("file"))
                target = "?page=" + str(selected.pk) if selected else ""
                return redirect(reverse("content_office") + target)
            if action == "remove_asset":
                media.remove(request.user, content.identity(data.get("asset_id")))
                target = "?page=" + str(selected.pk) if selected else ""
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
    return render(request, "commerce/content_office.html", {
        "selected": selected, "draft": draft, "pages": pages[:200], "can_edit": can_edit,
        "can_publish": can_publish, "errors": errors, "languages": ContentPage.Language.choices,
        "kinds": ContentPage.Kind.choices,
        "history": selected.revisions.select_related("actor").order_by("-version")[:12] if selected else [],
        "assets": assets[:100] if can_edit else [],
        "library": assets.filter(alt__icontains=asset_query)[:100] if can_edit else [],
        "asset_query": asset_query, "dependencies": dependencies,
        "can_remove_asset": can_edit and request.user.has_perm("commerce.delete_contentimage"),
        "selected_image_id": str(selected.image_id) if selected and selected.image_id else "",
        "addresses": ContentRoute.objects.filter(page=selected).select_related("actor").order_by("-created_at")[:30]
        if selected else [],
    }, status=status)
