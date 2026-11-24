from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.urls import reverse

from . import content, seo
from .contracts import Problem, missing, text_field
from .models import CatalogPath, CatalogTranslation, ContentPage


@dataclass(frozen=True)
class Variant:
    path: str
    fields: dict

    @property
    def indexable(self):
        return not self.fields.get("seo_noindex")


def draft_meta(data, previous):
    result = seo.draft_meta(data, previous)
    raw_slug = text_field(data, "seo_slug", 80, required=False) if "seo_slug" in data else previous.get("seo_slug")
    if raw_slug:
        result["seo_slug"] = content.slug_field({"seo_slug": raw_slug}, field="seo_slug")
    noindex = (data.get("seo_noindex") in (True, "on", "1") if {"seo_settings", "seo_noindex"} & data.keys()
               else previous.get("seo_noindex"))
    if noindex:
        result["seo_noindex"] = True
    return result


def reserve_path(row, actor, published):
    previous = row.paths.order_by("-created_at", "-pk").first()
    slug = published.get("seo_slug") or (previous.slug if previous else "")
    if slug:
        published["seo_slug"] = slug
    if slug and (previous is None or previous.slug != slug):
        try:
            with transaction.atomic():
                row.paths.create(language=row.language, kind="product" if row.product_id else "category",
                                 slug=slug, actor=actor)
        except IntegrityError:
            raise Problem("seo_path_taken", "Этот адрес уже используется или сохранён как перенаправление.", 409) from None


def route_path(kind, language, slug):
    return reverse("localized_product" if kind == "product" else "catalog_category", args=(language, slug))


def match_path(kind, language, slug):
    alias = CatalogPath.objects.select_related("translation").filter(kind=kind, language=language, slug=slug).first()
    if alias is None or not alias.translation.published.get("seo_slug"):
        raise missing()
    return alias.translation


def published_translations(**filter_by):
    return CatalogTranslation.objects.filter(language__in=ContentPage.Language.values, **filter_by).exclude(published={})


def product_variants(product_id, rows=None):
    if rows is None:
        rows = published_translations(product_id=product_id)
    fields = {row.language: row.published for row in rows}
    variants = {"ru": Variant(reverse("product_page", args=(product_id,)), fields.get("ru", {}))}
    for language, metadata in fields.items():
        if slug := metadata.get("seo_slug"):
            variants[language] = Variant(route_path("product", language, slug), metadata)
    return variants


def category_variants(category):
    return {row.language: Variant(route_path("category", row.language, slug), row.published)
            for row in published_translations(category=category, product__isnull=True)
            if (slug := row.published.get("seo_slug"))}


def category_links(keys, language):
    return {row.category: route_path("category", language, slug)
            for row in published_translations(category__in=keys, product__isnull=True).filter(language=language)
            if (slug := row.published.get("seo_slug"))}


def product_links(ids, language):
    return {str(row.product_id): route_path("product", language, slug)
            for row in published_translations(product_id__in=ids).filter(language=language)
            if (slug := row.published.get("seo_slug"))}


def indexable_paths(variants):
    return {language: variant.path for language, variant in variants.items() if variant.indexable}
