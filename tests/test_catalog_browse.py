from datetime import timedelta
from html import unescape
from urllib.parse import parse_qs, urlencode, urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from commerce.models import Audit, Company, Membership, Order, OrderLine, Product, Site, SitePrice


class CatalogBrowseTests(TestCase):
    endpoint = "/api/v1/catalog/products"

    @classmethod
    def setUpTestData(cls):
        cls.publisher = get_user_model().objects.create_user("catalog-publisher")
        cls.publisher.user_permissions.add(Permission.objects.get(codename="publish_contentpage"))
        cls.buyer = get_user_model().objects.create_user("customer:+996555017200")
        cls.a = cls.product("MNT-A", 32900)
        cls.b = cls.product("MNT-B", 49900)
        cls.c = cls.product("MNT-C", 14900)
        cls.held = cls.product("MNT-H", 12900, available=1)
        cls.other = cls.product("PLM-A", 25000, category="Пельмени")
        cls.archived = cls.product("MNT-X", 9900, active=False)
        cls.order_line(cls.held, 1, "accepted", held=True)
        cls.order_line(cls.b, 5, "fulfilled", delivery_days_ago=2, duplicate=True)
        cls.order_line(cls.a, 8, "fulfilled", delivery_days_ago=1)
        cls.order_line(cls.c, 22, "fulfilled", delivery_days_ago=31)
        cls.order_line(cls.c, 25, "accepted")

    @classmethod
    def product(cls, sku, price, **fields):
        return Product.objects.create(**({
            "external_id": sku, "sku": sku, "name": sku, "category": "Манты",
            "unit": "уп.", "retail_price_minor": price, "available": 10,
        } | fields))

    @classmethod
    def order_line(cls, product, quantity, status, *, delivery_days_ago=None,
                   held=False, duplicate=False):
        order = Order.objects.create(
            user=cls.buyer, contact="+996555017200", address="Бишкек",
            total_minor=quantity * product.retail_price_minor, payment_method="cash_on_delivery",
            status=status, idempotency_key=f"{product.sku}-{quantity}",
        )
        OrderLine.objects.create(
            order=order, product=product, sku=product.sku, name=product.name, unit=product.unit,
            unit_price_minor=product.retail_price_minor, quantity=quantity, held=held,
        )
        if delivery_days_ago is not None:
            for _ in range(2 if duplicate else 1):
                event = Audit.objects.create(order=order, action="delivery_deliver", current="delivered")
                Audit.objects.filter(pk=event.pk).update(
                    happened_at=timezone.now() - timedelta(days=delivery_days_ago),
                )

    def items(self, **filters):
        result = self.client.get(self.endpoint, filters)
        self.assertEqual(result.status_code, 200, result.content)
        return result.json()

    def collection(self, section, skus, **fields):
        self.client.force_login(self.publisher)
        response = self.client.post(reverse("homepage_office"), {
            "kind": "collection", "language": "ru", "rank": 10, "title": "Подборка",
            "enabled": "on", "channels": ["web", "mobile"], "catalog_section": section,
            "skus": " ".join(skus),
        } | fields)
        self.assertEqual(response.status_code, 302, response.content)
        self.client.logout()

    def test_availability_and_price_sort_before_paging_and_popularity_counts_recent_deliveries_once(self):
        filters = {"category": "Манты", "in_stock": 1, "sort": "price_asc"}
        first = self.items(**filters, limit=2)
        self.assertEqual([row["sku"] for row in first["items"]], ["MNT-C", "MNT-A"])
        self.assertEqual(first["next_offset"], 2)
        self.assertEqual([row["sku"] for row in self.items(**filters, offset=2)["items"]], ["MNT-B"])
        for sort in ("price_desc", "popular"):
            with self.subTest(sort=sort):
                expected = ["MNT-B", "MNT-A", "MNT-C"] if sort == "price_desc" else ["MNT-A", "MNT-B", "MNT-C"]
                self.assertEqual([row["sku"] for row in self.items(**(filters | {"sort": sort}))["items"]], expected)
        self.assertEqual(self.client.get(self.endpoint, {"sort": "unknown"}).status_code, 400)

    def test_wholesale_stock_and_price_sort_before_paging_for_selected_site(self):
        company = Company.objects.create(name="Оптовик")
        north = Site.objects.create(company=company, name="Север")
        south = Site.objects.create(company=company, name="Юг")
        partner = get_user_model().objects.create_user("wholesale-browse")
        self.client.force_login(partner)
        for site in (north, south):
            Membership.objects.create(site=site, user=partner)
        for site, first_price, second_price in ((north, 27000, 17000), (south, 16000, 24000)):
            SitePrice.objects.create(site=site, product=self.a, amount_minor=first_price)
            SitePrice.objects.create(site=site, product=self.b, amount_minor=second_price)
            SitePrice.objects.create(site=site, product=self.held, amount_minor=1000)

        SitePrice.objects.create(site=north, product=self.other, amount_minor=97000)
        SitePrice.objects.create(site=north, product=self.archived, amount_minor=500)
        Product.objects.filter(pk=self.archived.pk).update(category="Архив")
        SitePrice.objects.create(site=south, product=self.c, amount_minor=98000)
        Product.objects.filter(pk=self.c.pk).update(category="Деликатесы")

        filters = {"category": "Манты", "in_stock": 1, "sort": "price_asc", "limit": 1}
        first = self.items(site_id=north.pk, **filters)
        self.assertEqual(first["categories"], ["Манты", "Пельмени"])
        self.assertEqual(first["next_offset"], 1)
        self.assertEqual([row["sku"] for row in first["items"]], [self.b.sku])
        self.assertEqual(first["items"][0]["unit_price_minor"], 17000)
        second = self.items(site_id=north.pk, offset=first["next_offset"], **filters)
        self.assertEqual([row["sku"] for row in second["items"]], [self.a.sku])
        self.assertIsNone(second["next_offset"])
        other_site = self.items(site_id=south.pk, **filters)
        self.assertEqual([row["sku"] for row in other_site["items"]], [self.a.sku])
        self.assertEqual(other_site["items"][0]["unit_price_minor"], 16000)
        self.assertEqual(other_site["categories"], ["Деликатесы", "Манты"])
        empty = self.items(site_id=north.pk, q="unknown", **filters)
        self.assertEqual(empty["items"], [])
        self.assertEqual(empty["categories"], first["categories"])
        self.assertNotIn("categories", self.items())

    def test_sections_use_scheduled_catalog_collections_and_respect_channel(self):
        self.collection("new", ["MNT-A", "MNT-X"])
        self.collection("offers", ["MNT-B", "MNT-A"])
        self.collection("offers", ["MNT-C"], channels=["web"])
        self.collection("offers", ["PLM-A"], starts_at=(timezone.now() + timedelta(days=1)).isoformat())
        home = self.client.get("/", {"section": "new"})
        self.assertEqual([row["sku"] for row in home.context["products"]], ["MNT-A"])
        self.assertEqual([row["sku"] for row in self.items(section="offers", channel="mobile")["items"]],
                         ["MNT-A", "MNT-B"])
        self.assertEqual([row["sku"] for row in self.items(section="offers", channel="web")["items"]],
                         ["MNT-A", "MNT-B", "MNT-C"])

    def test_related_products_and_web_return_preserve_valid_catalog_query(self):
        self.collection("offers", ["MNT-A", "MNT-B", "MNT-H"])
        filters = {"q": "MNT", "category": "Манты", "section": "offers", "sort": "popular", "in_stock": "1", "language": "ky"}
        self.collection("offers", ["MNT-A", "MNT-B", "MNT-H"], language="ky")
        store = self.client.get("/", filters)
        self.assertEqual([row["sku"] for row in store.context["products"]], ["MNT-A", "MNT-B"])
        path = reverse("product_page", args=(self.a.pk,))
        suffix = "?" + urlencode({"from_catalog": "1"} | filters)
        self.assertIn(path + suffix, unescape(store.content.decode()))
        card = self.client.get(path + suffix)
        self.assertContains(card, "Окшош товарлар")
        self.assertContains(card, "MNT-B")
        self.assertContains(card, "MNT-C")
        self.assertNotContains(card, "MNT-H")
        back = urlsplit(card.context["catalog_url"])
        self.assertEqual((back.path, back.fragment, parse_qs(back.query)),
                         ("/", "catalog", {name: [value] for name, value in filters.items()}))
        self.assertEqual([row["sku"] for row in self.client.get(back.path + "?" + back.query).context["products"]],
                         ["MNT-A", "MNT-B"])
        detail = self.client.get(f"{self.endpoint}/{self.a.pk}", {"language": "ky"}).json()
        self.assertEqual([row["sku"] for row in detail["related_products"]], ["MNT-B", "MNT-C"])
