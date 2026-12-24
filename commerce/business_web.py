import uuid
from urllib.parse import urlencode

from django import forms
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods, require_POST

from . import catalog_browse, claim_photos, claims, content, fulfillment, gopay, operations, partner_finance
from . import partner_price_list, partners, retail_ui, sales
from .access import buyer_browser, financial_sites, password_user, sites_for, staff_role
from .contracts import Problem, bad_input, forbidden, identity, missing, natural
from .models import GoPayPayment, PartnerApplication


NOTIFICATIONS_PAGE_SIZE = 30


@never_cache
@require_http_methods(["GET", "POST"])
def apply(request):
    key = uuid.uuid4().hex
    if request.method == "POST":
        key = request.POST.get("key", "")
        try:
            receipt, _ = partners.submit(request.POST, key, request.META.get("REMOTE_ADDR", ""))
        except Problem as problem:
            error_field = next(iter(problem.details.get("field_errors", {})), "")
            return render(request, "commerce/partner_apply.html", {
                "fields": request.POST, "key": key, "kinds": partners.BusinessType.choices, "error": str(problem),
                "error_field": error_field if error_field not in {"key", "idempotency_key"} else "",
            }, status=problem.status)
        return render(request, "commerce/partner_apply.html", {"receipt": receipt, "kinds": partners.BusinessType.choices})
    return render(request, "commerce/partner_apply.html", {"key": key, "kinds": partners.BusinessType.choices})


@never_cache
@require_http_methods(["GET", "POST"])
def sign_in(request):
    error = ""
    error_fields = ()
    username = ""
    target = request.POST.get("next", request.GET.get("next", ""))
    finance_path = reverse("partner_finance")
    if not (target.split("?", 1)[0] == finance_path
            and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()})):
        target = ""
    if request.method == "POST":
        username = request.POST.get("username", "").strip()[:150]
        try:
            user = password_user(request, request.POST)
            can_order = sites_for(user).exists()
            if user.is_staff or staff_role(user) or not (can_order or financial_sites(user).exists()):
                raise Problem("invalid_credentials", "Этот аккаунт не может войти в кабинет партнёра.", 401)
        except Problem as problem:
            error, status = str(problem), problem.status
            if problem.code == "invalid_credentials":
                error_fields = ("username", "password")
            elif problem.code == "invalid_input":
                error_fields = tuple(name for name in ("username", "password")
                                     if name in problem.details.get("field_errors", {}))
                if error_fields == ("username",):
                    error = "Введите логин." if not username else "Проверьте логин."
                elif error_fields == ("password",):
                    error = "Введите пароль." if not request.POST.get("password") else "Проверьте пароль."
        else:
            login(request, user)
            return redirect(target or ("partner_overview" if can_order else "partner_finance"))
    else:
        status = 200
    return render(request, "commerce/partner_login.html", {
        "error": error, "error_fields": error_fields, "focus_field": error_fields[0] if error_fields else "",
        "username": username, "next": target,
    }, status=status)


@never_cache
@require_POST
def sign_out(request):
    logout(request)
    return redirect("partner_login")


def partner_navigation(user, selected_site, *, finance_current_site_only=False):
    links = {}
    for key, route, memberships in (
        ("cabinet", "partner_cabinet", sites_for(user).order_by("site__company__name", "site__name", "site_id")),
        ("finance", "partner_finance", financial_sites(user)),
    ):
        site_ids = [str(site_id) for site_id in memberships.values_list("site_id", flat=True)]
        if key == "finance" and finance_current_site_only and str(selected_site) not in site_ids:
            continue
        if site_ids:
            site = str(selected_site) if str(selected_site) in site_ids else site_ids[0]
            query = "?" + urlencode({"site": site})
            links[key] = reverse(route) + query
            if key == "cabinet":
                links["overview"] = reverse("partner_overview") + query
                links["terms"] = reverse("partner_terms") + query
                links["offers"] = reverse("partner_offers") + query
    return links


class PartnerOrderFilters(forms.Form):
    order_status = forms.ChoiceField(
        label="Статус заказа", required=False,
        choices=[("", "Все статусы"), *retail_ui.ORDER_STATES.items()],
        error_messages={"invalid_choice": "Выберите статус из списка."},
    )
    order_from = forms.DateField(
        label="Дата с", required=False, input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(attrs={"type": "date"}),
        error_messages={"invalid": "Укажите корректную дату."},
    )
    order_to = forms.DateField(
        label="Дата по", required=False, input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(attrs={"type": "date"}),
        error_messages={"invalid": "Укажите корректную дату."},
    )

    def clean(self):
        values = super().clean()
        start, end = values.get("order_from"), values.get("order_to")
        if start and end and end < start:
            self.add_error("order_to", "Дата окончания должна быть не раньше даты начала.")
        return values

    def apply(self, rows):
        if not self.is_valid():
            return rows.none()
        for key, lookup in (("order_status", "status"), ("order_from", "created_at__date__gte"),
                            ("order_to", "created_at__date__lte")):
            value = self.cleaned_data[key]
            if value:
                rows = rows.filter(**{lookup: value})
        return rows


def partner_history_query(params, order_filters):
    query = {}
    for key in ("q", "order_q"):
        value = params.get(key, "").strip()[:100]
        if value:
            query[key] = value
    if order_filters.is_valid():
        query.update({key: value for key, value in order_filters.cleaned_data.items() if value})
    if (claim_status := params.get("claim_status")) in retail_ui.CLAIM_STATES:
        query["claim_status"] = claim_status
    for key in ("orders_page", "claims_page"):
        value = params.get(key, "")
        if value.isascii() and value.isdecimal() and len(value) <= 9 and int(value) > 0:
            query[key] = int(value)
    return query


def partner_purchase_site(request):
    if request.user.is_staff or staff_role(request.user):
        raise forbidden()
    memberships = list(sites_for(request.user).order_by("site__company__name", "site__name", "site_id"))
    if not memberships:
        raise forbidden()
    if "site" not in request.GET:
        return memberships, memberships[0].site
    selected = identity(request.GET["site"])
    for membership in memberships:
        if membership.site_id == selected:
            return memberships, membership.site
    raise missing()


@never_cache
@login_required(login_url="partner_login")
@require_http_methods(["GET"])
def overview(request):
    template = "commerce/partner_overview.html"
    try:
        memberships, site = partner_purchase_site(request)
    except Problem as error:
        return render(request, template, {"error": str(error)}, status=error.status)

    return render(request, template, {
        "site": site, "memberships": memberships,
        **sales.partner_purchase_overview(request.user, site),
        "partner_nav": partner_navigation(request.user, site.pk, finance_current_site_only=True),
    })


@never_cache
@login_required(login_url="partner_login")
@require_http_methods(["GET"])
def terms_page(request):
    template = "commerce/partner_terms.html"
    try:
        memberships, site = partner_purchase_site(request)
    except Problem as error:
        return render(request, template, {"error": str(error)}, status=error.status)
    return render(request, template, {
        "site": site, "memberships": memberships,
        "partner_nav": partner_navigation(request.user, site.pk, finance_current_site_only=True),
    })


@never_cache
@login_required(login_url="partner_login")
@require_http_methods(["GET"])
def offers_page(request):
    template = "commerce/partner_offers.html"
    try:
        memberships, site = partner_purchase_site(request)
    except Problem as error:
        return render(request, template, {"error": str(error)}, status=error.status)
    offers = Paginator(content.partner_offers("web"), 12).get_page(request.GET.get("page"))
    return render(request, template, {
        "site": site, "memberships": memberships, "offers": offers,
        "partner_nav": partner_navigation(request.user, site.pk, finance_current_site_only=True),
    })


@never_cache
@login_required(login_url="partner_login")
@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def cabinet(request):
    unread_only = request.GET.get("notification_status") == "unread"
    notice_page = request.GET.get("notifications_page", "")
    if not (notice_page.isascii() and notice_page.isdecimal() and len(notice_page) <= 9):
        notice_page = ""
    try:
        memberships, site = partner_purchase_site(request)
        all_notices_query = {"site": site.pk}
        unread_query = all_notices_query | {"notification_status": "unread"}
        notice_query = unread_query if unread_only else all_notices_query
        if request.method == "POST":
            if request.POST.get("flow") != "notification_read":
                raise bad_input("flow")
            try:
                event_id = int(request.POST.get("event_id", ""))
            except ValueError:
                raise bad_input("event_id") from None
            event_id = natural({"event_id": event_id}, "event_id", maximum=2**63 - 1)
            operations.mark_notification(request.user, event_id, site=site)
            if notice_page and int(notice_page) > 1:
                notice_query = notice_query | {"notifications_page": int(notice_page)}
            fragment = "partner-notifications"
            if not unread_only:
                notice_ids = operations.notifications(request.user, site=site).values_list("pk", flat=True)
                visible_ids = Paginator(notice_ids, NOTIFICATIONS_PAGE_SIZE).get_page(notice_page)
                if event_id in visible_ids:
                    fragment = f"partner-notification-{event_id}"
            return redirect(reverse("partner_cabinet", query=notice_query, fragment=fragment))
    except Problem as error:
        return render(request, "commerce/partner_cabinet.html", {"error": str(error)}, status=error.status)
    order_filters = PartnerOrderFilters(request.GET)
    history = partner_history_query(request.GET, order_filters)
    query, order_query = history.get("q", ""), history.get("order_q", "")
    category = request.GET.get("category", "")[:120]
    sort = request.GET.get("sort", "")
    if sort not in ("price_asc", "price_desc"):
        sort = ""
    in_stock = request.GET.get("in_stock") == "1"
    raw_page = request.GET.get("catalog_page", "")
    page = max(1, int(raw_page)) if raw_page.isascii() and raw_page.isdecimal() and len(raw_page) <= 9 else 1
    page_size = 24
    catalog_options = {"query": query, "sort": sort, "in_stock": in_stock, "limit": page_size}
    product_feed = sales.catalog(request.user, site.pk, category=category,
                                 offset=(page - 1) * page_size, **catalog_options)
    if category and category not in product_feed["categories"]:
        category = ""
        page = 1
        product_feed = sales.catalog(request.user, site.pk, **catalog_options)
    elif page > 1 and not product_feed["items"]:
        page = 1
        product_feed = sales.catalog(request.user, site.pk, category=category, **catalog_options)
    catalog_params = {key: value for key, value in (
        {"site": site.pk} | history | {"category": category, "sort": sort, "in_stock": "1" if in_stock else ""}
    ).items() if value}
    prev_catalog_query = urlencode(catalog_params | {"catalog_page": page - 1}) if page > 1 else ""
    next_catalog_query = (urlencode(catalog_params | {"catalog_page": page + 1})
                          if product_feed["next_offset"] is not None else "")
    rows = sales.visible_orders(request.user).filter(site=site).order_by("-created_at", "pk")
    repeat_order_id = None
    if requested_repeat := request.GET.get("repeat"):
        try:
            repeat_order_id = rows.filter(pk=identity(requested_repeat)).values_list("pk", flat=True).first()
        except Problem:
            pass
    rows = sales.search_orders(order_filters.apply(rows), order_query)
    orders_page = Paginator(rows, 30).get_page(history.get("orders_page"))
    claims_feed = claims.visible_claims(request.user).filter(line__order__site=site)
    if claim_status := history.get("claim_status"):
        claims_feed = claims_feed.filter(status=claim_status)
    claims_page = Paginator(claims_feed, 30).get_page(history.get("claims_page"))
    params = {"site": site.pk, "q": query} | history
    status_query = {key: value for key, value in ({"site": site.pk} | history).items()
                    if key not in {"orders_page", "order_status"}}
    selected_status = history.get("order_status", "")
    order_status_links = [
        {"label": "Все заказы" if not status else retail_ui.ORDER_STATES[status],
         "query": urlencode(status_query | ({"order_status": status} if status else {})),
         "current": status == selected_status}
        for status in ("", "in_progress", "fulfilled", "cancelled")
    ]
    claim_filter_fields = {key: value for key, value in ({"site": site.pk} | history).items()
                           if key not in {"claim_status", "claims_page"}}
    prev_order_query = (urlencode(params | {"orders_page": orders_page.previous_page_number()})
                        if orders_page.has_previous() else "")
    next_order_query = (urlencode(params | {"orders_page": orders_page.next_page_number()})
                        if orders_page.has_next() else "")
    prev_claim_query = (urlencode(params | {"claims_page": claims_page.previous_page_number()})
                        if claims_page.has_previous() else "")
    next_claim_query = (urlencode(params | {"claims_page": claims_page.next_page_number()})
                        if claims_page.has_next() else "")
    notices = operations.notifications(request.user, site=site)
    unread_notices = notices.filter(already_read=False)
    notices_page = Paginator(unread_notices if unread_only else notices, NOTIFICATIONS_PAGE_SIZE).get_page(notice_page)
    visible_notice_query = notice_query | ({"notifications_page": notices_page.number} if notices_page.number > 1 else {})
    return render(request, "commerce/partner_cabinet.html", {
        "site": site, "memberships": memberships, "products": product_feed["items"],
        "catalog_categories": product_feed["categories"], "catalog_category": category,
        "catalog_sorts": {key: catalog_browse.SORTS[key] for key in ("", "price_asc", "price_desc")},
        "catalog_sort": sort, "catalog_in_stock": in_stock, "catalog_page": page,
        "prev_catalog_query": prev_catalog_query, "next_catalog_query": next_catalog_query,
        "partner_nav": partner_navigation(request.user, site.pk),
        "orders": orders_page, "claims": claims_page, "q": query, "order_q": order_query,
        "repeat_order_id": repeat_order_id,
        "prev_claim_query": prev_claim_query, "next_claim_query": next_claim_query,
        "prev_order_query": prev_order_query, "next_order_query": next_order_query,
        "order_filters": order_filters, "order_status_links": order_status_links,
        "order_context": urlencode(history | {"orders_page": orders_page.number}),
        "reset_order_query": urlencode({key: value for key, value in params.items()
                                        if key not in {"order_q", "orders_page", *order_filters.fields}}),
        "selected_claims_page": history.get("claims_page"),
        "claim_status": claim_status, "claim_statuses": retail_ui.CLAIM_STATES,
        "claim_filter_fields": claim_filter_fields, "reset_claim_query": urlencode(claim_filter_fields),
        "claim_context": urlencode(history | {"claims_page": claims_page.number}),
        "notifications": [operations.notification_view(event) | {"created_at": event.happened_at}
                          for event in notices_page],
        "notices_page": notices_page, "unread_only": unread_only,
        "unread_notice_count": notices_page.paginator.count if unread_only else unread_notices.count(),
        "all_notices_query": urlencode(all_notices_query), "unread_notices_query": urlencode(unread_query),
        "mark_notice_url": reverse("partner_cabinet", query=visible_notice_query, fragment="partner-notifications"),
        "prev_notice_url": reverse("partner_cabinet", fragment="partner-notifications",
                                   query=notice_query | {"notifications_page": notices_page.previous_page_number()})
        if notices_page.has_previous() else "",
        "next_notice_url": reverse("partner_cabinet", fragment="partner-notifications",
                                   query=notice_query | {"notifications_page": notices_page.next_page_number()})
        if notices_page.has_next() else "",
    })


@never_cache
@login_required(login_url="partner_login")
@require_http_methods(["GET"])
def download_price_list(request, site_id, file_format):
    try:
        return partner_price_list.download(request.user, site_id, file_format)
    except Problem as error:
        return HttpResponse(str(error), status=error.status, content_type="text/plain; charset=utf-8")


@never_cache
@login_required(login_url="partner_login")
@require_http_methods(["GET"])
def finance_page(request):
    from .api import paging

    try:
        memberships = list(financial_sites(request.user))
        if not memberships:
            raise forbidden()
        selected = identity(request.GET.get("site") or memberships[0].site_id)
        offset, limit = paging(request)
        kind = request.GET.get("kind", "")
        status = request.GET.get("status", "")
        issued_from = request.GET.get("issued_from", "")
        issued_to = request.GET.get("issued_to", "")
        context = partner_finance.overview(request.user, selected, offset, limit, kind=kind,
                                          query=request.GET.get("q", ""), status=status,
                                          issued_from=issued_from, issued_to=issued_to,
                                          order_id=request.GET.get("order_id", ""))
    except Problem as problem:
        return render(request, "commerce/partner_finance.html", {"error": str(problem)}, status=problem.status)
    base_query = {"site": selected}
    if context["document_order_id"]:
        base_query["order_id"] = context["document_order_id"]
    if "limit" in request.GET:
        base_query["limit"] = limit
    filters = {key: value for key, value in {"q": context["document_query"], "status": status,
                                             "issued_from": issued_from, "issued_to": issued_to}.items() if value}
    query = base_query | filters
    kinds = [{"value": "", "label": "Все документы"}, *context["document_kinds"]]
    for option in kinds:
        kind_query = {"kind": option["value"]} if option["value"] else {}
        option["url_query"] = urlencode(query | kind_query)
    selected_kind = {"kind": kind} if kind else {}
    query |= selected_kind
    if offset:
        context["prev_query"] = urlencode(query | {"offset": max(0, offset - limit)})
    if context["next_offset"] is not None:
        context["next_query"] = urlencode(query | {"offset": context["next_offset"]})
    return render(request, "commerce/partner_finance.html", {
        **context, "memberships": memberships, "partner_nav": partner_navigation(request.user, selected),
        "document_kind": kind, "kind_filters": kinds, "document_status": status,
        "reset_query": urlencode(base_query | selected_kind), "page_limit": base_query.get("limit"),
        "issued_from": issued_from, "issued_to": issued_to, "has_document_filters": bool(filters),
        "document_start": offset + 1, "document_end": offset + len(context["documents"]),
    })


@never_cache
@login_required(login_url="partner_login")
@require_http_methods(["GET", "POST"])
def order_page(request, order_id):
    return customer_order(request, order_id, partner=True)


def customer_order(request, order_id, *, partner):
    language = "ru" if partner else retail_ui.browser_language(request)
    error, status, details, cases = "", 200, None, []
    focused_claim = None
    key = uuid.uuid4().hex
    order_page_name = "partner_order" if partner else "buyer_order"
    cabinet_url = reverse("partner_cabinet" if partner else "buyer_account")
    payment, can_pay, payment_available = None, False, False
    order_context = {}
    if partner and (request.GET.get("orders_page") or request.GET.get("claims_page")):
        order_context = partner_history_query(request.GET, PartnerOrderFilters(request.GET))
    order_url = reverse(order_page_name, kwargs={"order_id": order_id}, query=order_context or None)

    def claim_order_url(claim_id, *, photo_id=None):
        fragment = f"claim-photo-{photo_id}" if photo_id else f"claim-{claim_id}"
        return reverse(order_page_name, kwargs={"order_id": order_id},
                       query=order_context | {"claim": claim_id}, fragment=fragment)

    try:
        if partner:
            allowed = not (request.user.is_staff or staff_role(request.user)) and sites_for(request.user).exists()
        else:
            allowed = buyer_browser(request.user)
        if not allowed:
            raise forbidden()
        details = fulfillment.order_details(request.user, order_id)
        if bool(details["site_id"]) != partner:
            details = None
            raise missing()
        if partner:
            cabinet_url += "?" + urlencode({"site": details["site_id"]} | order_context)
            if request.GET.get("claim") and "claims_page" in order_context:
                cabinet_url += "#partner-claims"
            elif order_context:
                cabinet_url += "#partner-orders"
        claim_rows = claim_photos.with_photos(
            claims.visible_claims(request.user).filter(line__order_id=order_id), request.user,
        )
        cases = list(claim_rows[:60])
        requested_claim = request.GET.get("claim")
        if requested_claim:
            try:
                focused_claim = str(uuid.UUID(requested_claim))
            except ValueError:
                pass
        if focused_claim and all(str(case.pk) != focused_claim for case in cases):
            older_case = claim_rows.filter(pk=focused_claim).first()
            if older_case is not None:
                cases.insert(0, older_case)
        if partner:
            histories = {case["id"]: case["history"] for case in details["claim_cases"]}
            for case in cases:
                case_id = str(case.pk)
                case.decision_history = histories.get(case_id, [])
                if case_id == focused_claim and case_id not in histories:
                    case.decision_history = list(case.decisions.order_by("created_at", "pk").values(
                        "state", "reason", "created_at",
                    ))
        payment_available = details["payment_method"] == "gopay" and gopay.enabled()
        if details["payment_method"] == "gopay":
            saved = GoPayPayment.objects.filter(order_id=order_id).first()
            payment = gopay.view(saved) if saved else None
            can_pay = (payment_available and details["exchange_status"] == "acknowledged"
                       and details["cancellation_status"] not in {"pending_review", "external_pending"}
                       and details["status"] in {"accepted", "confirmed"})
        if request.method == "POST":
            data = request.POST.dict()
            key = data.get("key", "")
            flow = data.get("flow")
            if flow == "claim_photo":
                claim_id = identity(data.get("claim_id"))
                saved, _ = claim_photos.add_photo(request.user, claim_id, request.FILES.get("file"), order_id=order_id)
                return redirect(claim_order_url(claim_id, photo_id=saved["id"]))
            if flow in {"payment_start", "payment_refresh"}:
                action = gopay.start if flow == "payment_start" else gopay.refresh
                action(request.user, order_id)
                return redirect(order_url)
            if flow not in {"claim", "cancel"}:
                raise bad_input("flow")
            field = "quantity" if flow == "claim" else "version"
            try:
                data[field] = int(data.get(field, ""))
            except ValueError:
                raise bad_input(field) from None
            if flow == "claim":
                claim, _ = claims.create_claim(request.user, data | {"order_id": str(order_id)}, key)
                if partner:
                    return redirect(claim_order_url(claim["id"]))
            else:
                operations.request_cancellation(request.user, order_id, data, key)
            return redirect(order_url)
    except Problem as problem:
        error, status = retail_ui.error_text(language, str(problem)), problem.status
    lines = [] if details is None else [
        line | {"claim_quantity": min(details["claim_eligible_lines"][line["sku"]], claims.MAX_CLAIM_QUANTITY)}
        for line in details["lines"] if line["sku"] in details["claim_eligible_lines"]
    ]
    return render(request, "commerce/partner_order.html", {
        "details": details, "key": key, "cases": cases, "claim_lines": lines, "error": error, "cabinet_url": cabinet_url,
        "claim_form_max": max((line["claim_quantity"] for line in lines), default=0),
        "payment": payment, "can_pay": can_pay, "payment_available": payment_available, "retail": not partner,
        "language": language, "retail_ui": not partner, "max_claim_photos": claim_photos.MAX_PHOTOS,
        "focused_claim": focused_claim,
        "partner_nav": partner_navigation(request.user, details["site_id"]) if partner and details else {},
    }, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def office(request):
    error = ""
    selected = None
    status = 200
    rows = []
    history = []
    query = request.GET.get("q", "").strip()[:160]
    state = request.GET.get("status", "")
    if state not in PartnerApplication.Status.values:
        state = ""
    filters = {key: value for key, value in (("q", query), ("status", state)) if value}
    current = request.GET.get("page", "")
    detail_filters = dict(filters)
    if current.isascii() and current.isdecimal() and len(current) <= 9 and int(current) > 0:
        detail_filters["page"] = current
    page = None
    previous = following = ""
    try:
        if request.method == "POST":
            fulfillment.require_role(request.user, "manager")
        queryset = partners.applications(request.user)
        application_id = request.POST.get("id") if request.method == "POST" else request.GET.get("id")
        if application_id:
            selected = partners.application_detail(request.user, identity(application_id))
        if request.method == "POST" and selected:
            data = request.POST.dict()
            try:
                data["version"] = int(data.get("version", ""))
            except ValueError:
                raise bad_input("version") from None
            updated = partners.review(request.user, identity(application_id), data)
            params = urlencode(detail_filters | {"id": updated["id"]})
            return redirect(f"{reverse('partner_office')}?{params}")
        if state:
            queryset = queryset.filter(status=state)
        if query:
            queryset = queryset.filter(Q(company_name__icontains=query) | Q(site_name__icontains=query)
                                       | Q(tax_id__contains=query) | Q(phone__contains=query))
        page = Paginator(queryset, 100).get_page(detail_filters.get("page"))
        rows = page.object_list
        if page.has_previous():
            previous = urlencode(filters | {"page": page.previous_page_number()})
        if page.has_next():
            following = urlencode(filters | {"page": page.next_page_number()})
    except Problem as problem:
        error, status = str(problem), problem.status
    allowed = []
    if selected and staff_role(request.user) == "manager":
        allowed = [(code, states[1]) for code, states in partners.TRANSITIONS.items()
                   if selected["status"] in states[0]]
    labels = dict(PartnerApplication.Status.choices)
    if selected:
        selected["status_label"] = labels[selected["status"]]
        history = selected["history"]
    return render(request, "commerce/partner_office.html", {
        "error": error, "rows": rows, "selected": selected, "history": history,
        "allowed": [(code, labels[state]) for code, state in allowed], "status_choices": labels.items(),
        "search": query, "state": state, "page": page,
        "detail_query": urlencode(detail_filters), "prev_query": previous, "next_query": following,
    }, status=status)
