from django.test import TestCase

from commerce.models import Product


class CatalogPagesTests(TestCase):
    def test_product_is_indexable_only_while_available_for_publication(self):
        product = Product.objects.create(external_id="demo-1", sku="SALE-1", name="Манты", description="Тестовый состав",
                                         category="Заморозка", unit="упаковка", retail_price_minor=14990, available=2)
        path = f"/products/{product.pk}/"
        self.assertContains(self.client.get("/"), path)
        detail = self.client.get(path)
        self.assertContains(detail, "Тестовый состав")
        self.assertContains(detail, "149,90 сом")
        self.assertContains(detail, f'<link rel="canonical" href="http://testserver{path}">')
        self.assertContains(self.client.get("/sitemap.xml"), path)
        product.active = False
        product.save(update_fields=("active",))
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertNotContains(self.client.get("/sitemap.xml"), path)
