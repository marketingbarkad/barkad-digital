from datetime import datetime, timedelta, timezone as utc
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from commerce.models import Delivery, DeliveryPlan, Order, StaffProfile


class DeliveryOverviewTests(TestCase):
    def setUp(self):
        # After midnight in Bishkek, while UTC is still on the previous day.
        self.now = datetime(2026, 11, 25, 20, tzinfo=utc.utc)
        self.day = timezone.localtime(self.now).date()
        users = get_user_model().objects
        self.staff = {}
        for role in ("logist", "director", "courier", "expediter"):
            user = users.create_user(role)
            StaffProfile.objects.create(user=user, role=role)
            self.staff[role] = user
        self.buyer = users.create_user("buyer")

    def plan(self, name, role="courier", channel="b2c", day=None, capacity=4):
        return DeliveryPlan.objects.create(name=name, channel=channel, day=day or self.day,
                                           shift="Утро", vehicle="Машина 1", capacity=capacity,
                                           assignee=self.staff[role])

    def stop(self, plan, key, status, *, promised=True, attempt=1, order=None, **fields):
        if order is None:
            pricing = {"delivery_window": {"starts_at": (self.now - timedelta(hours=2)).isoformat(),
                                           "ends_at": (self.now - timedelta(hours=1)).isoformat()}}
            order = Order.objects.create(user=self.buyer, idempotency_key=key, request_hash="hash",
                                         total_minor=100, address="Скрытый адрес", contact="+996555020000",
                                         pricing=pricing if promised else {})
        return Delivery.objects.create(plan=plan, order=order, assignee=plan.assignee,
                                       status=status, attempt=attempt, **fields)

    def test_scoped_route_progress_and_assignee_overdue_totals_use_promised_intervals(self):
        route = self.plan("Утренний маршрут")
        second = self.plan("Вечерний маршрут", capacity=2)
        wholesale = self.plan("Оптовый маршрут", "expediter", "b2b")
        yesterday = self.plan("Вчерашний маршрут", day=self.day - timedelta(days=1))
        late = self.stop(route, "late", "in_transit")
        self.stop(route, "delivered", "delivered")
        self.stop(route, "unknown", "assigned", promised=False)
        failed = self.stop(second, "failed", "failed", is_current=False)
        self.stop(second, "retry", "assigned", attempt=2, order=failed.order,
                  retry_starts_at=self.now - timedelta(minutes=15), retry_ends_at=self.now)
        self.stop(wholesale, "partial", "partial")
        self.stop(yesterday, "yesterday", "assigned")
        self.client.force_login(self.staff["logist"])

        with patch("django.utils.timezone.now", return_value=self.now):
            response = self.client.get("/office/delivery-overview/", {"channel": "b2c"})
        self.assertContains(response, "Оперативная сводка доставки")
        self.assertContains(response, "Утренний маршрут")
        self.assertNotContains(response, "Оптовый маршрут")
        self.assertNotContains(response, "Вчерашний маршрут")
        self.assertNotContains(response, "Скрытый адрес")
        self.assertEqual(response.context["day"], self.day)
        rows = {row["plan"].pk: row for row in response.context["routes"]}
        self.assertEqual((rows[route.pk]["total"], rows[route.pk]["completed"], rows[route.pk]["overdue"]),
                         (3, 1, 1))
        self.assertEqual((rows[second.pk]["completed"], rows[second.pk]["failed"], rows[second.pk]["overdue"]),
                         (1, 1, 0))
        employees = response.context["employees"]
        self.assertEqual(len(employees), 1)
        self.assertEqual((employees[0]["route_count"], employees[0]["total"],
                          employees[0]["completed"], employees[0]["overdue"]), (2, 5, 2, 1))
        self.assertContains(response, reverse("delivery_control") + f"?plan_id={route.pk}")
        result = self.client.get(reverse("delivery_control"), {"plan_id": str(route.pk)})
        self.assertContains(result, late.order_id)
        self.assertNotContains(result, failed.order_id)
        self.assertEqual(self.client.get(reverse("delivery_control"), {"plan_id": "invalid"}).status_code, 404)
        response = self.client.get("/office/delivery-overview/", {"day": yesterday.day.isoformat()})
        self.assertContains(response, "Вчерашний маршрут")
        self.assertNotContains(response, "Утренний маршрут")

    def test_summary_access_and_filter_validation(self):
        path = "/office/delivery-overview/"
        self.client.force_login(self.staff["courier"])
        self.assertEqual(self.client.get(path).status_code, 403)
        self.client.force_login(self.staff["director"])
        response = self.client.get(path)
        self.assertContains(response, "Маршрутов по этим фильтрам нет.")
        self.assertNotContains(response, reverse("delivery_plan_office"))
        self.assertEqual(self.client.get(path, {"day": "2026-02-30"}).status_code, 400)
        self.assertEqual(self.client.get(path, {"channel": "invalid"}).status_code, 400)
