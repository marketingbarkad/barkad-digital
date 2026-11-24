from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from commerce.access import new_session
from commerce.models import Audit, Favorite, Order, OrderLine, Product


class RecommendationTests(TestCase):
    home = "/api/v1/content/home"

    @classmethod
    def setUpTestData(cls):
        cls.first, cls.second, cls.new = [
            get_user_model().objects.create_user(f"customer:+99655501723{index}") for index in range(3)
        ]
        cls.manti = cls.product("REC-M", "Манты", 32900, 5)
        cls.dough = cls.product("REC-D", "Тесто", 11900, 5)
        held = cls.product("REC-H", "Манты", 9900, 1)
        cls.product("REC-X", "Тесто", 9900, 9, active=False)
        Favorite.objects.create(user=cls.first, product=cls.manti)
        cls.order(cls.second, cls.dough, "fulfilled", 2)
        cls.order(cls.new, cls.dough, "accepted", 1)
        cls.order(cls.new, held, "accepted", 1, held=True)

    @staticmethod
    def product(sku, category, price, available, **fields):
        return Product.objects.create(external_id=sku, sku=sku, name=sku, category=category,
                                      retail_price_minor=price, available=available, unit="уп.", **fields)

    @staticmethod
    def order(user, product, status, quantity, held=False):
        order = Order.objects.create(user=user, status=status, idempotency_key=product.sku, address="Бишкек",
                                     total_minor=product.retail_price_minor * quantity, payment_method="cash_on_delivery")
        OrderLine.objects.create(order=order, product=product, sku=product.sku, name=product.name, unit=product.unit,
                                 quantity=quantity, unit_price_minor=product.retail_price_minor, held=held)
        if status == "fulfilled":
            Audit.objects.create(order=order, action="delivery_deliver", current="delivered")

    def test_same_channels_distinct_accounts_and_popular_fallback(self):
        anonymous = Client().get(self.home).json()["recommendations"]
        self.assertEqual([item["sku"] for item in anonymous], ["REC-D", "REC-M"])
        for buyer, expected in ((self.first, ["REC-M"]), (self.second, ["REC-D"]), (self.new, ["REC-D", "REC-M"])):
            with self.subTest(buyer=buyer.username):
                browser = Client()
                browser.force_login(buyer)
                auth = {"HTTP_AUTHORIZATION": "Bearer " + new_session(buyer)["token"]}
                mobile = Client().get(self.home, {"channel": "mobile", "language": "ru"}, **auth)
                self.assertIn("no-store", mobile["Cache-Control"])
                site = browser.get("/")
                self.assertContains(site, 'id="recommendations"')
                self.assertEqual([row["sku"] for row in site.context["recommendations"]], expected)
                self.assertEqual([row["sku"] for row in mobile.json()["recommendations"]], expected)
                self.assertNotContains(browser.get("/", {"q": "REC"}), 'id="recommendations"')

    def test_recommended_item_uses_existing_shared_cart_and_current_price(self):
        browser = Client()
        browser.force_login(self.first)
        self.assertContains(browser.get("/"), 'data-recommended-price="32900"')
        auth = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.first)["token"]}
        request = {"action": "add_product", "sku": "REC-M", "version": 0, "delta": 1,
                   "expected_unit_price_minor": 32900}
        self.assertEqual(browser.post("/api/v1/cart", request, content_type="application/json").status_code, 200)
        mobile = Client()
        self.assertEqual(mobile.get("/api/v1/cart", **auth).json()["lines"][0]["quantity"], 1)
        self.assertEqual(mobile.post("/api/v1/cart", request | {"version": 1},
                                    content_type="application/json", **auth).status_code, 200)
        self.assertEqual(browser.get("/api/v1/cart").json()["lines"][0]["quantity"], 2)
