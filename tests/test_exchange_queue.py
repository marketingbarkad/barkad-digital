from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from commerce.models import Order, Outbox, StaffProfile


API = "/api/v1"


@override_settings(BARKAD_1C_TOKEN="test-exchange-key")
class ExchangeQueueTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.admin = users.objects.create_superuser("root", password="Test-root-password")
        cls.warehouse = users.objects.create_user("warehouse")
        StaffProfile.objects.create(user=cls.warehouse, role="warehouse")
        buyer = users.objects.create_user("buyer")
        cls.order = Order.objects.create(user=buyer, total_minor=1200, contact="+996555010101",
                                         address="Конфиденциальный адрес", payment_method="cash_on_delivery",
                                         idempotency_key="test", request_hash="hash")
        cls.event = Outbox.objects.create(order=cls.order, payload={"address":"Конфиденциальный адрес"})

    def integration(self, path, method="get", data=None):
        call = getattr(self.client, method)
        return call(API + "/integration/1c" + path, data=data, content_type="application/json",
                    HTTP_AUTHORIZATION="Bearer test-exchange-key")

    def retry(self, version):
        return self.client.post(API + f"/office/integration/orders/{self.event.pk}/retry",
                                {"version":version,"reason":"Восстановили связь"}, content_type="application/json")

    def test_transport_error_has_versioned_retry_and_no_personal_payload(self):
        response = self.integration(f"/orders/{self.event.pk}/failure", "post",
                                    {"version":1,"kind":"transport","error_code":"TIMEOUT"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.integration("/orders").json()["items"], [])
        self.client.force_login(self.warehouse)
        self.assertEqual(self.client.get(API + "/office/integration/orders").status_code, 403)
        self.client.force_login(self.admin)
        status = self.client.get(API + "/office/integration/orders")
        self.assertContains(status, "transport_error")
        self.assertNotContains(status, "Конфиденциальный адрес")
        self.assertEqual(self.retry(1).status_code, 409)
        self.assertEqual(self.retry(2).status_code, 200)
        pending = self.integration("/orders").json()["items"]
        self.assertEqual(pending[0]["id"], str(self.event.pk))
        self.assertEqual(pending[0]["version"], 3)

    def test_unknown_result_waits_for_ack_and_rejects_late_failure(self):
        path = f"/orders/{self.event.pk}"
        failed = self.integration(path + "/failure", "post", {"version":1,"kind":"unknown","error_code":"LOST_ANSWER"})
        self.assertEqual(failed.status_code, 200, failed.content)
        self.client.force_login(self.admin)
        self.assertEqual(self.retry(2).json()["code"], "exchange_unknown")
        self.assertEqual(self.integration(path + "/ack", "post", {"external_id":"booked-doc"}).status_code, 200)
        late = self.integration(path + "/failure", "post", {"version":2,"kind":"transport","error_code":"LATE"})
        self.assertEqual(late.status_code, 409)
        self.order.refresh_from_db()
        self.assertEqual(self.order.exchange_status, "acknowledged")
