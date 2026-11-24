from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from commerce.access import new_session
from commerce.models import CatalogTranslation, CustomerProfile, Order, OrderLine, Product, SharedCart


class BuyAgainTests(TestCase):
    home = "/api/v1/content/home"
    cart = "/api/v1/cart"

    @classmethod
    def setUpTestData(cls):
        accounts = get_user_model().objects
        cls.buyer = accounts.create_user("customer:+996555017210")
        cls.other_buyer = accounts.create_user("customer:+996555017211")
        CustomerProfile.objects.create(user=cls.buyer, language="ky")
        cls.changed = cls.product("BUY-A", "Манты", 32900)
        cls.withdrawn = cls.product("BUY-B", "Снятый товар", 15000, active=False)
        cls.pending = cls.product("BUY-P", "Текущий товар", 8200)
        cls.other = cls.product("BUY-X", "Товар другого покупателя", 9900)
        CatalogTranslation.objects.create(product=cls.changed, language="ky",
                                          published={"name": "Буудагы манты"})
        cls.purchase(cls.buyer, "older", "fulfilled", [(cls.changed, 21900)], days_ago=2)
        cls.purchase(cls.buyer, "last", "fulfilled", [(cls.changed, 24900), (cls.withdrawn, 15000)], days_ago=1)
        cls.purchase(cls.buyer, "pending", "accepted", [(cls.pending, 8200)])
        cls.purchase(cls.other_buyer, "other", "fulfilled", [(cls.other, 9900)])
        SharedCart.objects.create(user=cls.buyer, quantities={cls.other.sku: 2}, version=1)

    @classmethod
    def product(cls, sku, name, price, *, active=True):
        return Product.objects.create(external_id=sku, sku=sku, name=name, category="Заморозка",
                                      unit="уп.", retail_price_minor=price, available=10, active=active)

    @classmethod
    def purchase(cls, user, key, status, rows, *, days_ago=0):
        order = Order.objects.create(user=user, idempotency_key=key, status=status, contact="",
                                     address="Бишкек", total_minor=sum(price for _, price in rows),
                                     payment_method="cash_on_delivery")
        if days_ago:
            Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(days=days_ago))
        for product, price in rows:
            OrderLine.objects.create(order=order, product=product, sku=product.sku, name=product.name,
                                     unit=product.unit, unit_price_minor=price, quantity=1, held=False)

    def test_home_uses_latest_delivered_items_current_price_and_current_publication(self):
        mobile = Client()
        auth = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.buyer)["token"]}
        feed = mobile.get(self.home, {"channel": "mobile", "language": "ky"}, **auth)
        self.assertEqual(feed.status_code, 200)
        self.assertIn("no-store", feed["Cache-Control"])
        rows = {row["sku"]: row for row in feed.json()["buy_again"]}
        self.assertEqual(set(rows), {"BUY-A", "BUY-B"})
        self.assertEqual(rows["BUY-A"]["name"], "Буудагы манты")
        self.assertEqual(rows["BUY-A"]["unit_price_minor"], 32900)
        self.assertEqual(rows["BUY-A"]["previous_unit_price_minor"], 24900)
        self.assertEqual(rows["BUY-A"]["available"], 10)
        self.assertIsNone(rows["BUY-B"]["unit_price_minor"])
        self.assertEqual(rows["BUY-B"]["available"], 0)
        self.assertTrue(rows["BUY-B"]["withdrawn"])
        self.assertNotIn("buy_again", mobile.get(self.home).json())
        browser = Client()
        browser.force_login(self.buyer)
        page = browser.get("/")
        self.assertContains(page, 'id="buy-again"')
        self.assertContains(page, 'data-buy-again-price="32900"')
        self.assertContains(page, 'data-minor="24900"')
        self.assertContains(page, "Товар сатуудан алынды")
        self.assertContains(page, "Снятый товар")
        self.assertNotContains(browser.get("/", {"q": self.changed.sku}), 'id="buy-again"')
        other = Client()
        other.force_login(self.other_buyer)
        self.assertEqual([row["sku"] for row in other.get(self.home).json()["buy_again"]], ["BUY-X"])
        self.assertNotContains(Client().get("/"), 'id="buy-again"')

    def test_add_checks_displayed_price_and_keeps_existing_shared_cart(self):
        browser = Client()
        browser.force_login(self.buyer)
        auth = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.buyer)["token"]}
        mobile = Client()
        change = {"action": "add_product", "version": 1, "sku": "BUY-A", "delta": 1}
        stale = browser.post(self.cart, change | {"expected_unit_price_minor": 24900},
                             content_type="application/json")
        self.assertEqual(stale.status_code, 409, stale.content)
        self.assertEqual(stale.json()["code"], "price_changed")
        self.assertEqual(SharedCart.objects.get(user=self.buyer).quantities, {"BUY-X": 2})

        added = mobile.post(self.cart, change | {"expected_unit_price_minor": 32900},
                            content_type="application/json", **auth)
        self.assertEqual(added.status_code, 200, added.content)
        cart = browser.get(self.cart, {"language": "ky"}).json()
        self.assertEqual(cart["version"], 2)
        self.assertEqual({line["sku"]: line["quantity"] for line in cart["lines"]}, {"BUY-X": 2, "BUY-A": 1})
        quote = browser.post(self.cart + "/quote", {"cart_version": 2, "lines": cart["lines"]},
                             content_type="application/json")
        self.assertEqual(quote.status_code, 200, quote.content)
        self.assertEqual(quote.json()["total_minor"], 52700)
        withdrawn = browser.post(self.cart, change | {"version": 2, "sku": "BUY-B"},
                                 content_type="application/json")
        self.assertEqual(withdrawn.json()["code"], "out_of_stock")
        self.assertEqual(browser.get(self.cart, {"language": "ky"}).json(), cart)
