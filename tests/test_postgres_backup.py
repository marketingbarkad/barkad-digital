import os
from datetime import timedelta
from io import BytesIO, StringIO
from unittest import skipUnless
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client, SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone
from PIL import Image

from commerce.models import DeliveryWindow, Outbox, Product


class PostgresBackupGuardTests(SimpleTestCase):
    @override_settings(BARKAD_DEMO=False)
    def test_requires_demo_mode_before_accessing_a_database(self):
        with self.assertRaisesMessage(CommandError, "BARKAD_DEMO=1"):
            call_command("verify_postgres_backup", "barkad_restore_training")

    @override_settings(BARKAD_DEMO=True)
    def test_rejects_sqlite(self):
        if connection.vendor == "postgresql":
            self.skipTest("Requires SQLite settings")
        with self.assertRaisesMessage(CommandError, "PostgreSQL"):
            call_command("verify_postgres_backup", "barkad_restore_training")


@skipUnless(connection.vendor == "postgresql" and os.environ.get("BARKAD_TEST_PG_BIN"),
            "Requires a local PostgreSQL drill and BARKAD_TEST_PG_BIN")
@override_settings(BARKAD_DEMO=True, BARKAD_REQUIRE_DELIVERY_ZONE=False)
class PostgresBackupDrillTests(TransactionTestCase):
    def post(self, client, endpoint, payload, status=200, **headers):
        response = client.post(f"/api/v1{endpoint}", payload, content_type="application/json", **headers)
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def test_archive_restores_orders_publications_and_private_image_bytes(self):
        restore_db = "barkad_restore_" + uuid4().hex
        source_db = connection.settings_dict["NAME"]
        roles = get_user_model().objects
        editor = roles.create_user("backup-editor")
        editor.user_permissions.set(Permission.objects.filter(
            content_type__app_label="commerce", codename__in=("change_contentpage", "publish_contentpage"),
        ))
        buyer = roles.create_user("customer:+996555016801")
        other = roles.create_user("customer:+996555016802")
        staff = Client()
        staff.force_login(editor)
        shop = Client()
        shop.force_login(buyer)
        stranger = Client()
        stranger.force_login(other)
        buffer = BytesIO()
        Image.new("RGB", (2000, 1000), "red").save(buffer, "JPEG")
        original = buffer.getvalue()
        upload = staff.post("/api/v1/content/assets", {
            "alt": "Фото до копии", "file": SimpleUploadedFile("backup.jpg", original, "image/jpeg"),
        })
        self.assertEqual(upload.status_code, 201, upload.content)
        asset = upload.json()
        product = Product.objects.create(external_id="restore-product", sku="RESTORE", name="Манты",
                                         retail_price_minor=12000, available=8, image_id=asset["id"])
        draft = self.post(staff, "/content/drafts", {"slug": "restore-training", "language": "ru", "kind": "page",
                          "title": "Публикация для восстановления", "body": "Текст для сверки", "image_id": asset["id"]}, 201)
        self.post(staff, f'/content/{draft["id"]}/publish', {"version": 1, "channels": ["web"]})
        start = timezone.now() + timedelta(days=1)
        delivery = DeliveryWindow.objects.create(name="Учебная доставка", channel="b2c", starts_at=start,
                                                 ends_at=start + timedelta(hours=2), capacity=10, fee_minor=1000, active=True)
        address = "Бишкек, учебный адрес"
        quote = self.post(shop, "/cart/quote", {"lines": [{"sku": "RESTORE", "quantity": 2}],
                          "delivery_window_id": str(delivery.pk), "address": address})
        order = self.post(shop, "/orders", {"quote": quote["quote"], "address": address, "contact": "+996555016801",
                          "payment_method": "cash_on_delivery"}, 201, HTTP_IDEMPOTENCY_KEY="pg-restore-test")
        event = Outbox.objects.get(order_id=order["id"])
        output = StringIO()
        try:
            call_command("verify_postgres_backup", restore_db, pg_bin=os.environ["BARKAD_TEST_PG_BIN"], stdout=output)
            self.assertIn(restore_db, output.getvalue())
            self.assertIn("SHA-256", output.getvalue())
            with self.assertRaisesMessage(CommandError, "already exists"):
                call_command("verify_postgres_backup", restore_db, pg_bin=os.environ["BARKAD_TEST_PG_BIN"])
            Product.objects.filter(pk=product.pk).update(name="Изменено после снимка")
            connection.close()
            connection.settings_dict["NAME"] = restore_db
            saved = shop.get(f'/api/v1/orders/{order["id"]}')
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.json()["id"], order["id"])
            self.assertEqual(saved.json()["lines"][0]["quantity"], 2)
            self.assertEqual(stranger.get(f'/api/v1/orders/{order["id"]}').status_code, 404)
            self.assertEqual(Product.objects.get(pk=product.pk).name, "Манты")
            self.assertEqual(Outbox.objects.get(pk=event.pk).order_id, event.order_id)
            guest = Client()
            self.assertContains(guest.get("/pages/ru/restore-training/"), "Текст для сверки")
            for name, size in (("thumbnail", (320, 160)), ("catalog", (640, 320)), ("detail", (1600, 800))):
                response = guest.get(asset["variants"][name])
                self.assertEqual(response.status_code, 200)
                self.assertEqual(Image.open(BytesIO(response.content)).size, size)
            original_url = f'/office/content/assets/{asset["id"]}/original/'
            self.assertEqual(guest.get(original_url).status_code, 302)
            self.assertEqual(shop.get(original_url).status_code, 404)
            restored = staff.get(original_url)
            self.assertEqual(restored.status_code, 200)
            self.assertEqual(restored.content, original)
            self.assertIn("attachment", restored["Content-Disposition"])
        finally:
            connection.close()
            connection.settings_dict["NAME"] = source_db
            with connection.cursor() as cursor:
                cursor.execute(f"DROP DATABASE IF EXISTS {connection.ops.quote_name(restore_db)}")
        self.assertEqual(Product.objects.get(pk=product.pk).name, "Изменено после снимка")
