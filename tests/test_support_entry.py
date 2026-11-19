from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.models import Company, Delivery, Membership, Order, OrderLine, Product, Site


class PartnerSupportEntryTests(TestCase):
    def test_web_order_page_submits_a_claim_with_tenant_scope(self):
        users = get_user_model()
        owner = users.objects.create_user("partner")
        stranger = users.objects.create_user("stranger")
        site = Site.objects.create(company=Company.objects.create(name="Оптовик А"), name="Точка")
        other_site = Site.objects.create(company=Company.objects.create(name="Оптовик Б"), name="Точка")
        Membership.objects.create(user=owner, site=site)
        Membership.objects.create(user=stranger, site=other_site)
        product = Product.objects.create(external_id="1c-1", sku="S-1", name="Манты", category="Заморозка",
                                         unit="уп.", retail_price_minor=25000)
        order = Order.objects.create(user=owner, site=site, status="fulfilled", total_minor=25000,
                                     contact="+996555010000", address="Учебный адрес", payment_method="cash_on_delivery",
                                     idempotency_key="test-order", request_hash="hash")
        OrderLine.objects.create(order=order, product=product, sku=product.sku, name=product.name,
                                 unit=product.unit, unit_price_minor=25000, quantity=1, held=False)
        Delivery.objects.create(order=order, assignee=owner, status="delivered")
        path = f"/business/account/orders/{order.pk}/"
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.client.force_login(owner)
        self.assertContains(self.client.get(path), "Подать претензию")
        payload = {"flow":"claim","sku":"S-1","quantity":"1","reason":"Повреждена коробка","key":"claim-form"}
        self.assertRedirects(self.client.post(path, payload), path)
        self.assertContains(self.client.get(path), "Повреждена коробка")
        self.assertRedirects(self.client.post(path, payload), path)
        self.assertEqual(self.client.get("/api/v1/claims").json()["items"][0]["quantity"], 1)
        self.assertEqual(len(self.client.get("/api/v1/claims").json()["items"]), 1)
