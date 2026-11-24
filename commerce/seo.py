from django.urls import reverse
from django.utils.text import Truncator

from .contracts import text_field


META_LIMITS = {"seo_title": 160, "seo_description": 300, "og_title": 160, "og_description": 300}
PRIVATE_PREFIXES = ("/admin/", "/office/", "/api/", "/account/", "/business/account/", "/staff/", "/invite/")


def draft_meta(data, previous, *, fields=META_LIMITS):
    result = {}
    for field in fields:
        value = text_field(data, field, META_LIMITS[field], required=False) if field in data else previous.get(field)
        if value:
            result[field] = value
    return result


def metadata(request, path, *, title, description="", fields=None, image=None, indexable=True,
             variants=None, structured=None):
    fields = fields or {}
    title = fields.get("seo_title") or title
    description = fields.get("seo_description") or Truncator(description).chars(155)
    url = request.build_absolute_uri(path)
    image_url = request.build_absolute_uri(image) if image else None
    return {
        "title": title, "description": description, "canonical": url,
        "og_title": fields.get("og_title") or title,
        "og_description": fields.get("og_description") or description,
        "image": image_url, "indexable": indexable,
        "alternates": [(language, request.build_absolute_uri(link)) for language, link in (variants or {}).items()]
        if indexable and len(variants or {}) > 1 else [],
        "structured": {"@context": "https://schema.org", "url": url,
                       **({"image": image_url} if image_url else {}), **structured} if structured else None,
    }


def protected_robots(get_response):
    def middleware(request):
        response = get_response(request)
        if (request.path_info.startswith(PRIVATE_PREFIXES) or
                request.path_info in {"/business/sign-in/", "/business/sign-out/"}):
            response["X-Robots-Tag"] = "noindex"
        return response
    return middleware


def page_path(row):
    return reverse("company_page", args=(row.page.language, row.page.slug))
