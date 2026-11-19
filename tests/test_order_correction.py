from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from commerce.models import DeliveryWindow, Order, OrderLine, Outbox, Product, StaffProfile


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


    def test_composition_edit_reuses_own_stock_and_delivery_slot_and_freezes_on_export(self):
        users = get_user_model().objects
        buyer = users.create_user("composition-buyer")
        manager = users.create_user("composition-manager")
        StaffProfile.objects.create(user=manager, role="manager")
        common = {"category": "Продукты", "unit": "уп."}
        old = Product.objects.create(external_id="old", sku="OLD", name="Тесто", available=4,
                                     retail_price_minor=12000, **common)
        added = Product.objects.create(external_id="new", sku="NEW", name="Вареники", available=2,
                                       retail_price_minor=17000, **common)
        now = timezone.now()
        slot = DeliveryWindow.objects.create(name="Интервал", channel="b2c", active=True, capacity=1,
                                             starts_at=now + timedelta(hours=1), ends_at=now + timedelta(hours=2),
                                             fee_minor=5000, minimum_minor=25000)
        order = Order.objects.create(user=buyer, contact="999", address="Бишкек", total_minor=45000,
                                     delivery_window=slot, payment_method="cash_on_delivery",
                                     idempotency_key="composition", request_hash="order-hash")
        OrderLine.objects.create(order=order, product=old, sku=old.sku, name=old.name, unit=old.unit,
                                 quantity=4, unit_price_minor=10000)
        event = Outbox.objects.create(order=order, payload={"lines": [], "total_minor": 45000})
        url = f"/api/v1/orders/{order.pk}/corrections"
        self.client.force_login(manager)
        office = self.client.get(f"/office/orders/{order.pk}/")
        self.assertContains(office, "Изменить состав")
        body = {"version": 1, "reason": "Уточнили количество",
                "lines": [{"sku": "OLD", "quantity": 4}, {"sku": "NEW", "quantity": 3}]}
        failure = self.client.post(url, body, content_type="application/json")
        self.assertEqual(failure.json()["code"], "insufficient_stock")
        order.refresh_from_db()
        self.assertEqual(order.version, 1)
        self.assertEqual(order.lines.get().quantity, 4)
        body["lines"][1]["quantity"] = 1
        saved = self.client.post(url, body, content_type="application/json")
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(saved.json()["total_minor"], 70000)
        entry = saved.json()["corrections"][0]
        self.assertEqual(entry["before"]["lines"][0]["unit_price_minor"], 10000)
        self.assertEqual(entry["after"]["total_minor"], 70000)
        self.assertEqual(order.lines.filter(held=True).count(), 2)
        self.assertEqual(self.client.post(url, body, content_type="application/json").status_code, 409)
        path = "/api/v1/integration/1c/orders"
        queue = self.client.get(path, HTTP_AUTHORIZATION="Bearer synthetic-adapter").json()["items"][0]
        self.assertEqual(queue["id"], str(event.pk))
        self.assertEqual(queue["payload"]["lines"], entry["after"]["lines"])
        self.assertEqual(queue["payload"]["pricing"]["delivery_fee_minor"], 5000)
        late = self.client.post(url, body | {"version": 2}, content_type="application/json")
        self.assertEqual(late.status_code, 409)
