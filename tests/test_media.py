from io import BytesIO

from PIL import Image

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase


API = "/api/v1"


class ContentMediaTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("editor", password="Test-editor-password")
        self.client.force_login(self.admin)

    def post(self, path, data):
        return self.client.post(API + path, data, content_type="application/json")

    def test_upload_rejects_non_images_and_only_serves_the_published_snapshot(self):
        bad = SimpleUploadedFile("fake.png", b"<svg onload='alert(1)'/>", content_type="image/png")
        self.assertEqual(self.client.post(API + "/content/assets", {"file":bad,"alt":"Изображение"}).status_code, 400)
        buffer = BytesIO()
        Image.new("RGB", (4, 4), "#f33").save(buffer, format="PNG")
        good = SimpleUploadedFile("picture.png", buffer.getvalue(), content_type="image/png")
        upload = self.client.post(API + "/content/assets", {"file":good,"alt":"Обложка рецепта"})
        self.assertEqual(upload.status_code, 201, upload.content)
        asset = upload.json()
        self.assertEqual(self.client.get(asset["url"]).status_code, 404)
        draft = self.post("/content/drafts", {"slug":"recipe", "language":"ru", "kind":"recipe", "title":"Рецепт",
                                                "body":"Проверка изображения", "image_id":asset["id"]}).json()
        publication = self.post("/content/" + draft["id"] + "/publish", {"version":1,"channels":["web"]})
        self.assertEqual(publication.status_code, 200, publication.content)
        self.assertContains(self.client.get("/pages/ru/recipe/"), "Обложка рецепта")
        media = self.client.get(asset["url"])
        self.assertEqual(media.status_code, 200)
        self.assertEqual(media["Content-Type"], "image/png")
        self.assertEqual(media["X-Content-Type-Options"], "nosniff")

    def test_renamed_public_url_redirects_without_reuse_or_cycles(self):
        def add(slug):
            return self.post("/content/drafts", {"slug":slug,"language":"ru","kind":"page","title":"Компания","body":"Тест"})
        first = add("company").json()
        root = "/content/" + first["id"]
        self.assertEqual(self.post(root + "/publish", {"version":1,"channels":["web"]}).status_code, 200)
        changed = self.post(root + "/rename", {"version":2,"slug":"about","reason":"Новый адрес"})
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assertEqual(self.post(root + "/rename", {"version":3,"slug":"company","reason":"Старый URL"}).status_code, 409)
        self.assertEqual(add("company").status_code, 409)
        self.assertRedirects(self.client.get("/pages/ru/company/"), "/pages/ru/about/", status_code=301)
        self.assertContains(self.client.get("/sitemap.xml"), "/pages/ru/about/")
        self.assertNotContains(self.client.get("/sitemap.xml"), "/pages/ru/company/")
