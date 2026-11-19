from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from commerce.models import Order, Outbox, StaffProfile


@override_settings(BARKAD_1C_TOKEN="synthetic-adapter")
class OrderCorrectionTests(TestCase):
    def test_manager_correction_is_versioned_and_freezes_when_exported(self):
        users = get_user_model()
        buyer = users.objects.create_user("buyer")
        manager = users.objects.create_user("manager")
        other = users.objects.create_user("another-manager")
        for user in (manager, other):
            StaffProfile.objects.create(user=user, role="manager")
        order = Order.objects.create(user=buyer, contact="999", address="Старый адрес",
                                     total_minor=1250, payment_method="cash_on_delivery",
                                     idempotency_key="draft", request_hash="order-hash")
        event = Outbox.objects.create(order=order, payload={"order_id": str(order.pk), "total_minor": 1250,
                                                          "address": "Старый адрес"})
        payload = {"version": 1, "address": "Новый адрес", "comment": "Вход со двора", "reason": "Уточнили адрес"}
        endpoint = f"/api/v1/orders/{order.pk}/corrections"

        def change(actor, fields):
            self.client.force_login(actor)
            return self.client.post(endpoint, fields, content_type="application/json")

        self.assertEqual(change(buyer, payload).status_code, 403)
        self.assertEqual(change(manager, {**payload, "lines": []}).status_code, 400)
        saved = change(manager, payload)
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(saved.json()["version"], 2)
        self.assertEqual(saved.json()["corrections"][0]["before"], {"address": "Старый адрес", "comment": ""})
        self.assertEqual(change(other, payload).status_code, 409)
        office = self.client.get(f"/office/orders/{order.pk}/")
        self.assertContains(office, "Уточнили адрес")
        self.assertContains(office, "Новый адрес")
        self.assertContains(office, "Сохранить уточнение")
        queue = "/api/v1/integration/1c/orders"
        service = {"HTTP_AUTHORIZATION": "Bearer synthetic-adapter"}
        fetched = self.client.get(queue, **service).json()["items"][0]
        self.assertEqual(fetched["id"], str(event.pk))
        self.assertEqual(fetched["payload"]["address"], "Новый адрес")
        self.assertEqual(fetched["payload"]["comment"], "Вход со двора")
        self.assertEqual(fetched["payload"]["total_minor"], 1250)
        self.assertEqual(fetched["version"], 2)
        late = change(other, {**payload, "version": 2, "address": "Запоздалая правка"})
        self.assertEqual(late.status_code, 409)
        self.assertEqual(self.client.get(queue, **service).json()["items"][0], fetched)
        self.assertNotContains(self.client.get(f"/office/orders/{order.pk}/"), "Сохранить уточнение")
