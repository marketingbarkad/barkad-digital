from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from commerce.models import Audit, GoPayPayment, Order


class RefundReviewTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.proposer = users.objects.create_superuser("proposer")
        self.reviewer = users.objects.create_user("reviewer")
        self.buyer = users.objects.create_user("buyer")
        order = Order.objects.create(user=self.buyer, contact="", address="Демо", total_minor=1800,
                                     payment_method="gopay", payment_status="test_paid",
                                     idempotency_key="paid", request_hash="hash")
        self.payment = GoPayPayment.objects.create(order=order, amount_minor=1800, status="committed",
                                                   provider_id="ed" * 16)
        self.endpoint = "/api/v1/office/finance/refunds"
        self.payload = {"payment_id": str(self.payment.pk), "amount_minor": 1200, "reason": "Частичный возврат"}

    def send(self, actor, payload, path=None, key="case-key"):
        self.client.force_login(actor)
        return self.client.post(path or self.endpoint, payload, content_type="application/json",
                                HTTP_IDEMPOTENCY_KEY=key)

    def test_partial_refunds_reserve_balance_and_require_independent_review(self):
        self.assertEqual(self.send(self.buyer, self.payload).status_code, 403)
        grant = Permission.objects.filter(content_type__app_label="commerce", codename="review_refundcase").get()
        self.reviewer.user_permissions.add(grant)
        first = self.send(self.proposer, self.payload)
        self.assertEqual(first.status_code, 201, first.content)
        row = first.json()
        self.assertEqual(row["status"], "pending_review")
        self.assertEqual(self.send(self.proposer, self.payload).json()["id"], row["id"])
        self.assertEqual(self.send(self.proposer, {**self.payload, "amount_minor": 1201}).status_code, 409)
        path = f"{self.endpoint}/{row['id']}/decision"
        decision = {"version": 1, "decision": "approve", "reason": "Сумма проверена"}
        self.assertEqual(self.send(self.proposer, decision, path).status_code, 403)
        self.assertEqual(self.send(self.reviewer, {**decision, "version": 2}, path).status_code, 409)
        approved = self.send(self.reviewer, decision, path)
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertEqual(approved.json()["status"], "approved")
        self.assertEqual(approved.json()["execution_status"], "not_submitted")
        self.assertEqual(self.send(self.proposer, {**self.payload, "amount_minor": 601}, key="excess").status_code, 409)

        second = self.send(self.proposer, {**self.payload, "amount_minor": 600}, key="remainder")
        self.assertEqual(second.status_code, 201, second.content)
        rejection = dict(decision, decision="reject")
        rejected = self.send(self.reviewer, rejection, f"{self.endpoint}/{second.json()['id']}/decision")
        self.assertEqual(rejected.status_code, 200, rejected.content)
        self.assertEqual(self.send(self.proposer, {**self.payload, "amount_minor": 600}, key="replacement").status_code, 201)
        self.assertEqual(Audit.objects.filter(order_id=self.payment.order_id, action="refund_review_approve").count(), 1)
        self.assertContains(self.client.get("/office/finance/refunds/"), "Согласование возвратов")
        self.payment.order.refresh_from_db()
        self.assertEqual(self.payment.order.payment_status, "test_paid")
