from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from commerce.models import Company, Delivery, Order, Outbox, Product, Site, StaffProfile


OFFICE = "/office/marketing/word/"
PROGRESS = "/api/v1/me/word-campaign"


class WordCampaignTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.manager = users.objects.create_superuser("word-manager")
        self.buyer = users.objects.create_user("customer:+996555011741")
        self.other = users.objects.create_user("customer:+996555011742")
        self.courier = users.objects.create_user("courier")
        self.expediter = users.objects.create_user("expediter")
        StaffProfile.objects.create(user=self.courier, role="courier")
        StaffProfile.objects.create(user=self.expediter, role="expediter")
        self.product = Product.objects.create(external_id="promo-p1", sku="MANTI", name="Манты",
                                              category="Заморозка", unit="уп.", retail_price_minor=1000)
        now = timezone.now().astimezone(timezone.get_current_timezone())
        self.draft = {"action": "create", "title": "Собери БАРКАД", "word": "БАРКАД",
                      "minimum_som": "1500.00", "rare_letter": "К", "rarest_letter": "Д",
                      "rare_every": 3, "rarest_every": 4, "prize_limit": 10,
                      "prize_title": "Корзина продукции БАРКАД",
                      "starts_at": (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
                      "ends_at": (now + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M")}

    def draft_round(self):
        self.client.force_login(self.manager)
        created = self.client.post(OFFICE, self.draft)
        self.assertEqual(created.status_code, 302, created.content)
        return created["Location"].split("campaign=")[-1]

    def activate_round(self):
        campaign_id = self.draft_round()
        published = self.client.post(OFFICE, {"action": "activate", "id": campaign_id, "version": 1})
        self.assertEqual(published.status_code, 302, published.content)
        return campaign_id

    def order(self, key, *, buyer=None, amount=150000, method="gopay", payment="test_paid", partner=False, online=True):
        account = buyer or self.buyer
        site = Site.objects.create(name="Оптовая точка", company=Company.objects.create(name="Компания")) if partner else None
        row = Order.objects.create(user=account, site=site, address="Учебный адрес", contact="", status="in_progress",
                                   total_minor=amount, payment_method=method, payment_status=payment,
                                   pricing={"subtotal_minor": amount, "discount_minor": 0, "delivery_fee_minor": 0},
                                   exchange_status="acknowledged", idempotency_key=key, request_hash="fixture")
        if online:
            Outbox.objects.create(order=row, payload={"order_id": str(row.pk)})
        task = Delivery.objects.create(order=row, assignee=self.expediter if partner else self.courier,
                                       status="in_transit")
        return row, task

    def deliver(self, order):
        _, task = order
        self.client.force_login(task.assignee)
        response = self.client.post(f"/api/v1/deliveries/{task.pk}/actions",
                                    {"version": 1, "action": "deliver", "reason": "Доставлено"},
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)

    def progress(self, user=None):
        self.client.force_login(user or self.buyer)
        response = self.client.get(PROGRESS)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_draft_terms_publication_and_private_progress(self):
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(OFFICE).status_code, 403)
        campaign_id = self.draft_round()
        self.assertIsNone(self.progress()["campaign"])
        self.client.force_login(self.manager)
        impossible = self.client.post(OFFICE, self.draft | {"action": "save", "id": campaign_id, "version": 1,
                                                            "rare_every": 5, "rarest_every": 4})
        self.assertEqual(impossible.status_code, 400)
        applied = self.client.post(OFFICE, {"action": "activate", "id": campaign_id, "version": 1})
        self.assertEqual(applied.status_code, 302)
        impossible = self.client.post(OFFICE, self.draft | {"action": "save", "id": campaign_id, "version": 2,
                                                            "minimum_som": "90.00"})
        self.assertEqual(impossible.status_code, 409)
        campaign = self.progress()["campaign"]
        self.assertEqual(campaign["minimum_minor"], 150000)
        self.assertEqual(campaign["word"], "БАРКАД")
        self.assertEqual(campaign["prize"]["items"], [{"sku": "MANTI", "name": "Манты", "quantity": 1}])
        self.assertEqual([slot["letter"] for slot in self.progress()["slots"]], list("БАРКАД"))
        self.assertContains(self.client.get("/promotions/barkad/"), "Корзина продукции БАРКАД")
        self.client.force_login(self.buyer)
        self.client.post("/account/", {"flow": "language", "language": "ky"})
        page = self.client.get("/promotions/barkad/")
        self.assertContains(page, 'lang="ky"')
        self.assertContains(page, "Менин сөзүм")
        self.assertContains(page, "0 / 6")
        self.assertContains(page, "Корзина продукции БАРКАД")

    def test_only_confirmed_fulfilled_online_retail_orders_earn_a_letter(self):
        self.activate_round()
        for key, kwargs in (("small", {"amount":149999}), ("partner", {"partner":True}),
                            ("offline", {"online":False}), ("unpaid", {"payment":"unpaid"})):
            self.deliver(self.order(key, **kwargs))
        self.assertEqual(self.progress()["awards"], [])
        purchase = self.order("cash", method="cash_on_delivery", payment="unpaid")
        self.deliver(purchase)
        self.assertEqual(self.progress()["awards"], [])
        self.client.force_login(self.manager)
        payload = {"action":"confirm_cash", "order_id": str(purchase[0].pk), "receipt":"CHECK-001"}
        for _ in range(2):
            self.assertEqual(self.client.post(OFFICE, payload).status_code, 302)
        awards = self.progress()["awards"]
        self.assertEqual(len(awards), 1)
        self.assertEqual(awards[0]["order_id"], str(purchase[0].pk))
        self.assertEqual(self.progress(self.other)["awards"], [])
        self.deliver(self.order("card"))
        self.assertEqual(len(self.progress()["awards"]), 2)

    def test_rare_schedule_collision_and_multiset_prize(self):
        campaign_id = self.activate_round()
        # Ordinary positions are controlled here so both А slots can be verified.
        ordinary = iter(["Б", "А", "Р", "А", "Б", "Б", "Б", "Б"])
        with patch("commerce.word_campaign.choice", side_effect=ordinary):
            for index in range(1, 14):
                self.deliver(self.order(f"winner-{index}"))
                progress = self.progress()
                if index == 2:
                    self.assertEqual([slot["collected"] for slot in progress["slots"]], [True, True, False, False, False, False])
                if index < 7:
                    self.assertIsNone(progress["prize"])
        self.assertEqual([row["letter"] for row in reversed(progress["awards"])], list("БАКДРКАДКББДК"))
        self.assertTrue(all(row["collected"] for row in progress["slots"]))
        self.assertEqual(progress["prize"]["status"], "pending")
        self.assertIsNone(self.progress(self.other)["prize"])
        self.client.force_login(self.manager)
        handoff = self.client.post(OFFICE, {"action": "handoff", "id": campaign_id,
                                           "prize_id": progress["prize"]["id"]})
        self.assertEqual(handoff.status_code, 302)
        self.assertEqual(self.progress()["prize"]["status"], "handed_over")
