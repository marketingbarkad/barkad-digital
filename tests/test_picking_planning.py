from datetime import datetime, timezone

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from commerce.models import Order, OrderLine, Picking, Product, StaffProfile


class PickingPlanningTests(TestCase):
    office = "/office/picking/"
    api = "/api/v1/picking-tasks"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.lead, cls.picker, cls.other, cls.buyer = [users.create_user(name) for name in
                                                    ("lead", "picker", "other", "buyer")]
        for user in (cls.lead, cls.picker, cls.other):
            StaffProfile.objects.create(user=user, role="warehouse")
        cls.product = Product.objects.create(external_id="test", sku="TEST-SKU", name="Учебная позиция", retail_price_minor=50)
        cls.lead.user_permissions.add(Permission.objects.get(
            content_type__app_label="commerce", codename="dispatch_picking",
        ))

    def task(self, key):
        order = Order.objects.create(user=self.buyer, idempotency_key=key, request_hash="hash",
                                     total_minor=100, status="confirmed")
        OrderLine.objects.create(order=order, product=self.product, sku="TEST-SKU", name="Учебная позиция", quantity=2,
                                 unit="шт", unit_price_minor=50)
        return Picking.objects.create(order=order)

    def assign(self, task, **data):
        values = {"version": task.version, "assignee_id": self.picker.pk, **data}
        return self.client.post(f"{self.api}/{task.order_id}/assign", values, content_type="application/json")

    def test_office_plans_task_in_bishkek_time_and_picker_sees_order_lines(self):
        task = self.task("office")
        self.client.force_login(self.lead)
        detail = {"task": task.order_id}
        response = self.client.get(self.office, detail)
        self.assertContains(response, 'name="warehouse"')
        self.assertContains(response, 'name="due_at"')
        response = self.client.post(self.office, {
            "id": task.order_id, "version": task.version, "action": "assign", "assignee_id": self.picker.pk,
            "priority": "high", "warehouse": "Холодильная зона Б", "due_at": "2026-11-27T15:30",
        })
        self.assertEqual(response.status_code, 302)
        task.refresh_from_db()
        self.assertEqual(task.assignee, self.picker)
        self.assertEqual(task.due_at, datetime(2026, 11, 27, 9, 30, tzinfo=timezone.utc))
        response = self.client.get(self.office, {**detail, "priority": "high"})
        self.assertContains(response, 'value="2026-11-27T15:30"')
        self.client.force_login(self.picker)
        response = self.client.get(self.office, detail)
        for label in ("Высокий", "Холодильная зона Б", "27.11.2026 15:30", "Учебная позиция", "2 шт"):
            self.assertContains(response, label)
        self.assertNotContains(response, 'name="warehouse"')
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.office, detail).status_code, 404)

    def test_api_orders_and_filters_queue_and_limits_planning_to_lead(self):
        normal, later, sooner, unscheduled, hidden = [self.task(key) for key in
                                                       ("normal", "later", "sooner", "unscheduled", "hidden")]
        self.client.force_login(self.lead)
        for task, day in ((later, 28), (sooner, 27)):
            response = self.assign(task, priority="high", warehouse="Склад 2", due_at=f"2026-11-{day}T09:30:00Z")
            self.assertEqual(response.status_code, 200, response.content)
            plan = response.json()
            self.assertEqual((plan["priority"], plan["warehouse"]), ("high", "Склад 2"))
            self.assertEqual(datetime.fromisoformat(plan["due_at"]), datetime(2026, 11, day, 9, 30, tzinfo=timezone.utc))
        self.assertEqual(self.assign(unscheduled, priority="high").status_code, 200)
        self.assertEqual(self.assign(hidden, assignee_id=self.other.pk, priority="high").status_code, 200)
        self.assertEqual(self.assign(normal, priority="urgent").status_code, 400)
        self.assertEqual(self.assign(normal, due_at="2026-11-27T09:30:00").status_code, 400)
        self.assertEqual(self.assign(normal, warehouse="x" * 81).status_code, 400)
        self.assertEqual(self.assign(sooner, due_at=None).status_code, 409)
        sooner.refresh_from_db()
        self.assertEqual(self.assign(sooner).json()["warehouse"], "Склад 2")
        self.client.force_login(self.picker)
        result = self.client.get(self.api).json()["items"]
        self.assertEqual([row["order_id"] for row in result], [str(row.order_id) for row in
                         (sooner, later, unscheduled, normal)])
        self.assertEqual((result[-1]["priority"], result[-1]["warehouse"], result[-1]["due_at"]), ("normal", "", None))
        self.assertEqual(self.client.get(self.api, {"priority": "high"}).json()["items"], result[:3])
        self.assertEqual(self.assign(normal, priority="low").status_code, 403)
        self.assertEqual(self.assign(normal).status_code, 200)
        self.client.force_login(self.lead)
        sooner.refresh_from_db()
        cleared = self.assign(sooner, warehouse="", due_at=None).json()
        self.assertEqual((cleared["priority"], cleared["warehouse"], cleared["due_at"]), ("high", "", None))
        self.assertEqual(self.client.post(f"{self.api}/{sooner.order_id}/actions", {
            "version": cleared["version"], "action": "start",
        }, content_type="application/json").status_code, 404)
        self.client.force_login(self.picker)
        self.assertEqual(self.client.post(f"{self.api}/{sooner.order_id}/actions", {
            "version": cleared["version"], "action": "start",
        }, content_type="application/json").status_code, 200)
        self.client.force_login(self.lead)
        sooner.refresh_from_db()
        self.assertEqual(self.assign(sooner, priority="low").status_code, 409)
