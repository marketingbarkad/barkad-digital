from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie

from . import content, reporting
from .access import staff_role
from .contracts import Problem, bad_input
from .models import ContentPage
from .sales import catalog


@never_cache
@ensure_csrf_cookie
def storefront(request):
    result = catalog(request.user, query=request.GET.get("q", "")[:100])
    navigation = content.public_queryset("web", "ru").filter(page__kind="page")
    return render(request, "commerce/store.html", {
        "products": result["items"], "q": request.GET.get("q", "")[:100], "navigation": navigation[:12],
    })


@never_cache
@login_required
@ensure_csrf_cookie
def office(request):
    role = staff_role(request.user)
    if role == "quality":
        return redirect("return_office")
    if role not in reporting.REPORT_ROLES:
        if request.user.has_perm("commerce.manage_staffprofile"):
            return redirect("staff_office")
        if request.user.has_perm("commerce.operate_exchange"):
            return redirect("exchange_office")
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
def company_page(request, language, slug):
    page = get_object_or_404(content.public_queryset("web", language), page__slug=slug)
    navigation = content.public_queryset("web", language).filter(page__kind="page")
    return render(request, "commerce/company_page.html", {
        "page": page, "navigation": navigation[:12], "language": language,
    })


@never_cache
def sitemap(request):
    urls = [request.build_absolute_uri(reverse("storefront"))]
    urls.extend(request.build_absolute_uri(reverse("company_page", args=(row.page.language, row.page.slug)))
                for row in content.public_queryset("web", indexable=True)[:49999])
    return render(request, "commerce/sitemap.xml", {"urls": urls}, content_type="application/xml")


def robots(request):
    sitemap_url = request.build_absolute_uri(reverse("sitemap"))
    return HttpResponse(
        "User-agent: *\nDisallow: /admin/\nDisallow: /office/\nDisallow: /api/\n"
        f"Disallow: /business/account/\nSitemap: {sitemap_url}\n",
        content_type="text/plain; charset=utf-8",
    )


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
    draft = None
    try:
        if page_id:
            selected = get_object_or_404(pages, pk=content.identity(page_id))
        if request.method == "POST":
            data = request.POST.dict()
            action = data.get("action")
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
            else:
                raise bad_input("action")
            return redirect(reverse("content_office") + "?page=" + str(page_id))
    except Problem as problem:
        errors = str(problem)
        status = problem.status
    if draft is None:
        draft = content.draft_view(selected) if selected else {"indexable": True, "language": "ru", "kind": "page"}
    return render(request, "commerce/content_office.html", {
        "selected": selected, "draft": draft, "pages": pages[:200], "can_edit": can_edit,
        "can_publish": can_publish, "errors": errors, "languages": ContentPage.Language.choices,
        "kinds": ContentPage.Kind.choices,
        "history": selected.revisions.select_related("actor").order_by("-version")[:12] if selected else [],
    }, status=status)
