from . import catalog_translations, sales
from .models import ContentPage, Product


def products_by_revision(revisions, language):
    recipes = [row for row in revisions if row.page.kind == ContentPage.Kind.RECIPE]
    ids = {product_id for row in recipes for product_id in row.recipe_product_ids}
    products = list(Product.objects.filter(pk__in=ids, active=True)
                    .select_related("image").defer("image__body"))
    available = sales.available_for(products)
    texts = catalog_translations.product_texts(products, language)
    items = {str(p.pk): sales.product_view(p, p.retail_price_minor, available[p.pk], text=texts.get(p.pk))
             for p in products}
    return {row.pk: [items[pk] for pk in row.recipe_product_ids if pk in items] for row in recipes}
