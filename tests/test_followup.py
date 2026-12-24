from datetime import datetime, timedelta, timezone as utc_timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from commerce.models import Audit, Cancellation, Claim, ClaimComment, ClaimDecision, ClaimRepeatLink, Company, Delivery, DeliveryHandoff, DeliveryWindow, DeliveryZone, Membership, Order, OrderLine, Picking, Product, PublicSettings, Site, SitePrice, StaffProfile


API = "/api/v1"


@override_settings(BARKAD_1C_TOKEN="test-exchange-token")
class ExceptionFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.customer = users.objects.create_user("customer")
        cls.partner = users.objects.create_user("partner")
        cls.logist = users.objects.create_user("logist")
        cls.courier = users.objects.create_user("courier")
        cls.courier_two = users.objects.create_user("courier2")
        cls.expeditor = users.objects.create_user("expeditor")
        cls.warehouse = users.objects.create_user("warehouse")
        cls.manager = users.objects.create_user("manager")
        StaffProfile.objects.create(user=cls.manager, role="manager")
        for user, role in ((cls.logist, "logist"), (cls.courier, "courier"), (cls.courier_two, "courier"),
                           (cls.expeditor, "expediter"), (cls.warehouse, "warehouse")):
            StaffProfile.objects.create(user=user, role=role)
        cls.site = Site.objects.create(company=Company.objects.create(name="Demo company"), name="Demo shop")
        Membership.objects.create(user=cls.partner, site=cls.site)
        cls.product = Product.objects.create(
            external_id="1c-10", sku="S-10", name="Манты", category="Каталог", unit="уп.",
            retail_price_minor=15000, available=40, stock_version=5,
        )
        SitePrice.objects.create(site=cls.site, product=cls.product, amount_minor=14000, multiple=2)

    def post(self, path, data, client=None, **headers):
        return (client or self.client).post(API + path, data, content_type="application/json", **headers)

    def direct_order(self, *, partner=False, status="confirmed", key="test-id"):
        user = self.partner if partner else self.customer
        order = Order.objects.create(user=user, site=self.site if partner else None, status=status,
                                     contact="+996555010015", address="Test address", total_minor=56000,
                                     payment_method="cash_on_delivery", idempotency_key=key,
                                     request_hash="test-hash", exchange_status="acknowledged")
        OrderLine.objects.create(order=order, product=self.product, sku=self.product.sku, name=self.product.name,
                                 unit=self.product.unit, unit_price_minor=14000, quantity=4)
        return order

    def test_support_filters_claims_and_keeps_cancellations_visible(self):
        retail = self.direct_order()
        partner_open = self.direct_order(partner=True, key="partner-open")
        partner_closed = self.direct_order(partner=True, key="partner-closed")
        for order, state, reason in ((retail, "open", "Retail claim"),
                                     (partner_open, "open", "Partner claim to review"),
                                     (partner_closed, "accepted", "Closed partner claim")):
            Claim.objects.create(line=order.lines.get(), user=order.user, quantity=1,
                                 reason=reason, status=state, idempotency_key=reason)
        Cancellation.objects.create(order=retail, user=retail.user, reason="Retail cancellation",
                                    idempotency_key="retail-cancel")
        url = reverse("support_office")
        self.client.force_login(self.manager)
        page = self.client.get(url, {"claim_q": "Demo company", "claim_status": "open"})
        self.assertContains(page, "Partner claim to review")
        self.assertNotContains(page, "Closed partner claim")
        self.assertNotContains(page, "Retail claim")
        self.assertContains(page, "Retail cancellation")
        page = self.client.get(url, {"claim_q": str(retail.pk)})
        self.assertContains(page, "Retail claim")
        self.assertNotContains(page, "Partner claim to review")

    def test_support_lists_older_claims_and_preserves_filters_after_decision(self):
        order = self.direct_order()
        line = order.lines.get()
        older = Claim.objects.create(line=line, user=order.user, quantity=1, reason="Oldest S-10 claim",
                                     idempotency_key="oldest-claim")
        Claim.objects.bulk_create([
            Claim(line=line, user=order.user, quantity=1, reason="Newer claim", idempotency_key=f"newer-{index}")
            for index in range(60)
        ])
        Claim.objects.filter(pk=older.pk).update(created_at=older.created_at - timedelta(days=1))
        self.client.force_login(self.manager)
        url = reverse("support_office")
        query = "claim_q=S-10&claim_status=open"
        first = self.client.get(f"{url}?{query}")
        self.assertNotContains(first, older.reason)
        self.assertContains(first, f'?{query.replace("&", "&amp;")}&amp;claims_page=2#support-claims')
        second_url = f"{url}?{query}&claims_page=2"
        second = self.client.get(second_url)
        self.assertContains(second, older.reason)
        decision = {"flow": "claim", "id": older.pk, "version": 1, "action": "review",
                    "reason": "Checked by manager"}
        self.assertRedirects(self.client.post(second_url, decision), f"{second_url}#support-claims")
        older.refresh_from_db()
        self.assertEqual(older.status, "reviewing")
        self.assertNotContains(self.client.get(second_url), older.reason)

    def test_support_claim_deadlines_use_bishkek_date_for_active_scoped_claims(self):
        partner = self.direct_order(partner=True)
        scoped_out = self.direct_order(partner=True, key="other-company")
        other_manager = get_user_model().objects.create_user("deadline-manager")
        StaffProfile.objects.create(user=other_manager, role="manager")
        scoped_out.site = Site.objects.create(
            name="Other site", company=Company.objects.create(name="Other deadline company", manager=other_manager),
        )
        scoped_out.save(update_fields=["site"])
        self.client.force_login(self.manager)
        path = reverse("support_office")
        now = datetime(2026, 12, 6, 19, tzinfo=utc_timezone.utc)
        today = datetime(2026, 12, 7).date()

        def claim(order, reason, *, owner=None, due=None, state="open"):
            return Claim.objects.create(line=order.lines.get(), user=order.user, quantity=1, reason=reason,
                                        idempotency_key=reason, assigned_to=owner, due_on=due, status=state)

        late = claim(partner, "My overdue", owner=self.manager, due=today - timedelta(days=1))
        current = claim(partner, "My deadline today", owner=self.manager, due=today, state="reviewing")
        upcoming = claim(partner, "Future claim", owner=self.manager, due=today + timedelta(days=1))
        unassigned = claim(partner, "Queue without deadline")
        theirs = claim(partner, "Another manager overdue", owner=other_manager, due=late.due_on)
        closed = claim(partner, "Closed old deadline", owner=self.manager, due=late.due_on, state="accepted")
        claim(scoped_out, "Out of scope overdue", owner=other_manager, due=late.due_on)

        cases = [({"claim_assignee": "mine", "claim_due": "overdue"}, {late.pk}),
                 ({"claim_due": "today"}, {current.pk}),
                 ({"claim_assignee": "unassigned", "claim_due": "unset"}, {unassigned.pk}),
                 ({"claim_due": "overdue"}, {late.pk, theirs.pk}),
                 ({"claim_due": "invalid", "claim_assignee": "invalid"},
                  {late.pk, current.pk, upcoming.pk, unassigned.pk, theirs.pk, closed.pk})]
        with patch("django.utils.timezone.now", return_value=now), timezone.override("UTC"):
            for params, expected in cases:
                with self.subTest(params=params):
                    page = self.client.get(path, params)
                    self.assertEqual({row.pk for row in page.context["claims"]}, expected)
            page = self.client.get(path, {"claim_assignee": "mine", "claim_due": "overdue"})
            self.assertContains(page, '<option value="overdue" selected>Просроченные</option>', html=True)
            self.assertContains(page, '<option value="mine" selected>Мои</option>', html=True)
            self.assertContains(page, "Срок просрочен")
            self.assertContains(self.client.get(path, {"claim_due": "today"}), "Срок сегодня")
            self.assertNotContains(self.client.get(path, {"claim_status": "accepted"}), "Срок просрочен")

    def test_support_deadline_filters_apply_before_paging_and_survive_assignment(self):
        order = self.direct_order()
        line = order.lines.get()
        yesterday = timezone.localdate() - timedelta(days=1)
        older = Claim.objects.create(line=line, user=order.user, quantity=1, reason="Oldest overdue claim",
                                     idempotency_key="deadline-oldest", assigned_to=self.manager, due_on=yesterday)
        Claim.objects.filter(pk=older.pk).update(created_at=older.created_at - timedelta(days=1))
        Claim.objects.bulk_create([
            Claim(line=line, user=order.user, quantity=1, reason="Other deadline", idempotency_key=f"deadline-{index}",
                  assigned_to=self.manager, due_on=yesterday if index < 60 else None)
            for index in range(120)
        ])
        self.client.force_login(self.manager)
        path = reverse("support_office")
        query = "claim_q=S-10&claim_status=open&claim_assignee=mine&claim_due=overdue&cancel_q=example"
        page = self.client.get(f"{path}?{query}")
        self.assertEqual(page.context["claims"].paginator.count, 61)
        self.assertNotContains(page, older.reason)
        self.assertContains(page, f'?{query.replace("&", "&amp;")}&amp;claims_page=2#support-claims')
        second_url = f"{path}?{query}&claims_page=2"
        page = self.client.get(second_url)
        self.assertContains(page, older.reason)
        self.assertContains(page, '<input type="hidden" name="claim_due" value="overdue">', html=True)
        self.assertContains(page, 'href="/office/support/?cancel_q=example#support-claims"')
        self.assertRedirects(self.client.post(second_url, {
            "flow": "claim_assignment", "id": older.pk, "version": 1, "assignee_id": self.manager.pk,
            "due_on": (timezone.localdate() + timedelta(days=1)).isoformat(), "note": "Deadline extended",
        }), f"{second_url}#support-claims")
        page = self.client.get(second_url)
        self.assertEqual(page.context["claims"].paginator.count, 60)
        self.assertNotContains(page, older.reason)

    def test_support_filters_cancellations_without_hiding_claims(self):
        retail = self.direct_order()
        partner = self.direct_order(partner=True, key="partner-cancel")
        for order, state, reason in ((retail, "pending_review", "Retail cancellation"),
                                     (partner, "external_pending", "Partner reconciliation"),
                                     (partner, "rejected", "Partner rejected cancellation")):
            Cancellation.objects.create(order=order, user=order.user, reason=reason, status=state,
                                        idempotency_key=reason)
        Claim.objects.create(line=retail.lines.get(), user=retail.user, quantity=1,
                             reason="Separate claim", idempotency_key="separate-claim")
        self.client.force_login(self.manager)
        url = reverse("support_office")
        response = self.client.get(url, {"cancel_q": "Demo company", "cancel_status": "external_pending"})
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("Partner reconciliation", html)
        self.assertNotIn("Partner rejected cancellation", html)
        self.assertNotIn("Retail cancellation", html)
        self.assertIn("Separate claim", html)
        response = self.client.get(url, {"cancel_q": str(retail.pk)})
        self.assertContains(response, "Retail cancellation")
        self.assertNotIn("Partner reconciliation", response.content.decode())

    def test_support_pages_cancellations_and_retains_both_lists_after_decision(self):
        order = self.direct_order(partner=True)
        older = Cancellation.objects.create(order=order, user=order.user, reason="Older cancellation",
                                            idempotency_key="older-cancel")
        Cancellation.objects.filter(pk=older.pk).update(created_at=timezone.now() - timedelta(days=1))
        for index in range(60):
            order = self.direct_order(partner=True, key=f"order-{index}")
            Cancellation.objects.create(order=order, user=order.user, reason="Newer cancellation",
                                        idempotency_key=f"cancel-{index}")
        self.client.force_login(self.manager)
        url = reverse("support_office")
        filters = "claim_q=S-10&cancel_q=Demo+shop&cancel_status=pending_review"
        first = self.client.get(f"{url}?{filters}")
        self.assertNotIn(older.reason, first.content.decode())
        params = f"{filters}&cancellations_page=2"
        self.assertIn(f'?{params.replace("&", "&amp;")}#support-cancellations', first.content.decode())
        second = f"{url}?{params}"
        self.assertContains(self.client.get(second), older.reason)
        decision = {"flow": "cancellation", "id": older.pk, "version": 1, "action": "reject",
                    "reason": "Checked by manager"}
        self.assertRedirects(self.client.post(second, decision), f"{second}#support-cancellations")
        older.refresh_from_db()
        self.assertEqual(older.status, "rejected")
        self.assertNotIn(older.reason, self.client.get(second).content.decode())

    def test_b2b_quote_uses_its_own_price_and_multiple(self):
        self.client.force_login(self.partner)
        params = {"site_id": str(self.site.pk)}
        result = self.client.get(API + "/catalog/products", params).json()["items"]
        self.assertEqual(result[0]["unit_price_minor"], 14000)
        self.assertEqual(result[0]["multiple"], 2)
        body = {**params, "lines": [{"sku": self.product.sku, "quantity": 3}]}
        self.assertEqual(self.post("/cart/quote", body).json()["code"], "invalid_multiple")
        body["lines"][0]["quantity"] = 4
        self.assertEqual(self.post("/cart/quote", body).json()["total_minor"], 56000)

    def test_partner_claim_feed_filters_by_site_before_pagination(self):
        second_site = Site.objects.create(company=self.site.company, name="Second shop")
        Membership.objects.create(user=self.partner, site=second_site)
        private_site = Site.objects.create(company=self.site.company, name="Private shop")
        claims = []
        created_at = timezone.now()
        for index, site in enumerate((self.site, self.site, second_site, private_site)):
            order = self.direct_order(partner=True, key=f"feed-order-{index}")
            Order.objects.filter(pk=order.pk).update(site=site)
            claims.append(Claim.objects.create(
                line=order.lines.get(), user=self.partner, quantity=1, reason=f"Claim {index}",
                status="accepted" if index != 1 else "open", idempotency_key=f"feed-claim-{index}",
            ))
            Claim.objects.filter(pk=claims[-1].pk).update(created_at=created_at + timedelta(seconds=index))
        self.client.force_login(self.partner)
        url = API + "/claims"
        params = {"site_id": str(self.site.pk), "limit": 1}
        first = self.client.get(url, params).json()
        self.assertEqual([row["id"] for row in first["items"]], [str(claims[1].pk)])
        self.assertEqual(first["next_offset"], 1)
        second = self.client.get(url, params | {"offset": first["next_offset"]}).json()
        self.assertEqual([row["id"] for row in second["items"]], [str(claims[0].pk)])
        self.assertIsNone(second["next_offset"])
        self.assertEqual(self.client.get(url, {"site_id": str(private_site.pk)}).json()["items"], [])
        self.assertEqual(self.client.get(url, {"site_id": "invalid"}).status_code, 400)
        self.assertEqual(len(self.client.get(url).json()["items"]), 3)
        filtered = self.client.get(url, params | {"status": "accepted"})
        self.assertEqual(filtered.status_code, 200)
        page = filtered.json()
        self.assertEqual([row["id"] for row in page["items"]], [str(claims[0].pk)])
        self.assertEqual(page["items"][0]["name"], "Манты")
        self.assertIsNone(page["next_offset"])
        self.assertEqual(self.client.get(url, {"status": "unknown"}).status_code, 400)
        hidden = self.client.get(url, {"site_id": str(private_site.pk), "status": "accepted"})
        self.assertEqual(hidden.json()["items"], [])

    def seed_partner_claims(self, order, count):
        line = order.lines.get()
        first = Claim.objects.create(line=line, user=self.partner, quantity=1, reason="Ранняя претензия",
                                     status="rejected", idempotency_key="earliest-claim")
        Claim.objects.filter(pk=first.pk).update(created_at=timezone.now() - timedelta(days=1))
        Claim.objects.bulk_create([
            Claim(line=line, user=self.partner, quantity=1, reason="Недавняя претензия",
                  idempotency_key=f"recent-claim-{index}")
            for index in range(count - 1)
        ])
        return first

    def test_partner_order_summary_shows_som_and_keeps_selected_outlet_actions(self):
        order = self.direct_order(partner=True)
        self.client.force_login(self.partner)
        path = reverse("partner_order", args=[order.pk])
        response = self.client.get(path, {"orders_page": "2", "order_status": "confirmed"})
        self.assertContains(response, '<h2 id="partner-order-items-title">Состав заказа</h2>', html=True)
        self.assertContains(response, '<h2 id="partner-order-summary-title">Сводка заказа</h2>', html=True)
        self.assertContains(response, '<dt>Адрес доставки</dt><dd>Test address</dd>', html=True)
        self.assertContains(response, '<dt>Итого по заказу</dt><dd><strong>560,00 сом</strong></dd>', html=True)
        self.assertNotContains(response, "56000 тыйын")
        cabinet = reverse("partner_cabinet")
        self.assertContains(response, f'href="{cabinet}?site={self.site.pk}&amp;order_status=confirmed&amp;orders_page=2#partner-orders"')
        self.assertContains(response, f'href="{cabinet}?site={self.site.pk}&amp;repeat={order.pk}#basket-title"')
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(path).status_code, 403)

    def test_partner_claim_pages_preserve_site_and_catalog_query(self):
        order = self.direct_order(partner=True)
        first = self.seed_partner_claims(order, 31)
        second_site = Site.objects.create(company=self.site.company, name="Second shop")
        Membership.objects.create(user=self.partner, site=second_site)
        other_order = self.direct_order(partner=True, key="other-site")
        Order.objects.filter(pk=other_order.pk).update(site=second_site)
        Claim.objects.create(line=other_order.lines.get(), user=self.partner, quantity=1,
                             reason="Претензия другой точки", idempotency_key="other-site-claim")
        self.client.force_login(self.partner)
        cabinet = reverse("partner_cabinet")
        params = {"site": str(self.site.pk), "q": "S-10"}
        page = self.client.get(cabinet, params)
        self.assertNotContains(page, first.reason)
        self.assertEqual(page.context["site"].pk, self.site.pk)
        self.assertTrue(f'?site={self.site.pk}&amp;q=S-10&amp;claims_page=2#partner-claims' in page.content.decode(),
                        "Missing site-scoped link to the next claims page")
        older = self.client.get(cabinet, params | {"claims_page": 2})
        order_url = reverse("partner_order", args=[order.pk])
        self.assertContains(older,
                            f'{order_url}?q=S-10&amp;claims_page=2&amp;claim={first.pk}#claim-{first.pk}')
        self.assertNotContains(older, "Претензия другой точки")
        self.assertNotContains(older, "Недавняя претензия")
        self.assertIn(f'?site={self.site.pk}&amp;q=S-10&amp;claims_page=1#partner-claims', older.content.decode())

    def test_partner_claim_status_filter_preserves_list_on_order_return(self):
        order = self.direct_order(partner=True)
        first = self.seed_partner_claims(order, 32)
        self.client.force_login(self.partner)
        cabinet = reverse("partner_cabinet")
        filters = {"site": str(self.site.pk), "q": "S-10", "order_q": "S-10"}

        page = self.client.get(cabinet, filters | {"claim_status": "rejected"})
        self.assertContains(page, 'name="claim_status"')
        self.assertContains(page, '<option value="rejected" selected>Отклонена</option>', html=True)
        self.assertContains(page, first.reason)
        self.assertNotContains(page, "Недавняя претензия")
        self.assertContains(page, f'href="?site={self.site.pk}&amp;q=S-10&amp;order_q=S-10#partner-claims"')
        claim_context = "q=S-10&amp;order_q=S-10&amp;claim_status=rejected&amp;claims_page=1"
        order_url = reverse("partner_order", args=[order.pk])
        self.assertContains(page, f'{order_url}?{claim_context}&amp;claim={first.pk}#claim-{first.pk}')
        detail = self.client.get(order_url, {"q": "S-10", "order_q": "S-10", "claim_status": "rejected",
                                             "claims_page": 1, "claim": first.pk})
        self.assertContains(detail, f'href="{cabinet}?site={self.site.pk}&amp;{claim_context}#partner-claims"')

        open_page = self.client.get(cabinet, filters | {"claim_status": "open"})
        self.assertContains(open_page, "Недавняя претензия", count=30)
        self.assertContains(open_page, "Показано 1–30 из 31")
        later = self.client.get(cabinet, filters | {"claim_status": "open", "claims_page": 2})
        self.assertContains(later, "Показано 31–31 из 31")
        self.assertContains(later, "Недавняя претензия", count=1)
        self.assertContains(page, '<span class="retail-state" data-state="rejected">Отклонена</span>', html=True)
        self.assertContains(page, f'datetime="{timezone.localtime(Claim.objects.get(pk=first.pk).created_at).isoformat()}"')
        self.assertContains(open_page,
                            f'?site={self.site.pk}&amp;q=S-10&amp;order_q=S-10&amp;claim_status=open&amp;claims_page=2#partner-claims')
        empty = self.client.get(cabinet, filters | {"claim_status": "accepted"})
        self.assertContains(empty, "Претензий с этим статусом нет.")
        invalid = self.client.get(cabinet, filters | {"claim_status": "invalid"})
        self.assertContains(invalid, "Недавняя претензия", count=30)
        self.assertNotContains(invalid, "claim_status=invalid")

    def test_partner_deep_link_loads_old_claim_history_for_this_order_only(self):
        order = self.direct_order(partner=True)
        first = self.seed_partner_claims(order, 61)
        ClaimDecision.objects.create(claim=first, actor=self.manager, state="rejected",
                                     reason="Решение по ранней претензии")
        self.client.force_login(self.partner)
        order_url = reverse("partner_order", args=[order.pk])
        self.assertNotContains(self.client.get(order_url), first.reason)
        focused = self.client.get(order_url, {"claim": first.pk})
        self.assertTrue(f'<li id="claim-{first.pk}"' in focused.content.decode(),
                        "The order omitted the earlier claim selected by the deep link")
        self.assertContains(focused, "Решение по ранней претензии")
        self.assertContains(focused, '<details open>', count=1)
        self.assertNotContains(focused, self.manager.username)
        other_order_url = reverse("partner_order", args=[self.direct_order(partner=True, key="other").pk])
        self.assertNotContains(self.client.get(other_order_url, {"claim": first.pk}), first.reason)
        self.assertEqual(self.client.get(order_url, {"claim": "invalid"}).status_code, 200)

    def test_partner_claim_links_use_published_contacts_and_reference_only_the_claim(self):
        order = self.direct_order(partner=True)
        claim = self.seed_partner_claims(order, 1)
        settings = PublicSettings.objects.create(values={
            "display_name": "Barkad", "support_phone": "+996555010024",
            "support_email": "claims+partner@example.com",
        })
        self.client.force_login(self.partner)
        path = reverse("partner_order", args=[order.pk])
        response = self.client.get(path)
        self.assertContains(response, '<a href="tel:+996555010024">Позвонить в поддержку</a>', html=True)
        self.assertContains(response, f'href="mailto:claims%2Bpartner@example.com?subject=BARKAD%20claim%20{claim.pk}"')
        details_path = f"{API}/orders/{order.pk}"
        expected = {"phone": "+996555010024", "email": "claims+partner@example.com"}
        self.assertEqual(self.client.get(details_path).json()["claim_support"], expected)

        settings.values["support_phone"] = ""
        settings.values["support_email"] = ""
        settings.save(update_fields=["values"])
        response = self.client.get(path)
        self.assertNotContains(response, "Позвонить в поддержку")
        self.assertNotContains(response, "Написать в поддержку")

        retail = self.direct_order(key="retail-no-claim-contact")
        self.client.force_login(self.customer)
        self.assertNotIn("claim_support", self.client.get(f"{API}/orders/{retail.pk}").json())

    def test_partner_claim_uses_only_the_assigned_active_managers_published_contact(self):
        order = self.direct_order(partner=True)
        self.seed_partner_claims(order, 1)
        PublicSettings.objects.create(values={"support_phone": "+996555010024"})
        admin = get_user_model().objects.create_superuser("contact-admin")
        self.manager.email = "private@example.com"
        self.manager.save(update_fields=["email"])
        company = self.site.company
        company.manager = self.manager
        company.save(update_fields=["manager"])
        settings_path = reverse("staff_history", args=[self.manager.pk])
        claim_path = reverse("partner_order", args=[order.pk])
        details_path = f"{API}/orders/{order.pk}"
        change = {"version": 1, "client_phone": "+996 (555) 010-020",
                  "client_email": "work@example.com", "reason": "Линия оптовых клиентов"}

        self.client.force_login(self.partner)
        self.assertEqual(self.client.post(settings_path, change).status_code, 403)
        self.assertNotContains(self.client.get(claim_path), "private@example.com")
        self.assertContains(self.client.get(claim_path), "Позвонить в поддержку")

        self.client.force_login(admin)
        self.assertContains(self.client.get(settings_path), "Рабочий телефон для партнёров")
        self.assertEqual(self.client.post(settings_path, change | {"client_email": "invalid"}).status_code, 400)
        self.assertRedirects(self.client.post(settings_path, change), settings_path)
        self.assertContains(self.client.get(settings_path), "Рабочие контакты изменены")
        self.assertEqual(self.client.post(settings_path, change).status_code, 409)

        self.client.force_login(self.partner)
        self.assertEqual(self.client.get(details_path).json()["claim_support"], {
            "phone": "+996555010020", "email": "work@example.com", "recipient": "manager",
        })
        self.assertContains(self.client.get(claim_path), "Написать менеджеру")
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(details_path).status_code, 404)

        self.manager.is_active = False
        self.manager.save(update_fields=["is_active"])
        self.client.force_login(self.partner)
        self.assertEqual(self.client.get(details_path).json()["claim_support"], {
            "phone": "+996555010024", "email": "",
        })

    def test_partner_claim_submission_opens_the_same_claim_on_retry_and_keeps_order_filters(self):
        order = self.direct_order(partner=True, status="fulfilled")
        Delivery.objects.create(order=order, assignee=self.expeditor, status="delivered")
        self.client.force_login(self.partner)
        filters = {"order_q": self.product.sku, "orders_page": 2}
        path = reverse("partner_order", args=[order.pk], query=filters)
        data = {"flow": "claim", "key": "web-claim-confirmation", "sku": self.product.sku,
                "quantity": "1", "reason": "Повреждение при доставке"}
        result = self.client.post(path, data)
        claim = Claim.objects.get(user=self.partner, idempotency_key=data["key"])
        target = reverse("partner_order", args=[order.pk], query=filters | {"claim": str(claim.pk)},
                         fragment=f"claim-{claim.pk}")
        self.assertRedirects(result, target)
        self.assertRedirects(self.client.post(path, data), target)
        self.assertEqual(Claim.objects.filter(line__order=order).count(), 1)
        page = self.client.get(target)
        self.assertContains(page, f'<li id="claim-{claim.pk}" tabindex="-1">')
        self.assertContains(page, data["reason"])
        self.assertContains(page, f'site={self.site.pk}&amp;order_q={self.product.sku}&amp;orders_page=2#partner-orders')

    def test_b2b_claim_discussion_is_shared_and_scoped_to_its_participants(self):
        order = self.direct_order(partner=True)
        claim = self.seed_partner_claims(order, 1)
        company = self.site.company
        company.manager = self.manager
        company.save(update_fields=["manager"])
        users = get_user_model()
        colleague = users.objects.create_user("colleague")
        Membership.objects.create(user=colleague, site=self.site)
        unrelated_manager = users.objects.create_user("other-manager")
        StaffProfile.objects.create(user=unrelated_manager, role="manager")
        order_page = reverse("partner_order", args=[order.pk])
        thread = f"/business/claims/{claim.pk}/discussion/"
        api = f"/claims/{claim.pk}/comments"
        self.client.force_login(self.partner)
        self.assertContains(self.client.get(order_page), f'href="{thread}"')
        data = {"body": "Упаковка повреждена при приёмке"}
        key = {"HTTP_IDEMPOTENCY_KEY": "reply-claim-01"}
        self.assertEqual(self.post(api, data, **key).status_code, 201)
        self.assertEqual(self.post(api, data, **key).status_code, 200)
        self.assertEqual(self.post(api, {"body": "Другой текст"}, **key).status_code, 409)

        self.client.force_login(self.manager)
        self.assertContains(self.client.get(reverse("support_office")), f'href="{thread}"')
        self.assertContains(self.client.get(thread), data["body"])
        self.assertRedirects(self.client.post(thread, {"body": "Спасибо, проверим поставку", "key": "manager-reply"}), thread)

        self.client.force_login(self.partner)
        discussion = self.client.get(API + api).json()
        summary = discussion["claim"]
        self.assertEqual((summary["id"], summary["order_id"], summary["name"], summary["reason"]),
                         (str(claim.pk), str(order.pk), claim.line.name, claim.reason))
        self.assertEqual([(row["author"], row["body"]) for row in discussion["items"]], [
            ("manager", "Спасибо, проверим поставку"), ("partner", data["body"]),
        ])
        self.assertTrue(all(set(row) == {"id", "author", "body", "created_at"} for row in discussion["items"]))
        for outsider in (colleague, self.customer, unrelated_manager):
            self.client.force_login(outsider)
            self.assertEqual(self.client.get(API + api).status_code, 404)
            self.assertEqual(self.post(api, data, **key).status_code, 404)
            self.assertEqual(self.client.get(thread).status_code, 404)

    def test_b2b_claim_discussion_has_history_navigation_and_accessible_comment_errors(self):
        order = self.direct_order(partner=True)
        claim = self.seed_partner_claims(order, 1)
        first_comment = ClaimComment.objects.create(
            claim=claim, actor=self.partner, author="partner",
            body="Первый комментарий <уточнение>", idempotency_key="first",
        )
        ClaimComment.objects.filter(pk=first_comment.pk).update(created_at=timezone.now() - timedelta(days=1))
        ClaimComment.objects.bulk_create([
            ClaimComment(claim=claim, actor=self.partner, author="partner", body="Поздний комментарий",
                         idempotency_key=f"comment-{index}") for index in range(30)
        ])
        self.client.force_login(self.partner)
        path = reverse("claim_discussion", args=[claim.pk])
        first = self.client.get(path)
        self.assertContains(first, f"Заказ № {order.pk}")
        back = reverse("partner_order", args=[order.pk], query={"claim": claim.pk}, fragment=f"claim-{claim.pk}")
        self.assertContains(first, f'<a href="{back}">Вернуться к претензии</a>', html=True)
        self.assertContains(first, "Всего комментариев: 31")
        self.assertContains(first, 'href="?page=2#claim-comments" rel="next"')
        self.assertNotContains(first, "Первый комментарий")
        older = self.client.get(path, {"page": "2"})
        self.assertContains(older, "Первый комментарий &lt;уточнение&gt;")
        self.assertContains(older, 'href="?page=1#claim-comments" rel="prev"')
        self.assertNotContains(older, "Поздний комментарий")
        invalid = self.client.post(path, {"body": " ", "key": "blank-comment"})
        self.assertContains(invalid, 'id="claim-comment-error"', status_code=400)
        self.assertContains(invalid, 'aria-invalid="true"', status_code=400)
        self.assertContains(invalid, 'aria-describedby="claim-comment-help claim-comment-error"', status_code=400)
        self.assertEqual(claim.comments.count(), 31)

    def test_b2b_claim_comment_notices_are_private_and_shared_between_channels(self):
        order = self.direct_order(partner=True)
        claim = self.seed_partner_claims(order, 1)
        company = self.site.company
        company.manager = self.manager
        company.save(update_fields=["manager"])
        author = get_user_model().objects.create_user("claim-author")
        membership = Membership.objects.create(user=author, site=self.site)
        claim.user = author
        claim.save(update_fields=["user"])
        thread = reverse("claim_discussion", args=[claim.pk])
        support = reverse("support_office")
        cabinet = reverse("partner_cabinet")
        api = f"/claims/{claim.pk}/comments"
        secret = "Детали только для участников обсуждения"
        label = "Новый комментарий к претензии"

        def notices():
            return [row for row in self.client.get(API + "/notifications").json()["items"]
                    if row["event"] == "claim_comment"]

        self.client.force_login(author)
        for status in (201, 200):
            self.assertEqual(self.post(api, {"body": secret}, HTTP_IDEMPOTENCY_KEY="partner-notice").status_code, status)
        self.assertEqual(notices(), [])
        self.client.force_login(self.manager)
        page = self.client.get(support)
        self.assertContains(page, label, count=1)
        self.assertNotContains(page, secret)
        [manager_notice] = notices()
        self.assertEqual(manager_notice["destination"], "claim_discussion")
        self.assertEqual(manager_notice["claim_id"], str(claim.pk))
        self.assertRedirects(self.client.post(support, {
            "flow": "claim_notification_read", "event_id": manager_notice["id"],
        }), support)
        self.assertTrue(notices()[0]["read"])
        self.assertNotContains(self.client.get(support), label)
        self.assertRedirects(self.client.post(thread, {"body": secret, "key": "manager-notice"}), thread)
        self.assertEqual(len(notices()), 1)

        self.client.force_login(self.partner)
        self.assertEqual(notices(), [])
        self.assertNotContains(self.client.get(cabinet), label)
        self.client.force_login(author)
        [notice] = notices()
        self.assertEqual((notice["order_id"], notice["claim_id"], notice["destination"], notice["read"]),
                         (str(order.pk), str(claim.pk), "claim_discussion", False))
        self.assertNotIn(secret, str(notice))
        page = self.client.get(cabinet)
        self.assertContains(page, f'<a id="partner-notice-title-{notice["id"]}" href="{thread}">{label}</a>', html=True)
        self.assertNotContains(page, secret)
        read_path = f'/notifications/{notice["id"]}/read'
        self.assertEqual(self.post(read_path, {}).status_code, 200)
        self.assertContains(self.client.get(cabinet), "Прочитано")
        membership.active = False
        membership.save(update_fields=["active"])
        self.assertEqual(notices(), [])
        self.assertEqual(self.post(read_path, {}).status_code, 404)

    def test_support_assigns_claim_deadline_and_keeps_internal_history(self):
        order = self.direct_order(partner=True)
        claim = self.seed_partner_claims(order, 1)
        claim.status = "open"
        claim.save(update_fields=["status"])
        users = get_user_model()
        second = users.objects.create_user("second-manager")
        inactive = users.objects.create_user("inactive-manager", is_active=False)
        for manager in (second, inactive):
            StaffProfile.objects.create(user=manager, role="manager")
        support = reverse("support_office")
        decision = f"/claims/{claim.pk}/decision"
        deadline = (timezone.localdate() + timedelta(days=3)).isoformat()
        internal = "Первая проверка по внутреннему регламенту"
        assignment = {"flow": "claim_assignment", "id": claim.pk, "version": 1,
                      "assignee_id": second.pk, "due_on": deadline, "note": internal}
        self.client.force_login(self.manager)
        page = self.client.get(support)
        self.assertContains(page, "Назначить ответственного")
        self.assertNotContains(page, inactive.username)
        self.assertEqual(self.client.post(support, assignment | {"assignee_id": inactive.pk}).status_code, 400)
        self.assertEqual(self.client.post(support, assignment | {"due_on": "2026-02-30"}).status_code, 400)
        self.assertRedirects(self.client.post(support, assignment), support)
        self.assertEqual(self.client.post(support, assignment).status_code, 409)
        page = self.client.get(support)
        self.assertContains(page, "История назначения")
        self.assertContains(page, second.username)
        self.assertContains(page, internal, count=1)
        self.assertContains(page, deadline)
        data = {"version": 2, "action": "review", "reason": "Проверяем товар"}
        self.assertEqual(self.post(decision, data).status_code, 403)

        self.client.force_login(self.partner)
        self.assertEqual(self.client.post(support, assignment | {"version": 2}).status_code, 403)
        self.assertNotContains(self.client.get(reverse("partner_order", args=[order.pk])), internal)
        result = self.post(f"/claims/{claim.pk}/comments", {"body": "Уточнение по товару"},
                           HTTP_IDEMPOTENCY_KEY="notify-claim-assignee")
        self.assertEqual(result.status_code, 201)
        self.client.force_login(second)
        page = self.client.get(support)
        self.assertContains(page, "Новый комментарий к претензии", count=1)
        response = self.post(decision, data)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["history"][0]["reason"], data["reason"])
        self.assertNotIn(internal, str(response.json()))
        self.assertRedirects(self.client.post(support, assignment | {
            "version": 3, "assignee_id": self.manager.pk, "note": "Передача по смене",
        }), support)
        self.assertContains(self.client.get(support), "Передача по смене")
        self.assertContains(self.client.get(support), internal, count=1)

    def test_support_assignment_respects_company_manager_scope(self):
        order = self.direct_order(partner=True)
        claim = self.seed_partner_claims(order, 1)
        claim.status = "open"
        claim.save(update_fields=["status"])
        company = self.site.company
        company.manager = self.manager
        company.save(update_fields=["manager"])
        outsider = get_user_model().objects.create_user("outside-manager")
        StaffProfile.objects.create(user=outsider, role="manager")
        support = reverse("support_office")
        assignment = {"flow": "claim_assignment", "id": claim.pk, "version": 1, "note": "Назначение",
                      "due_on": (timezone.localdate() + timedelta(days=1)).isoformat(), "assignee_id": outsider.pk}
        self.client.force_login(self.manager)
        self.assertNotContains(self.client.get(support), f'value="{outsider.pk}">{outsider.username}')
        self.assertEqual(self.client.post(support, assignment).status_code, 400)
        assignment["assignee_id"] = self.manager.pk
        self.client.force_login(outsider)
        self.assertEqual(self.client.post(support, assignment).status_code, 404)
        self.client.force_login(self.manager)
        self.assertRedirects(self.client.post(support, assignment), support)

    def test_support_links_repeat_claim_to_earlier_claim_without_changing_resolution(self):
        order = self.direct_order(partner=True)
        first = self.seed_partner_claims(order, 1)
        repeat = Claim.objects.create(line=first.line, user=first.user, quantity=2, reason="Уточнение недовеса",
                                      idempotency_key="repeat-claim")
        support = reverse("support_office")
        focused_url = f"{support}?claim_q={repeat.pk}"
        original_url = f"{support}?claim_q={first.pk}#claim-{first.pk}"
        fields = {"flow": "claim_link_original", "id": repeat.pk, "version": 1,
                  "original_id": first.pk, "note": "Уточнение по исходной поставке"}
        self.client.force_login(self.manager)
        page = self.client.get(focused_url)
        self.assertEqual([row.pk for row in page.context["claims"]], [repeat.pk])
        self.assertContains(page, "Связать с исходной претензией")
        self.assertContains(page, f'<option value="{first.pk}">')
        self.assertNotContains(page, f'<option value="{repeat.pk}">')
        self.assertRedirects(self.client.post(focused_url, fields), f"{focused_url}#support-claims")
        self.assertEqual(self.client.post(focused_url, fields).status_code, 409)
        self.assertEqual(self.client.post(focused_url, fields | {"version": 2}).status_code, 409)
        repeat.refresh_from_db()
        self.assertEqual((repeat.version, repeat.status, repeat.quantity), (2, "open", 2))
        first.refresh_from_db()
        self.assertEqual((first.version, first.status, first.quantity), (1, "rejected", 1))
        page = self.client.get(focused_url)
        self.assertContains(page, f'href="{original_url}"')
        self.assertContains(page, fields["note"], count=1)
        self.assertContains(page, self.manager.username)
        original = self.client.get(original_url.split("#")[0])
        self.assertContains(original, f'id="claim-{first.pk}"')
        self.assertContains(original, f'href="{focused_url}#claim-{repeat.pk}"')
        self.client.force_login(self.partner)
        self.assertEqual(self.client.post(focused_url, fields).status_code, 403)
        self.assertNotContains(self.client.get(reverse("partner_order", args=[order.pk])), fields["note"])

    def test_support_rejects_unrelated_and_forward_claim_links(self):
        order = self.direct_order(partner=True)
        first = self.seed_partner_claims(order, 1)
        repeat = Claim.objects.create(line=first.line, user=first.user, quantity=1, reason="Repeat",
                                      idempotency_key="repeat-case")
        future = Claim.objects.create(line=first.line, user=first.user, quantity=1, reason="Newer",
                                      idempotency_key="later-case")
        other_order = self.direct_order(partner=True, key="different-order")
        other_line = Claim.objects.create(line=other_order.lines.get(), user=first.user, quantity=1, reason="Other line",
                                          idempotency_key="other-line")
        colleague = get_user_model().objects.create_user("other-claimant")
        Membership.objects.create(user=colleague, site=self.site)
        other_author = Claim.objects.create(line=first.line, user=colleague, quantity=1, reason="Other author",
                                            idempotency_key="other-author")
        Claim.objects.filter(pk__in=[other_line.pk, other_author.pk]).update(created_at=first.created_at)
        support = reverse("support_office")
        body = {"flow": "claim_link_original", "id": repeat.pk, "version": 1, "note": "Проверили связь"}
        self.client.force_login(self.manager)
        for target in (repeat, future, other_line, other_author):
            with self.subTest(target=target.reason):
                response = self.client.post(support, body | {"original_id": target.pk})
                self.assertEqual(response.status_code, 400)
        repeat.refresh_from_db()
        self.assertEqual(repeat.version, 1)
        self.assertRedirects(self.client.post(support, body | {"original_id": first.pk}), support)

    def test_support_classifies_claims_and_preserves_internal_decision_history(self):
        order = self.direct_order(partner=True)
        claim = Claim.objects.create(line=order.lines.get(), user=self.partner, quantity=1,
                                     reason="Описание покупателя", idempotency_key="classified")
        support = reverse("support_office")
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(support), "Категория причины")
        review = {"flow": "claim", "id": claim.pk, "version": 1, "action": "review",
                  "reason": "Проверяем обращение"}
        self.assertEqual(self.client.post(support, review | {"cause": "unknown"}).status_code, 400)
        claim.refresh_from_db()
        self.assertEqual((claim.status, claim.version, claim.assigned_to_id), ("open", 1, None))
        self.assertFalse(claim.decisions.exists())
        self.assertRedirects(self.client.post(support, review | {"cause": "damage"}), support)
        self.assertRedirects(self.client.post(support, review | {
            "action": "accept", "version": 2, "reason": "Подтверждено",
        }), support)
        claim.refresh_from_db()
        self.assertEqual((claim.status, claim.reason, claim.cause),
                         ("accepted", "Описание покупателя", "damage"))
        self.assertEqual(list(claim.decisions.order_by("id").values_list("cause", flat=True)),
                         ["damage", "damage"])
        self.assertContains(self.client.get(support), "Повреждение товара или упаковки")
        self.client.force_login(self.partner)
        detail = self.client.get(f"{API}/claims/{claim.pk}")
        self.assertEqual(detail.status_code, 200)
        self.assertNotContains(detail, '"cause"')
        self.assertNotContains(detail, '"damage"')

    def test_temperature_violation_can_be_classified_and_reported_as_its_own_cause(self):
        order = self.direct_order(partner=True)
        claim = Claim.objects.create(line=order.lines.get(), user=self.partner, quantity=1,
                                     reason="Описание покупателя", idempotency_key="temperature")
        self.client.force_login(self.manager)
        support = reverse("support_office")
        self.assertRedirects(self.client.post(support, {
            "flow": "claim", "id": claim.pk, "version": 1, "action": "review",
            "reason": "Проверяем обращение", "cause": "temperature",
        }), support)
        result = self.client.get(reverse("claim_report_office"), {"group": "cause", "cause": "temperature"})
        self.assertContains(result, "Нарушение температурного режима")
        self.assertEqual([(row["cause"], row["total"]) for row in result.context["items"]], [("temperature", 1)])

    def test_claim_report_groups_and_filters_causes_including_legacy_claims(self):
        order = self.direct_order(partner=True)
        for key in ("classified", "legacy"):
            claim = Claim.objects.create(line=order.lines.get(), user=self.partner, quantity=1,
                                         reason=f"Private {key}", idempotency_key=key)
            if key == "classified":
                classified = claim
        self.client.force_login(self.manager)
        path = reverse("claim_report_office")
        self.assertEqual(self.client.get(path, {"group": "cause"}).status_code, 200)
        self.assertRedirects(self.client.post(reverse("support_office"), {
            "flow": "claim", "id": classified.pk, "version": 1, "action": "review",
            "reason": "Проверяем", "cause": "damage",
        }), reverse("support_office"))
        page = self.client.get(path, {"group": "cause"})
        self.assertContains(page, "Повреждение товара или упаковки")
        self.assertContains(page, "Без категории")
        self.assertNotContains(page, "Private legacy")
        self.assertEqual({row["cause"]: row["total"] for row in page.context["items"]},
                         {"damage": 1, "": 1})
        filtered = self.client.get(path, {"cause": "damage"})
        self.assertEqual([(row["total"], row["active"]) for row in filtered.context["items"]], [(1, 1)])
        legacy = self.client.get(path, {"cause": "unclassified", "group": "site"})
        self.assertContains(legacy, self.site.name)
        self.assertEqual([row["total"] for row in legacy.context["items"]], [1])
        self.assertEqual(self.client.get(path, {"cause": "unknown"}).status_code, 400)

    def test_claim_report_groups_registrations_and_respects_scope_and_bishkek_period(self):
        partner = self.direct_order(partner=True)
        retail = self.direct_order(key="report-retail")
        other = self.direct_order(partner=True, key="report-hidden")
        users = get_user_model()
        another_manager = users.objects.create_user("report-other-manager")
        director = users.objects.create_user("report-director")
        StaffProfile.objects.create(user=another_manager, role="manager")
        StaffProfile.objects.create(user=director, role="director")
        other.site = Site.objects.create(name="Hidden point", company=Company.objects.create(
            name="Hidden company", manager=another_manager,
        ))
        other.save(update_fields=["site"])
        start = datetime(2026, 12, 6, 18, tzinfo=utc_timezone.utc)

        def record(order, name, status, timestamp):
            row = Claim.objects.create(line=order.lines.get(), user=order.user, reason=name,
                                       quantity=1, status=status, idempotency_key=name)
            Claim.objects.filter(pk=row.pk).update(created_at=timestamp)
            return row

        first = record(partner, "Private reason", "accepted", start)
        repeat = record(partner, "Second reason", "reviewing", start + timedelta(hours=1))
        ClaimRepeatLink.objects.create(repeat=repeat, original=first, actor=self.manager, note="Private note")
        rejected = record(retail, "Retail reason", "rejected", start + timedelta(hours=23, minutes=59))
        record(other, "Other private reason", "open", start)
        record(partner, "Previous day", "open", start - timedelta(seconds=1))
        record(partner, "Next day", "open", start + timedelta(days=1))
        date_filter = {"start": "2026-12-07", "end": "2026-12-07"}
        path = "/office/reports/claims/"
        self.client.force_login(self.manager)
        page = self.client.get(path, date_filter)
        self.assertContains(page, "Аналитика претензий")
        self.assertContains(page, self.product.sku)
        self.assertContains(page, self.product.name)
        self.assertNotContains(page, "Private reason")
        self.assertNotContains(page, "Private note")
        [row] = page.context["items"]
        self.assertEqual((row["total"], row["active"], row["accepted"], row["rejected"], row["repeats"]),
                         (3, 1, 1, 1, 1))
        metrics = {"active": (repeat, "В работе"), "accepted": (first, "Одобрено"),
                   "rejected": (rejected, "Отклонено"), "repeats": (repeat, "Из них повторные")}
        for field, (expected, label) in metrics.items():
            with self.subTest(metric=field):
                self.assertContains(page, f'aria-label="Открыть претензии: {label}"')
                selection = self.client.get(row["metric_cells"][field]["url"])
                self.assertContains(selection, label)
                self.assertContains(selection, f'name="report_metric" value="{field}"')
                self.assertEqual(list(selection.context["claims"]), [expected])
        self.assertEqual(self.client.get(reverse("support_office"), {
            "report_group": "product", "report_start": date_filter["start"], "report_end": date_filter["end"],
            "report_key": self.product.sku, "report_metric": "wrong",
        }).status_code, 400)
        params = date_filter | {"channel": "b2b", "group": "site"}
        page = self.client.get(path, params)
        self.assertContains(page, self.site.name)
        self.assertNotContains(page, "Hidden point")
        self.assertEqual([row["total"] for row in page.context["items"]], [2])
        self.assertFalse(page.context["items"][0]["metric_cells"]["rejected"]["url"])
        self.assertContains(self.client.get(reverse("report_office")), f'href="{path}"')
        self.assertEqual(self.client.get(path, date_filter | {"group": "anything"}).status_code, 400)
        self.assertEqual(self.client.get(path, date_filter | {"end": "2026-12-06"}).status_code, 400)

        self.client.force_login(director)
        page = self.client.get(path, params | {"limit": 1})
        self.assertContains(page, "Demo shop")
        self.assertContains(page, 'channel=b2b&amp;group=site&amp;limit=1&amp;offset=1')
        self.assertContains(self.client.get(path, params | {"limit": 1, "offset": 1}), "Hidden point")
        self.client.force_login(self.partner)
        self.assertEqual(self.client.get(path, date_filter).status_code, 403)
        self.client.force_login(self.warehouse)
        self.assertEqual(self.client.get(path, date_filter).status_code, 403)

    def test_claim_report_rows_open_exact_registry_selection(self):
        partner = self.direct_order(partner=True)
        retail = self.direct_order()
        sku = self.product.sku
        zone = DeliveryZone.objects.create(name="Учебная зона")
        partner.pricing = {"delivery_window": {"zone": {"id": str(zone.pk), "name": zone.name}}}
        partner.save(update_fields=["pricing"])
        delivery = Delivery.objects.create(order=partner, assignee=self.expeditor, status="delivered")
        handoff = DeliveryHandoff.objects.create(delivery=delivery, collector=self.expeditor, delivery_version=1,
                                                 status="confirmed", packed_lines={}, received_lines={}, places=1,
                                                 lots={sku: [{"code": "LOT A#1", "quantity": 2}]})
        start = datetime(2026, 12, 6, 18, tzinfo=utc_timezone.utc)
        all_claims = []
        for order, cause, key, created_at in (
            (partner, "temperature", "in-scope", start),
            (partner, "temperature", "no-lot", start + timedelta(minutes=5)),
            (partner, "temperature", "before", start - timedelta(seconds=1)),
            (partner, "temperature", "after", start + timedelta(days=1)),
            (partner, "damage", "wrong-cause", start),
            (retail, "temperature", "wrong-channel", start),
        ):
            claim = Claim.objects.create(line=order.lines.get(), user=order.user, quantity=1, cause=cause,
                                         reason=key, idempotency_key=key)
            Claim.objects.filter(pk=claim.pk).update(created_at=created_at)
            all_claims.append(claim)
        all_claims[0].lot_links.create(handoff=handoff, code="LOT A#1")
        self.client.force_login(self.manager)
        params = {"start": "2026-12-07", "end": "2026-12-07", "channel": "b2b", "cause": "temperature"}
        report_url = reverse("claim_report_office")
        for group in ("product", "site", "cause", "zone", "lot"):
            with self.subTest(group=group):
                report = self.client.get(report_url, params | {"group": group})
                self.assertContains(report, "Открыть претензии")
                for row in report.context["items"]:
                    selection = self.client.get(row["claims_url"])
                    self.assertContains(selection, "Отбор из аналитики")
                    expected = all_claims[:2]
                    if group == "lot":
                        expected = [all_claims[0] if row["lot_code"] else all_claims[1]]
                    self.assertCountEqual(list(selection.context["claims"]), expected)
                    self.assertEqual(len(expected), row["total"])
                    active = self.client.get(row["metric_cells"]["active"]["url"])
                    self.assertCountEqual(list(active.context["claims"]), expected)
        self.client.force_login(self.partner)
        self.assertEqual(self.client.get(reverse("support_office"), {"report_group": "lot"}).status_code, 403)

    def test_claim_report_groups_by_recorded_delivery_zone_and_keeps_unknown_separate(self):
        north = DeliveryZone.objects.create(name="Север Бишкека")
        south = DeliveryZone.objects.create(name="Юг Бишкека", active=True)
        now = timezone.now()
        # The window was moved to the southern zone after the older order was placed.
        window = DeliveryWindow.objects.create(name="Утро", channel="b2b", capacity=5, zone=south,
                                               starts_at=now, ends_at=now + timedelta(hours=2), fee_minor=0)
        other_manager = get_user_model().objects.create_user("other-zone-manager")
        StaffProfile.objects.create(user=other_manager, role="manager")
        hidden_site = Site.objects.create(name="Закрытая точка", company=Company.objects.create(
            name="Другая компания", manager=other_manager,
        ))
        for key, zone, label, site in (
            ("north-old", north, "Старая северная зона", self.site),
            ("north-new", north, north.name, self.site),
            ("south", south, south.name, self.site),
            ("legacy", None, "", self.site),
            ("hidden", south, south.name, hidden_site),
        ):
            order = self.direct_order(partner=True, key=key)
            order.site, order.delivery_window = site, window
            if zone:
                order.pricing = {"delivery_window": {"zone": {"id": str(zone.pk), "name": label}}}
            order.save(update_fields=["site", "delivery_window", "pricing"])
            Claim.objects.create(line=order.lines.get(), user=order.user, quantity=1,
                                 reason=f"Private {key}", idempotency_key=key, cause="damage")
        self.client.force_login(self.manager)
        params = {"group": "zone", "channel": "b2b", "cause": "damage"}
        page = self.client.get(reverse("claim_report_office"), params)
        self.assertEqual(page.status_code, 200)
        self.assertEqual({row["zone_id"]: row["total"] for row in page.context["items"]},
                         {str(north.pk): 2, str(south.pk): 1, None: 1})
        self.assertContains(page, "Север Бишкека")
        self.assertContains(page, "Юг Бишкека")
        self.assertContains(page, "Зона не указана")
        self.assertNotContains(page, "Private")
        for row in page.context["items"]:
            selection = self.client.get(row["claims_url"])
            self.assertEqual(selection.context["claims"].paginator.count, row["total"])
            self.assertNotContains(selection, "Private hidden")
            if row["zone_id"] is None:
                self.assertContains(selection, "Private legacy")
        self.assertEqual(self.client.get(reverse("support_office"), {"report_group": "zone"}).status_code, 400)
        limited = self.client.get(reverse("claim_report_office"), params | {"limit": 1})
        self.assertContains(limited, 'group=zone&amp;channel=b2b&amp;cause=damage&amp;limit=1&amp;offset=1')

    def test_manager_links_verified_lots_from_the_current_handoff_and_reports_by_sku(self):
        order = self.direct_order(partner=True)
        failed = Delivery.objects.create(order=order, assignee=self.expeditor, status="failed", is_current=False)
        delivered = Delivery.objects.create(order=order, assignee=self.expeditor, status="partial", attempt=2)
        sku = self.product.sku
        for delivery, lots in (
            (failed, {sku: [{"code": "FAILED-LOT", "quantity": 4}]}),
            (delivered, {sku: [{"code": "BATCH-A", "quantity": 1}, {"code": "BATCH-B", "quantity": 3}],
                         "OTHER-SKU": [{"code": "OTHER-LOT", "quantity": 1}]}),
        ):
            DeliveryHandoff.objects.create(delivery=delivery, collector=self.expeditor, delivery_version=1,
                                           status="confirmed", packed_lines={}, received_lines={}, places=1, lots=lots)
        DeliveryHandoff.objects.create(delivery=delivered, collector=self.expeditor, delivery_version=2,
                                       status="discrepancy", packed_lines={}, received_lines={}, places=1,
                                       lots={sku: [{"code": "REJECTED-LOT", "quantity": 4}]})
        claim = Claim.objects.create(line=order.lines.get(), user=self.partner, quantity=2, cause="damage",
                                     reason="Private classified", idempotency_key="lots")
        Claim.objects.create(line=order.lines.get(), user=self.partner, quantity=1, cause="damage",
                             reason="Private legacy", idempotency_key="no-lots")
        support = reverse("support_office")
        report = reverse("claim_report_office")
        self.client.force_login(self.manager)
        page = self.client.get(support)
        self.assertContains(page, "Подтверждённые партии")
        self.assertContains(page, "BATCH-A")
        for code in ("FAILED-LOT", "REJECTED-LOT", "OTHER-LOT"):
            self.assertNotContains(page, code)
            self.assertEqual(self.client.post(support, {
                "flow": "claim_lots", "id": claim.pk, "version": 1, "lot_codes": [code],
            }).status_code, 400)
        selection = {"flow": "claim_lots", "id": claim.pk, "version": 1, "lot_codes": ["BATCH-A", "BATCH-B"]}
        self.assertRedirects(self.client.post(support, selection), support)
        self.assertEqual(self.client.post(support, selection).status_code, 409)
        params = {"group": "lot", "channel": "b2b", "cause": "damage"}
        page = self.client.get(report, params)
        self.assertContains(page, "Партия товара")
        self.assertContains(page, "Партия не установлена")
        self.assertNotContains(page, "Private")
        self.assertEqual({(row["sku"], row["lot_code"]): row["total"] for row in page.context["items"]},
                         {(sku, "BATCH-A"): 1, (sku, "BATCH-B"): 1, (sku, None): 1})
        self.assertRedirects(self.client.post(support, selection | {"version": 2, "lot_codes": []}), support)
        page = self.client.get(report, params)
        self.assertEqual([(row["lot_code"], row["total"]) for row in page.context["items"]], [(None, 2)])
        self.client.force_login(self.partner)
        detail = self.client.get(f"{API}/claims/{claim.pk}")
        self.assertEqual(detail.status_code, 200)
        self.assertNotContains(detail, "BATCH-A")

    def test_claim_shows_only_the_successful_delivery_attempt_and_verified_lot(self):
        order = self.direct_order(partner=True)
        failed = Delivery.objects.create(order=order, assignee=self.expeditor, status="failed",
                                         is_current=False, completion_temperature_c="-5.5")
        delivered = Delivery.objects.create(order=order, assignee=self.expeditor, status="partial", attempt=2,
                                            actual_lines={self.product.sku: 2}, completion_temperature_c="-18")
        for delivery, action in ((failed, "delivery_fail"), (delivered, "delivery_partial")):
            Audit.objects.create(order=order, actor=self.expeditor, delivery=delivery, action=action,
                                 current=delivery.status)
        DeliveryHandoff.objects.create(delivery=delivered, collector=self.expeditor, delivery_version=1,
                                       status="confirmed", packed_lines={}, received_lines={}, places=1,
                                       lots={self.product.sku: [{"code": "VERIFIED-LOT", "quantity": 2}]})
        claim = Claim.objects.create(line=order.lines.get(), user=self.partner, quantity=1,
                                     reason="Проверьте температуру", idempotency_key="cold-chain")
        support = reverse("support_office")
        self.client.force_login(self.manager)
        page = self.client.get(support)
        self.assertContains(page, "Замеры по претензии")
        self.assertContains(page, "Попытка доставки 2")
        self.assertContains(page, "Температура -18 °C")
        self.assertContains(page, "Партия в претензии не подтверждена")
        self.assertNotContains(page, "Неудачная доставка")
        link = reverse("sales_order", args=[order.pk]) + "#order-cold-chain"
        self.assertContains(page, f'href="{link}"')
        self.assertRedirects(self.client.post(support, {
            "flow": "claim_lots", "id": claim.pk, "version": 1, "lot_codes": ["VERIFIED-LOT"],
        }), support)
        page = self.client.get(support)
        self.assertContains(page, "Партии в претензии · VERIFIED-LOT")
        self.assertNotContains(page, "Партия в претензии не подтверждена")
        self.assertNotContains(page, "Неудачная доставка")

        for user in (self.partner, self.logist):
            self.client.force_login(user)
            self.assertNotContains(self.client.get(support), "Замеры по претензии", status_code=403)
        order.site.company.manager = get_user_model().objects.create_user("other-manager")
        order.site.company.save(update_fields=["manager"])
        self.client.force_login(self.manager)
        self.assertNotContains(self.client.get(support), "VERIFIED-LOT")
        self.assertNotContains(self.client.get(support), "Температура -18 °C")

    def test_claim_explains_unconfirmed_attempt_and_missing_measurements(self):
        support = reverse("support_office")
        for key, has_completion, expected in (
            ("no-attempt", False, "Попытка доставки для претензии не подтверждена"),
            ("no-measurements", True, "Для подтверждённой попытки замеры не записаны"),
        ):
            order = self.direct_order(key=key)
            delivery = Delivery.objects.create(order=order, assignee=self.courier, status="delivered")
            claim = Claim.objects.create(line=order.lines.get(), user=self.customer, quantity=1,
                                         reason=key, idempotency_key=key)
            event = Audit.objects.create(order=order, actor=self.courier, delivery=delivery,
                                         action="delivery_deliver", current="delivered")
            offset = timedelta(seconds=-1 if has_completion else 1)
            Audit.objects.filter(pk=event.pk).update(happened_at=claim.created_at + offset)
            self.client.force_login(self.manager)
            self.assertContains(self.client.get(support, {"claim_q": claim.pk}), expected)

    def test_director_can_review_claims_and_cancellations_without_editing(self):
        users = get_user_model().objects
        director = users.create_user("support-director")
        StaffProfile.objects.create(user=director, role="director")
        other_manager = users.create_user("other-company-manager")
        StaffProfile.objects.create(user=other_manager, role="manager")
        Company.objects.filter(pk=self.site.company_id).update(manager=other_manager)
        partner_order = self.direct_order(partner=True)
        delivery = Delivery.objects.create(order=partner_order, assignee=self.expeditor, status="delivered",
                                           completion_temperature_c="-18")
        Audit.objects.create(order=partner_order, delivery=delivery, actor=self.expeditor,
                             action="delivery_deliver", current="delivered")
        claim = Claim.objects.create(line=partner_order.lines.get(), user=self.partner, quantity=1,
                                     reason="Претензия партнёра другого менеджера", idempotency_key="director-claim")
        retail_order = self.direct_order()
        Claim.objects.create(line=retail_order.lines.get(), user=self.customer, quantity=1,
                             reason="Претензия B2C", idempotency_key="director-retail")
        cancellation = Cancellation.objects.create(order=retail_order, user=self.customer, reason="Отмена B2C")
        url = reverse("support_office")

        self.client.force_login(director)
        self.assertContains(self.client.get(reverse("office")), f'href="{url}"')
        self.assertContains(self.client.get(reverse("claim_report_office")), f'href="{url}#support-claims"')
        page = self.client.get(url)
        for text in ("Только просмотр", claim.reason, "Температура -18 °C", "Претензия B2C", cancellation.reason):
            self.assertContains(page, text)
        main = page.content.decode().split('<main class="bound office">', 1)[1].split('</main>', 1)[0]
        self.assertNotIn('method="post"', main)
        self.assertNotContains(page, reverse("claim_discussion", args=[claim.pk]))
        for flow, item in (("claim", claim), ("claim_assignment", claim), ("claim_lots", claim),
                           ("claim_link_original", claim), ("cancellation", cancellation)):
            with self.subTest(flow=flow):
                self.assertEqual(self.client.post(url, {"flow": flow, "id": item.pk, "version": item.version,
                                                       "action": "reject", "reason": "test"}).status_code, 403)
        claim.refresh_from_db()
        cancellation.refresh_from_db()
        self.assertEqual(claim.status, "open")
        self.assertEqual(cancellation.status, "pending_review")
        self.assertNotContains(self.client.get(url, {"claim_q": claim.pk}), "Претензия B2C")

        self.client.force_login(self.manager)
        self.assertNotContains(self.client.get(url), claim.reason)
        self.client.force_login(other_manager)
        page = self.client.get(url)
        self.assertContains(page, claim.reason)
        self.assertContains(page, 'name="flow" value="claim"')

    def test_cookie_api_mutation_requires_csrf(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.customer)
        body = {"lines": [{"sku": self.product.sku, "quantity": 1}]}
        self.assertEqual(self.post("/cart/quote", body, client=browser).status_code, 403)
        browser.get("/")
        token = browser.cookies["csrftoken"].value
        self.assertEqual(self.post("/cart/quote", body, client=browser, HTTP_X_CSRFTOKEN=token).status_code, 200)

    def test_pick_shortage_preserves_1c_projection(self):
        order = self.direct_order()
        Picking.objects.create(order=order, status="working")
        self.client.force_login(self.warehouse)
        result = self.post(f"/picking-tasks/{order.pk}/actions", {
            "version": 1, "action": "discrepancy", "reason": "Одна упаковка не найдена",
            "actual_lines": [{"sku": self.product.sku, "quantity": 3}],
        })
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["status"], "discrepancy")
        self.product.refresh_from_db()
        self.assertEqual(self.product.available, 40)

    def test_reassignment_removes_old_access_and_compares_version(self):
        order = self.direct_order()
        delivery = Delivery.objects.create(order=order, assignee=self.courier)
        self.client.force_login(self.logist)
        path = f"/deliveries/{delivery.pk}/reassign"
        body = {"version": 1, "assignee_id": self.courier_two.pk, "reason": "Замена смены"}
        self.assertEqual(self.post(path, body).status_code, 200)
        self.assertEqual(self.post(path, body).json()["code"], "version_conflict")
        self.client.force_login(self.courier)
        self.assertEqual(self.client.get(API + "/my/deliveries").json()["items"], [])
        self.client.force_login(self.courier_two)
        self.assertEqual(self.client.get(API + "/my/deliveries").json()["items"][0]["version"], 2)

    def test_partial_delivery_caps_claims_to_accepted_quantity(self):
        order = self.direct_order(partner=True, status="in_progress")
        delivery = Delivery.objects.create(order=order, assignee=self.expeditor, status="in_transit")
        order_path = f"/deliveries/{delivery.pk}/actions"
        self.client.force_login(self.expeditor)
        result = self.post(order_path, {
            "version": 1, "action": "partial", "reason": "Одна коробка повреждена",
            "actual_lines": [{"sku": self.product.sku, "quantity": 3}],
        })
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["status"], "partial")
        self.client.force_login(self.partner)
        draft = {"order_id": str(order.pk), "sku": self.product.sku, "quantity": 2, "reason": "Нарушена упаковка"}
        details_path = f"{API}/orders/{order.pk}"
        web_path = f"/business/account/orders/{order.pk}/"
        opened = self.post("/claims", draft, HTTP_IDEMPOTENCY_KEY="claim-1")
        self.assertEqual(opened.status_code, 201)
        self.assertEqual(opened.json()["claim_eligible_lines"], {self.product.sku: 1})
        self.assertEqual(self.client.get(details_path).json()["claim_eligible_lines"], {self.product.sku: 1})
        self.assertContains(self.client.get(web_path), "Доступно для претензии: 1")
        replay = self.post("/claims", draft, HTTP_IDEMPOTENCY_KEY="claim-1")
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json()["id"], opened.json()["id"])
        self.assertEqual(replay.json()["claim_eligible_lines"], {self.product.sku: 1})
        self.assertEqual(self.post("/claims", draft, HTTP_IDEMPOTENCY_KEY="claim-2").json()["code"], "claim_quantity")
        last = self.post("/claims", draft | {"quantity": 1, "reason": "Недовес"}, HTTP_IDEMPOTENCY_KEY="claim-last")
        self.assertEqual(last.status_code, 201)
        self.assertEqual(last.json()["claim_eligible_lines"], {})
        replay = self.post("/claims", draft, HTTP_IDEMPOTENCY_KEY="claim-1")
        self.assertEqual(replay.json()["claim_eligible_lines"], {})
        self.assertEqual(self.client.get(details_path).json()["claim_eligible_lines"], {})
        self.assertNotContains(self.client.get(web_path), 'name="flow" value="claim"')
        self.client.force_login(self.manager)
        claim_path = f"/claims/{opened.json()['id']}"
        self.assertEqual(self.client.get(API + claim_path).json()["quantity"], 2)
        office_path = "/office/support/"
        self.assertContains(self.client.get(office_path), draft["reason"])
        decision = {"id": opened.json()["id"], "flow": "claim", "version": 1,
                    "action": "review", "reason": "Запросили фото"}
        self.assertRedirects(self.client.post(office_path, decision), office_path)
        decision |= {"version": 2, "action": "reject", "reason": "Проверили упаковку"}
        self.assertRedirects(self.client.post(office_path, decision), office_path)
        self.assertEqual(self.client.get(API + claim_path).json()["status"], "rejected")
        self.client.force_login(self.partner)
        self.assertEqual(self.client.get(details_path).json()["claim_eligible_lines"], {self.product.sku: 2})
        page = self.client.get(web_path)
        self.assertContains(page, "Доступно для претензии: 2")
        self.assertContains(page, "История рассмотрения")
        self.assertContains(page, "Запросили фото")
        self.assertContains(page, "Проверили упаковку")
        self.assertContains(page, "Отклонена")
        self.assertNotContains(page, self.manager.username)
        order_cases = self.client.get(details_path).json()["claim_cases"]
        decided = next(case for case in order_cases if case["id"] == opened.json()["id"])
        self.assertEqual((decided["sku"], decided["quantity"], decided["status"]), (self.product.sku, 2, "rejected"))
        self.assertEqual([(event["state"], event["reason"]) for event in decided["history"]], [
            ("reviewing", "Запросили фото"), ("rejected", "Проверили упаковку"),
        ])
        self.assertTrue(all(set(event) == {"state", "reason", "created_at"} for event in decided["history"]))
        notices = self.client.get(API + "/notifications").json()["items"]
        claim_id = opened.json()["id"]
        rejection = next(row for row in notices if row["event"] == "claim_reject")
        self.assertEqual(rejection["order_id"], str(order.pk))
        self.assertEqual(rejection["claim_id"], claim_id)
        self.assertNotIn("reason", rejection)
        cabinet = self.client.get("/business/account/", {"site": self.site.pk})
        self.assertContains(cabinet, f'href="{web_path}?claim={claim_id}#claim-{claim_id}"')
        self.assertNotContains(page, ' open>')
        focused = self.client.get(web_path, {"claim": claim_id})
        self.assertContains(focused, f'<li id="claim-{claim_id}" tabindex="-1">')
        self.assertContains(focused, '<details open>', count=1)
        other_claim_id = last.json()["id"]
        self.assertContains(cabinet, f'<a href="{web_path}?claims_page=1&amp;claim={other_claim_id}#claim-{other_claim_id}">Недовес</a>',
                            html=True)
        open_claim = self.client.get(web_path, {"claim": other_claim_id})
        self.assertContains(open_claim, f'<li id="claim-{other_claim_id}" tabindex="-1">')
        self.assertNotContains(open_claim, '<details open>')

        unrelated_order = self.direct_order(partner=True, key="other-order")
        stale_notice = Audit.objects.create(order=unrelated_order, action="claim_reject", reason=f"claim_id={claim_id}")
        notices = self.client.get(API + "/notifications").json()["items"]
        self.assertNotIn("claim_id", next(row for row in notices if row["id"] == stale_notice.pk))
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(details_path).status_code, 404)
        self.assertEqual(self.post("/claims", draft, HTTP_IDEMPOTENCY_KEY="claim-3").status_code, 404)
