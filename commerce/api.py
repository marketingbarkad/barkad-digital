import json
import secrets
import uuid
from functools import wraps

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.http import HttpResponse, JsonResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from . import (
    access, account, bulk_crm, catalog_browse, catalog_translations, claim_discussion, claim_photos, claims, content, courier_report, crm, delivery_monitor, dispatch, exchange, expediter_reports, expediter_routes, fulfillment, gopay, homepage, inbox, marketing, marketing_metrics,
    operations, order_corrections, partner_finance, partner_price_list, partners, pricing, product_reviews, push, recipes, redelivery, referrals, refunds, reporting, sales,
    retail_ui, shared_cart, site_options, staff,
    payment_register, stock_monitor,
    word_campaign,
)
from .contracts import Problem, bad_input, forbidden, identity, missing, natural, text_field
from .models import ApiSession, ContentPage, ContentRevision, Order, Picking, Product
from .pricing import personal_offers


def error_response(problem, language="ru"):
    response = JsonResponse({"code": problem.code, "message": retail_ui.error_text(language, str(problem)),
                             "correlation_id": str(uuid.uuid4()), **problem.details}, status=problem.status)
    response["Cache-Control"] = "no-store"
    return response


def require_csrf(request):
    def protected_view(request):
        return None

    check = CsrfViewMiddleware(protected_view)
    if check.process_view(request, protected_view, (), {}) is not None:
        raise Problem("csrf_failed", "Обновите страницу и повторите действие.", 403)


def api(method, *, public=False, exchange=False, multipart=False):
    def decorate(view):
        @csrf_exempt
        @wraps(view)
        def endpoint(request, *args, **kwargs):
            try:
                if request.method != method:
                    response = error_response(Problem("method_not_allowed", "Метод не поддерживается.", 405))
                    response["Allow"] = method
                    return response
                if exchange:
                    token = settings.BARKAD_1C_TOKEN
                    supplied = request.headers.get("Authorization", "")
                    if not token or not secrets.compare_digest(supplied.encode(), ("Bearer " + token).encode()):
                        raise Problem("authentication_required", "Требуется ключ обмена.", 401)
                    user = None
                elif request.headers.get("Authorization"):
                    user = access.token_user(request)
                    sales.require_user(user)
                else:
                    user = request.user
                    if request.method != "GET" and user.is_authenticated:
                        require_csrf(request)
                if not public and not exchange:
                    sales.require_user(user)
                data = {}
                if method == "POST":
                    try:
                        if multipart:
                            if request.content_type != "multipart/form-data":
                                raise Problem("unsupported_media_type", "Ожидается multipart/form-data.", 415)
                            data = request.POST
                        else:
                            if request.content_type != "application/json":
                                raise Problem("unsupported_media_type", "Ожидается application/json.", 415)
                            data = json.loads(request.body)
                            if not isinstance(data, dict):
                                raise bad_input("body")
                    except (ValueError, RequestDataTooBig):
                        raise bad_input("body") from None
                result = view(request, user, data, *args, **kwargs)
                if isinstance(result, HttpResponse):
                    return result
                body, status = result if isinstance(result, tuple) else (result, 200)
                response = JsonResponse(body, status=status)
                response["Cache-Control"] = "no-store"
                return response
            except Problem as problem:
                return error_response(problem, request.headers.get("Accept-Language"))
        return endpoint
    return decorate


def paging(request):
    try:
        offset = int(request.GET.get("offset", "0"))
        limit = int(request.GET.get("limit", "30"))
    except ValueError:
        raise bad_input("offset/limit") from None
    if not 0 <= offset <= 50000 or not 1 <= limit <= 100:
        raise bad_input("offset/limit")
    return offset, limit


def listing(request, queryset, serialize):
    offset, limit = paging(request)
    rows = list(queryset[offset:offset + limit + 1])
    return {"items": [serialize(row) for row in rows[:limit]],
            "next_offset": offset + limit if len(rows) > limit else None}


@api("GET", public=True)
def health(request, user, data):
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return {"status": "ok"}


@api("POST", public=True)
def login(request, user, data):
    return access.password_login(request, data)


@api("POST", public=True)
def challenge(request, user, data):
    return access.start_phone(data, request.META.get("REMOTE_ADDR", ""))


@api("POST", public=True)
def verify(request, user, data):
    return access.verify_phone(data, referral_code=data.get("referral_code"), language=data.get("language"))


@api("POST", public=True)
def web_verify(request, user, data):
    from django.contrib.auth import login

    require_csrf(request)

    def establish_session(customer):
        login(request, customer)
        return access.context(customer)

    result = access.verify_phone(data, establish_session, referral_code=request.session.get(referrals.SESSION_INVITATION),
                                 language=request.session.get(retail_ui.SESSION_LANGUAGE))
    request.session[retail_ui.SESSION_LANGUAGE] = result["language"]
    request.session["retail_just_signed_in"] = True
    request.session.pop(referrals.SESSION_INVITATION, None)
    return result


@api("GET")
def me(request, user, data):
    return access.context(user)


@api("GET")
def word_campaign_progress(request, user, data):
    selected = request.GET.get("campaign")
    return word_campaign.progress(user, identity(selected) if selected else None)


@api("GET")
def referral_account(request, user, data):
    from django.urls import reverse

    result = referrals.details(user)
    code = result.get("code")
    return result | {"invite_url": request.build_absolute_uri(reverse("referral_invite", args=(code,))) if code else None}


@api("GET")
def staff_list(request, user, data):
    return listing(request, staff.staff_list(user), staff.staff_view)


@api("GET")
def staff_detail(request, user, data, employee):
    return staff.staff_detail(user, employee)


@api("POST")
def staff_invite(request, user, data):
    return staff.invite(user, data)


@api("POST", public=True)
def staff_activate(request, user, data):
    return staff.activate(data)


@api("POST")
def staff_deactivate(request, user, data, employee):
    return staff.change_access(user, employee, data)


@api("POST")
def staff_reinvite(request, user, data, employee):
    return staff.change_access(user, employee, data, reinvite=True)


@api("GET")
def profile_read(request, user, data):
    return account.profile(user)


@api("POST")
def profile_write(request, user, data):
    return account.update_profile(user, data)


@csrf_exempt
def profile_collection(request):
    endpoint = profile_write if request.method == "POST" else profile_read
    return endpoint(request)


@api("GET")
def address_list(request, user, data):
    return listing(request, account.address_queryset(user), account.address_view)


@api("POST")
def address_write(request, user, data, address_id=None):
    return account.address_write(user, data, address_id)


@api("POST")
def address_archive(request, user, data, address_id):
    return account.address_write(user, data, address_id, archive=True)


@csrf_exempt
def address_collection(request):
    endpoint = address_write if request.method == "POST" else address_list
    return endpoint(request)


@api("GET")
def favorite_list(request, user, data):
    return account.favorite_feed(user, *paging(request), language=catalog_translations.request_language(request))


@api("POST")
def favorite_write(request, user, data):
    return account.favorite_write(user, data)


@csrf_exempt
def favorite_collection(request):
    endpoint = favorite_write if request.method == "POST" else favorite_list
    return endpoint(request)


@api("POST")
def logout(request, user, data):
    _, _, token = request.headers.get("Authorization", "").partition(" ")
    if token:
        ApiSession.objects.filter(digest=access.token_digest(token), user=user).delete()
    else:
        from django.contrib.auth import logout as logout_user

        logout_user(request)
    return {"signed_out": True}


@api("POST")
def push_device(request, user, data):
    return push.register(request, user, data)


@api("GET", public=True)
def catalog(request, user, data):
    skus = request.GET.getlist("sku")
    if len(skus) > shared_cart.MAX_LINES or any(not sku.strip() or len(sku) > 64 for sku in skus):
        raise bad_input("sku")
    return sales.catalog(
        user, request.GET.get("site_id"), text_field(request.GET, "q", 100, required=False),
        text_field(request.GET, "category", 120, required=False), *paging(request),
        language=catalog_translations.request_language(request), skus=skus,
        channel=content.query_code(request.GET, "channel", content.CHANNELS, "web"),
        **catalog_browse.controls(request.GET),
    )


@api("GET", public=True)
def product_detail(request, user, data, product_id):
    site = sales.scoped_site(user, request.GET.get("site_id"))
    product = Product.objects.filter(pk=product_id, active=True).select_related("image").defer("image__body").first()
    if product is None:
        raise missing()
    detail = sales.product_detail(product, catalog_translations.request_language(request), user=user, site=site)
    if site is not None:
        return detail
    return detail | {"reviews": product_reviews.snapshot(product_id, user)}


@api("GET", public=True)
def list_product_reviews(request, user, data, product_id):
    if not Product.objects.filter(pk=product_id, active=True).exists():
        raise missing()
    offset, limit = paging(request)
    return product_reviews.snapshot(product_id, user, offset=offset, limit=limit)


@api("POST")
def submit_product_review(request, user, data, product_id):
    if not Product.objects.filter(pk=product_id, active=True).exists():
        raise missing()
    return product_reviews.submit(user, product_id, data)


@csrf_exempt
def product_review_collection(request, product_id):
    endpoint = submit_product_review if request.method == "POST" else list_product_reviews
    return endpoint(request, product_id)


def check_cart_account(request, user):
    expected = request.headers.get("X-Cart-Account")
    if expected is not None and expected != str(user.pk):
        raise Problem("cart_account_changed", "Аккаунт изменился. Обновите страницу.", 409)


@api("GET")
def cart_get(request, user, data):
    check_cart_account(request, user)
    return shared_cart.read(user, catalog_translations.request_language(request))


@api("POST")
def cart_post(request, user, data):
    check_cart_account(request, user)
    return shared_cart.change(user, data, catalog_translations.request_language(request))


@csrf_exempt
def cart_collection(request):
    return (cart_post if request.method == "POST" else cart_get)(request)


@api("POST")
def quote(request, user, data):
    check_cart_account(request, user)
    return sales.quote(user, data)


@api("GET", public=True)
def checkout_capabilities(request, user, data):
    return {"payment_methods": ["cash_on_delivery"] + (["gopay"] if gopay.enabled() else []),
            "gopay_test_mode": gopay.enabled(), **referrals.wallet_status(user)}


@api("POST")
def payment_start(request, user, data, order_id):
    return gopay.start(user, order_id)


@api("GET")
def payment_get(request, user, data, order_id):
    return gopay.get_payment(user, order_id)


@csrf_exempt
def payment_collection(request, order_id):
    endpoint = payment_start if request.method == "POST" else payment_get
    return endpoint(request, order_id)


@api("POST")
def payment_refresh(request, user, data, order_id):
    return gopay.refresh(user, order_id)


@csrf_exempt
def gopay_event(request):
    if request.method != "POST":
        return error_response(Problem("method_not_allowed", "Требуется POST.", 405))
    try:
        if request.content_type != "application/json":
            raise bad_input("body")
        return JsonResponse(gopay.handle_event(request.body, request.headers.get("GoPay-Nonce"),
                                               request.headers.get("GoPay-Signature")))
    except RequestDataTooBig:
        return error_response(bad_input("body"))
    except Problem as error:
        return error_response(error)


@api("GET")
def delivery_windows(request, user, data):
    if access.staff_role(user):
        raise forbidden()
    site = sales.scoped_site(user, request.GET.get("site_id"))
    return listing(request, pricing.listed_windows(user, site), pricing.window_view)


@api("POST")
def checkout(request, user, data):
    channel = Order.SourceChannel.MOBILE if request.headers.get("Authorization") else Order.SourceChannel.WEB
    return sales.checkout(user, data, request.headers.get("Idempotency-Key", ""), source_channel=channel)


@api("GET")
def orders(request, user, data):
    queryset = sales.visible_orders(user).prefetch_related("lines").order_by("-created_at", "pk")
    queryset = reporting.registry_filter(queryset, request.GET)
    if site_id := request.GET.get("site_id"):
        queryset = queryset.filter(site_id=identity(site_id))
    query = request.GET.get("q", "").strip()[:100]
    return listing(request, sales.search_orders(queryset, query), sales.order_view)


@api("GET")
def warehouse_stock(request, user, data):
    result = listing(request, stock_monitor.products(user, request.GET), stock_monitor.view)
    last_applied = stock_monitor.last_applied_at()
    return {**result, "fresh_for_minutes": stock_monitor.FRESH_FOR_MINUTES,
            "last_applied_at": last_applied.isoformat() if last_applied else None}


@api("GET")
def finance_verification(request, user, data):
    return payment_register.register(user, request.GET, *paging(request))


@api("GET")
def refund_registry(request, user, data):
    return listing(request, refunds.registry(user), refunds.view)


@api("GET")
def marketing_results(request, user, data):
    return marketing_metrics.summary(user, request.GET)


@api("GET")
def audience_segments(request, user, data):
    return listing(request, marketing.segments(user), marketing.segment_view)


@api("POST")
def audience_segment_write(request, user, data, segment_id=None):
    return marketing.save_segment(user, data, segment_id)


@csrf_exempt
def audience_segment_collection(request):
    return (audience_segment_write if request.method == "POST" else audience_segments)(request)


@api("GET")
def campaign_drafts(request, user, data):
    return listing(request, marketing.drafts(user), marketing.campaign_view)


@api("POST")
def campaign_draft_write(request, user, data, campaign_id=None):
    return marketing.save_campaign(user, data, campaign_id)


@csrf_exempt
def campaign_draft_collection(request):
    return (campaign_draft_write if request.method == "POST" else campaign_drafts)(request)


@api("POST")
def campaign_preview(request, user, data, campaign_id):
    return marketing.preview(user, campaign_id, data)


@api("POST")
def campaign_launch(request, user, data, campaign_id):
    return marketing.launch(user, campaign_id, data)


@api("POST")
def campaign_schedule(request, user, data, campaign_id):
    return marketing.schedule(user, campaign_id, data)


@api("POST")
def campaign_cancel_schedule(request, user, data, campaign_id):
    return marketing.cancel_schedule(user, campaign_id, data)


@api("GET")
def campaign_push_report(request, user, data, campaign_id):
    return marketing.push_report(user, campaign_id)


@api("GET")
def campaign_preview_history(request, user, data, campaign_id):
    return listing(request, marketing.previews(user, campaign_id), marketing.preview_view)


@api("POST")
def refund_proposal(request, user, data):
    return refunds.propose(user, data, request.headers.get("Idempotency-Key", ""))


@csrf_exempt
def refund_collection(request):
    endpoint = refund_proposal if request.method == "POST" else refund_registry
    return endpoint(request)


@api("POST")
def refund_decision(request, user, data, refund_id):
    return refunds.decide(user, refund_id, data)


@api("POST")
def refund_execution(request, user, data, refund_id):
    return refunds.execute(user, refund_id, data)


@api("GET")
def delivery_monitoring(request, user, data):
    now = timezone.now()
    return listing(request, delivery_monitor.deliveries(user, request.GET), lambda row: delivery_monitor.view(row, now))


@api("POST")
def delivery_retry(request, user, data, delivery_id):
    return redelivery.retry(user, delivery_id, data)


@api("GET")
def partner_financials(request, user, data, site_id):
    return partner_finance.overview(
        user, site_id, *paging(request), kind=request.GET.get("kind", ""),
        query=request.GET.get("q", ""), status=request.GET.get("status", ""),
        issued_from=request.GET.get("issued_from", ""), issued_to=request.GET.get("issued_to", ""),
        order_id=request.GET.get("order_id", ""),
    )


@api("GET")
def partner_document_file(request, user, data, site_id, document_id):
    version = None
    if "version" in request.GET:
        try:
            version = int(request.GET["version"])
        except ValueError:
            raise bad_input("version") from None
        version = natural({"version": version}, "version")
    return partner_finance.download(user, site_id, document_id, version=version)


@api("POST", exchange=True)
def financial_balance(request, user, data, site_id):
    return partner_finance.import_balance(site_id, data)


@api("POST", exchange=True, multipart=True)
def financial_document(request, user, data, site_id):
    return partner_finance.import_document(site_id, data, request.FILES.get("file"))


@api("GET")
def dashboard(request, user, data):
    return reporting.dashboard(user, request.GET)


@api("GET")
def orders_export(request, user, data):
    return reporting.export_orders(user, request.GET)


@api("GET")
def assortment_report(request, user, data):
    metadata, rows = reporting.assortment(user, request.GET)
    return metadata | listing(request, rows, dict)


@api("GET")
def assortment_export(request, user, data):
    return reporting.export_assortment(user, request.GET)


@api("GET")
def saved_report_list(request, user, data):
    return listing(request, reporting.saved_reports(user), reporting.preset_view)


@api("POST")
def saved_report_create(request, user, data):
    return reporting.save_report(user, data)


@csrf_exempt
def saved_report_collection(request):
    endpoint = saved_report_create if request.method == "POST" else saved_report_list
    return endpoint(request)


@api("GET")
def saved_report_export(request, user, data, preset_id):
    return reporting.export_preset(user, preset_id)


@api("GET")
def crm_companies(request, user, data):
    keyword = text_field(request.GET, "q", 100, required=False)
    rows = crm.companies(user).select_related("manager")
    if keyword:
        from django.db.models import Q

        rows = rows.filter(Q(name__icontains=keyword) | Q(tax_id__icontains=keyword))
    return listing(request, rows, crm.company_view)


@api("GET")
def crm_customers(request, user, data):
    keyword = text_field(request.GET, "q", 100, required=False)
    rows = crm.customers(user)
    if keyword:
        from django.db.models import Q

        rows = rows.filter(Q(customer_profile__name__icontains=keyword) | Q(username__icontains=keyword))
    return listing(request, rows, crm.customer_view)


@api("GET")
def crm_company(request, user, data, company_id):
    return crm.company_detail(user, company_id)


@api("POST")
def crm_note(request, user, data, company_id):
    return crm.note(user, company_id, data)


@api("POST")
def crm_transfer(request, user, data, company_id):
    return crm.transfer(user, company_id, data)


@api("POST")
def bulk_transfer_preview(request, user, data):
    return bulk_crm.preview(user, data)


@api("POST")
def bulk_transfer(request, user, data):
    return bulk_crm.execute(user, data, request.headers.get("Idempotency-Key", ""))


@api("GET", public=True)
def public_settings(request, user, data):
    return site_options.public_view()


@api("POST")
def change_settings(request, user, data):
    return site_options.change(user, data)


@api("POST")
def restore_settings(request, user, data):
    return site_options.change(user, data, restore=True)


@api("GET")
def settings_history(request, user, data):
    return listing(request, site_options.history(user), site_options.revision_view)


@api("GET", public=True)
def public_homepage(request, user, data):
    channel = content.query_code(request.GET, "channel", content.CHANNELS, "web")
    language = content.query_code(request.GET, "language", ContentPage.Language.values, "ru")
    result = homepage.public_feed(channel, language, user=user)
    result["recommendations"] = sales.recommendations(user, language)
    result["personal_offers"] = personal_offers(user, language)
    if referrals.retail(user):
        result["buy_again"] = sales.buy_again(user, language)
    return result


def serialize_partner_offer(row):
    return content.public_view(row) | {"ends_at": timezone.localtime(row.ends_at).isoformat() if row.ends_at else None}


@api("GET")
def partner_offers(request, user, data):
    if not content.can_view_partner_offers(user):
        raise forbidden()
    return listing(request, content.partner_offers("mobile"), serialize_partner_offer)


@api("GET", public=True)
def public_content(request, user, data):
    channel = content.query_code(request.GET, "channel", content.CHANNELS, "web")
    language = content.query_code(request.GET, "language", ContentPage.Language.values, "ru")
    entries = content.public_queryset(channel, language)
    if "kind" in request.GET:
        kind = content.query_code(request.GET, "kind", ContentPage.Kind.values)
        entries = entries.filter(page__kind=kind)
    offset, limit = paging(request)
    fetched = list(entries[offset:offset + limit + 1])
    page = fetched[:limit]
    products = recipes.products_by_revision(page, language)
    return {
        "items": [content.public_view(row) | ({"products": products[row.pk]} if row.pk in products else {})
                  for row in page],
        "next_offset": offset + limit if len(fetched) > limit else None,
    }


@api("POST")
def content_draft(request, user, data, page_id=None):
    return content.save_draft(user, data, page_id)


@api("POST")
def content_publish(request, user, data, page_id):
    return content.publish(user, page_id, data)


@api("POST")
def content_withdraw(request, user, data, page_id):
    return content.publish(user, page_id, data, withdraw=True)


@api("POST")
def content_rename(request, user, data, page_id):
    return content.rename(user, page_id, data)


@api("GET")
def content_revisions(request, user, data, page_id):
    content.require_permission(user, "publish")
    if not ContentPage.objects.filter(pk=page_id).exists():
        raise missing()
    queryset = ContentRevision.objects.filter(page_id=page_id).select_related("actor").order_by("-version")
    return listing(request, queryset, content.revision_view)


def order_collection(request):
    endpoint = checkout if request.method == "POST" else orders
    return endpoint(request)


order_collection = csrf_exempt(order_collection)


@api("GET")
def detail(request, user, data, order_id):
    return fulfillment.order_details(user, order_id)


@api("GET")
def repeat_order(request, user, data, order_id):
    return sales.repeat_order(user, order_id)


@api("GET")
def partner_overview(request, user, data, site_id):
    if user.is_staff or access.staff_role(user):
        raise forbidden()
    site = sales.scoped_site(user, site_id)
    overview = sales.partner_purchase_overview(user, site)
    return overview | {
        "recent_orders": [
            {"id": str(order.pk), "created_at": order.created_at.isoformat(),
             "status": order.status, "total_minor": order.total_minor}
            for order in overview["recent_orders"]
        ],
    }


@api("GET")
def partner_price_pdf(request, user, data, site_id):
    return partner_price_list.download(user, site_id, "pdf")


@api("GET")
def partner_terms(request, user, data, site_id):
    if user.is_staff or access.staff_role(user):
        raise forbidden()
    site = sales.scoped_site(user, site_id)
    return {"company": site.company.name, "site": site.name,
            "cooperation_terms": site.company.cooperation_terms, "return_terms": site.company.return_terms}


@api("GET")
def partner_site(request, user, data, site_id):
    return partners.site_view(sales.scoped_site(user, site_id))


@api("POST", public=True)
def partner_submit(request, user, data):
    return partners.submit(data, request.headers.get("Idempotency-Key", ""), request.META.get("REMOTE_ADDR", ""))


@api("GET")
def partner_list(request, user, data):
    return listing(request, partners.applications(user), partners.application_view)


@csrf_exempt
def partner_collection(request):
    endpoint = partner_submit if request.method == "POST" else partner_list
    return endpoint(request)


@api("GET")
def partner_detail(request, user, data, application_id):
    return partners.application_detail(user, application_id)


@api("POST")
def partner_review(request, user, data, application_id):
    return partners.review(user, application_id, data)


@api("POST")
def order_action(request, user, data, order_id):
    return fulfillment.order_action(user, order_id, data)


@api("POST")
def correct_order(request, user, data, order_id):
    return order_corrections.amend(user, order_id, data)


@api("POST")
def cancel_order(request, user, data, order_id):
    return operations.request_cancellation(user, order_id, data, request.headers.get("Idempotency-Key", ""))


@api("GET")
def cancellation_list(request, user, data):
    return listing(request, operations.cancellations(user), operations.cancellation_view)


@api("POST")
def cancellation_decision(request, user, data, cancellation_id):
    return operations.decide_cancellation(user, cancellation_id, data)


@api("GET")
def notification_list(request, user, data):
    result = inbox.listing(user, *paging(request))
    for item in result["items"]:
        item["created_at"] = item["created_at"].isoformat()
    return result


@api("POST")
def notification_read(request, user, data, event_id):
    return operations.mark_notification(user, event_id)


@api("POST")
def campaign_notification_read(request, user, data, notice_id):
    return inbox.mark_campaign(user, notice_id)


@api("GET")
def claim_list(request, user, data):
    rows = claims.visible_claims(user)
    if "site_id" in request.GET:
        try:
            site_id = uuid.UUID(request.GET["site_id"])
        except ValueError:
            raise bad_input("site_id") from None
        rows = rows.filter(line__order__site_id=site_id)
    if status := request.GET.get("status"):
        if status not in retail_ui.CLAIM_STATES:
            raise bad_input("status")
        rows = rows.filter(status=status)
    return listing(request, rows, claims.claim_view)


@api("POST")
def claim_create(request, user, data):
    return claims.create_claim(user, data, request.headers.get("Idempotency-Key", ""))


@api("GET")
def claim_detail(request, user, data, claim_id):
    return claims.claim_detail(user, claim_id)


@api("POST")
def claim_decision(request, user, data, claim_id):
    return claims.decide_claim(user, claim_id, data)


@csrf_exempt
def claim_collection(request):
    endpoint = claim_create if request.method == "POST" else claim_list
    return endpoint(request)


@api("GET")
def claim_comment_list(request, user, data, claim_id):
    claim = claim_discussion.claim_for(user, claim_id)
    page = listing(request, claim.comments.all(), claim_discussion.describe)
    return {"claim": claims.claim_view(claim), **page}


@api("POST")
def claim_comment_create(request, user, data, claim_id):
    comment, status = claim_discussion.add_comment(user, claim_id, data, request.headers.get("Idempotency-Key", ""))
    return claim_discussion.describe(comment), status


@csrf_exempt
def claim_comments(request, claim_id):
    endpoint = claim_comment_create if request.method == "POST" else claim_comment_list
    return endpoint(request, claim_id)


@api("GET")
def claim_photo_list(request, user, data, claim_id):
    return claim_photos.list_photos(user, claim_id)


@api("POST", multipart=True)
def claim_photo_upload(request, user, data, claim_id):
    return claim_photos.add_photo(user, claim_id, request.FILES.get("file"))


@csrf_exempt
def claim_photo_collection(request, claim_id):
    endpoint = claim_photo_upload if request.method == "POST" else claim_photo_list
    return endpoint(request, claim_id)


@api("GET")
def claim_photo_file(request, user, data, claim_id, photo_id):
    return claim_photos.file_response(user, claim_id, photo_id)


@api("GET")
def picking(request, user, data):
    queryset = fulfillment.visible_picking(user).select_related("order")
    queryset = fulfillment.filter_picking_priority(queryset, request.GET.get("priority"))
    return listing(request, fulfillment.order_picking_queue(queryset), fulfillment.picking_view)


@api("POST")
def picking_action(request, user, data, order_id):
    return fulfillment.picking_action(user, order_id, data)


@api("POST")
def picking_assign(request, user, data, order_id):
    return fulfillment.assign_picking(user, order_id, data)


@api("POST")
def picking_inspect(request, user, data, order_id):
    return fulfillment.inspect_picking(user, order_id, data)


@api("POST")
def route(request, user, data):
    return fulfillment.create_delivery(user, data), 201


@api("GET")
def plan_list(request, user, data):
    return listing(request, dispatch.visible_plans(user), lambda row: dispatch.plan_view(row, include_stops=False))


@api("POST")
def plan_create(request, user, data):
    return dispatch.create(user, data)


@csrf_exempt
def plan_collection(request):
    endpoint = plan_create if request.method == "POST" else plan_list
    return endpoint(request)


@api("GET")
def plan_detail(request, user, data, plan_id):
    return dispatch.plan_detail(user, plan_id)


@api("GET")
def expediter_report(request, user, data, plan_id):
    return expediter_reports.report(user, plan_id)


@api("POST")
def expediter_close(request, user, data, plan_id):
    return expediter_reports.close(user, plan_id, data)


@api("GET")
def expediter_point(request, user, data, plan_id, site_id):
    return expediter_routes.point(user, plan_id, site_id)


@api("GET")
def expediter_document(request, user, data, delivery_id, document_id, version):
    return expediter_routes.download(user, delivery_id, document_id, version)


@api("POST")
def expediter_review(request, user, data, delivery_id):
    return expediter_routes.confirm_review(user, delivery_id, data)


@api("POST")
def plan_reorder(request, user, data, plan_id):
    return dispatch.change(user, plan_id, data)


@api("POST")
def plan_reassign(request, user, data, plan_id):
    return dispatch.change(user, plan_id, data, reassign=True)


@api("GET")
def deliveries(request, user, data):
    queryset = fulfillment.own_deliveries(user).select_related("order__site", "order__retailreceipt", "order__picking", "plan").order_by(
        "-plan__day", "plan_id", "position", "-created_at", "pk",
    )
    return listing(request, queryset, fulfillment.delivery_view)


@api("GET")
def courier_shift_report(request, user, data):
    return courier_report.read(user, request.GET)


@api("POST")
def delivery_action(request, user, data, delivery_id):
    return fulfillment.delivery_action(user, delivery_id, data, request.headers.get("Idempotency-Key"))


@api("POST")
def reassign(request, user, data, delivery_id):
    return fulfillment.reassign(user, delivery_id, data)


@api("GET")
def warehouse_returns(request, user, data):
    return listing(request, operations.return_tasks(user), operations.return_view)


@api("POST")
def warehouse_receive(request, user, data, return_id):
    return operations.receive_return(user, return_id, data)


@api("POST")
def warehouse_quality(request, user, data, return_id):
    return operations.assess_return(user, return_id, data)


@api("POST", exchange=True)
def stock(request, user, data):
    try:
        return sales.apply_stock(data)
    except Problem as problem:
        # The stock transaction has rolled back before recording the rejection.
        exchange.record_stock_rejection(data, problem)
        raise


@api("GET", exchange=True)
def exchange_orders(request, user, data):
    cursor = request.GET.get("cursor")
    if cursor is not None and "offset" in request.GET:
        raise bad_input("cursor")
    return exchange.exported_page(*paging(request), cursor=cursor)


@api("POST", exchange=True)
def exchange_ack(request, user, data, event_id):
    return sales.acknowledge(event_id, data)


@api("POST", exchange=True)
def exchange_failure(request, user, data, event_id):
    return exchange.failure(event_id, data)


@api("GET")
def exchange_queue(request, user, data):
    return listing(request, exchange.operator_queue(user, request.GET.get("state")), exchange.queue_view)


@api("POST")
def exchange_retry(request, user, data, event_id):
    return exchange.retry(user, event_id, data)
