from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.urls import reverse

from commerce.access import new_session
from commerce.models import CustomerProfile, Order, OrderLine, Product


class ProductReviewTests(TestCase):
    moderation = "/office/content/reviews/"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.buyer = users.create_user("customer:+996555017221")
        cls.second = users.create_user("customer:+996555017222")
        cls.waiting = users.create_user("customer:+996555017223")
        cls.stranger = users.create_user("customer:+996555017224")
        cls.moderator = users.create_user("review-publisher")
        cls.moderator.user_permissions.add(Permission.objects.get(codename="publish_contentpage"))
        cls.editor = users.create_user("review-editor")
        cls.editor.user_permissions.add(Permission.objects.get(codename="change_contentpage"))
        CustomerProfile.objects.create(user=cls.buyer, language="ky")
        cls.product = Product.objects.create(
            external_id="review-product", sku="REVIEW", name="Учебные манты",
            category="Заморозка", unit="уп.", retail_price_minor=32900, available=12,
        )
        cls.delivery(cls.buyer, "fulfilled")
        cls.delivery(cls.second, "fulfilled")
        cls.delivery(cls.waiting, "accepted")

    @classmethod
    def delivery(cls, user, status):
        order = Order.objects.create(user=user, status=status, idempotency_key="review-order",
                                     contact="", address="Бишкек", total_minor=32900,
                                     payment_method="cash_on_delivery")
        OrderLine.objects.create(order=order, product=cls.product, sku=cls.product.sku,
                                 name=cls.product.name, unit="уп.", unit_price_minor=32900,
                                 quantity=1, held=False)

    @property
    def product_url(self):
        return reverse("product_page", args=(self.product.pk,))

    @property
    def review_api(self):
        return f"/api/v1/catalog/products/{self.product.pk}/reviews"

    def as_user(self, user):
        browser = Client()
        browser.force_login(user)
        return browser

    def decision(self, browser, review, action, **fields):
        return browser.post(self.moderation, {
            "review_id": review["id"], "version": review["version"], "action": action,
        } | fields)

    def test_own_delivered_purchase_required_in_browser_and_api(self):
        self.assertEqual(Client().post(self.review_api, {"rating": 5}, content_type="application/json").status_code, 401)
        self.assertNotContains(Client().get(self.product_url), 'id="product-review-form"')
        payload = {"action": "review", "rating": 5, "text": "После покупки"}
        for user in (self.stranger, self.waiting):
            with self.subTest(user=user.username):
                browser = self.as_user(user)
                self.assertNotContains(browser.get(self.product_url), 'id="product-review-form"')
                self.assertEqual(browser.post(self.product_url, payload).status_code, 403)
                self.assertEqual(browser.post(self.review_api, {"rating": 5}, content_type="application/json").status_code, 403)
        buyer = self.as_user(self.buyer)
        self.assertContains(buyer.get(self.product_url), 'id="product-review-form"')
        self.assertEqual(buyer.post(self.product_url, payload | {"rating": 6}).status_code, 400)
        self.assertEqual(buyer.post(self.product_url, payload).status_code, 302)
        self.assertContains(buyer.get(self.product_url), "Сын-пикир текшерүүдө")
        self.assertNotContains(Client().get(self.product_url), "После покупки")

    def test_publication_matches_site_and_flutter_without_exposing_buyer(self):
        header = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.buyer)["token"]}
        mobile = Client()
        payload = {"rating": 5, "text": "Упаковка целая <b>всегда</b>"}
        created = mobile.post(self.review_api, payload, content_type="application/json", **header)
        self.assertEqual(created.status_code, 201, created.content)
        review = created.json()
        replay = mobile.post(self.review_api, payload, content_type="application/json", **header)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json()["id"], review["id"])
        public = Client()
        self.assertEqual(public.get(self.review_api).json()["count"], 0)
        self.assertIsNone(public.get(self.review_api).json()["own"])
        self.assertEqual(mobile.get(self.review_api, **header).json()["own"]["status"], "pending")
        editor = self.as_user(self.editor)
        self.assertEqual(editor.get(self.moderation).status_code, 403)
        self.assertEqual(self.decision(editor, review, "publish").status_code, 403)
        mod = self.as_user(self.moderator)
        self.assertContains(mod.get(self.moderation), "Упаковка целая")
        self.assertEqual(self.decision(mod, review, "publish").status_code, 302)
        self.assertEqual(self.decision(mod, review, "publish").status_code, 409)
        second = self.as_user(self.second).post(self.review_api, {"rating": 4}, content_type="application/json").json()
        self.assertEqual(self.decision(mod, second, "publish").status_code, 302)
        summary = mobile.get(self.review_api.removesuffix("/reviews"), **header).json()["reviews"]
        self.assertEqual((summary["count"], summary["average"], summary["own"]["status"]), (2, "4.5", "published"))
        visible = public.get(self.review_api).json()
        self.assertEqual({row["rating"] for row in visible["items"]}, {4, 5})
        self.assertEqual(set(visible["items"][0]), {"rating", "text"})
        page = public.get(self.product_url)
        self.assertContains(page, "Упаковка целая &lt;b&gt;всегда&lt;/b&gt;")
        self.assertNotContains(page, self.buyer.username)
        self.assertIn("no-store", public.get(self.review_api)["Cache-Control"])

        published = summary["own"]
        self.assertEqual(self.decision(mod, published, "reject").status_code, 400)
        self.assertEqual(self.decision(mod, published, "reject", reason="Исправьте формулировку").status_code, 302)
        self.assertEqual(public.get(self.review_api).json()["average"], "4.0")
        self.assertNotContains(public.get(self.product_url), "Упаковка целая")
        own = mobile.get(self.review_api, **header).json()["own"]
        self.assertEqual((own["status"], own["reason"]), ("rejected", "Исправьте формулировку"))
        self.assertEqual(mobile.post(self.review_api, payload | {"text": "Упаковка целая"},
                                     content_type="application/json", **header).status_code, 201)
        self.assertEqual(public.get(self.review_api).json()["count"], 1)
