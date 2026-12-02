from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from commerce.models import Company, Order, Site, StaffProfile


class SalesRegistryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.manager = users.objects.create_user("sales-manager")
        cls.logist = users.objects.create_user("sales-logist")
        StaffProfile.objects.create(user=cls.manager, role="manager")
        StaffProfile.objects.create(user=cls.logist, role="logist")
        buyer = users.objects.create_user("sales-buyer")
        site = Site.objects.create(company=Company.objects.create(name="Учебный оптовик"), name="Север")
        cls.retail = Order.objects.create(user=buyer, address="Бишкек", total_minor=31500,
                                          idempotency_key="retail", status="accepted")
        cls.wholesale = Order.objects.create(user=buyer, site=site, address="Бишкек", total_minor=70000,
                                             idempotency_key="wholesale", status="cancelled")

    def test_manager_has_one_registry_with_channel_and_cancellation_filters(self):
        self.client.force_login(self.manager)
        orders = "/office/orders/"
        nav = self.client.get(reverse("office"))
        for path in (orders, orders + "?channel=b2c", orders + "?channel=b2b", orders + "?status=cancelled"):
            self.assertContains(nav, f'href="{path}"')
        for filters, shown, omitted in (
            ({}, (self.retail, self.wholesale), ()),
            ({"channel": "b2c"}, (self.retail,), (self.wholesale,)),
            ({"channel": "b2b"}, (self.wholesale,), (self.retail,)),
            ({"status": "cancelled"}, (self.wholesale,), (self.retail,)),
            ({"q": "Учебный оптовик"}, (self.wholesale,), (self.retail,)),
            ({"q": str(self.retail.pk)}, (self.retail,), (self.wholesale,)),
        ):
            with self.subTest(filters=filters):
                result = self.client.get(orders, filters)
                self.assertEqual(result.status_code, 200)
                for row in shown:
                    self.assertContains(result, reverse("sales_order", args=[row.pk]))
                for row in omitted:
                    self.assertNotContains(result, reverse("sales_order", args=[row.pk]))
        self.assertContains(self.client.get(orders, {"channel": "b2b"}),
                            'href="/office/orders/?channel=b2b" aria-current="page"')

    def test_registry_does_not_grant_access_to_logist(self):
        self.client.force_login(self.logist)
        self.assertEqual(self.client.get("/office/orders/", {"channel": "b2b"}).status_code, 403)
