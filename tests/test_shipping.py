from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from commerce.models import Audit, Company, Delivery, DeliveryPlan, Membership, Order, OrderLine, Outbox, Picking, Product, Site, StaffProfile


def receive_full_handoff(client, warehouse_user, delivery):
    result = client.post(f"/api/v1/deliveries/{delivery.pk}/actions", {
        "action": "collect", "version": delivery.version, "places": 1,
        "actual_lines": list(delivery.order.lines.values("sku", "quantity")),
    }, content_type="application/json")
    assert result.status_code == 200, result.content
    delivery.refresh_from_db()
    warehouse = Client()
    warehouse.force_login(warehouse_user)
    response = confirm_handoff(warehouse, delivery)
    assert response.status_code == 302, response.content
    delivery.refresh_from_db()


def confirm_handoff(client, delivery, *, decision="confirm", reason=""):
    return client.post("/office/shipping/", {
        "id": delivery.pk, "version": delivery.version, "decision": decision, "reason": reason,
    })


class ShippingTests(TestCase):
    office = "/office/shipping/"

    def setUp(self):
        users = get_user_model().objects
        self.staff = {}
        for username, role in (("warehouse", "warehouse"), ("other", "warehouse"), ("reserve", "courier"),
                               ("logist", "logist"), ("courier", "courier"), ("expediter", "expediter"),
                               ("director", "director")):
            user = users.create_user(username)
            StaffProfile.objects.create(user=user, role=role)
            self.staff[username] = user
        self.buyer = users.create_user("buyer")
        self.site = Site.objects.create(company=Company.objects.create(name="Barkad Partner"), name="Точка А")
        self.product = Product.objects.create(external_id="handoff", sku="BOX", name="Манты", retail_price_minor=50)

    def order(self, channel, status="ready"):
        order = Order.objects.create(user=self.buyer, site=self.site if channel == "b2b" else None,
                                     address="Учебный адрес", idempotency_key=f"{channel}-{status}",
                                     request_hash="hash", total_minor=100, status="confirmed")
        OrderLine.objects.create(order=order, product=self.product, sku="BOX", name="Манты",
                                 quantity=2, unit="шт", unit_price_minor=50)
        Picking.objects.create(order=order, assignee=self.staff["warehouse"], status=status, actual_lines={"BOX": 2})
        Outbox.objects.create(order=order, payload={}, state="acknowledged", external_id=f"1C-{channel}-{status}")
        return Delivery.objects.create(order=order, assignee=self.staff["expediter" if channel == "b2b" else "courier"])

    def login(self, name):
        client = Client()
        client.force_login(self.staff[name])
        return client

    def post(self, client, delivery, action="collect", **fields):
        key = fields.pop("key", "")
        headers = {"HTTP_IDEMPOTENCY_KEY": key} if key else {}
        return client.post(f"/api/v1/deliveries/{delivery.pk}/actions", {
            "action": action, "version": delivery.version, **fields,
        }, content_type="application/json", **headers)

    def test_invalid_handoff_schedule_preserves_order_filter_and_transport_notes(self):
        delivery = self.order("b2c")
        unrelated = self.order("b2b")
        url = f"{self.office}?order={delivery.order_id}&state=ready"
        logist = self.login("logist")
        fields = {"id": delivery.pk, "version": delivery.version, "decision": "schedule",
                  "transport_notes": "Хрупкая упаковка: термоконтейнер", "scheduled_at": "2027-01-21T25:00"}
        invalid = logist.post(url, fields)
        self.assertContains(invalid, 'role="alert"', status_code=400)
        self.assertContains(invalid, f'value="{delivery.order_id}"', status_code=400)
        self.assertContains(invalid, 'value="Хрупкая упаковка: термоконтейнер"', status_code=400)
        self.assertNotContains(invalid, str(unrelated.order_id), status_code=400)
        delivery.refresh_from_db()
        self.assertIsNone(delivery.handoff_scheduled_at)
        self.assertEqual(delivery.transport_notes, "")

        corrected = logist.post(url, fields | {"scheduled_at": "2027-01-21T09:00"})
        self.assertRedirects(corrected, url, fetch_redirect_response=False)
        self.assertContains(logist.get(corrected.url), "Хрупкая упаковка: термоконтейнер")

    def test_schedule_and_confirm_keep_filtered_shipment_in_view(self):
        delivery = self.order("b2c")
        unrelated = self.order("b2b")
        delivery.plan = DeliveryPlan.objects.create(
            name="Утренний маршрут", day=timezone.localdate(), shift="Утро", vehicle="Фургон",
            channel="b2c", capacity=1, assignee=delivery.assignee,
        )
        delivery.save(update_fields=["plan"])
        selected = f"order={delivery.order_id}&channel=b2c&plan={delivery.plan_id}"
        ready = f"{self.office}?{selected}&state=ready"
        logist = self.login("logist")
        scheduled = logist.post(ready, {
            "id": delivery.pk, "version": delivery.version, "decision": "schedule",
            "scheduled_at": "2027-01-21T09:00", "transport_notes": "Термоконтейнер",
        })
        self.assertRedirects(scheduled, ready, fetch_redirect_response=False)
        self.assertContains(logist.get(scheduled.url), "Термоконтейнер")
        delivery.refresh_from_db()
        received = self.post(self.login("courier"), delivery, places=1, temperature_c="-18.25",
                             actual_lines=[{"sku": "BOX", "quantity": 2}])
        self.assertEqual(received.status_code, 200)
        delivery.refresh_from_db()
        warehouse = self.login("warehouse")
        confirmed = warehouse.post(ready, {
            "id": delivery.pk, "version": delivery.version, "decision": "confirm", "temperature_c": "-18.75",
        })
        history = f"{self.office}?{selected}&state=handed_off"
        self.assertRedirects(confirmed, history, fetch_redirect_response=False)
        page = warehouse.get(confirmed.url)
        self.assertContains(page, delivery.order_id)
        self.assertContains(page, "Температура на складе -18,75 °C")
        self.assertNotContains(page, unrelated.order_id)
        self.assertNotContains(page, 'value="confirm"')
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, "collected")

    def test_shipping_permission_is_managed_separately_from_picking_dispatch(self):
        retail = self.order('b2c')
        partner = self.order('b2b')
        for delivery, role in ((retail, 'courier'), (partner, 'expediter')):
            receipt = self.post(self.login(role), delivery, places=1,
                                actual_lines=[{'sku': 'BOX', 'quantity': 2}])
            self.assertEqual(receipt.status_code, 200, receipt.content)
            delivery.refresh_from_db()

        employee = self.staff['other']
        shipper = self.login('other')
        admin = get_user_model().objects.create_superuser('demo-root')
        self.client.force_login(admin)
        access_url = f'/office/staff/{employee.pk}/'
        change = {'action': 'shipping_handoff', 'access': 'grant', 'version': 1, 'reason': 'Дежурство на отгрузке'}
        self.assertNotContains(shipper.get(self.office), retail.order_id)
        self.assertEqual(confirm_handoff(shipper, retail).status_code, 404)
        self.assertContains(self.client.get(access_url), 'Полномочия сотрудника отгрузки')
        self.assertRedirects(self.client.post(access_url, change), access_url)
        self.assertContains(shipper.get(self.office), 'Подтвердить передачу')
        self.assertEqual(shipper.get('/office/warehouse/analytics/').status_code, 403)
        assign = shipper.post(f'/api/v1/picking-tasks/{partner.order_id}/assign',
                              {'version': 1, 'assignee_id': self.staff['warehouse'].pk},
                              content_type='application/json')
        self.assertEqual(assign.status_code, 403)
        self.assertEqual(confirm_handoff(shipper, retail).status_code, 302)
        handoff = retail.handoffs.get(status='confirmed')
        self.assertEqual(handoff.collector_id, self.staff['courier'].pk)
        self.assertEqual(handoff.warehouse_user_id, employee.pk)
        self.assertEqual(Audit.objects.get(order=retail.order, action='picking_handoff').actor_id, employee.pk)

        revoke = {**change, 'access': 'revoke', 'version': 2, 'reason': 'Конец дежурства'}
        self.assertRedirects(self.client.post(access_url, revoke), access_url)
        self.assertNotContains(shipper.get(self.office), partner.order_id)
        self.assertEqual(confirm_handoff(shipper, partner).status_code, 404)
        self.assertEqual(list(employee.staff_profile.changes.values_list('action', 'current', 'actor_id')), [
            ('shipping_handoff', 'granted', admin.pk), ('shipping_handoff', 'not_granted', admin.pk),
        ])
        self.assertContains(self.client.get(access_url), 'Конец дежурства')

    def test_shipping_queue_filters_ready_orders_and_respects_roles(self):
        retail = self.order("b2c")
        partner = self.order("b2b")
        unfinished = self.order("b2c", status="quality_pending")
        logist = self.login("logist")
        response = logist.get(self.office, {"channel": "b2b"})
        self.assertContains(response, "Готовые к отгрузке")
        self.assertContains(response, partner.order_id)
        self.assertContains(response, "Точка А")
        self.assertContains(response, "1C-b2b")
        self.assertNotContains(response, retail.order_id)
        response = self.login("warehouse").get(self.office)
        self.assertContains(response, retail.order_id)
        self.assertNotContains(response, unfinished.order_id)
        self.assertNotContains(self.login("other").get(self.office), retail.order_id)
        self.assertEqual(self.login("courier").get(self.office).status_code, 403)

    def test_director_can_review_ready_and_handed_off_shipments(self):
        retail = self.order("b2c")
        partner = self.order("b2b")
        retail.plan = DeliveryPlan.objects.create(
            name="Учебный маршрут", day=timezone.localdate(), shift="Утро", vehicle="Фургон",
            channel="b2c", capacity=1, assignee=retail.assignee,
        )
        retail.save(update_fields=["plan"])
        director = self.login("director")
        self.assertContains(director.get(reverse("office")), f'href="{self.office}"')
        ready = director.get(self.office, {"plan": retail.plan_id, "channel": "b2c"})
        self.assertContains(ready, "Режим просмотра")
        self.assertContains(ready, "Учебный маршрут")
        self.assertContains(ready, retail.order_id)
        self.assertContains(ready, "1C-b2c-ready")
        self.assertNotContains(ready, partner.order_id)
        self.assertNotContains(director.get(self.office, {"plan": retail.plan_id, "channel": "b2b"}), retail.order_id)
        self.assertNotContains(ready, 'value="schedule"')
        self.assertContains(ready, f'href="{reverse("sales_order", args=[retail.order_id])}"')

        received = self.post(self.login("courier"), retail, places=1, temperature_c="-18.25",
                             actual_lines=[{"sku": "BOX", "quantity": 2}])
        self.assertEqual(received.status_code, 200)
        retail.refresh_from_db()
        pending = director.get(self.office)
        self.assertContains(pending, "Ожидает подтверждения склада")
        self.assertNotIn('method="post"', pending.content.decode().split("<main", 1)[1].split("</main>", 1)[0])
        self.assertEqual(confirm_handoff(director, retail).status_code, 403)
        self.assertEqual(confirm_handoff(director, retail, decision="reject", reason="Расхождение").status_code, 403)
        self.assertEqual(retail.handoffs.get().status, "waiting")
        self.assertEqual(confirm_handoff(self.login("warehouse"), retail).status_code, 302)
        self.assertNotContains(director.get(self.office), retail.order_id)
        history = director.get(self.office, {"state": "handed_off", "plan": retail.plan_id})
        self.assertContains(history, retail.order_id)
        self.assertContains(history, "Температура при получении -18,25 °C")
        self.assertContains(history, "Передано")

    def test_director_can_follow_one_order_from_picking_to_shipping_and_back(self):
        retail = self.order("b2c")
        partner = self.order("b2b")
        unfinished = self.order("b2c", status="quality_pending")
        director = self.login("director")
        picking_url = reverse("picking_office") + f"?task={retail.order_id}#picking-detail"
        ready_url = self.office + f"?order={retail.order_id}&state=ready"
        self.assertContains(director.get(picking_url), ready_url.replace("&", "&amp;"))
        ready = director.get(ready_url)
        self.assertContains(ready, f'href="{picking_url}"')
        self.assertContains(ready, f'name="order" maxlength="36" value="{retail.order_id}"')
        self.assertNotContains(ready, partner.order_id)
        hidden = director.get(ready_url + "&channel=b2b")
        self.assertContains(hidden, "Заказов по этому фильтру нет.")
        unfinished_url = reverse("picking_office") + f"?task={unfinished.order_id}"
        self.assertNotContains(director.get(unfinished_url), "К отгрузке заказа")

        receive_full_handoff(self.login("courier"), self.staff["warehouse"], retail)
        history_url = self.office + f"?order={retail.order_id}&state=handed_off"
        self.assertContains(director.get(picking_url), history_url.replace("&", "&amp;"))
        self.assertContains(director.get(history_url), "Передано")
        self.assertContains(director.get(ready_url), "Заказов по этому фильтру нет.")

    def test_shipping_order_filter_preserves_access_rules(self):
        order = self.order("b2c")
        filters = {"order": str(order.order_id)}
        self.assertContains(self.login("other").get(self.office, filters), "Заказов по этому фильтру нет.")
        self.assertEqual(self.login("courier").get(self.office, filters).status_code, 403)
        response = self.login("director").get(self.office, {"order": "invalid"})
        self.assertEqual(response.status_code, 400)

    def test_director_cannot_schedule_or_mark_logistics_notices(self):
        delivery = self.order("b2c")
        director = self.login("director")
        for data in ({"decision": "schedule", "id": delivery.pk, "version": delivery.version,
                      "scheduled_at": "2026-12-09T08:00"}, {"decision": "read_notice", "notice_id": 1}):
            with self.subTest(decision=data["decision"]):
                self.assertEqual(director.post(self.office, data).status_code, 403)
        delivery.refresh_from_db()
        self.assertIsNone(delivery.handoff_scheduled_at)

    def test_logist_sees_readiness_notice_and_plans_warehouse_pickup(self):
        delivery = self.order("b2b")
        Audit.objects.create(order=delivery.order, actor=self.staff["warehouse"],
                             action="picking_submit", previous="working", current="ready")
        logist = self.login("logist")
        feed = logist.get("/api/v1/notifications")
        self.assertEqual(feed.status_code, 200)
        self.assertEqual(feed.json()["items"][0]["label"], "Заказ готов к отгрузке")
        self.assertContains(logist.get(self.office), "Новых готовых заказов")
        response = logist.post(self.office, {
            "id": delivery.pk, "version": delivery.version, "decision": "schedule",
            "scheduled_at": "2026-11-27T10:30", "transport_notes": "Выдача у ворот 2",
        })
        self.assertEqual(response.status_code, 302, response.content)
        page = self.login("warehouse").get(self.office)
        self.assertContains(page, "27.11.2026 10:30")
        self.assertContains(page, "Выдача у ворот 2")
        self.assertNotContains(self.login("other").get(self.office), "Выдача у ворот 2")

    def test_final_temperature_is_available_for_delivered_and_partial_attempts(self):
        for channel, role, action, temperature, expected, status in (
            ("b2c", "courier", "deliver", "0", "0.00", "delivered"),
            ("b2b", "expediter", "partial", "-11,25", "-11.25", "partial"),
        ):
            with self.subTest(action=action):
                delivery = self.order(channel)
                Delivery.objects.filter(pk=delivery.pk).update(status="in_transit")
                Order.objects.filter(pk=delivery.order_id).update(status="in_progress")
                recipient = self.login(role)
                fields = {"reason": "Учебная приёмка", "key": "temperature-at-stop"}
                if action == "partial":
                    fields["actual_lines"] = [{"sku": "BOX", "quantity": 1}]
                invalid = self.post(recipient, delivery, action, **fields, temperature_c="NaN")
                self.assertEqual(invalid.status_code, 400)
                self.assertFalse(delivery.audit_set.exists())
                self.assertEqual(Delivery.objects.get(pk=delivery.pk).version, 1)
                response = self.post(recipient, delivery, action, **fields, temperature_c=temperature)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json()["completion_temperature_c"], expected)
                replay = self.post(recipient, delivery, action, **fields, temperature_c=temperature)
                self.assertEqual(replay.json()["completion_temperature_c"], expected)
                self.assertEqual(delivery.audit_set.filter(action=f"delivery_{action}").count(), 1)
                delivery.refresh_from_db()
                self.assertEqual(delivery.status, status)
                self.assertEqual(delivery.completion_temperature_c, Decimal(expected))
                logist = self.login("logist")
                registry = logist.get("/api/v1/office/deliveries", {"channel": channel}).json()
                self.assertEqual(registry["items"][0]["completion_temperature_c"], expected)
                display = "0" if action == "deliver" else "-11,25"
                self.assertContains(logist.get("/office/deliveries/", {"channel": channel}),
                                    f"Температура при завершении доставки {display} °C")
                if channel == "b2b":
                    Membership.objects.create(user=self.buyer, site=self.site)
                self.client.force_login(self.buyer)
                buyer = self.client.get(f"/api/v1/orders/{delivery.order_id}")
                self.assertEqual(buyer.status_code, 200)
                self.assertNotContains(buyer, "completion_temperature_c")

    def test_recipient_temperature_is_validated_and_kept_separate_from_warehouse(self):
        for channel, role in (("b2c", "courier"), ("b2b", "expediter")):
            with self.subTest(role=role):
                delivery = self.order(channel)
                recipient = self.login(role)
                warehouse = self.login("warehouse")
                counts = {"places": 1, "actual_lines": [{"sku": "BOX", "quantity": 2}]}
                bad = self.post(recipient, delivery, **counts, temperature_c="-18.001")
                self.assertEqual(bad.status_code, 400)
                self.assertFalse(delivery.handoffs.exists())
                self.assertEqual(self.post(self.login("reserve"), delivery, **counts, temperature_c="0").status_code, 404)
                result = self.post(recipient, delivery, **counts, temperature_c="-13,50")
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()["handoff"]["collector_temperature_c"], "-13.50")
                delivery.refresh_from_db()
                self.assertEqual(delivery.version, 2)
                confirmed = warehouse.post(self.office, {"id": delivery.pk, "version": delivery.version,
                                                         "decision": "confirm", "temperature_c": "0"})
                self.assertEqual(confirmed.status_code, 302)
                receipt = delivery.handoffs.get()
                self.assertEqual(receipt.collector_temperature_c, Decimal("-13.50"))
                self.assertEqual(receipt.warehouse_temperature_c, Decimal(0))
                page = self.login("logist").get(self.office, {"state": "handed_off", "channel": channel})
                self.assertContains(page, "Температура при получении -13,50 °C")
                self.assertContains(page, "Температура на складе 0 °C")

    def grant_exception_approval(self):
        admin = get_user_model().objects.create_superuser("shipping-admin")
        self.client.force_login(admin)
        url = f"/office/staff/{self.staff['other'].pk}/"
        self.assertContains(self.client.get(url), "Согласование повторной передачи")
        self.assertRedirects(self.client.post(url, {
            "action": "handoff_retry", "access": "grant", "version": 1, "reason": "Руководитель склада",
        }), url)
        return self.login("other")

    def test_logist_and_director_can_open_route_retry_queue_and_return_to_route(self):
        delivery = self.order("b2c")
        plan = DeliveryPlan.objects.create(name="Утренний маршрут", day=timezone.localdate(), shift="Утро",
                                           vehicle="Фургон", channel="b2c", capacity=1, assignee=delivery.assignee)
        delivery.plan = plan
        delivery.position = 1
        delivery.save(update_fields=["plan", "position"])
        route = f"{reverse('delivery_plan_office')}?plan={plan.pk}"
        queue = f"{self.office}?plan={plan.pk}&state=retry_pending"
        warehouse = self.login("warehouse")
        self.assertEqual(self.post(self.login("courier"), delivery, places=1,
                                   actual_lines=[{"sku": "BOX", "quantity": 2}]).status_code, 200)
        delivery.refresh_from_db()
        self.assertEqual(confirm_handoff(warehouse, delivery, decision="reject", reason="Повреждена коробка").status_code,
                         302)

        for role in ("logist", "director"):
            with self.subTest(role=role):
                client = self.login(role)
                self.assertContains(client.get(route), f'<a href="{self.office}?plan={plan.pk}&amp;state=retry_pending">'
                                     'Ожидают согласования</a>', html=True)
                result = client.get(queue)
                self.assertContains(result, "Повреждена коробка")
                self.assertContains(result, f'<a href="{route}">К маршруту «Утренний маршрут»</a>', html=True)
                empty = client.get(f"{queue}&channel=b2b")
                self.assertContains(empty, "Заказов по этому фильтру нет.")
                self.assertContains(empty, f'<a href="{route}">К маршруту «Утренний маршрут»</a>', html=True)
        self.assertNotContains(warehouse.get(queue), f'href="{route}"')

    def test_retry_queue_lists_only_shipments_currently_waiting_for_approval(self):
        delivery = self.order("b2b")
        unrelated = self.order("b2c")
        warehouse = self.login("warehouse")
        expediter = self.login("expediter")
        counts = {"places": 1, "actual_lines": [{"sku": "BOX", "quantity": 2}]}
        self.assertEqual(self.post(expediter, delivery, **counts).status_code, 200)
        delivery.refresh_from_db()
        self.assertEqual(confirm_handoff(warehouse, delivery, decision="reject", reason="Повреждена коробка").status_code,
                         302)
        supervisor = self.grant_exception_approval()
        supervisor_queue = f"{self.office}?state=retry_pending"
        queue = supervisor.get(supervisor_queue)
        self.assertContains(queue, '<option value="retry_pending" selected>Ожидают согласования</option>', html=True)
        self.assertContains(queue, delivery.order_id)
        self.assertNotContains(queue, unrelated.order_id)
        self.assertContains(queue, "Разрешить повторную передачу")
        director_queue = self.login("director").get(supervisor_queue)
        self.assertContains(director_queue, "Повреждена коробка")
        self.assertNotContains(director_queue, "Разрешить повторную передачу")
        self.assertNotContains(self.login("logist").get(supervisor_queue + "&channel=b2c"), delivery.order_id)

        approval = supervisor.post(supervisor_queue, {"id": delivery.pk, "version": delivery.version,
                                   "decision": "approve_retry", "reason": "Коробку заменили"})
        self.assertRedirects(approval, supervisor_queue, fetch_redirect_response=False)
        self.assertNotContains(supervisor.get(supervisor_queue), delivery.order_id)
        self.assertContains(supervisor.get(self.office), "Коробку заменили")
        self.assertEqual(self.post(expediter, delivery, **counts).status_code, 200)
        delivery.refresh_from_db()
        self.assertNotContains(self.login("logist").get(supervisor_queue), delivery.order_id)
        self.assertEqual(confirm_handoff(warehouse, delivery, decision="reject", reason="Нужна пересверка").status_code,
                         302)
        self.assertContains(supervisor.get(supervisor_queue), "Нужна пересверка")

    def test_retry_approval_keeps_selected_order_and_reason_on_validation_error(self):
        delivery = self.order("b2b")
        self.assertEqual(self.post(self.login("expediter"), delivery, places=1,
                                   actual_lines=[{"sku": "BOX", "quantity": 2}]).status_code, 200)
        delivery.refresh_from_db()
        warehouse = self.login("warehouse")
        rejection = confirm_handoff(warehouse, delivery, decision="reject", reason="Повреждена коробка")
        self.assertEqual(rejection.status_code, 302)
        supervisor = self.grant_exception_approval()
        url = f"{self.office}?state=retry_pending&channel=b2b&order={delivery.order_id}"
        reason = "Упаковку заменили. " * 24
        fields = {"id": delivery.pk, "version": delivery.version, "decision": "approve_retry", "reason": reason}

        invalid = supervisor.post(url, fields)
        self.assertContains(invalid, "Укажите основание для повторной передачи (до 400 символов).", status_code=400)
        self.assertContains(invalid, f'value="{delivery.order_id}"', status_code=400)
        self.assertContains(invalid, '<option value="retry_pending" selected>Ожидают согласования</option>',
                            status_code=400, html=True)
        self.assertContains(invalid, f'value="{reason}"', status_code=400)
        self.assertIsNone(delivery.handoffs.get().retry_approved_at)
        self.assertFalse(delivery.audit_set.filter(action="handoff_retry_approved").exists())

        corrected = supervisor.post(url, fields | {"reason": "Упаковку заменили"})
        self.assertRedirects(corrected, url, fetch_redirect_response=False)
        self.assertContains(supervisor.get(url), "Заказов по этому фильтру нет.")
        self.assertEqual(delivery.handoffs.get().retry_approval_reason, "Упаковку заменили")

    def test_supervisor_releases_warehouse_rejection_for_fresh_confirmation(self):
        delivery = self.order("b2b")
        recipient = self.login("expediter")
        warehouse = self.login("warehouse")
        counts = {"places": 1, "actual_lines": [{"sku": "BOX", "quantity": 2}]}
        self.assertEqual(self.post(recipient, delivery, **counts).status_code, 200)
        delivery.refresh_from_db()
        self.assertEqual(confirm_handoff(warehouse, delivery, decision="reject", reason="Разрыв упаковки").status_code, 302)
        self.assertEqual(self.post(recipient, delivery, **counts).status_code, 409)
        tasks = "/api/v1/my/deliveries"
        pending = recipient.get(tasks).json()["items"][0]
        self.assertEqual(pending["actions"], [])
        self.assertEqual(pending["handoff_retry_status"], "pending")
        self.assertEqual(pending["handoff"]["reason"], "Разрыв упаковки")
        schedule = {"id": delivery.pk, "version": delivery.version, "decision": "schedule",
                    "scheduled_at": "2026-12-14T09:00"}
        self.assertEqual(self.login("logist").post(self.office, schedule).status_code, 302)
        delivery.refresh_from_db()
        rescheduled = recipient.get(tasks).json()["items"][0]
        self.assertEqual(rescheduled["actions"], [])
        self.assertEqual(rescheduled["handoff_retry_status"], "pending")
        self.assertEqual(rescheduled["handoff"]["reason"], "Разрыв упаковки")
        fields = {"id": delivery.pk, "version": delivery.version, "decision": "approve_retry",
                  "reason": "Упаковку заменили"}
        self.assertEqual(warehouse.post(self.office, fields).status_code, 403)
        self.assertEqual(self.login("director").post(self.office, fields).status_code, 403)
        supervisor = self.grant_exception_approval()
        unrelated = self.order("b2c")
        queue = supervisor.get(self.office)
        self.assertContains(queue, "Разрешить повторную передачу")
        self.assertNotContains(queue, unrelated.order_id)
        self.assertEqual(supervisor.post(self.office, fields | {"reason": ""}).status_code, 400)
        self.assertEqual(supervisor.post(self.office, fields | {"version": 1}).status_code, 409)
        self.assertEqual(supervisor.post(self.office, fields).status_code, 302)
        self.assertEqual(supervisor.post(self.office, fields).status_code, 409)
        self.assertContains(supervisor.get(self.office), "Упаковку заменили")
        approved = recipient.get(tasks).json()["items"][0]
        self.assertIn("collect", approved["actions"])
        self.assertEqual(approved["handoff_retry_status"], "approved")
        self.assertNotIn("Упаковку заменили", str(approved))
        event = delivery.audit_set.get(action="handoff_retry_approved")
        self.assertEqual((event.actor, event.reason), (self.staff["other"], "Упаковку заменили"))
        self.assertEqual(delivery.handoffs.get().warehouse_reason, "Разрыв упаковки")
        self.assertEqual(confirm_handoff(warehouse, delivery).status_code, 409)
        renewed = self.post(recipient, delivery, **counts)
        self.assertEqual(renewed.status_code, 200)
        self.assertNotIn("handoff_retry_status", renewed.json())
        delivery.refresh_from_db()
        self.assertEqual(confirm_handoff(supervisor, delivery).status_code, 404)
        self.assertEqual(confirm_handoff(warehouse, delivery).status_code, 302)

    def test_invalid_warehouse_temperature_keeps_the_rejection_form_for_one_shipment(self):
        retail = self.order("b2c")
        partner = self.order("b2b")
        for delivery, role in ((retail, "courier"), (partner, "expediter")):
            response = self.post(self.login(role), delivery, places=1,
                                 actual_lines=[{"sku": "BOX", "quantity": 2}])
            self.assertEqual(response.status_code, 200)
            delivery.refresh_from_db()
        warehouse = self.login("warehouse")
        url = self.office + "?state=ready"
        values = {"id": retail.pk, "version": retail.version, "decision": "reject",
                  "reason": "Повреждена упаковка", "temperature_c": "-18.123"}
        failed = warehouse.post(url, values)
        self.assertContains(failed, "с точностью до двух знаков", status_code=400)
        self.assertContains(failed, 'value="reject"', count=2, status_code=400)
        self.assertContains(failed, 'value="-18.123"', count=1, status_code=400)
        self.assertContains(failed, 'value="Повреждена упаковка"', count=1, status_code=400)
        self.assertEqual(retail.handoffs.get().status, "waiting")
        self.assertEqual(partner.handoffs.get().status, "waiting")
        stale = warehouse.post(url, values | {"version": retail.version + 1})
        self.assertNotContains(stale, "Повреждена упаковка", status_code=409)
        foreign = self.login("other").post(url, values)
        self.assertNotContains(foreign, "Повреждена упаковка", status_code=404)
        corrected = warehouse.post(url, values | {"temperature_c": "-18.12"})
        self.assertRedirects(corrected, url)
        receipt = retail.handoffs.get()
        self.assertEqual((receipt.status, receipt.warehouse_reason, receipt.warehouse_temperature_c),
                         ("discrepancy", "Повреждена упаковка", Decimal("-18.12")))
        deliveries = self.login("courier").get("/api/v1/my/deliveries").json()["items"]
        self.assertEqual(deliveries[0]["handoff_retry_status"], "pending")

    def test_shipping_records_optional_warehouse_temperature_per_handoff(self):
        delivery = self.order("b2c")
        courier = self.login("courier")
        warehouse = self.login("warehouse")
        counts = {"places": 1, "actual_lines": [{"sku": "BOX", "quantity": 2}]}
        self.assertEqual(self.post(courier, delivery, **counts).status_code, 200)
        delivery.refresh_from_db()
        self.assertContains(warehouse.get(self.office), 'name="temperature_c"')
        fields = {"id": delivery.pk, "version": delivery.version}
        bad = warehouse.post(self.office, fields | {"decision": "confirm", "temperature_c": "-18.001"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(delivery.handoffs.get().status, "waiting")
        rejected = warehouse.post(self.office, fields | {"decision": "reject", "reason": "Нужна пересверка",
                                                         "temperature_c": "-12,50"})
        self.assertEqual(rejected.status_code, 302)
        supervisor = self.grant_exception_approval()
        self.assertEqual(supervisor.post(self.office, fields | {"decision": "approve_retry",
                                                              "reason": "Пересверка проведена"}).status_code, 302)
        self.assertEqual(self.post(courier, delivery, **counts).status_code, 200)
        delivery.refresh_from_db()
        accepted = warehouse.post(self.office, {"id": delivery.pk, "version": delivery.version,
                                               "decision": "confirm", "temperature_c": "0"})
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(list(delivery.handoffs.order_by("delivery_version").values_list(
            "status", "warehouse_temperature_c")), [("discrepancy", Decimal("-12.50")), ("confirmed", Decimal(0))])
        shipping_filter = {"state": "handed_off"}
        page = self.login("logist").get(self.office, shipping_filter)
        self.assertContains(page, "Температура на складе -12,50 °C")
        self.assertContains(page, "Температура на складе 0 °C")
        self.assertNotContains(self.login("other").get(self.office, shipping_filter), "-12,50 °C")

        older = self.order("b2b")
        self.assertEqual(self.post(self.login("expediter"), older, **counts).status_code, 200)
        older.refresh_from_db()
        self.assertEqual(confirm_handoff(warehouse, older).status_code, 302)
        self.assertIsNone(older.handoffs.get().warehouse_temperature_c)

    def test_reassignment_waits_until_the_warehouse_resolves_pending_receipt(self):
        delivery = self.order("b2c")
        courier = self.login("courier")
        reserve = self.login("reserve")
        warehouse = self.login("warehouse")
        logist = self.login("logist")
        counts = {"places": 1, "actual_lines": [{"sku": "BOX", "quantity": 2}]}
        result = self.post(courier, delivery, **counts)
        self.assertEqual(result.status_code, 200, result.content)
        delivery.refresh_from_db()
        path = f"/api/v1/deliveries/{delivery.pk}/reassign"
        data = {"version": delivery.version, "assignee_id": self.staff["reserve"].pk, "reason": "Замена смены"}
        self.assertEqual(logist.post(path, data, content_type="application/json").status_code, 409)
        self.assertEqual(confirm_handoff(warehouse, delivery, decision="reject",
                                         reason="Курьер вернул все места").status_code, 302)
        self.assertEqual(logist.post(path, data, content_type="application/json").status_code, 200)
        delivery.refresh_from_db()
        tasks = "/api/v1/my/deliveries"
        self.assertEqual(courier.get(tasks).json()["items"], [])
        self.assertEqual(self.post(courier, delivery, **counts).status_code, 404)
        pending, = reserve.get(tasks).json()["items"]
        self.assertIsNone(pending["handoff"])
        self.assertEqual(pending["handoff_retry_status"], "pending")
        self.assertEqual(pending["actions"], [])
        self.assertEqual(self.post(reserve, delivery, **counts).status_code, 409)

        supervisor = self.grant_exception_approval()
        approval = supervisor.post(self.office, {"id": delivery.pk, "version": delivery.version,
                                   "decision": "approve_retry", "reason": "Упаковку заменили"})
        self.assertEqual(approval.status_code, 302)
        approved, = reserve.get(tasks).json()["items"]
        self.assertIsNone(approved["handoff"])
        self.assertEqual(approved["handoff_retry_status"], "approved")
        self.assertEqual(approved["actions"], ["collect"])
        self.assertEqual(self.post(reserve, delivery, **counts).status_code, 200)
        delivery.refresh_from_db()
        self.assertEqual(confirm_handoff(warehouse, delivery).status_code, 302)
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, "collected")
        self.assertEqual(list(delivery.handoffs.order_by("pk").values_list("collector__username", "status")),
                         [("courier", "discrepancy"), ("reserve", "confirmed")])
        page = logist.get(self.office, {"state": "handed_off", "order": delivery.order_id})
        self.assertContains(page, "Курьер вернул все места")
        self.assertContains(page, "Упаковку заменили")
        self.assertContains(page, "груз. мест · reserve")

    def test_both_channels_require_matching_receipt_and_warehouse_confirmation(self):
        for channel, role in (("b2c", "courier"), ("b2b", "expediter")):
            with self.subTest(channel=channel):
                delivery = self.order(channel)
                recipient = self.login(role)
                warehouse = self.login("warehouse")
                self.assertEqual(self.post(recipient, delivery).status_code, 400)
                shortage = self.post(recipient, delivery, places=1, reason="Не хватает товара",
                                     actual_lines=[{"sku": "BOX", "quantity": 1}])
                self.assertEqual(shortage.status_code, 200, shortage.content)
                self.assertEqual(shortage.json()["handoff"]["status"], "discrepancy")
                delivery.refresh_from_db()
                self.assertEqual(confirm_handoff(warehouse, delivery).status_code, 409)
                fields = {"places": 2, "actual_lines": [{"sku": "BOX", "quantity": 2}], "key": f"receipt-{role}"}
                result = self.post(recipient, delivery, **fields)
                self.assertEqual(result.status_code, 200, result.content)
                self.assertEqual(result.json()["handoff"]["status"], "waiting")
                self.assertEqual(self.post(recipient, delivery, **fields).json(), result.json())
                self.assertEqual(result.json()["actions"], [])
                delivery.refresh_from_db()
                self.assertEqual(self.post(recipient, delivery, "depart").status_code, 409)
                self.assertEqual(confirm_handoff(self.login("logist"), delivery).status_code, 403)
                self.assertEqual(confirm_handoff(self.login("other"), delivery).status_code, 404)
                self.assertContains(warehouse.get(self.office), "Не хватает товара")
                self.assertEqual(confirm_handoff(warehouse, delivery).status_code, 302)
                self.assertEqual(confirm_handoff(warehouse, delivery).status_code, 409)
                delivery.refresh_from_db()
                self.assertEqual(delivery.status, "collected")
                self.assertEqual(Audit.objects.filter(order=delivery.order, action="picking_handoff").count(), 1)
                self.assertContains(warehouse.get(self.office, {"state": "handed_off"}), delivery.order_id)
                self.assertEqual(self.post(recipient, delivery, "depart").status_code, 200)
