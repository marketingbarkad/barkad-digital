from io import BytesIO

from PIL import Image

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse

from commerce.access import new_session
from commerce.models import Company, Delivery, Membership, Order, OrderLine, Product, Site, StaffProfile


def photo(color="red", content_type="image/png"):
    output = BytesIO()
    Image.new("RGB", (4, 4), color).save(output, format="PNG")
    return SimpleUploadedFile("evidence.png", output.getvalue(), content_type=content_type)


class ClaimPhotoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("customer:+996555017291")
        cls.other = users.create_user("customer:+996555017292")
        cls.manager = users.create_user("claims-manager", is_staff=True)
        cls.warehouse = users.create_user("claims-warehouse", is_staff=True)
        StaffProfile.objects.create(user=cls.manager, role="manager")
        StaffProfile.objects.create(user=cls.warehouse, role="warehouse")
        cls.product = Product.objects.create(
            external_id="claim-product", sku="EVIDENCE", name="Учебные манты",
            category="Заморозка", unit="уп.", retail_price_minor=32900, available=12,
        )
        cls.order = Order.objects.create(
            user=cls.owner, status="fulfilled", idempotency_key="claim-photo-order",
            contact="", address="Бишкек", total_minor=32900, payment_method="cash_on_delivery",
        )
        OrderLine.objects.create(
            order=cls.order, product=cls.product, sku=cls.product.sku, name=cls.product.name,
            unit="уп.", unit_price_minor=32900, quantity=1, held=False,
        )
        Delivery.objects.create(order=cls.order, assignee=cls.manager, status="delivered")

    def setUp(self):
        self.browser = Client()
        self.browser.force_login(self.owner)
        self.order_url = reverse("buyer_order", args=(self.order.pk,))
        self.token = self.bearer(self.owner)
        created = Client().post("/api/v1/claims", {
            "order_id": str(self.order.pk), "sku": self.product.sku, "quantity": 1,
            "reason": "Учебная претензия",
        }, content_type="application/json", HTTP_IDEMPOTENCY_KEY="claim-photo-request-001", **self.token)
        self.assertEqual(created.status_code, 201, created.content)
        self.claim_id = created.json()["id"]
        self.photos_url = f"/api/v1/claims/{self.claim_id}/photos"

    def bearer(self, user):
        return {"HTTP_AUTHORIZATION": "Bearer " + new_session(user)["token"]}

    def test_site_upload_mobile_and_back_office_can_view_only_with_permission(self):
        uploaded = self.browser.post(self.order_url, {
            "flow": "claim_photo", "claim_id": self.claim_id, "file": photo(),
        })
        self.assertEqual(uploaded.status_code, 302)
        mobile = Client()
        entries = mobile.get(self.photos_url, **self.token)
        self.assertEqual(entries.status_code, 200)
        saved = entries.json()["items"][0]
        url = saved["url"]
        target = f"claim-photo-{saved['id']}"
        destination = f"{self.order_url}?claim={self.claim_id}#{target}"
        self.assertRedirects(uploaded, destination)
        self.assertContains(self.browser.get(destination), f'<a id="{target}" href="{url}">Фото 1</a>', html=True)
        replay = self.browser.post(self.order_url, {"flow": "claim_photo", "claim_id": self.claim_id, "file": photo()})
        self.assertRedirects(replay, destination)
        self.assertEqual(mobile.get(self.photos_url, **self.token).json()["items"], [saved])
        order = mobile.get(f"/api/v1/orders/{self.order.pk}", **self.token).json()
        self.assertEqual(order["claim_photo_cases"], [{"id": self.claim_id, "sku": self.product.sku}])

        manager = Client()
        manager.force_login(self.manager)
        self.assertContains(manager.get(reverse("support_office")), url)
        for response in [self.browser.get(url), manager.get(url), mobile.get(url, **self.token)]:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertEqual(response["X-Content-Type-Options"], "nosniff")
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(Image.open(BytesIO(response.content)).getpixel((0, 0)), (255, 0, 0))
        for user in [self.other, self.warehouse]:
            actor = self.bearer(user)
            self.assertEqual(mobile.get(self.photos_url, **actor).status_code, 404)
            self.assertEqual(mobile.get(url, **actor).status_code, 404)
            self.assertEqual(mobile.post(self.photos_url, {"file": photo()}, **actor).status_code, 404)
        self.assertEqual(mobile.get(url).status_code, 401)
        self.assertEqual(manager.post(self.photos_url, {"file": photo()}).status_code, 404)

    def test_b2b_photo_is_only_visible_to_manager_with_company_access(self):
        company = Company.objects.create(name="Claim partner", manager=self.manager)
        site = Site.objects.create(company=company, name="Claim site")
        Order.objects.filter(pk=self.order.pk).update(site=site)
        Membership.objects.create(user=self.owner, site=site)
        other_manager = get_user_model().objects.create_user("other-claims-manager", is_staff=True)
        StaffProfile.objects.create(user=other_manager, role="manager")
        Company.objects.create(name="Another partner", manager=other_manager)

        uploaded = Client().post(self.photos_url, {"file": photo()}, **self.token)
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        file_url = uploaded.json()["url"]
        for actor, status in ((self.manager, 200), (other_manager, 404)):
            with self.subTest(actor=actor):
                client = Client()
                client.force_login(actor)
                self.assertEqual(client.get(file_url).status_code, status)
                self.assertEqual(client.get(self.photos_url).status_code, status)

    def test_mobile_upload_validates_normalizes_limits_and_replays(self):
        mobile = Client()
        fake = SimpleUploadedFile("fake.png", b"not an image", content_type="image/png")
        self.assertEqual(mobile.post(self.photos_url, {"file": fake}, **self.token).status_code, 400)
        for color in ("red", "green", "blue"):
            uploaded = mobile.post(
                self.photos_url, {"file": photo(color, "application/octet-stream")}, **self.token,
            )
            self.assertEqual(uploaded.status_code, 201, uploaded.content)
        replay = mobile.post(self.photos_url, {"file": photo()}, **self.token)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(mobile.post(self.photos_url, {"file": photo("black")}, **self.token).status_code, 409)
        self.assertEqual(len(mobile.get(self.photos_url, **self.token).json()["items"]), 3)
        self.assertContains(self.browser.get(self.order_url), replay.json()["url"])

    def test_partner_colleague_can_open_order_without_access_to_claim_photos(self):
        site = Site.objects.create(company=Company.objects.create(name="Учебный партнёр"), name="Точка")
        Order.objects.filter(pk=self.order.pk).update(site=site)
        membership = Membership.objects.create(user=self.owner, site=site)
        Membership.objects.create(user=self.other, site=site)
        order_url = reverse("partner_order", args=(self.order.pk,))
        uploaded = self.browser.post(f"{order_url}?claims_page=2", {
            "flow": "claim_photo", "claim_id": self.claim_id, "file": photo(),
        })
        mobile = Client()
        saved = mobile.get(self.photos_url, **self.token).json()["items"][0]
        url = saved["url"]
        target = f"claim-photo-{saved['id']}"
        self.assertRedirects(uploaded, f"{order_url}?claims_page=2&claim={self.claim_id}#{target}")
        self.assertContains(self.browser.get(uploaded.url), f'<a id="{target}" href="{url}">Фото 1</a>', html=True)
        colleague = Client()
        colleague.force_login(self.other)
        page = colleague.get(order_url)
        self.assertContains(page, "Учебная претензия")
        self.assertNotContains(page, url)
        self.assertNotContains(page, 'value="claim_photo"')
        self.assertEqual(colleague.get(url).status_code, 404)
        order = colleague.get(f"/api/v1/orders/{self.order.pk}").json()
        self.assertEqual(order["claim_photo_cases"], [])
        membership.delete()
        self.assertEqual(mobile.get(url, **self.token).status_code, 404)
