from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from commerce.models import Delivery, Order, OrderLine, Outbox, Picking, Product, StaffProfile
from tests.test_shipping import receive_full_handoff


@override_settings(BARKAD_1C_TOKEN="acceptance-local-adapter")
class BackOfficeAcceptanceTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.actors = {}
        for role in ("manager", "warehouse", "logist", "courier", "director"):
            user = users.create_user(f"acceptance-{role}", password="Acceptance-local-test-872")
            StaffProfile.objects.create(user=user, role=role)
            self.actors[role] = user
        buyer = users.create_user("acceptance-buyer")
        self.order = Order.objects.create(user=buyer, address="Бишкек, учебный адрес", idempotency_key="acceptance",
                                          total_minor=150000, payment_method="cash_on_delivery")
        product = Product.objects.create(external_id="acceptance", sku="ACCEPT", name="Учебный товар",
                                         retail_price_minor=75000)
        OrderLine.objects.create(order=self.order, product=product, sku=product.sku, name=product.name,
                                 unit="уп.", quantity=2, unit_price_minor=75000)
        self.exchange = Outbox.objects.create(order=self.order, payload={"order_id": str(self.order.pk)})
        self.detail = reverse("sales_order", args=[self.order.pk])

    def staff_browser(self, role):
        client = Client()
        user = self.actors[role]
        result = client.post(reverse("office_login"), {"username": user.username, "password": "Acceptance-local-test-872"})
        self.assertEqual(result.status_code, 302)
        return client

    def acknowledge(self):
        response = self.client.post(f"/api/v1/integration/1c/orders/{self.exchange.pk}/ack",
                                    {"external_id": "ACCEPTANCE-1C"}, content_type="application/json",
                                    HTTP_AUTHORIZATION="Bearer acceptance-local-adapter")
        self.assertEqual(response.status_code, 200)
        self.order.refresh_from_db()

    def test_order_is_confirmed_in_sales_then_picked_dispatched_and_visible_to_director(self):
        manager = self.staff_browser("manager")
        office = reverse("office")
        registry = reverse("sales_registry")
        picking = reverse("picking_office")
        plans = reverse("delivery_plan_office")
        self.assertContains(manager.get(office), "Заказы B2C")
        self.assertContains(manager.get(registry, {"q": self.order.pk}), self.detail)
        pending = manager.get(self.detail)
        self.assertNotContains(pending, 'value="confirm"')
        self.assertNotContains(pending, 'id="sales-picking-status"')
        self.assertNotContains(pending, '#picking-detail')
        payload = {"version": self.order.version, "flow": "confirm"}
        self.assertEqual(manager.post(self.detail, payload).status_code, 409)
        self.assertFalse(Picking.objects.filter(order=self.order).exists())
        self.acknowledge()
        self.assertContains(manager.get(self.detail), 'value="confirm"')
        self.assertContains(manager.get(self.detail), f'href="{registry}">К реестру')
        director = self.staff_browser("director")
        self.assertNotContains(director.get(self.detail), 'value="confirm"')
        self.assertEqual(director.post(self.detail, payload).status_code, 403)
        payload["version"] = self.order.version
        self.assertRedirects(manager.post(self.detail, payload), self.detail)
        self.assertEqual(manager.post(self.detail, payload).status_code, 409)
        self.assertEqual(Picking.objects.filter(order=self.order).count(), 1)
        self.assertEqual(manager.get(picking).status_code, 403)
        manager_order = manager.get(self.detail)
        self.assertContains(manager_order, 'id="sales-picking-status"')
        self.assertContains(manager_order, 'data-state="pending">')
        self.assertNotContains(manager_order, '#picking-detail')
        self.assertContains(director.get(self.detail), f'href="{picking}?task={self.order.pk}#picking-detail"')

        warehouse = self.staff_browser("warehouse")
        task = Picking.objects.get(order=self.order)
        self.assertContains(warehouse.get(office), "Комплектация")
        task_url = f"{picking}?task={self.order.pk}"
        task_page = warehouse.get(task_url)
        self.assertContains(task_page, "Учебный товар")
        self.assertContains(task_page, 'value="assign"')
        self.assertNotContains(task_page, f'href="{self.detail}"')
        self.assertEqual(warehouse.get(self.detail).status_code, 403)
        self.assertContains(director.get(task_url), f'href="{self.detail}"')
        self.assertEqual(warehouse.post(task_url, {"id": self.order.pk, "version": task.version,
                                                   "action": "assign"}).status_code, 302)
        task.refresh_from_db()
        self.assertContains(warehouse.get(task_url), 'value="start"')
        self.assertEqual(warehouse.post(task_url, {"id": self.order.pk, "version": task.version,
                                                   "action": "start"}).status_code, 302)
        task.refresh_from_db()
        self.assertContains(manager.get(self.detail), 'data-state="working">')
        self.assertEqual(warehouse.post(picking, {"id": self.order.pk, "version": task.version, "action": "submit",
                                                 "sku": "ACCEPT", "quantity": 2, "packaging_intact": "yes",
                                                 "label_readable": "yes"}).status_code, 302)
        task.refresh_from_db()
        self.assertEqual(task.status, "ready")
        self.assertContains(manager.get(self.detail), 'data-state="ready">')
        self.assertEqual(warehouse.get(plans).status_code, 403)

        logist = self.staff_browser("logist")
        self.assertContains(logist.get(office), "Маршруты")
        self.assertEqual(logist.get(registry).status_code, 403)
        self.assertEqual(logist.get(picking).status_code, 403)
        day = timezone.localdate()
        plan = logist.post(plans, {"action": "create", "name": "Учебный маршрут", "day": day.isoformat(),
                                   "shift": "Утро", "vehicle": "Учебный транспорт", "capacity": 2,
                                   "channel": "b2c", "assignee_id": self.actors["courier"].pk,
                                   "sequence": self.order.pk}, follow=True)
        self.assertContains(plan, "Учебный маршрут")
        delivery = Delivery.objects.get(order=self.order)
        self.assertContains(warehouse.get(reverse("shipping_office")), self.order.pk)
        with self.subTest(stage="director observes assignment across departments"):
            dashboard = director.get(office)
            self.assertEqual(dashboard.context["delivery_today"]["active_routes"], 1)
            self.assertEqual(dashboard.context["delivery_today"]["total"], 1)
            self.assertContains(director.get(picking, {"task": self.order.pk}), "Учебный товар")
            self.assertContains(director.get(reverse("delivery_control")), self.order.pk)
            routes = reverse("director_overview", args=["routes"])
            route_url = f"{plans}?plan={delivery.plan_id}"
            shipping = reverse("shipping_office")
            self.assertContains(director.get(routes), f'href="{route_url}">Учебный маршрут')
            self.assertRedirects(director.get(plans), routes)
            route = director.get(route_url)
            self.assertContains(route, "Режим просмотра")
            self.assertContains(route, self.order.pk)
            monitoring = reverse("delivery_control")
            stop_url = f"{monitoring}?plan_id={delivery.plan_id}&delivery_id={delivery.pk}"
            for staff in (director, logist):
                self.assertContains(staff.get(route_url), stop_url.replace("&", "&amp;"))
                stop_page = staff.get(stop_url)
                self.assertContains(stop_page, f'href="{route_url}">Учебный маршрут')
                self.assertEqual([row["id"] for row in stop_page.context["items"]], [str(delivery.pk)])
                self.assertContains(stop_page, 'data-state="assigned">Назначено')
            self.assertEqual(manager.get(stop_url).status_code, 403)
            self.assertContains(route, "Точка добавлена")
            self.assertContains(route, self.actors["logist"].username)
            self.assertContains(route, f'href="{shipping}?plan={delivery.plan_id}"')
            self.assertContains(route, f'href="{shipping}?plan={delivery.plan_id}&amp;state=handed_off"')
            main = route.content.decode().split("<main", 1)[1].split("</main>", 1)[0]
            self.assertNotIn('method="post"', main)
            self.assertEqual(director.post(route_url, {"action": "reorder", "plan_id": delivery.plan_id,
                                                      "sequence": self.order.pk, "reason": "Проверка"}).status_code, 403)
            self.assertEqual(director.get(plans, {"plan": self.order.pk}).status_code, 404)
            self.assertEqual(manager.get(route_url).status_code, 403)
            self.assertContains(director.get(shipping, {"plan": delivery.plan_id}), self.order.pk)

        courier = Client()
        courier.force_login(self.actors["courier"])
        receive_full_handoff(courier, self.actors["warehouse"], delivery)
        self.assertContains(manager.get(self.detail), 'data-state="handed_off">')
        shipped = director.get(reverse("shipping_office"), {"plan": delivery.plan_id, "state": "handed_off"})
        self.assertContains(shipped, self.order.pk)
        self.assertContains(shipped, "Передано")
        for action in ("depart", "deliver"):
            response = courier.post(f"/api/v1/deliveries/{delivery.pk}/actions",
                                    {"version": delivery.version, "action": action, "reason": "Учебная доставка"},
                                    content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content)
            delivery.refresh_from_db()
        self.assertContains(director.get(stop_url), 'data-state="delivered">Доставлено')
        task.refresh_from_db()
        self.assertEqual(task.status, "handed_off")
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "fulfilled")
        dashboard = director.get(office)
        self.assertEqual(dashboard.context["delivery_today"]["active_routes"], 0)
        delivered = next(card for card in dashboard.context["delivery_today"]["cards"] if card["code"] == "delivered")
        self.assertEqual(delivered["count"], 1)
        self.assertContains(director.get(reverse("delivery_control") + "?" + delivered["query"]), self.order.pk)

    def test_gopay_without_test_payment_stays_blocked_in_back_office(self):
        self.order.payment_method = "gopay"
        self.order.save(update_fields=["payment_method"])
        self.acknowledge()
        manager = self.staff_browser("manager")
        self.assertNotContains(manager.get(self.detail), 'value="confirm"')
        self.assertContains(manager.post(self.detail, {"version": self.order.version, "flow": "confirm"}),
                            "Дождитесь подтверждения оплаты GoPay.", status_code=409)
        self.assertFalse(Picking.objects.filter(order=self.order).exists())
