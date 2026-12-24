from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.models import Audit, Company, Delivery, Membership, NotificationReceipt, Order, OrderLine, Product, Site
from commerce.sales import audit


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
        response = self.client.post(path, payload)
        [claim] = self.client.get("/api/v1/claims").json()["items"]
        self.assertEqual(claim["quantity"], 1)
        target = f'{path}?claim={claim["id"]}#claim-{claim["id"]}'
        self.assertRedirects(response, target)
        self.assertContains(self.client.get(target), "Повреждена коробка")
        self.assertRedirects(self.client.post(path, payload), target)
        self.assertEqual(len(self.client.get("/api/v1/claims").json()["items"]), 1)
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(target).status_code, 404)

    def test_partner_web_notifications_share_receipts_with_app_and_respect_selected_site(self):
        users = get_user_model()
        partner = users.objects.create_user("partner")
        colleague = users.objects.create_user("colleague")
        company = Company.objects.create(name="Оптовая компания")
        north = Site.objects.create(company=company, name="Север")
        south = Site.objects.create(company=company, name="Юг")
        Membership.objects.create(user=partner, site=north)
        Membership.objects.create(user=partner, site=south)
        Membership.objects.create(user=colleague, site=south)
        orders = [Order.objects.create(user=partner, site=site, status="exception", total_minor=10000,
                                       contact="+996555010000", address=site.name, payment_method="cash_on_delivery",
                                       idempotency_key=site.name, request_hash="hash") for site in (north, south)]
        audit(orders[0], None, "claim_reject", "reviewing", "rejected", "служебный комментарий")
        audit(orders[1], None, "claim_accept", "reviewing", "accepted")
        reject = orders[0].audit.get(action="claim_reject")
        accept = orders[1].audit.get(action="claim_accept")
        base = "/business/account/"
        north_url = f"{base}?site={north.pk}"
        south_url = f"{base}?site={south.pk}"
        api = "/api/v1/notifications"
        self.client.force_login(partner)
        page = self.client.get(north_url)
        self.assertContains(page, 'href="#partner-notifications"')
        self.assertContains(page, "Претензия отклонена")
        self.assertContains(page, f'href="{base}orders/{orders[0].pk}/"')
        self.assertContains(page, "Новое")
        self.assertNotContains(page, "Претензия одобрена")
        self.assertNotContains(page, "служебный комментарий")
        form = {"flow": "notification_read", "event_id": reject.pk}
        self.assertEqual(self.client.post(south_url, form).status_code, 404)
        self.assertFalse(NotificationReceipt.objects.filter(event=reject).exists())
        target = f"partner-notification-{reject.pk}"
        for _ in range(2):
            self.assertRedirects(self.client.post(north_url, form), f"{north_url}#{target}")
        self.assertContains(self.client.get(north_url), f'<li id="{target}" tabindex="-1"')
        self.assertEqual(NotificationReceipt.objects.filter(event=reject, user=partner).count(), 1)
        self.assertContains(self.client.get(north_url), "Прочитано")
        flags = {row["id"]: row["read"] for row in self.client.get(api).json()["items"]}
        self.assertEqual(flags, {reject.pk: True, accept.pk: False})
        self.assertEqual(self.client.post(f"{api}/{accept.pk}/read", {}, content_type="application/json").status_code, 200)
        self.assertContains(self.client.get(south_url), "Прочитано")
        self.client.force_login(colleague)
        self.assertContains(self.client.get(south_url), "Новое")
        self.assertNotContains(self.client.get(south_url), "Претензия отклонена")
        self.assertEqual(self.client.get(north_url).status_code, 404)
        self.assertEqual(self.client.post(south_url, form).status_code, 404)

    def test_partner_unread_notifications_paginate_and_mark_read_for_the_selected_site(self):
        partner = get_user_model().objects.create_user("partner-notices")
        site = Site.objects.create(company=Company.objects.create(name="Оптовик"), name="Точка")
        Membership.objects.create(user=partner, site=site)
        order = Order.objects.create(user=partner, site=site, total_minor=10000,
                                     contact="+996555010000", address=site.name, payment_method="cash_on_delivery",
                                     idempotency_key="notifications-order", request_hash="hash")
        oldest = audit(order, None, "claim_reject", "reviewing", "rejected")
        Audit.objects.bulk_create([Audit(order=order, action="claim_accept", current="accepted") for _ in range(30)])
        self.client.force_login(partner)
        base = f"/business/account/?site={site.pk}"
        unread = f"{base}&notification_status=unread"
        older = f"{unread}&notifications_page=2"
        escaped_older = older.replace("&", "&amp;")

        first = self.client.get(unread)
        self.assertContains(first, "Непрочитанных: 31")
        self.assertNotContains(first, "Претензия отклонена")
        self.assertContains(first, f'href="{escaped_older}#partner-notifications" rel="next"')
        second = self.client.get(older)
        self.assertContains(second, "Претензия отклонена")
        self.assertContains(second, f'action="{escaped_older}#partner-notifications"')
        marked = self.client.post(older, {"flow": "notification_read", "event_id": oldest.pk})
        self.assertRedirects(marked, older + "#partner-notifications")
        filtered = self.client.get(unread)
        self.assertContains(filtered, "Непрочитанных: 30")
        self.assertNotContains(filtered, "Претензия отклонена")
        all_page = f"{base}&notifications_page=2"
        self.assertRedirects(self.client.post(all_page, {"flow": "notification_read", "event_id": oldest.pk}),
                             f"{all_page}#partner-notification-{oldest.pk}")
        all_items = self.client.get(all_page)
        self.assertContains(all_items, "Претензия отклонена")
        self.assertContains(all_items, "Прочитано")
        self.assertTrue(NotificationReceipt.objects.filter(event=oldest, user=partner).exists())

