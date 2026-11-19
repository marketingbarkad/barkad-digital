from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from commerce.models import Product


class CatalogMediaTests(TestCase):
    def test_editor_attaches_approved_image_and_archival_hides_it(self):
        product = Product.objects.create(external_id="item-1", sku="ITEM1", name="Манты",
                                         category="Заморозка", unit="уп.", retail_price_minor=12990)
        admin = get_user_model().objects.create_superuser("catalog-admin")
        self.client.force_login(admin)
        image = BytesIO()
        Image.new("RGB", (4, 6), "red").save(image, format="PNG")
        asset = self.client.post("/api/v1/content/assets", {
            "alt": "Упаковка мантов", "file": SimpleUploadedFile("product.png", image.getvalue(), "image/png"),
        })
        self.assertEqual(asset.status_code, 201, asset.content)
        details = asset.json()
        self.assertEqual(self.client.get(details["url"]).status_code, 404)
        changed = self.client.post(reverse("admin:commerce_product_change", args=[product.pk]), {
            "external_id": product.external_id, "sku": product.sku, "name": product.name, "category": product.category,
            "unit": product.unit, "retail_price_minor": product.retail_price_minor, "active": "on",
            "image": details["id"], "_save": "Save",
        })
        self.assertEqual(changed.status_code, 302, changed.content[:300])
        self.client.logout()
        public = self.client.get(details["url"])
        self.assertEqual(public.status_code, 200)
        self.assertEqual(public.headers["X-Content-Type-Options"], "nosniff")
        self.assertContains(self.client.get("/"), details["url"])
        self.assertContains(self.client.get(reverse("product_page", args=[product.pk])), "Упаковка мантов")
        catalog = self.client.get("/api/v1/catalog/products").json()["items"]
        self.assertEqual(catalog[0]["image"], details)
        Product.objects.filter(pk=product.pk).update(active=False)
        self.assertEqual(self.client.get(details["url"]).status_code, 404)
        self.assertEqual(self.client.get("/api/v1/catalog/products").json()["items"], [])
