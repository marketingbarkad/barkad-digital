from io import BytesIO
from urllib.parse import parse_qs, urlencode, urlsplit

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

    def test_editors_can_organize_images_without_changing_public_links(self):
        from django.urls import reverse
        from commerce.models import ContentImage, Product

        office = reverse("content_office")
        self.assertEqual(self.client.post(office, {"action": "create_asset_folder", "name": "Рецепты"}).status_code, 302)
        library = self.client.get(office)
        folder = library.context["asset_folders"][0]
        self.assertContains(library, "Рецепты")
        for name in ("Рецепты", "рецепты"):
            self.assertEqual(self.client.post(office, {"action": "create_asset_folder", "name": name}).status_code, 409)

        buffer = BytesIO()
        Image.new("RGB", (4, 4), "red").save(buffer, format="PNG")
        def upload(alt, **fields):
            return self.client.post(API + "/content/assets", {
                "file": SimpleUploadedFile("image.png", buffer.getvalue(), content_type="image/png"),
                "alt": alt, **fields,
            })
        legacy = upload("Обложка старого рецепта").json()
        new_upload = upload("Обложка нового рецепта", folder_id=str(folder.pk))
        self.assertEqual(new_upload.status_code, 201)
        self.assertEqual(upload("Неверная папка", folder_id="not-a-uuid").status_code, 404)
        self.assertEqual(upload("Неизвестная папка", folder_id="5ee6ce63-b9ba-4cc9-b71a-22238e4b9feb").status_code, 404)
        current = new_upload.json()
        Product.objects.create(external_id="public-image", sku="IMAGE", name="Товар",
                               retail_price_minor=1200, image_id=legacy["id"])
        self.assertEqual(self.client.get(legacy["url"]).status_code, 200)

        def listed(**filters):
            return [str(image.pk) for image in self.client.get(office, filters).context["library"]]

        self.assertEqual(listed(asset_folder=str(folder.pk), asset_q="нового"), [current["id"]])
        self.assertEqual(listed(asset_folder=str(folder.pk), asset_q="старого"), [])
        self.assertEqual(listed(asset_folder="unfiled"), [legacy["id"]])
        move = {"action": "move_asset", "asset_id": legacy["id"], "folder_id": str(folder.pk)}
        self.assertEqual(self.client.post(office, move).status_code, 302)
        self.assertEqual(set(listed(asset_folder=str(folder.pk))), {legacy["id"], current["id"]})
        self.assertEqual(listed(asset_folder="unfiled"), [])
        self.assertEqual(self.client.get(legacy["url"]).status_code, 200)
        self.assertEqual(self.client.get(current["url"]).status_code, 404)
        self.assertEqual(self.client.post(office, {"action": "remove_asset", "asset_id": legacy["id"]}).status_code, 409)
        self.assertEqual(self.client.post(office, move | {"folder_id": ""}).status_code, 302)
        self.assertIsNone(ContentImage.objects.get(pk=legacy["id"]).folder_id)

    def test_publisher_without_edit_permission_cannot_manage_folders(self):
        from django.contrib.auth.models import Permission
        from django.urls import reverse

        publisher = get_user_model().objects.create_user("media-publisher")
        publisher.user_permissions.add(Permission.objects.get(codename="publish_contentpage"))
        self.client.force_login(publisher)
        office = reverse("content_office")
        self.assertNotContains(self.client.get(office), "Новая папка")
        self.assertEqual(self.client.post(office, {"action": "create_asset_folder", "name": "Реклама"}).status_code, 403)
        self.assertEqual(self.client.post(office, {
            "action": "move_asset", "asset_id": "5ee6ce63-b9ba-4cc9-b71a-22238e4b9feb", "folder_id": "",
        }).status_code, 403)

    def test_image_tags_combine_with_folder_and_caption_filters(self):
        from django.urls import reverse
        from commerce.models import ContentImage, MediaFolder, Product

        office = reverse("content_office")
        folder = MediaFolder.objects.create(name="Баннеры", name_key="баннеры")

        def create(alt, folder=None):
            return ContentImage.objects.create(alt=alt, folder=folder, uploaded_by=self.admin,
                                               body=b"image bytes", width=4, height=4)

        def edit(image, alt, tags, url=office):
            return self.client.post(url, {"action": "edit_asset", "asset_id": image.pk, "alt": alt, "tags": tags})

        image = create("Старая подпись", folder)
        create("Каталог без тегов", folder)
        other = create("Каталог вне папки")
        Product.objects.create(external_id="tagged-image", sku="TAGGED", name="Товар",
                               retail_price_minor=1200, image=image)
        public_url = reverse("content_image", args=[image.pk])
        self.assertEqual(edit(image, "Каталог зимы", " Зима, акции, зима ").status_code, 302)
        self.assertEqual(edit(other, "Каталог вне папки", "ЗИМА").status_code, 302)
        self.assertEqual(self.client.get(public_url).content, b"image bytes")
        library = self.client.get(office)
        self.assertEqual([tag.name for tag in library.context["asset_tags"]], ["акции", "Зима"])
        self.assertContains(library, "Изменить подпись и теги")
        winter = library.context["asset_tags"][1]
        query = {"asset_q": "Каталог", "asset_folder": str(folder.pk), "asset_tag": str(winter.pk)}
        filters = f"{office}?{urlencode(query)}"
        filtered = self.client.get(filters)
        self.assertEqual([row.pk for row in filtered.context["library"]], [image.pk])
        self.assertContains(filtered, "Каталог зимы")
        self.assertEqual(list(image.tags.values_list("name", flat=True)), ["акции", "Зима"])
        location = urlsplit(edit(image, "Каталог зимы", "", filters).url)
        self.assertEqual(location.path, office)
        self.assertEqual(parse_qs(location.query), {key: [value] for key, value in query.items()})
        self.assertEqual(list(self.client.get(filters).context["library"]), [])
        self.assertEqual([tag.name for tag in self.client.get(office).context["asset_tags"]], ["Зима"])

    def test_image_metadata_permissions_and_validation(self):
        from django.contrib.auth.models import Permission
        from django.urls import reverse
        from commerce.models import ContentImage

        image = ContentImage.objects.create(alt="Старая подпись", uploaded_by=self.admin,
                                            body=b"image bytes", width=4, height=4)
        office = reverse("content_office")
        publisher = get_user_model().objects.create_user("tag-publisher")
        publisher.user_permissions.add(Permission.objects.get(codename="publish_contentpage"))
        self.client.force_login(publisher)
        payload = {"action": "edit_asset", "asset_id": image.pk, "alt": "Новая подпись", "tags": "Новости"}
        self.assertNotContains(self.client.get(office), "Изменить подпись и теги")
        self.assertEqual(self.client.post(office, payload).status_code, 403)
        editor = get_user_model().objects.create_user("tag-editor")
        editor.user_permissions.add(Permission.objects.get(codename="change_contentpage"))
        self.client.force_login(editor)
        self.assertEqual(self.client.post(office, payload).status_code, 302)
        for invalid in ({"alt": "  "}, {"tags": "x" * 41}, {"tags": ",".join(map(str, range(11)))}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.client.post(office, payload | {"alt": "Другая подпись"} | invalid).status_code, 400)
        image.refresh_from_db()
        self.assertEqual(image.alt, "Новая подпись")
        self.assertEqual(list(image.tags.values_list("name", flat=True)), ["Новости"])
        self.assertEqual(self.client.post(office, payload | {"asset_id": "5ee6ce63-b9ba-4cc9-b71a-22238e4b9feb"}).status_code, 404)

    def test_library_shows_file_details_and_combines_usage_filters(self):
        from django.urls import reverse
        from commerce.models import ContentImage, MediaFolder, MediaTag, Product

        office = reverse("content_office")
        folder = MediaFolder.objects.create(name="Рецепты", name_key="рецепты")
        tag = MediaTag.objects.create(name="Зима", name_key="зима")
        buffer = BytesIO()
        Image.new("RGB", (8, 4), "red").save(buffer, format="PNG")

        def upload(alt, in_folder=True):
            file = SimpleUploadedFile("banner.png", buffer.getvalue(), content_type="image/png")
            response = self.client.post(API + "/content/assets", {
                "file": file, "alt": alt, "folder_id": str(folder.pk) if in_folder else "",
            })
            self.assertEqual(response.status_code, 201)
            row = ContentImage.objects.get(pk=response.json()["id"])
            row.tags.add(tag)
            return row

        used = upload("Зимний товар")
        free = upload("Зимний свободный")
        historical = upload("Архивное изображение")
        outside = upload("Зимний другой раздел", in_folder=False)
        Product.objects.create(external_id="media-usage", sku="MEDIA-USAGE", name="Колбаса зимняя",
                               retail_price_minor=1200, image=used)
        Product.objects.create(external_id="media-outside", sku="MEDIA-OUTSIDE", name="Другой товар",
                               retail_price_minor=1200, image=outside)
        payload = {"slug": "winter", "language": "ru", "kind": "recipe", "title": "Зимний рецепт",
                   "body": "Описание", "image_id": str(historical.pk)}
        created = self.post("/content/drafts", payload)
        self.assertEqual(created.status_code, 201)
        page_id = created.json()["id"]
        self.assertEqual(self.post(f"/content/{page_id}/publish", {"version": 1, "channels": ["web"]}).status_code, 200)
        updated = self.client.post(office, {"action": "draft", "id": page_id, "version": 2,
                                           **(payload | {"image_id": str(used.pk)})})
        self.assertEqual(updated.status_code, 302)
        self.assertEqual(self.post(f"/content/{page_id}/publish", {"version": 3, "channels": ["web"]}).status_code, 200)

        filters = {"asset_folder": folder.pk, "asset_tag": tag.pk, "asset_q": "Зимний", "asset_usage": "used"}
        filtered = self.client.get(office, filters)
        self.assertContains(filtered, "Где используется")
        self.assertContains(filtered, "Товар Колбаса зимняя (MEDIA-USAGE)")
        self.assertContains(filtered, "Черновик Зимний рецепт")
        self.assertContains(filtered, "История публикации «Зимний рецепт», версия")
        self.assertContains(filtered, "Формат: PNG")
        self.assertContains(filtered, "Дата загрузки")
        self.assertContains(filtered, "Автор: editor")
        self.assertContains(filtered, "8 × 4")
        self.assertEqual([(row.pk, row.byte_size) for row in filtered.context["library"]], [(used.pk, len(used.body))])
        self.assertEqual([row.pk for row in self.client.get(office, filters | {"asset_q": "Архивное"}).context["library"]],
                         [historical.pk])
        free_filters = filters | {"asset_usage": "unused"}
        unlinked = self.client.get(office, free_filters)
        self.assertContains(unlinked, "Файл пока нигде не используется.")
        self.assertEqual([row.pk for row in unlinked.context["library"]], [free.pk])
        rejected = self.client.post(office, {"action": "remove_asset", "asset_id": historical.pk})
        self.assertContains(rejected, "История публикации «Зимний рецепт», версия", status_code=409)
        removed = self.client.post(f"{office}?{urlencode(free_filters)}", {"action": "remove_asset", "asset_id": free.pk})
        self.assertEqual(removed.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(removed.url).query)["asset_usage"], ["unused"])
        self.assertFalse(ContentImage.objects.filter(pk=free.pk).exists())

    def test_batch_upload_reports_each_file_and_preserves_valid_images(self):
        from django.urls import reverse
        from commerce.models import ContentImage, MediaFolder

        office = reverse("content_office")
        folder = MediaFolder.objects.create(name="Баннеры", name_key="баннеры")

        def image(name, format, content_type):
            buffer = BytesIO()
            Image.new("RGB", (8, 4), "red").save(buffer, format=format)
            return SimpleUploadedFile(name, buffer.getvalue(), content_type=content_type)

        files = [image("Зима.png", "PNG", "image/png"),
                 SimpleUploadedFile("broken.png", b"not an image", content_type="image/png"),
                 image("Весна.jpg", "JPEG", "image/jpeg")]
        response = self.client.post(office, {
            "action": "upload_asset_batch", "files": files, "folder_id": folder.pk,
        })
        self.assertEqual(response.status_code, 302)
        report = self.client.get(response.url)
        self.assertContains(report, "Зима.png — загружен")
        self.assertContains(report, "Весна.jpg — загружен")
        self.assertContains(report, "broken.png — файл повреждён или параметры изображения не поддерживаются")
        self.assertEqual(parse_qs(urlsplit(response.url).query)["asset_folder"], [str(folder.pk)])
        assets = list(ContentImage.objects.filter(folder=folder).order_by("alt"))
        self.assertEqual([asset.alt for asset in assets], ["Весна", "Зима"])
        for asset in assets:
            preview = self.client.get(reverse("content_preview_image", args=[asset.pk]))
            self.assertEqual(preview.status_code, 200)
            self.assertEqual(preview["Content-Type"], "image/png")
            self.assertEqual(Image.open(BytesIO(preview.content)).size, (8, 4))
            self.assertEqual(asset.uploaded_by, self.admin)
        self.assertNotContains(self.client.get(response.url), "broken.png")
        self.assertEqual(ContentImage.objects.count(), 2)

    def test_batch_upload_validates_permission_folder_and_file_count(self):
        from django.contrib.auth.models import Permission
        from django.urls import reverse
        from commerce.models import ContentImage

        office = reverse("content_office")
        form = {"action": "upload_asset_batch"}
        publisher = get_user_model().objects.create_user("batch-publisher")
        publisher.user_permissions.add(Permission.objects.get(codename="publish_contentpage"))
        self.client.force_login(publisher)
        self.assertNotContains(self.client.get(office), "Массовая загрузка")
        self.assertEqual(self.client.post(office, form).status_code, 403)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(office), 'name="files" multiple')
        self.assertEqual(self.client.post(office, form).status_code, 400)
        test_file = SimpleUploadedFile("folder-test.png", b"invalid", content_type="image/png")
        self.assertEqual(self.client.post(office, form | {
            "folder_id": "5ee6ce63-b9ba-4cc9-b71a-22238e4b9feb", "files": [test_file],
        }).status_code, 404)
        files = [SimpleUploadedFile(f"{index}.png", b"invalid", content_type="image/png") for index in range(11)]
        self.assertContains(self.client.post(office, form | {"files": files}), "до 10 изображений", status_code=400)
        self.assertFalse(ContentImage.objects.exists())
