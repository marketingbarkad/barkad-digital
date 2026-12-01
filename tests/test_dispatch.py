from datetime import datetime, timezone as utc_timezone

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from commerce.access import new_session
from commerce.models import Audit, Company, Delivery, Membership, Order, OrderLine, Outbox, Picking, Product, RetailReceipt, Site, StaffProfile


from .test_shipping import receive_full_handoff


API = "/api/v1"


class DispatchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.logist = users.objects.create_user("logist")
        cls.courier = users.objects.create_user("courier")
        cls.other_courier = users.objects.create_user("other")
        cls.expediter = users.objects.create_user("expediter")
        cls.warehouse = users.objects.create_user("warehouse")
        cls.other_warehouse = users.objects.create_user("other-wh")
        cls.quality = users.objects.create_user("quality")
        cls.buyer = users.objects.create_user("buyer")
        cls.manager = users.objects.create_user("manager")
        StaffProfile.objects.create(user=cls.manager, role="manager")
        for user, role in [(cls.logist, "logist"), (cls.courier, "courier"), (cls.other_courier, "courier"),
                           (cls.expediter, "expediter"), (cls.warehouse, "warehouse"), (cls.quality, "quality"),
                           (cls.other_warehouse, "warehouse")]:
            StaffProfile.objects.create(user=user, role=role)
        cls.product = Product.objects.create(sku="M", name="Манты", external_id="SKU1", category="Заморозка",
                                             unit="уп", available=20, retail_price_minor=4300)

    def order(self, key, *, partner=False):
        site = Site.objects.create(company=Company.objects.create(name="Тест"), name="Точка") if partner else None
        result = Order.objects.create(user=self.buyer, site=site, address="Бишкек, учебная улица",
                                      contact="+996555010101", total_minor=8600, payment_method="cash_on_delivery",
                                      request_hash="fingerprint", idempotency_key=key, status="confirmed",
                                      exchange_status="acknowledged")
        OrderLine.objects.create(order=result, product=self.product, sku="M", name="Манты", unit="уп",
                                 quantity=2, unit_price_minor=4300)
        Picking.objects.create(order=result)
        return result

    def post(self, path, body):
        return self.client.post(API + path, body, content_type="application/json")

    def plan_payload(self, *orders):
        return {"name":"Утренняя смена", "day":timezone.localdate().isoformat(), "shift":"Утро", "vehicle":"Тест-01",
                "channel":"b2c", "capacity":2, "assignee_id":self.courier.pk,
                "order_ids":[str(order.pk) for order in orders]}

    def test_delivery_staff_context_has_a_stable_device_storage_account(self):
        for employee in (self.courier, self.expediter):
            with self.subTest(employee=employee):
                for _ in range(2):
                    token = new_session(employee)["token"]
                    response = self.client.get(API + "/me/contexts", HTTP_AUTHORIZATION=f"Bearer {token}")
                    self.assertEqual(response.status_code, 200, response.content)
                    self.assertEqual(response.json().get("account_id"), employee.pk)

    def test_wholesale_route_allows_only_eligible_replacements_and_moves_mobile_access(self):
        users = get_user_model().objects
        replacement = users.create_user("reserve-expediter")
        inactive = users.create_user("inactive-expediter", is_active=False)
        for account in (replacement, inactive):
            StaffProfile.objects.create(user=account, role="expediter")
        wholesale = self.order("role-scoped-route", partner=True)
        self.client.force_login(self.logist)
        data = self.plan_payload(wholesale) | {"channel": "b2b"}
        self.assertEqual(self.post("/delivery-plans", data).status_code, 404)
        self.assertFalse(Delivery.objects.filter(order=wholesale).exists())
        created = self.post("/delivery-plans", data | {"assignee_id": self.expediter.pk})
        self.assertEqual(created.status_code, 201, created.content)
        plan = created.json()
        stop = plan["stops"][0]
        path = f"/delivery-plans/{plan['id']}"
        duplicate = self.post("/routes", {"order_id": str(wholesale.pk), "assignee_id": replacement.pk})
        self.assertEqual(duplicate.status_code, 409, duplicate.content)
        change = {"version": plan["version"], "reason": "Замена на смене"}
        for ineligible in (self.courier, inactive):
            denied = self.post(path + "/reassign", change | {"assignee_id": ineligible.pk})
            self.assertEqual(denied.status_code, 404, denied.content)

        def mobile(account):
            return {"HTTP_AUTHORIZATION": "Bearer " + new_session(account)["token"]}

        courier_headers = mobile(self.courier)
        old_headers, new_headers = mobile(self.expediter), mobile(replacement)
        self.assertEqual(self.client.get(API + path, **courier_headers).status_code, 404)
        self.assertEqual(self.client.get(API + path, **old_headers).status_code, 200)
        self.assertEqual(self.client.get(API + path, **new_headers).status_code, 404)
        page = self.client.get("/office/delivery-plans/", {"plan": plan["id"]})
        self.assertContains(page, "Новый исполнитель")
        options = page.content.decode().split("Новый исполнитель", 1)[1].split("</select>", 1)[0]
        self.assertIn(f'<option value="{replacement.pk}">', options)
        for ineligible in (self.courier, self.other_courier, inactive, self.expediter):
            self.assertNotIn(f'<option value="{ineligible.pk}">', options)

        changed = self.post(path + "/reassign", change | {"assignee_id": replacement.pk})
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assertEqual(changed.json()["stops"][0]["id"], stop["id"])
        self.assertEqual(self.post(path + "/reassign", change | {"assignee_id": self.expediter.pk}).status_code, 409)
        self.assertEqual(self.client.get(API + path, **old_headers).status_code, 404)
        self.assertEqual(self.client.get(API + path, **new_headers).status_code, 200)
        self.assertEqual(self.client.get(API + "/my/deliveries", **old_headers).json()["items"], [])
        new_deliveries = self.client.get(API + "/my/deliveries", **new_headers).json()["items"]
        self.assertEqual([item["id"] for item in new_deliveries], [stop["id"]])
        self.assertEqual(list(Delivery.objects.filter(order=wholesale, is_current=True)
                              .values_list("assignee_id", flat=True)), [replacement.pk])

    def test_multi_stop_plan_is_atomic_and_reorders_before_pickup(self):
        first, second, wholesale = self.order("first"), self.order("other"), self.order("wholesale", partner=True)
        self.client.force_login(self.logist)
        invalid = self.post("/delivery-plans", self.plan_payload(first, wholesale))
        self.assertEqual(invalid.status_code, 409)
        self.assertFalse(Delivery.objects.exists())
        plan = self.post("/delivery-plans", self.plan_payload(first, second))
        self.assertEqual(plan.status_code, 201, plan.content)
        body = plan.json()
        plan_path = "/delivery-plans/" + body["id"]
        self.assertEqual([stop["order_id"] for stop in body["stops"]], [str(first.pk), str(second.pk)])
        reverse = {"version": 1, "order_ids": [str(second.pk), str(first.pk)], "reason": "Приоритет точки"}
        reordered = self.post(plan_path + "/reorder", reverse)
        self.assertEqual(reordered.status_code, 200, reordered.content)
        self.assertEqual(reordered.json()["stops"][0]["order_id"], str(second.pk))
        self.assertEqual(self.post(plan_path + "/reorder", reverse).status_code, 409)
        self.client.force_login(self.other_courier)
        self.assertEqual(self.client.get(API + plan_path).status_code, 404)
        self.client.force_login(self.courier)
        self.assertEqual(self.client.get(API + "/my/deliveries").json()["items"][0]["position"], 1)
        self.assertEqual(self.client.get(API + plan_path).status_code, 200)
        Picking.objects.filter(order=second).update(status="ready")
        stop = reordered.json()["stops"][0]
        receive_full_handoff(self.client, self.warehouse, Delivery.objects.get(pk=stop["id"]))
        self.client.force_login(self.logist)
        self.assertEqual(self.post(plan_path + "/reorder", {**reverse, "version":2}).status_code, 409)

    def test_confirmed_cancellation_updates_route_and_notifies_only_the_original_assignee(self):
        first, second = self.order("cancel-stop"), self.order("keep-stop")
        self.client.force_login(self.logist)
        route = self.post("/delivery-plans", self.plan_payload(first, second)).json()
        path = f"/delivery-plans/{route['id']}"
        self.client.force_login(self.buyer)
        request = self.client.post(API + f"/orders/{first.pk}/cancel", {"version": 1, "reason": "Не нужен"},
                                   content_type="application/json", HTTP_IDEMPOTENCY_KEY="cancel-stop")
        self.assertEqual(request.status_code, 202, request.content)
        decision_path = f"/cancellations/{request.json()['id']}/decision"
        result = {"version": 2, "action": "confirm_external", "reason": "Сверено с учётом, документ Т-15"}
        self.assertEqual(self.post(decision_path, result).status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.post(decision_path, {"version": 1, "action": "external", "reason": "На сверку"}).status_code, 200)
        self.client.force_login(self.courier)
        self.assertEqual(len(self.client.get(API + path).json()["stops"]), 2)
        feed = self.client.get(API + "/notifications")
        self.assertEqual(feed.status_code, 200, feed.content)
        self.assertEqual(feed.json()["items"], [])
        self.client.force_login(self.manager)
        self.assertContains(self.client.get("/office/support/"), 'value="confirm_external"')
        confirmed = self.post(decision_path, result)
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        self.assertEqual(confirmed.json()["status"], "cancelled")
        self.assertEqual(self.post(decision_path, result).status_code, 409)
        first.refresh_from_db()
        self.assertEqual((first.status, first.payment_status), ("cancelled", "unpaid"))
        self.assertEqual(first.picking.status, "cancelled")
        self.assertFalse(first.lines.filter(held=True).exists())
        self.client.force_login(self.courier)
        updated = self.client.get(API + path).json()
        self.assertEqual(updated["version"], 2)
        self.assertEqual([(item["order_id"], item["position"]) for item in updated["stops"]], [(str(second.pk), 1)])
        self.assertEqual([item["order_id"] for item in self.client.get(API + "/my/deliveries").json()["items"]],
                         [str(second.pk)])
        self.assertEqual(self.post(f"/deliveries/{route['stops'][0]['id']}/actions", {"version": 1, "action": "collect"}).status_code, 404)
        items = self.client.get(API + "/notifications").json()["items"]
        self.assertEqual([(item["order_id"], item["event"], item["read"]) for item in items],
                         [(str(first.pk), "delivery_plan_cancel", False)])
        self.assertNotIn("reason", items[0])
        read_path = f"/notifications/{items[0]['id']}/read"
        self.assertEqual(self.post(read_path, {}).status_code, 200)
        self.assertTrue(self.client.get(API + "/notifications").json()["items"][0]["read"])
        self.client.force_login(self.logist)
        self.assertContains(self.client.get(f"/office/delivery-plans/?plan={route['id']}"), "Точка отменена")
        change = self.post(path + "/reassign", {"version": 2, "assignee_id": self.other_courier.pk, "reason": "Замена"})
        self.assertEqual(change.status_code, 200, change.content)
        self.client.force_login(self.other_courier)
        feed = self.client.get(API + "/notifications")
        self.assertEqual(feed.status_code, 200, feed.content)
        self.assertEqual(feed.json()["items"], [])
        self.assertEqual(self.post(read_path, {}).status_code, 404)
        self.client.force_login(self.buyer)
        events = [item["event"] for item in self.client.get(API + "/notifications").json()["items"]]
        self.assertIn("order_cancel_external", events)
        self.assertNotIn("delivery_plan_cancel", events)

    def test_route_cancellation_requires_reconciliation_and_untouched_fulfillment(self):
        order = self.order("already-collected", partner=True)
        self.client.force_login(self.logist)
        route = self.post("/delivery-plans", self.plan_payload(order) | {"channel": "b2b",
                          "assignee_id": self.expediter.pk}).json()
        row = order.cancellations.create(user=self.buyer, reason="Отмена", idempotency_key="after-pickup")
        url = f"/cancellations/{row.pk}/decision"
        self.client.force_login(self.manager)
        decision = {"version": 1, "action": "confirm_external", "reason": "Сверено с учётом"}
        self.assertEqual(self.post(url, decision).status_code, 409)
        self.assertEqual(self.post(url, decision | {"action": "external"}).status_code, 200)
        Picking.objects.filter(order=order).update(status="ready")
        self.client.force_login(self.expediter)
        stop = route["stops"][0]
        receive_full_handoff(self.client, self.warehouse, Delivery.objects.get(pk=stop["id"]))
        self.client.force_login(self.manager)
        self.assertEqual(self.post(url, decision | {"version": 2}).status_code, 409)
        row.refresh_from_db()
        self.assertEqual(row.status, "external_pending")
        self.client.force_login(self.expediter)
        updated = self.client.get(API + f"/delivery-plans/{route['id']}").json()
        self.assertEqual(updated["version"], 1)
        self.assertEqual(updated["stops"][0]["status"], "collected")
        feed = self.client.get(API + "/notifications")
        self.assertEqual(feed.status_code, 200, feed.content)
        self.assertEqual(feed.json()["items"], [])

    def test_partner_sees_confirmed_cancellation_and_expediter_gets_the_notice(self):
        order = self.order("partner-cancel", partner=True)
        Membership.objects.create(user=self.buyer, site=order.site)
        self.client.force_login(self.logist)
        route = self.post("/delivery-plans", self.plan_payload(order) | {"channel": "b2b",
                          "assignee_id": self.expediter.pk}).json()
        row = order.cancellations.create(user=self.buyer, reason="Отмена", idempotency_key="partner-cancel",
                                         status="external_pending")
        self.client.force_login(self.manager)
        result = self.client.post("/office/support/", {"id": str(row.pk), "flow": "cancellation", "version": 1,
                                  "action": "confirm_external", "reason": "Отмена отражена в учёте"})
        self.assertRedirects(result, "/office/support/")
        self.client.force_login(self.expediter)
        self.assertEqual(self.client.get(API + f"/delivery-plans/{route['id']}").json()["stops"], [])
        self.assertEqual(self.client.get(API + "/notifications").json()["items"][0]["order_id"], str(order.pk))
        self.client.force_login(self.buyer)
        page = self.client.get(f"/business/account/orders/{order.pk}/")
        self.assertContains(page, "Отмена подтверждена")
        self.assertNotContains(page, "Отклонён")

    def test_assigned_route_includes_saved_window_and_partner_point(self):
        wholesale = self.order("route-point", partner=True)
        wholesale.pricing = {"delivery_window": {"name": "Утро", "starts_at": "2026-11-25T04:00:00+00:00",
                                                  "ends_at": "2026-11-25T06:00:00+00:00", "fee_minor": 90}}
        wholesale.save(update_fields=("pricing",))
        self.client.force_login(self.logist)
        day = timezone.localdate().isoformat()
        result = self.post("/delivery-plans", {**self.plan_payload(wholesale), "channel": "b2b", "day": day,
                                               "assignee_id": self.expediter.pk})
        self.assertEqual(result.status_code, 201, result.content)
        self.client.force_login(self.expediter)
        item = self.client.get(API + "/my/deliveries").json()["items"][0]
        self.assertEqual(item["site_name"], wholesale.site.name)
        self.assertEqual(item["plan_day"], day)
        self.assertEqual(item["order_id"], str(wholesale.pk))
        self.assertEqual(item["delivery_window"], {"name": "Утро", "starts_at": "2026-11-25T04:00:00+00:00",
                                                   "ends_at": "2026-11-25T06:00:00+00:00"})
        self.client.force_login(self.other_courier)
        self.assertEqual(self.client.get(API + "/my/deliveries").json()["items"], [])
        self.assertEqual(self.client.get(API + "/delivery-plans/" + result.json()["id"]).status_code, 404)

    def test_assigned_picker_counts_and_supervised_quality(self):
        order = self.order("pick")
        url = f"/picking-tasks/{order.pk}"
        self.client.force_login(self.warehouse)
        assigned = self.post(url + "/assign", {"version":1,"assignee_id":self.warehouse.pk,"quality_required":True})
        self.assertEqual(assigned.status_code, 200, assigned.content)
        self.client.force_login(self.other_warehouse)
        self.assertEqual(self.client.get(API + "/picking-tasks").json()["items"], [])
        self.assertEqual(self.post(url + "/actions", {"version":2,"action":"start"}).status_code, 404)
        self.client.force_login(self.warehouse)
        self.assertEqual(self.post(url + "/actions", {"version":2,"action":"start"}).status_code, 200)
        self.assertEqual(self.post(url + "/actions", {"version":3,"action":"ready"}).status_code, 409)
        packaging = {"packaging_intact": True, "label_readable": True}
        pending = self.post(url + "/actions", {"version": 3, "action": "submit", "packaging": packaging,
                                               "actual_lines": [{"sku": "M", "quantity": 2}]})
        self.assertEqual(pending.status_code, 200, pending.content)
        self.assertEqual(pending.json()["status"], "quality_pending")
        self.assertEqual(self.post(url + "/quality", {"version":4,"decision":"accept","reason":"Осмотрено"}).status_code, 403)
        self.client.force_login(self.quality)
        result = self.post(url + "/quality", {
            "version": 4, "decision": "accept", "reason": "Осмотрено",
            "inspection": {**packaging, "items_match": True, "quantity_verified": True},
        })
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["status"], "ready")
        self.product.refresh_from_db()
        self.assertEqual(self.product.available, 20)


    def test_delivery_retry_replays_one_result_and_preserves_current_assignment(self):
        order = self.order("retry")
        delivery = Delivery.objects.create(order=order, assignee=self.courier, status="in_transit", version=3)
        self.client.force_login(self.courier)
        url = f"{API}/deliveries/{delivery.pk}/actions"
        data = {"version": 3, "action": "deliver", "reason": "Покупатель принял заказ"}
        options = {"content_type": "application/json", "HTTP_IDEMPOTENCY_KEY": "delivery-attempt-retry"}
        first = self.client.post(url, data, **options)
        self.assertEqual(first.status_code, 200, first.content)
        again = self.client.post(url, data, **options)
        self.assertEqual(again.status_code, 200, again.content)
        self.assertEqual(first.json(), again.json())
        self.assertEqual(delivery.order.audit.filter(action="delivery_deliver").count(), 1)
        self.assertEqual(delivery.order.audit.filter(action="order_deliver").count(), 1)
        conflict = self.client.post(url, data | {"reason": "Другое подтверждение"}, **options)
        self.assertEqual(conflict.json().get("code"), "idempotency_conflict")
        self.client.force_login(self.other_courier)
        self.assertEqual(self.client.post(url, data, **options).status_code, 404)

    def test_courier_payment_instructions_and_shift_report_separate_cash_from_payment_status(self):
        accepted, outstanding, online, foreign = [self.order(key) for key in ("cash", "waiting", "online", "foreign")]
        online.payment_method = "gopay"
        online.payment_status = "test_paid"
        online.save(update_fields=["payment_method", "payment_status"])
        for order in (accepted, outstanding, online, foreign):
            delivery = Delivery.objects.create(order=order, assignee=self.other_courier if order == foreign else self.courier,
                                               status="delivered")
            event = Audit.objects.create(order=order, delivery=delivery, actor=delivery.assignee,
                                         action="delivery_deliver", current="delivered")
            Audit.objects.filter(pk=event.pk).update(happened_at=datetime(2026, 11, 18, 18, tzinfo=utc_timezone.utc))
        RetailReceipt.objects.create(order=accepted, actor=self.logist, reference="test-cash-receipt")
        self.client.force_login(self.courier)
        records = self.client.get(API + "/my/deliveries").json()["items"]
        methods = {row["order_id"]: row["payment"] for row in records}
        self.assertEqual(methods[str(accepted.pk)]["cash_due_minor"], 0)
        self.assertEqual(methods[str(outstanding.pk)]["cash_due_minor"], 8600)
        self.assertEqual(methods[str(online.pk)]["cash_due_minor"], 0)
        self.assertEqual(methods[str(online.pk)]["status"], "test_paid")
        url = API + "/my/courier-report"
        response = self.client.get(url, {"day": "2026-11-19"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["totals"], {
            "deliveries": 3, "expected_cash_minor": 17200, "documented_cash_minor": 8600,
            "cash_needs_confirmation_minor": 8600, "online_deliveries": 1,
        })
        self.assertEqual(self.client.get(url, {"day": "2026-11-18"}).json()["totals"]["deliveries"], 0)
        self.client.force_login(self.expediter)
        self.assertEqual(self.client.get(url).status_code, 403)


    def test_receipt_can_be_recorded_without_an_active_marketing_campaign(self):
        order = self.order("ordinary-cash")
        order.status = "fulfilled"
        order.save(update_fields=["status"])
        Outbox.objects.create(order=order, payload={})
        accountant = get_user_model().objects.create_superuser("local-accountant")
        self.client.force_login(accountant)
        settings = "/office/marketing/referrals/"
        receipt = {"action": "confirm_cash", "order_id": str(order.pk), "receipt": "QA-no-promos"}
        self.assertEqual(self.client.post(settings, receipt).status_code, 302)
        self.assertEqual(self.client.post(settings, receipt).status_code, 302)
        self.assertEqual(RetailReceipt.objects.filter(order=order).count(), 1)
        self.assertEqual(self.client.post(settings, receipt | {"receipt": "different"}).status_code, 409)
        order.refresh_from_db()
        self.assertEqual(order.payment_status, "unpaid")
