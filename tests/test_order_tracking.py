from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from commerce.access import new_session
from commerce.models import Delivery, DeliveryWindow, NotificationReceipt, Order, Outbox, Product, StaffProfile, WarehouseReturn


from .test_shipping import receive_full_handoff


@override_settings(BARKAD_1C_TOKEN="training-tracking-token")
class RetailTrackingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.buyer = users.objects.create_user("customer:+996555016811")
        cls.other = users.objects.create_user("customer:+996555016812")
        cls.staff = {}
        for role in ("manager", "warehouse", "logist", "courier"):
            user = users.objects.create_user("training-" + role)
            StaffProfile.objects.create(user=user, role=role)
            cls.staff[role] = user
        Product.objects.create(external_id="tracking-item", sku="TRAIN", name="Манты", category="Продукты",
                               unit="уп.", retail_price_minor=28700, available=50, stock_version=1)

    def post(self, client, path, data, status=200, **headers):
        result = client.post("/api/v1" + path, data, content_type="application/json", **headers)
        self.assertEqual(result.status_code, status, result.content)
        return result.json()

    def as_role(self, role):
        self.client.force_login(self.staff[role])
        return self.client

    def place(self, key):
        buyer = Client()
        buyer.force_login(self.buyer)
        start = timezone.now() + timedelta(days=2)
        window = DeliveryWindow.objects.create(name="Учебный интервал", channel="b2c",
                                                starts_at=start, ends_at=start + timedelta(hours=2),
                                                capacity=10, fee_minor=1000, active=True)
        quote = self.post(buyer, "/cart/quote", {
            "lines": [{"sku": "TRAIN", "quantity": 2}], "delivery_window_id": str(window.pk),
            "address": "Бишкек, учебный адрес",
        })
        order = self.post(buyer, "/orders", {
            "quote": quote["quote"], "address": "Бишкек, учебный адрес",
            "contact": "+996555016811", "payment_method": "cash_on_delivery",
        }, status=201, HTTP_IDEMPOTENCY_KEY=key)
        return buyer, order["id"], window

    def test_picking_shortage_blocks_handoff_and_shows_customer_order_needs_attention(self):
        browser, order, _ = self.place("picking-shortage")
        mobile = Client()
        bearer = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.buyer)["token"]}
        event = Outbox.objects.get(order_id=order)
        self.post(Client(), f"/integration/1c/orders/{event.pk}/ack", {"external_id": "TRAIN-shortage"},
                  HTTP_AUTHORIZATION="Bearer training-tracking-token")
        self.post(self.as_role("manager"), f"/orders/{order}/actions", {"action": "confirm", "version": 1})
        task = f"/picking-tasks/{order}/actions"
        started = self.post(self.as_role("warehouse"), task, {"action": "start", "version": 1})
        reason = "Учебная недостача одной упаковки на складе"
        packing = {"packaging_intact": True, "label_readable": True}
        discrepancy = self.post(self.as_role("warehouse"), task, {
            "action": "submit", "version": started["version"], "reason": reason,
            "actual_lines": [{"sku": "TRAIN", "quantity": 1}], "packaging": packing,
        })
        self.assertEqual(discrepancy["status"], "discrepancy")
        self.assertEqual(discrepancy["lines"][0]["quantity"], 2)
        self.assertEqual(discrepancy["actual_lines"], {"TRAIN": 1})
        office = self.as_role("warehouse").get("/office/picking/", {"task": order})
        self.assertContains(office, reason)
        route = {"order_id": order, "assignee_id": self.staff["courier"].pk}
        assigned = self.post(self.as_role("logist"), "/routes", route, status=201)
        delivery = Delivery.objects.get(pk=assigned["id"])
        delivery_actions = f"/deliveries/{delivery.pk}/actions"
        collect = {"action": "collect", "version": delivery.version, "places": 1,
                   "actual_lines": [{"sku": "TRAIN", "quantity": 2}]}
        self.post(self.as_role("courier"), delivery_actions, collect, status=409)
        reopen = {"action": "reopen", "version": discrepancy["version"], "reason": "Найдена новая упаковка"}
        self.post(self.as_role("manager"), task, reopen, status=403)

        api_path = f"/api/v1/orders/{order}"
        page_path = f"/account/orders/{order}/"
        response = mobile.get(api_path, **bearer)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reason)
        tracking = response.json()["tracking"]
        self.assertEqual(tracking["stage"], "exception")
        self.assertEqual(tracking["events"][-1]["label"], "Заказ требует уточнения")
        page = browser.get(page_path)
        self.assertContains(page, "Заказ требует уточнения")
        self.assertNotContains(page, reason)

        reopened = self.post(self.as_role("warehouse"), task, reopen)
        self.assertEqual(mobile.get(api_path, **bearer).json()["tracking"]["stage"], "picking")
        self.post(self.as_role("courier"), delivery_actions, collect, status=409)
        finished = self.post(self.as_role("warehouse"), task, {
            "action": "submit", "version": reopened["version"],
            "actual_lines": [{"sku": "TRAIN", "quantity": 2}], "packaging": packing,
        })
        self.assertEqual(finished["status"], "ready")
        tracking = mobile.get(api_path, **bearer).json()["tracking"]
        self.assertEqual(tracking["stage"], "ready")
        self.assertIn("Заказ требует уточнения", [row["label"] for row in tracking["events"]])
        self.assertContains(browser.get(page_path), "Заказ собран")
        receive_full_handoff(self.as_role("courier"), self.staff["warehouse"], delivery)

    def test_delivered_and_failed_orders_have_a_customer_timeline_in_web_and_mobile(self):
        mobile = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.buyer)["token"]}
        for outcome, delivery_state, label in (
            ("deliver", "delivered", "Заказ доставлен"),
            ("fail", "failed", "Не удалось доставить заказ"),
        ):
            with self.subTest(outcome=outcome):
                browser, order, window = self.place(outcome)
                event = Outbox.objects.get(order_id=order)
                self.post(Client(), f"/integration/1c/orders/{event.pk}/ack", {
                    "external_id": f"TRAIN-{outcome}",
                }, HTTP_AUTHORIZATION="Bearer training-tracking-token")
                self.post(self.as_role("manager"), f"/orders/{order}/actions", {"action": "confirm", "version": 1})
                picking = f"/picking-tasks/{order}/actions"
                self.post(self.as_role("warehouse"), picking, {"action": "start", "version": 1})
                self.post(self.as_role("warehouse"), picking, {
                    "action": "submit", "version": 2, "actual_lines": [{"sku": "TRAIN", "quantity": 2}],
                    "packaging": {"packaging_intact": True, "label_readable": True},
                })
                delivery = self.post(self.as_role("logist"), "/routes", {
                    "order_id": order, "assignee_id": self.staff["courier"].pk,
                }, status=201)
                path = f'/deliveries/{delivery["id"]}/actions'
                courier = self.as_role("courier")
                receipt = Delivery.objects.get(pk=delivery["id"])
                receive_full_handoff(courier, self.staff["warehouse"], receipt)
                self.post(courier, path, {"action": "depart", "version": receipt.version})
                action = {"action": outcome, "version": receipt.version + 1, "reason": "Внутренние данные курьера"}
                self.post(courier, path, action, HTTP_IDEMPOTENCY_KEY=outcome)
                self.post(courier, path, action, HTTP_IDEMPOTENCY_KEY=outcome)
                self.assertEqual(WarehouseReturn.objects.filter(delivery_id=delivery["id"]).count(), int(outcome == "fail"))

                window.name = "Изменено в справочнике"
                window.save(update_fields=["name"])
                api = Client().get(f"/api/v1/orders/{order}", **mobile)
                self.assertEqual(api.status_code, 200)
                tracking = api.json()["tracking"]
                self.assertEqual(tracking["stage"], delivery_state)
                self.assertEqual(tracking["label"], label)
                self.assertEqual(tracking["payment_label"], "Оплата при получении")
                self.assertEqual(tracking["delivery_window"]["name"], "Учебный интервал")
                self.assertEqual([entry["event"] for entry in tracking["events"]],
                                 ["accept", "confirm", "picking_start", "picking_submit",
                                  "delivery_collect", "delivery_depart", f"delivery_{outcome}"])
                self.assertTrue(all(entry["created_at"] for entry in tracking["events"]))
                self.assertNotIn("Внутренние данные курьера", api.content.decode())

                page = browser.get(f"/account/orders/{order}/")
                self.assertContains(page, label)
                self.assertContains(page, "История заказа")
                self.assertContains(page, '<li class="tracking-event" aria-current="step">', count=1)
                self.assertContains(browser.get("/account/"), "584,00 сом")
                self.assertContains(page, "584,00 сом")
                self.assertContains(page, "<time ", html=False)
                self.assertContains(page, "Оплата при получении")
                self.assertContains(page, "Учебный интервал")
                self.assertNotContains(page, "Внутренние данные курьера")
                foreign = Client()
                foreign.force_login(self.other)
                self.assertEqual(foreign.get(f"/account/orders/{order}/").status_code, 404)

    def test_old_order_status_does_not_mark_a_different_history_event_as_current(self):
        browser, order, _ = self.place("old-fulfilled")
        Order.objects.filter(pk=order).update(status="fulfilled")

        page = browser.get(f"/account/orders/{order}/")
        self.assertContains(page, 'data-state="fulfilled"><strong>Выполнен</strong>')
        self.assertContains(page, '<ol class="tracking-events" role="list" aria-labelledby="tracking-history-title">')
        self.assertContains(page, "Заказ принят")
        self.assertNotContains(page, 'aria-current="true"')
        self.assertNotContains(page, 'aria-current="step"')

    def test_shared_read_markers_require_csrf_and_stay_scoped_to_the_buyer(self):
        _, order, _ = self.place("notification")
        mobile = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.buyer)["token"]}
        events = Client().get("/api/v1/notifications", **mobile).json()["items"]
        event = next(row for row in events if row["order_id"] == order)
        self.assertFalse(event["read"])
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.buyer)
        page = browser.get("/account/")
        self.assertContains(page, "Отметить прочитанным")
        self.assertContains(page, "Новое")
        token = browser.cookies["csrftoken"].value
        data = {"flow": "notification_read", "event_id": event["id"]}
        self.assertEqual(browser.post("/account/", data).status_code, 403)
        target = f"notification-{event['id']}"
        for _ in range(2):
            self.assertRedirects(browser.post("/account/", data, HTTP_X_CSRFTOKEN=token), f"/account/#{target}")
        self.assertContains(browser.get("/account/"), f'<li id="{target}" tabindex="-1"')
        self.assertTrue(Client().get("/api/v1/notifications", **mobile).json()["items"][0]["read"])
        self.assertContains(browser.get("/account/"), "Прочитано")

        _, another, _ = self.place("another-order")
        unread = next(row for row in Client().get("/api/v1/notifications", **mobile).json()["items"]
                      if row["order_id"] == another)
        self.post(Client(), f'/notifications/{unread["id"]}/read', {}, **mobile)
        self.assertContains(browser.get("/account/"), "Прочитано", count=2)
        browser = Client()
        browser.force_login(self.other)
        self.assertEqual(browser.post("/account/", data).status_code, 404)
        self.assertEqual(NotificationReceipt.objects.filter(event_id=event["id"]).count(), 1)
