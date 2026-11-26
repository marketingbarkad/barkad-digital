from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from commerce.models import Audit, Delivery, DeliveryWindow, Order, StaffProfile


class DeliveryMonitorTests(TestCase):
    def test_registry_uses_order_snapshot_and_server_delivery_event(self):
        actors = {}
        for role in ("logist", "courier"):
            user = get_user_model().objects.create_user(role)
            StaffProfile.objects.create(user=user, role=role)
            actors[role] = user
        buyer = get_user_model().objects.create_user("buyer")
        now = timezone.now().replace(microsecond=0)
        start = now - timedelta(hours=3)
        end = now - timedelta(hours=2)
        window = DeliveryWindow.objects.create(name="Утро", channel="b2c", starts_at=now,
                                               ends_at=now + timedelta(days=1), capacity=10,
                                               fee_minor=0, minimum_minor=0)
        promised = {"starts_at": start.isoformat(), "ends_at": end.isoformat()}

        def delivery(key, status, snapshot=None):
            order = Order.objects.create(user=buyer, address="Скрытый адрес", contact="+996555020000",
                                         total_minor=100, idempotency_key=key, request_hash="hash",
                                         payment_method="cash_on_delivery", delivery_window=window,
                                         pricing={} if snapshot is None else {"delivery_window": snapshot})
            return Delivery.objects.create(order=order, assignee=actors["courier"], status=status)

        on_time = delivery("one", "delivered", promised)
        finished_at = end - timedelta(minutes=5)
        completed = Audit.objects.create(order=on_time.order, actor=actors["courier"], action="delivery_deliver",
                                         previous="in_transit", current="delivered")
        Audit.objects.filter(pk=completed.pk).update(happened_at=finished_at)
        late = delivery("two", "assigned", promised)
        undated = delivery("three", "collected")

        path = "/api/v1/office/deliveries"
        self.client.force_login(actors["courier"])
        self.assertEqual(self.client.get(path).status_code, 403)
        self.client.force_login(actors["logist"])
        response = self.client.get(path, {"assignee_id": actors["courier"].pk, "channel": "b2c"})
        self.assertEqual(response.status_code, 200, response.content)
        rows = {row["id"]: row for row in response.json()["items"]}
        self.assertEqual(rows[str(on_time.pk)]["timing"], "on_time")
        self.assertEqual(rows[str(on_time.pk)]["finished_at"], finished_at.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual(rows[str(late.pk)]["timing"], "overdue")
        self.assertIsNone(rows[str(late.pk)]["finished_at"])
        self.assertEqual(rows[str(undated.pk)]["timing"], "unknown")
        self.assertNotContains(response, "+996555020000")
        self.assertNotContains(response, "Скрытый адрес")
        filtered = self.client.get(path, {"status": "assigned"}).json()["items"]
        self.assertEqual([row["id"] for row in filtered], [str(late.pk)])
        self.assertContains(self.client.get("/office/deliveries/"), "Просрочено")
        self.assertContains(self.client.get("/office/"), "/office/deliveries/")

        office = "/office/deliveries/"
        result = self.client.get(office, {"channel": "b2c", "status": "assigned", "limit": 1})
        self.assertContains(result, 'aria-label="Реестр доставок"')
        self.assertContains(result, late.order_id)
        self.assertNotContains(result, on_time.order_id)
        self.assertNotContains(result, "Скрытый адрес")
        self.assertEqual({card["code"]: card["count"] for card in result.context["metrics"]},
                         {"assigned": 1, "collected": 1, "in_transit": 0,
                          "delivered": 1, "partial": 0, "failed": 0})
        self.assertContains(result, 'channel=b2c&amp;limit=1&amp;status=delivered')
        self.client.force_login(actors["courier"])
        result = self.client.get(office)
        self.assertNotContains(result, 'aria-label="Реестр доставок"', status_code=403)
