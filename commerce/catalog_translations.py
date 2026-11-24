from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.db.models.fields.json import KeyTextTransform

from . import catalog_seo, content
from .contracts import Problem, bad_input, identity, missing, natural, text_field
from .models import CatalogTranslation, ContentPage, Product


CHARACTERISTIC_FIELDS = {
    "package": "Вес и фасовка",
    "ingredients": "Состав",
    "nutrition": "Пищевая ценность",
    "storage": "Условия хранения",
    "shelf_life": "Срок годности",
    "preparation": "Способ приготовления",
}
CHARACTERISTIC_LIMIT = 1500


def request_language(request):
    if "language" in request.GET:
        return content.query_code(request.GET, "language", ContentPage.Language.values)
    language = request.headers.get("Accept-Language")
    return language if language in ContentPage.Language.values else None


def category_items(keys, language):
    labels = dict(CatalogTranslation.objects.filter(
        language=language, product__isnull=True, category__in=keys,
        published__name__isnull=False,
    ).annotate(label=KeyTextTransform("name", "published")).values_list("category", "label")) if language else {}
    return [{"key": key, "label": labels.get(key, key)} for key in keys]


def published_products(ids, language):
    if not language or not ids:
        return {}
    return dict(CatalogTranslation.objects.filter(
        language=language, product_id__in=ids,
    ).exclude(published={}).values_list("product_id", "published"))


def characteristics(product_id, language):
    snapshots = dict(CatalogTranslation.objects.filter(
        product_id=product_id, language__in=[CatalogTranslation.SOURCE, language],
    ).values_list("language", "published"))
    source = snapshots.get(CatalogTranslation.SOURCE, {})
    translated = snapshots.get(language, {})
    values = {key: translated.get(key) or source.get(key) for key in CHARACTERISTIC_FIELDS}
    return {key: value for key, value in values.items() if value}


def product_texts(products, language):
    if not language or not products:
        return {}
    translations = published_products([product.pk for product in products], language)
    categories = {row["key"]: row["label"] for row in
                  category_items({product.category for product in products}, language)}
    result = {}
    for product in products:
        translation = translations.get(product.pk, {})
        result[product.pk] = {
            "name": translation.get("name") or product.name,
            "description": translation.get("description") or product.description,
            "category_label": categories[product.category],
        }
    return result


def with_search_name(products, language):
    names = CatalogTranslation.objects.filter(
        product_id=OuterRef("pk"), language=language, published__name__isnull=False,
    ).annotate(translated=KeyTextTransform("name", "published")).values("translated")
    return products.annotate(translated_name=Subquery(names))


def source(data):
    kind = content.query_code(data, "kind", ("product", "category"), "product")
    if kind == "product":
        product_id = identity(data.get("product_id"))
        if not Product.objects.filter(pk=product_id).exists():
            raise missing()
        return {"product_id": product_id, "category": ""}
    category = data.get("category", "")
    if not isinstance(category, str) or not category.strip() or len(category) > 120:
        raise bad_input("category")
    if not Product.objects.filter(category=category).exists():
        raise missing()
    return {"product_id": None, "category": category}


@transaction.atomic
def save(user, data):
    action = content.query_code(data, "action", ("draft", "publish", "withdraw"))
    content.require_permission(user, "change" if action == "draft" else "publish")
    target = source(data)
    languages = [code for code, _ in CatalogTranslation.PRODUCT_LANGUAGES] if target["product_id"] else ContentPage.Language.values
    language = content.query_code(data, "language", languages)
    try:
        version = int(data["version"])
    except (KeyError, ValueError, TypeError):
        raise bad_input("version") from None
    natural({"version": version}, "version", minimum=0)
    row, _ = CatalogTranslation.objects.select_for_update().get_or_create(language=language, **target)
    if row.version != version:
        raise Problem("version_conflict", "Обновите карточку и повторите действие.", 409, current_version=row.version)
    if action == "draft":
        previous = row.draft
        row.draft = {}
        if language != CatalogTranslation.SOURCE:
            row.draft["name"] = text_field(data, "name", 180 if row.product_id else 120, required=not row.product_id)
            row.draft.update(catalog_seo.draft_meta(data, previous))
        if row.product_id:
            if language != CatalogTranslation.SOURCE:
                row.draft["description"] = text_field(data, "description", 4000, required=False)
            row.draft.update({key: text_field(data, key, CHARACTERISTIC_LIMIT, required=False)
                              for key in CHARACTERISTIC_FIELDS})
        row.draft = {key: value for key, value in row.draft.items() if value}
    elif action == "publish":
        if not row.draft:
            raise Problem("draft_required", "Сначала сохраните черновик.", 409)
        row.published = row.draft.copy()
        if language != CatalogTranslation.SOURCE:
            catalog_seo.reserve_path(row, user, row.published)
            row.draft = row.published.copy()
    else:
        if not row.published:
            raise Problem("not_published", "Перевод ещё не опубликован.", 409)
        row.published = {}
    row.version += 1
    row.save(update_fields=("draft", "published", "version"))
    row.revisions.create(version=row.version, action=action, actor=user, draft=row.draft, published=row.published)
    return row
