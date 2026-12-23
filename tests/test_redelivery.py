from datetime import datetime, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from commerce.access import new_session
from commerce.models import Audit, Company, CustomerProfile, Delivery, Order, OrderLine, Picking, PickingCheck, Product, Site, StaffProfile, UnidentifiedReturn, WarehouseReturn


class RedeliveryTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.users = {}
        for key, role in (("logist", "logist"), ("courier", "courier"), ("next", "courier"),
                          ("warehouse", "warehouse"), ("quality", "quality"),
                          ("director", "director"), ("manager", "manager")):
            user = users.objects.create_user(key)
            StaffProfile.objects.create(user=user, role=role)
            self.users[key] = user
        self.buyer = users.objects.create_user("customer:+996555010101")
        product = Product.objects.create(external_id="p", sku="P", name="Демо", category="Хлеб",
                                         unit="уп.", retail_price_minor=300, available=10)
        self.order = Order.objects.create(user=self.buyer, address="Бишкек", contact="+996555010101",
                                          total_minor=600, payment_method="cash_on_delivery",
                                          status="in_progress", exchange_status="acknowledged",
                                          idempotency_key="order", request_hash="hash")
        OrderLine.objects.create(order=self.order, product=product, sku="P", name=product.name,
                                 unit=product.unit, unit_price_minor=300, quantity=2)
        picking = Picking.objects.create(order=self.order, status="handed_off")
        event = Audit.objects.create(order=self.order, actor=self.users["quality"], action="picking_quality", current="ready")
        PickingCheck.objects.create(task=picking, audit=event, temperature_c=Decimal("-18.50"))
        self.first = Delivery.objects.create(order=self.order, assignee=self.users["courier"], status="in_transit")
        failed = self.post("courier", f"/deliveries/{self.first.pk}/actions",
                           {"version": 1, "action": "fail", "reason": "Покупателя не было", "temperature_c": "-15,25"})
        self.assertEqual(failed.status_code, 200)
        self.returned = WarehouseReturn.objects.get(delivery=self.first)
        self.path = f"/deliveries/{self.first.pk}/retry"
        now = timezone.now()
        self.retry = {"version": 2, "assignee_id": self.users["next"].pk, "reason": "Согласован новый интервал",
                      "starts_at": (now + timedelta(hours=2)).isoformat(),
                      "ends_at": (now + timedelta(hours=3)).isoformat()}

    def post(self, user, path, data):
        self.client.force_login(self.users[user])
        return self.client.post("/api/v1" + path, data, content_type="application/json")

    def receive(self, quantity):
        base = f"/warehouse-returns/{self.returned.pk}"
        received = self.post("warehouse", base + "/receive", {
            "version": 1, "actual_lines": [{"sku": "P", "quantity": quantity, "condition": "intact"}], "reason": "Проверено на складе",
        })
        self.assertEqual(received.status_code, 200, received.content)
        return self.post("quality", base + "/quality", {
            "version": 2, "decision": "redelivery", "reason": "Упаковка цела",
        })

    def test_retry_creates_separate_attempt_after_return_and_keeps_old_history(self):
        Picking.objects.filter(order=self.order).update(lots={"P": [{"code": "OLD", "quantity": 2}]})
        self.assertEqual(self.post("logist", self.path, self.retry).status_code, 409)
        approved = self.receive(2)
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertEqual(self.post("courier", self.path, self.retry).status_code, 403)
        self.client.force_login(self.users["logist"])
        self.assertContains(self.client.get("/office/deliveries/"), "Назначить повторную доставку")
        with override_settings(BARKAD_DEMO=False, SECURE_SSL_REDIRECT=False):
            self.assertEqual(self.post("logist", self.path, self.retry).status_code, 409)
        created = self.post("logist", self.path, self.retry)
        self.assertEqual(created.status_code, 201, created.content)
        second = created.json()
        self.assertEqual(second["attempt"], 2)
        self.assertNotEqual(second["id"], str(self.first.pk))
        self.assertEqual(self.post("logist", self.path, self.retry).status_code, 409)
        self.assertEqual(WarehouseReturn.objects.get(pk=self.returned.pk).decision, "redelivery")
        self.assertEqual(Delivery.objects.get(pk=self.first.pk).status, "failed")
        picking = Picking.objects.get(order=self.order)
        self.assertEqual((picking.status, picking.lots), ("pending", {}))
        self.assertEqual(self.post("next", f"/deliveries/{second['id']}/actions", {"version": 1, "action": "collect"}).status_code, 409)
        self.client.force_login(self.users["courier"])
        self.assertEqual(self.client.get("/api/v1/my/deliveries").json()["items"], [])
        self.client.force_login(self.users["logist"])
        rows = {row["attempt"]: row for row in self.client.get("/api/v1/office/deliveries").json()["items"]}
        self.assertIsNotNone(rows[1]["finished_at"])
        self.assertIsNone(rows[2]["finished_at"])
        self.assertEqual(rows[2]["timing"], "pending")
        url = reverse("delivery_control")
        for role in ("logist", "director"):
            with self.subTest(role=role):
                self.client.force_login(self.users[role])
                first = self.client.get(url, {"delivery_id": self.first.pk})
                self.assertContains(first, "Попытка 1")
                self.assertNotContains(first, "Попытка 2")
                self.assertContains(first, "Сбой доставки")
                current = self.client.get(url, {"delivery_id": second["id"], "current": "1"})
                self.assertContains(current, "Попытка 2")
                self.assertNotContains(current, "Попытка 1")
                self.assertContains(self.client.get(url, {"delivery_id": self.first.pk, "current": "1"}), "Доставок нет.")
                self.assertEqual(self.client.get(url, {"delivery_id": "invalid"}).status_code, 400)
        self.order.refresh_from_db()
        self.assertEqual([self.order.status, self.order.payment_status, self.order.total_minor],
                         ["confirmed", "unpaid", 600])

    @override_settings(BARKAD_DEMO=True)
    def test_retry_exposes_rescheduled_window_to_new_courier(self):
        original = {
            "name": "Первоначальный интервал",
            "starts_at": (timezone.now() - timedelta(hours=3)).isoformat(),
            "ends_at": (timezone.now() - timedelta(hours=2)).isoformat(),
        }
        self.order.pricing = {"delivery_window": original}
        self.order.save(update_fields=["pricing"])
        self.assertEqual(self.receive(2).status_code, 200)

        created = self.post("logist", self.path, self.retry)
        self.assertEqual(created.status_code, 201, created.content)
        self.client.force_login(self.users["next"])
        deliveries = self.client.get("/api/v1/my/deliveries")
        self.assertEqual(deliveries.status_code, 200, deliveries.content)
        [assigned] = deliveries.json()["items"]
        self.assertEqual(assigned["id"], created.json()["id"])

        for row in (created.json(), assigned):
            window = row["delivery_window"]
            self.assertIsNotNone(window)
            self.assertEqual(window["name"], "Повторная доставка")
            for field in ("starts_at", "ends_at"):
                self.assertEqual(datetime.fromisoformat(window[field]), datetime.fromisoformat(self.retry[field]))
        self.order.refresh_from_db()
        self.assertEqual(self.order.pricing["delivery_window"], original)

    @override_settings(BARKAD_DEMO=True)
    def test_buyer_tracks_rescheduled_window_on_site_and_mobile_api(self):
        now = timezone.now()
        original = {
            "name": "Первоначальный интервал",
            "starts_at": (now - timedelta(hours=3)).isoformat(),
            "ends_at": (now - timedelta(hours=2)).isoformat(),
        }
        self.order.pricing = {"delivery_window": original}
        self.order.save(update_fields=["pricing"])
        api_url = f"/api/v1/orders/{self.order.pk}"
        page_url = f"/account/orders/{self.order.pk}/"
        self.client.force_login(self.buyer)
        self.assertContains(self.client.get(page_url), original["name"])
        profile = CustomerProfile.objects.create(user=self.buyer, language="ky")
        self.assertContains(self.client.get(page_url), original["name"])
        profile.language = "ru"
        profile.save(update_fields=["language"])
        self.assertEqual(self.receive(2).status_code, 200)
        schedule = self.retry | {
            "starts_at": (now + timedelta(hours=2)).replace(second=0, microsecond=0).isoformat(),
            "ends_at": (now + timedelta(hours=3)).replace(second=0, microsecond=0).isoformat(),
        }
        created = self.post("logist", self.path, schedule)
        self.assertEqual(created.status_code, 201, created.content)

        self.client.force_login(self.buyer)
        bearer = {"HTTP_AUTHORIZATION": "Bearer " + new_session(self.buyer)["token"]}
        response = Client().get(api_url, **bearer)
        self.assertEqual(response.status_code, 200, response.content)
        tracking = response.json()["tracking"]
        self.assertEqual(tracking["stage"], "retry")
        self.assertIn("delivery_fail", [event["event"] for event in tracking["events"]])
        window = tracking["delivery_window"]
        self.assertEqual(window["name"], "Повторная доставка")
        page = self.client.get(page_url)
        self.assertContains(page, "Повторная доставка ·")
        profile.language = "ky"
        profile.save(update_fields=["language"])
        kyrgyz = self.client.get(page_url)
        self.assertContains(kyrgyz, '<html lang="ky">')
        self.assertContains(kyrgyz, "Кайра жеткирүү ·")
        self.assertNotContains(kyrgyz, "Повторная доставка ·")
        self.assertEqual(window["name_ky"], "Кайра жеткирүү")
        self.assertNotContains(page, original["name"])
        for field in ("starts_at", "ends_at"):
            expected = datetime.fromisoformat(schedule[field])
            self.assertEqual(datetime.fromisoformat(window[field]), expected)
            self.assertContains(page, timezone.localtime(expected).strftime("%d.%m.%Y %H:%M"))

    @override_settings(BARKAD_DEMO=True)
    def test_redelivery_notification_reaches_assignee_and_buyer_with_separate_read_status(self):
        self.assertEqual(self.receive(2).status_code, 200)
        created = self.post("logist", self.path, self.retry)
        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual(self.post("logist", self.path, self.retry).status_code, 409)
        inbox = "/api/v1/notifications"
        assignment = Audit.objects.get(order=self.order, action="delivery_retry")
        read_path = f"/notifications/{assignment.pk}/read"

        self.client.force_login(self.users["courier"])
        previous = self.client.get(inbox)
        self.assertEqual(previous.status_code, 200, previous.content)
        self.assertNotIn(assignment.pk, [event["id"] for event in previous.json()["items"]])
        self.assertEqual(self.post("courier", read_path, {}).status_code, 404)

        self.client.force_login(self.users["next"])
        assigned = self.client.get(inbox)
        self.assertEqual(assigned.status_code, 200, assigned.content)
        events = [event for event in assigned.json()["items"] if event["event"] == "delivery_retry"]
        self.assertEqual(len(events), 1, assigned.content)
        event = events[0]
        self.assertEqual(event["id"], assignment.pk)
        self.assertEqual(event["order_id"], str(self.order.pk))
        self.assertEqual(event["label"], "Назначена повторная доставка")
        self.assertNotIn(self.retry["reason"], str(event))
        self.assertFalse(event["read"])
        self.assertEqual(self.post("next", read_path, {}).status_code, 200)
        assigned_items = self.client.get(inbox).json()["items"]
        self.assertTrue(next(event for event in assigned_items if event["id"] == assignment.pk)["read"])

        self.client.force_login(self.buyer)
        buyer_items = self.client.get(inbox).json()["items"]
        self.assertFalse(next(event for event in buyer_items if event["id"] == assignment.pk)["read"])

    @override_settings(BARKAD_DEMO=True)
    def test_office_retry_preserves_selected_attempt_and_form_after_invalid_interval(self):
        self.assertEqual(self.receive(2).status_code, 200)
        self.client.force_login(self.users["logist"])
        url = f"{reverse('delivery_control')}?delivery_id={self.first.pk}&status=failed&current=1"
        now = timezone.localtime()
        start, end = ((now + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M") for hours in (2, 3))
        reason = "Новое время согласовано с покупателем"
        fields = self.retry | {"delivery_id": self.first.pk, "starts_at": start, "ends_at": start, "reason": reason}

        invalid = self.client.post(url, fields)
        self.assertContains(invalid, "Начало интервала должно быть в будущем, окончание — позже начала.", status_code=400)
        self.assertContains(invalid, "Интервал по Бишкеку", status_code=400)
        self.assertContains(invalid, f'type="search" name="delivery_id" maxlength="36" value="{self.first.pk}"',
                            status_code=400)
        self.assertContains(invalid, '<details open>', status_code=400)
        self.assertContains(invalid, f'<option value="{self.users["next"].pk}" selected>next</option>',
                            status_code=400, html=True)
        for field in ("starts_at", "ends_at"):
            self.assertContains(invalid, f'name="{field}" type="datetime-local" value="{start}"', status_code=400)
        self.assertContains(invalid, f'value="{reason}"', status_code=400)
        self.first.refresh_from_db()
        self.assertTrue(self.first.is_current)
        self.assertFalse(self.order.delivery_attempts.filter(attempt=2).exists())
        self.assertFalse(Audit.objects.filter(order=self.order, action="delivery_retry").exists())

        corrected = self.client.post(url, fields | {"ends_at": end})
        second = self.order.delivery_attempts.get(attempt=2)
        self.assertRedirects(corrected, reverse("delivery_control", query={"delivery_id": second.pk}))
        self.assertEqual(second.assignee_id, self.users["next"].pk)
        self.assertEqual(timezone.localtime(second.retry_starts_at).strftime("%Y-%m-%dT%H:%M"), start)
        self.assertEqual(timezone.localtime(second.retry_ends_at).strftime("%Y-%m-%dT%H:%M"), end)

    @override_settings(BARKAD_DEMO=True)
    def test_office_retry_opens_new_attempt_with_link_to_its_order_history(self):
        self.assertEqual(self.receive(2).status_code, 200)
        other_order = Order.objects.create(user=self.buyer, idempotency_key="unrelated", request_hash="hash",
                                           total_minor=600, status="confirmed")
        Delivery.objects.create(order=other_order, assignee=self.users["next"])
        self.client.force_login(self.users["logist"])
        url = reverse("delivery_control")
        old_attempt = (f"{url}?delivery_id={self.first.pk}&status=failed&current=1"
                       f"&assignee_id={self.users['courier'].pk}")
        self.assertContains(self.client.get(old_attempt), "Назначить повторную доставку")
        created = self.client.post(old_attempt, self.retry | {"delivery_id": self.first.pk})
        second = Delivery.objects.get(order=self.order, attempt=2)
        self.assertRedirects(created, f"{url}?delivery_id={second.pk}")
        page = self.client.get(created.url)
        history = f"{url}?order_id={self.order.pk}"
        self.assertContains(page, "Попытка 2")
        self.assertNotContains(page, "Попытка 1")
        self.assertContains(page, f'<a href="{history}">Все попытки заказа</a>', html=True)
        for role in ("logist", "director"):
            with self.subTest(role=role):
                self.client.force_login(self.users[role])
                attempts = self.client.get(history)
                self.assertContains(attempts, "Попытка 1")
                self.assertContains(attempts, "Сбой доставки")
                self.assertContains(attempts, "Попытка 2")
                self.assertNotContains(attempts, str(other_order.pk))
        self.assertEqual(self.client.get(url, {"order_id": "invalid"}).status_code, 400)

    @override_settings(BARKAD_DEMO=True)
    def test_sales_card_shows_scoped_cold_chain_for_both_delivery_attempts(self):
        base = f"/warehouse-returns/{self.returned.pk}"
        received = self.post("warehouse", base + "/receive", {
            "version": 1, "actual_lines": [{"sku": "P", "quantity": 2, "condition": "intact"}],
            "minutes_outside_storage": 0,
        })
        self.assertEqual(received.status_code, 200, received.content)
        for version, decision, value in ((2, "recheck", "-14"), (3, "redelivery", "-17,25")):
            assessed = self.post("quality", base + "/quality", {
                "version": version, "decision": decision, "reason": "Упаковка цела", "temperature_c": value,
            })
            self.assertEqual(assessed.status_code, 200, assessed.content)

        created = self.post("logist", self.path, self.retry)
        self.assertEqual(created.status_code, 201, created.content)
        delivery = f"/deliveries/{created.json()['id']}/actions"
        picking = f"/picking-tasks/{self.order.pk}"
        version = Picking.objects.get(order=self.order).version
        packaging = {"packaging_intact": True, "label_readable": True}
        for suffix, actor, data in (
            ("actions", "warehouse", {"action": "start", "version": version}),
            ("actions", "warehouse", {"action": "submit", "version": version + 1,
                                      "actual_lines": [{"sku": "P", "quantity": 2}], "packaging": packaging}),
            ("quality", "quality", {"version": version + 2, "decision": "accept", "reason": "Проверено",
                                    "inspection": packaging | {"items_match": True, "quantity_verified": True},
                                    "temperature_c": "-20"}),
        ):
            result = self.post(actor, f"{picking}/{suffix}", data)
            self.assertEqual(result.status_code, 200, result.content)
        collected = self.post("next", delivery, {"version": 1, "action": "collect", "places": 1,
            "actual_lines": [{"sku": "P", "quantity": 2}], "temperature_c": "-19,50"})
        self.assertEqual(collected.status_code, 200, collected.content)
        self.client.force_login(self.users["warehouse"])
        confirmed = self.client.post(reverse("shipping_office"), {"id": created.json()["id"], "version": 2,
                                       "decision": "confirm", "temperature_c": "-19"})
        self.assertEqual(confirmed.status_code, 302, confirmed.content)
        self.assertEqual(self.post("next", delivery, {"version": 3, "action": "depart"}).status_code, 200)
        delivered = self.post("next", delivery, {"version": 4, "action": "deliver",
                              "reason": "Заказ принят", "temperature_c": "-18"})
        self.assertEqual(delivered.status_code, 200, delivered.content)

        url = reverse("sales_order", args=[self.order.pk])
        self.client.force_login(self.users["director"])
        page = self.client.get(url)
        self.assertContains(page, "Холодовая цепь")
        self.assertContains(page, "Вне условий хранения 0 мин")
        self.assertContains(page, "Разрешить повторную доставку")
        self.assertContains(page, '<time datetime=', count=9)
        groups = page.context["cold_chain"]
        self.assertEqual([(group["attempt"], [(row["actor"], row["temperature"]) for row in group["events"]])
                          for group in groups], [
            (1, [("quality", Decimal("-18.50")), ("courier", Decimal("-15.25")), ("warehouse", None),
                 ("quality", Decimal("-14")), ("quality", Decimal("-17.25"))]),
            (2, [("quality", Decimal("-20")), ("next", Decimal("-19.50")), ("warehouse", Decimal("-19")),
                 ("next", Decimal("-18"))]),
        ])
        chain = reverse("order_cold_chain", args=[self.order.pk])
        monitor = reverse("delivery_control")
        second_id = created.json()["id"]
        for role in ("logist", "director"):
            with self.subTest(role=role):
                self.client.force_login(self.users[role])
                second_url = f"{chain}?delivery_id={second_id}"
                self.assertContains(self.client.get(monitor, {"delivery_id": second_id}), f'href="{second_url}"')
                specific = self.client.get(second_url)
                self.assertContains(specific, "Попытка доставки 2")
                self.assertContains(specific, "Температура -19,50 °C")
                self.assertNotContains(specific, "Попытка доставки 1")
                self.assertNotContains(specific, "-15,25 °C")
                self.assertContains(specific, f'href="{monitor}?delivery_id={second_id}"')
                self.assertContains(self.client.get(chain, {"delivery_id": self.first.pk}), "Температура -15,25 °C")
                self.assertEqual(self.client.get(chain, {"delivery_id": self.order.pk}).status_code, 404)
                self.assertEqual(self.client.get(chain, {"delivery_id": "invalid"}).status_code, 404)
        self.client.force_login(self.users["quality"])
        self.assertEqual(self.client.get(chain, {"delivery_id": second_id}).status_code, 404)
        self.client.force_login(self.users["manager"])
        self.assertContains(self.client.get(url), "Холодовая цепь")
        for user in (self.buyer, self.users["courier"], self.users["logist"]):
            self.client.force_login(user)
            self.assertNotContains(self.client.get(url), "Холодовая цепь", status_code=403)
        company = Company.objects.create(name="Чужая компания", manager=self.users["director"])
        Order.objects.filter(pk=self.order.pk).update(site=Site.objects.create(company=company, name="Чужая точка"))
        self.client.force_login(self.users["manager"])
        self.assertNotContains(self.client.get(url), "Холодовая цепь", status_code=404)

    def test_workspaces_link_to_read_only_cold_chain_with_role_scope(self):
        history = f"/office/orders/{self.order.pk}/cold-chain/"
        card = reverse("sales_order", args=[self.order.pk])
        without_return = Order.objects.create(user=self.buyer, address="Другой адрес", total_minor=600,
                                               idempotency_key="no-return", request_hash="hash")
        other_delivery = Delivery.objects.create(order=without_return, assignee=self.users["courier"])
        other_history = f"/office/orders/{without_return.pk}/cold-chain/"
        workspaces = {"logist": reverse("delivery_control"), "quality": reverse("return_office")}
        for role, workspace in workspaces.items():
            with self.subTest(role=role):
                self.client.force_login(self.users[role])
                exact = f"{history}?delivery_id={self.first.pk}"
                self.assertContains(self.client.get(workspace), f'href="{exact}"')
                self.assertContains(self.client.get(history), "Температура -15,25 °C")
                page = self.client.get(exact)
                self.assertContains(page, "Холодовая цепь")
                self.assertContains(page, "Температура -15,25 °C")
                filter_key = "delivery_id" if role == "logist" else "return_q"
                self.assertContains(page, f'href="{workspace}?{filter_key}={self.first.pk}"')
                self.assertNotContains(page, self.order.contact)
                self.assertNotContains(page, '<dt>Оплата</dt>')
                self.assertEqual(self.client.get(card).status_code, 403)
                self.assertEqual(self.client.post(history, {"temperature_c": "0"}).status_code, 405)
        self.assertEqual(self.client.get(other_history).status_code, 404)
        self.client.force_login(self.users["logist"])
        empty = self.client.get(other_history, {"delivery_id": other_delivery.pk})
        self.assertContains(empty, "Попытка доставки 1")
        self.assertContains(empty, "Замеров пока нет.")
        self.assertEqual(self.client.get(history, {"delivery_id": other_delivery.pk}).status_code, 404)
        Delivery.objects.filter(order=without_return).update(status="cancelled")
        self.assertEqual(self.client.get(other_history).status_code, 404)
        for user in (self.buyer, self.users["courier"], self.users["warehouse"]):
            self.client.force_login(user)
            self.assertNotContains(self.client.get(history), "-15,25 °C", status_code=403)

    def test_director_can_review_warehouse_returns_with_filters(self):
        queue_item = UnidentifiedReturn.objects.create(
            registered_by=self.users["warehouse"], reported_product="Учебный возврат", quantity=3,
            condition="unknown", notes="Поставка уточняется",
        )
        url = reverse("return_office")
        self.client.force_login(self.users["director"])
        self.assertContains(self.client.get(reverse("sales_order", args=[self.order.pk])), f'href="{url}"')
        expected = self.client.get(url, {"return_q": str(self.first.pk), "return_status": "expected"})
        self.assertContains(expected, str(self.order.pk))
        self.assertContains(expected, "Ожидаемые позиции")
        self.assertContains(expected, "P × 2")
        self.assertContains(expected, queue_item.reported_product)
        self.assertContains(expected, "Температура при завершении доставки -15,25 °C")
        self.assertNotContains(self.client.get(url, {"return_status": "assessed"}), str(self.first.pk))
        self.assertNotIn('method="post"', expected.content.decode().split("<main", 1)[1].split("</main>", 1)[0])
        self.assertEqual(self.client.get("/api/v1/warehouse-returns").status_code, 200)
        self.assertEqual(self.receive(2).status_code, 200)
        self.client.force_login(self.users["director"])
        assessed = self.client.get(url, {"return_q": str(self.order.pk), "return_status": "assessed"})
        self.assertContains(assessed, "Оценка качества проведена")
        self.assertContains(assessed, "Упаковка цела")
        history_url = reverse("sales_order", args=[self.order.pk]) + "#order-cold-chain"
        self.assertContains(assessed, f'href="{history_url}"')
        for user in (self.users["manager"], self.users["logist"], self.buyer):
            with self.subTest(user=user):
                self.client.force_login(user)
                self.assertEqual(self.client.get(url).status_code, 403)

    def test_director_cannot_change_warehouse_returns(self):
        url = reverse("return_office")
        self.client.force_login(self.users["director"])
        self.assertEqual(self.client.post(url, {
            "id": self.returned.pk, "version": 1, "quantity": 2, "condition": "intact", "reason": "Приёмка",
        }).status_code, 403)
        self.assertEqual(self.client.post(url, {
            "flow": "register_unidentified", "quantity": 1, "notes": "Тестовая запись",
        }).status_code, 403)
        self.assertEqual(self.post("director", f"/warehouse-returns/{self.returned.pk}/receive", {
            "version": 1, "actual_lines": [{"sku": "P", "quantity": 2, "condition": "intact"}], "reason": "Приёмка",
        }).status_code, 403)
        self.returned.refresh_from_db()
        self.assertEqual(self.returned.status, "expected")
        self.assertEqual(self.returned.version, 1)
        self.assertFalse(UnidentifiedReturn.objects.exists())

    def test_short_return_cannot_be_reused_for_the_full_order(self):
        rejected = self.receive(1)
        self.assertEqual(rejected.status_code, 409, rejected.content)
        self.assertEqual(self.post("logist", self.path, self.retry).status_code, 409)
        self.assertEqual(Delivery.objects.filter(order=self.order).count(), 1)
