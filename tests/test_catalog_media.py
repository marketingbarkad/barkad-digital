from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from PIL import Image

from commerce.models import ContentImage, Product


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

    def test_retail_variants_and_private_original_preserve_existing_image_urls(self):
        editor = get_user_model().objects.create_superuser("image-editor")
        self.client.force_login(editor)
        buffer = BytesIO()
        Image.new("RGB", (2000, 1000), "red").save(buffer, format="JPEG")
        original = buffer.getvalue()
        uploaded = self.client.post("/api/v1/content/assets", {
            "alt": "Новая упаковка", "file": SimpleUploadedFile("original.jpg", original, "image/jpeg"),
        })
        self.assertEqual(uploaded.status_code, 201)
        asset = uploaded.json()
        root = asset["url"]
        variants = {"thumbnail": root + "thumbnail/", "catalog": root + "catalog/", "detail": root}
        self.assertEqual(asset.get("variants"), variants)
        source = f"/office/content/assets/{asset['id']}/original/"
        visitor = Client()
        for url in variants.values():
            self.assertEqual(visitor.get(url).status_code, 404)
        self.assertContains(self.client.get(reverse("content_office")), source)
        self.assertEqual(visitor.get(source).status_code, 302)
        customer = get_user_model().objects.create_user("image-customer")
        visitor.force_login(customer)
        self.assertEqual(visitor.get(source).status_code, 404)
        visitor.logout()
        response = self.client.get(source)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/octet-stream")
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="original.jpg"')
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response.content, original)

        product = Product.objects.create(external_id="variants", sku="VARIANT", name="Продукт",
                                         retail_price_minor=1300, image_id=asset["id"])
        for kind, size in {"thumbnail": (320, 160), "catalog": (640, 320), "detail": (1600, 800)}.items():
            variant = visitor.get(variants[kind])
            self.assertEqual(variant.status_code, 200)
            self.assertEqual(Image.open(BytesIO(variant.content)).size, size)
            self.assertEqual(variant["Content-Type"], "image/png")
        self.assertEqual(visitor.get(root + "original/").status_code, 404)
        self.assertContains(visitor.get("/"), f'src="{variants["catalog"]}"')
        card = visitor.get(reverse("product_page", args=[product.pk]))
        self.assertContains(card, f'src="{root}"')
        self.assertEqual(visitor.get("/api/v1/catalog/products").json()["items"][0]["image"]["variants"], variants)
        self.assertEqual(visitor.get(f"/api/v1/catalog/products/{product.pk}").json()["image"]["variants"], variants)
        product.active = False
        product.save(update_fields=["active"])
        self.assertEqual(visitor.get(variants["catalog"]).status_code, 404)

        legacy = ContentImage.objects.create(alt="Архивное фото", body=b"legacy-image", width=4, height=3,
                                             uploaded_by=editor)
        Product.objects.create(external_id="legacy", sku="LEGACY", name="Архивный продукт",
                               retail_price_minor=1300, image=legacy)
        legacy_url = reverse("content_image", args=[legacy.pk])
        for path in (legacy_url, legacy_url + "catalog/", legacy_url + "thumbnail/"):
            self.assertEqual(visitor.get(path).content, b"legacy-image")
        self.assertEqual(self.client.get(f"/office/content/assets/{legacy.pk}/original/").status_code, 404)
