from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from commerce.models import Audit, Delivery, DeliveryPlan, Order, OrderLine, Picking, Product, StaffProfile


class DispatchWebTests(TestCase):
    def test_routes_and_supervised_picking_have_role_scoped_workspaces(self):
        for role, open_url, label in [("logist", "/office/delivery-plans/", "Маршруты"),
                                      ("warehouse", "/office/picking/", "Комплектация"),
                                      ("quality", "/office/picking/", "Проверка качества")]:
            user = get_user_model().objects.create_user(role)
            StaffProfile.objects.create(user=user, role=role)
            self.client.force_login(user)
            self.assertContains(self.client.get(open_url), label)
            other_url = "/office/picking/" if role == "logist" else "/office/delivery-plans/"
            self.assertEqual(self.client.get(other_url).status_code, 403)

    def test_picking_filters_counts_and_details_follow_warehouse_access(self):
        users = get_user_model().objects
        picker, other, controller, buyer = [users.create_user(name) for name in
                                            ("picker", "other", "controller", "buyer")]
        for user, role in ((picker, "warehouse"), (other, "warehouse"), (controller, "quality")):
            StaffProfile.objects.create(user=user, role=role)

        def task(key, status, assignee, quantity=1):
            order = Order.objects.create(user=buyer, idempotency_key=key, request_hash="hash",
                                         total_minor=100, status="confirmed")
            product = Product.objects.create(external_id=key, sku=key, name=key, retail_price_minor=100)
            OrderLine.objects.create(order=order, product=product, sku=key, name=key,
                                     quantity=quantity, unit="шт", unit_price_minor=100)
            return Picking.objects.create(order=order, status=status, assignee=assignee)

        own = task("VISIBLE-WORK", "working", picker, quantity=2)
        queued = task("VISIBLE-QUEUE", "pending", None)
        hidden = task("PRIVATE-WORK", "working", other)
        inspected = task("QUALITY-ONLY", "quality_pending", other)
        path = "/office/picking/"
        self.client.force_login(picker)
        result = self.client.get(path, {"status": "working", "task": own.order_id})
        self.assertContains(result, 'aria-label="Очередь комплектации"')
        self.assertContains(result, "VISIBLE-WORK")
        self.assertNotContains(result, queued.order_id)
        self.assertNotContains(result, hidden.order_id)
        self.assertEqual({card["code"]: card["count"] for card in result.context["metrics"]},
                         {"pending": 1, "working": 1, "quality_pending": 0,
                          "discrepancy": 0, "ready": 0, "handed_off": 0})
        self.assertEqual(self.client.get(path, {"task": hidden.order_id}).status_code, 404)
        self.assertEqual(self.client.get(path, {"status": "unknown"}).status_code, 400)
        page = self.client.get(path, {"channel": "b2c", "limit": 1})
        self.assertContains(page, 'channel=b2c&amp;limit=1&amp;offset=1')
        result = self.client.post(path + "?status=working", {
            "id": own.order_id, "version": own.version, "action": "submit",
            "sku": "VISIBLE-WORK", "quantity": 2, "packaging_intact": "yes", "label_readable": "yes",
        })
        self.assertRedirects(result, path + "?status=working")
        own.refresh_from_db()
        self.assertEqual(own.status, "ready")
        self.client.force_login(controller)
        result = self.client.get(path)
        self.assertContains(result, inspected.order_id)
        self.assertNotContains(result, own.order_id)
        self.assertNotContains(result, 'value="working"')


class PlanHistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.logist = users.create_user("route-logist")
        cls.courier = users.create_user("courier-before")
        cls.replacement = users.create_user("courier-after")
        buyer = users.create_user("route-buyer")
        for user, role in ((cls.logist, "logist"), (cls.courier, "courier"), (cls.replacement, "courier")):
            StaffProfile.objects.create(user=user, role=role)
        cls.first, cls.second, cls.unrelated = [
            Order.objects.create(user=buyer, idempotency_key=key, request_hash="hash", total_minor=100,
                                 status="confirmed") for key in ("route-one", "route-two", "route-unrelated")
        ]

    def create_plan(self, name, *orders):
        response = self.client.post("/office/delivery-plans/", {
            "action": "create", "name": name, "day": timezone.localdate().isoformat(), "shift": "Утро",
            "vehicle": "Тест-1", "channel": "b2c", "capacity": 5, "assignee_id": self.courier.pk,
            "sequence": "\n".join(str(order.pk) for order in orders),
        })
        self.assertEqual(response.status_code, 302, response.content)
        return response.url, DeliveryPlan.objects.get(name=name)

    def test_history_shows_committed_route_changes_and_keeps_legacy_scope(self):
        self.client.force_login(self.logist)
        url, plan = self.create_plan("Учебный маршрут", self.first, self.second)
        _, other_plan = self.create_plan("Посторонний маршрут", self.unrelated)
        reorder = self.client.post(url, {
            "action": "reorder", "plan_id": plan.pk, "version": 1,
            "sequence": f"{self.second.pk}\n{self.first.pk}", "reason": "Сначала открывается вторая точка",
        })
        self.assertEqual(reorder.status_code, 302, reorder.content)
        reassign = self.client.post(url, {"action": "reassign", "plan_id": plan.pk, "version": 2,
                                          "assignee_id": self.replacement.pk, "reason": "Замена курьера на смене"})
        self.assertEqual(reassign.status_code, 302, reassign.content)
        stale = self.client.post(url, {"action": "reassign", "plan_id": plan.pk, "version": 2,
                                       "assignee_id": self.courier.pk, "reason": "Ошибка старой версии"})
        self.assertEqual(stale.status_code, 409)
        audit = Audit.objects.filter(order__in=(self.first, self.second), action__startswith="delivery_plan_")
        self.assertEqual(audit.filter(delivery__plan=plan).count(), 6)
        # Older order-only audit rows must remain readable through the original route assignment.
        audit.filter(order=self.first).update(delivery=None)
        Audit.objects.create(order=self.unrelated, actor=self.logist, delivery=other_plan.stops.get(),
                             action="delivery_plan_reorder", previous="2", current="1", reason="Чужая причина")
        retry = Delivery.objects.create(order=self.first, assignee=self.courier, attempt=2, is_current=False)
        Audit.objects.create(order=self.first, actor=self.logist, delivery=retry,
                             action="delivery_plan_reorder", previous="2", current="1", reason="Другая попытка")
        response = self.client.get(url)
        self.assertContains(response, "История изменений маршрута")
        self.assertContains(response, "Сначала открывается вторая точка", count=2)
        self.assertContains(response, "Замена курьера на смене", count=2)
        self.assertContains(response, "route-logist", count=6)
        self.assertContains(response, "courier-before → courier-after", count=2)
        self.assertContains(response, "1 → 2")
        self.assertContains(response, "2 → 1")
        self.assertContains(response, "Точка добавлена", count=2)
        self.assertContains(response, 'datetime="', count=6)
        self.assertNotContains(response, "Чужая причина")
        self.assertNotContains(response, "Другая попытка")
        self.assertNotContains(response, "Ошибка старой версии")
        self.assertLess(response.content.index("Замена курьера".encode()), response.content.index("Сначала открывается".encode()))
        self.client.force_login(self.replacement)
        self.assertNotContains(self.client.get(url), "История изменений маршрута", status_code=403)

    def test_create_route_keeps_fields_and_candidates_after_capacity_error(self):
        self.client.force_login(self.logist)
        url = "/office/delivery-plans/"
        other_url, _ = self.create_plan("Другой маршрут", self.unrelated)
        sequence = f"{self.first.pk}\n{self.second.pk}"
        day = timezone.localdate().isoformat()
        data = {"action": "create", "name": "Вечерний рейс", "day": day, "shift": "Вечер",
                "vehicle": "Фургон 03", "channel": "b2c", "capacity": "1",
                "assignee_id": str(self.courier.pk), "sequence": sequence}
        for capacity, status in (("одна", 400), ("1", 409)):
            with self.subTest(capacity=capacity):
                invalid = self.client.post(url, data | {"capacity": capacity})
                self.assertContains(invalid, 'value="Вечерний рейс"', status_code=status)
                self.assertContains(invalid, f'value="{day}"', status_code=status)
                self.assertContains(invalid, 'value="Вечер"', status_code=status)
                self.assertContains(invalid, 'value="Фургон 03"', status_code=status)
                self.assertContains(invalid, '<option value="b2c" selected>Розница</option>', status_code=status, html=True)
                self.assertContains(invalid, f'<option value="{self.courier.pk}" selected>', status_code=status)
                self.assertContains(invalid, f'{sequence}</textarea>', status_code=status)
                self.assertContains(invalid, f'{self.second.pk} · B2C', status_code=status)
                self.assertContains(invalid, other_url.split("?", 1)[1], status_code=status)
                self.assertFalse(DeliveryPlan.objects.filter(name="Вечерний рейс").exists())
                self.assertFalse(Delivery.objects.filter(order__in=(self.first, self.second)).exists())

        corrected = self.client.post(url, data | {"capacity": "2"})
        self.assertEqual(corrected.status_code, 302)
        plan = DeliveryPlan.objects.get(name="Вечерний рейс")
        self.assertRedirects(corrected, f"{url}?plan={plan.pk}")
        self.assertEqual(list(plan.stops.order_by("position").values_list("order_id", flat=True)),
                         [self.first.pk, self.second.pk])

    def test_invalid_route_sequence_preserves_selection_and_draft(self):
        self.client.force_login(self.logist)
        url, plan = self.create_plan("Учебный маршрут", self.first, self.second)
        reason = "Вторая точка открывается раньше"
        data = {"action": "reorder", "plan_id": plan.pk, "version": plan.version,
                "sequence": str(self.second.pk), "reason": reason}

        invalid = self.client.post(url, data)
        self.assertContains(invalid, "Укажите все остановки маршрута по одному разу.", status_code=400)
        self.assertContains(invalid, 'id="route-history"', status_code=400)
        self.assertContains(invalid, f'>{self.second.pk}</textarea>', status_code=400)
        self.assertContains(invalid, f'value="{reason}"', status_code=400)
        plan.refresh_from_db()
        self.assertEqual(plan.version, data["version"])
        self.assertEqual(list(plan.stops.order_by("position").values_list("order_id", flat=True)),
                         [self.first.pk, self.second.pk])

        corrected = self.client.post(url, data | {"sequence": f"{self.second.pk}\n{self.first.pk}"})
        self.assertRedirects(corrected, url)
        self.assertContains(self.client.get(url), reason, count=2)
        self.assertEqual(list(plan.stops.order_by("position").values_list("order_id", flat=True)),
                         [self.second.pk, self.first.pk])

    def test_invalid_route_reassignment_keeps_replacement_and_reason(self):
        self.client.force_login(self.logist)
        url, plan = self.create_plan("Учебный маршрут", self.first)
        reason = "Замена курьера на смене. " * 20
        data = {"action": "reassign", "plan_id": plan.pk, "version": plan.version,
                "assignee_id": self.replacement.pk, "reason": reason}
        invalid = self.client.post(url, data)
        self.assertContains(invalid, "Укажите причину изменения маршрута (до 400 символов).", status_code=400)
        self.assertContains(invalid, f'<option value="{self.replacement.pk}" selected>', status_code=400)
        self.assertContains(invalid, f'value="{reason}"', status_code=400)
        plan.refresh_from_db()
        self.assertEqual(plan.assignee_id, self.courier.pk)
        self.assertEqual(plan.version, data["version"])
        self.assertRedirects(self.client.post(url, data | {"reason": "Замена курьера на смене"}), url)
        self.assertEqual(plan.stops.get().assignee_id, self.replacement.pk)

    def test_timeline_paginates_without_leaving_selected_route(self):
        self.client.force_login(self.logist)
        url, plan = self.create_plan("Длинная история", self.first)
        stop = plan.stops.get()
        Audit.objects.bulk_create([Audit(order=self.first, delivery=stop, actor=self.logist,
                                        action="delivery_plan_reorder", previous="1", current="2", reason="Смена порядка")
                                   for _ in range(31)])
        first = self.client.get(url)
        self.assertContains(first, f'?plan={plan.pk}&amp;history_page=2#route-history')
        self.assertContains(first, "Смена порядка", count=30)
        last = self.client.get(url + "&history_page=2")
        self.assertContains(last, "Точка добавлена", count=1)
        self.assertContains(last, "Смена порядка", count=1)
