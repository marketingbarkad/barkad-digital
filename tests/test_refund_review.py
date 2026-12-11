from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from commerce import refunds
from commerce.models import Audit, DemoRefundReceipt, GoPayPayment, Order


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

    def approved_execution_path(self, amount):
        self.reviewer.user_permissions.add(Permission.objects.get(content_type__app_label="commerce",
                                                                  codename="review_refundcase"))
        proposal = self.send(self.proposer, self.payload | {"amount_minor": amount})
        self.assertEqual(proposal.status_code, 201, proposal.content)
        base = f"{self.endpoint}/{proposal.json()['id']}"
        approved = self.send(self.reviewer, {"version": 1, "decision": "approve", "reason": "Сумма проверена"},
                             base + "/decision")
        self.assertEqual(approved.status_code, 200, approved.content)
        return base + "/execution"

    def test_retry_after_lost_confirmation_reuses_one_partial_return(self):
        path = self.approved_execution_path(1200)
        self.assertEqual(self.send(self.reviewer, {"action": "submit"}, path).status_code, 403)
        original = getattr(refunds, "send_demo_refund", None)

        def accept_then_timeout(case):
            original(case)
            raise TimeoutError

        with patch("commerce.refunds.send_demo_refund", create=True, side_effect=accept_then_timeout) as gateway:
            sent = self.send(self.proposer, {"action": "submit"}, path)
            self.assertEqual(sent.status_code, 202, sent.content)
            self.assertEqual(sent.json()["execution_status"], "awaiting_confirmation")
            self.assertIsNone(sent.json()["execution_id"])
            self.assertContains(self.client.get("/office/finance/refunds/"), "Проверить результат")
            confirmed = self.send(self.proposer, {"action": "submit"}, path)
            self.assertEqual(confirmed.status_code, 200, confirmed.content)
            row = confirmed.json()
            self.assertEqual(row["execution_status"], "succeeded")
            self.assertEqual(row["execution_source"], "demo")
            self.assertTrue(row["execution_id"])
            self.assertEqual(gateway.call_count, 1)
        replay = self.send(self.proposer, {"action": "reconcile"}, path).json()
        self.assertEqual(replay["execution_id"], row["execution_id"])
        receipt = DemoRefundReceipt.objects.get()
        self.assertEqual((str(receipt.pk), receipt.amount_minor), (row["execution_id"], 1200))
        self.assertEqual(Audit.objects.filter(order=self.payment.order, action="refund_demo_confirmed").count(), 1)
        self.assertEqual(self.send(self.proposer, self.payload | {"amount_minor": 601}, key="excess").status_code, 409)
        self.assertEqual(self.send(self.proposer, self.payload | {"amount_minor": 600}, key="remaining").status_code, 201)
        self.payment.order.refresh_from_db()
        self.assertEqual(self.payment.order.payment_status, "test_paid")

    def test_timeout_without_receipt_keeps_reservation_and_can_be_retried_after_lookup(self):
        path = self.approved_execution_path(1800)
        with self.settings(BARKAD_DEMO=False, SECURE_SSL_REDIRECT=False):
            self.assertEqual(self.send(self.proposer, {"action": "submit"}, path).status_code, 409)
        with patch("commerce.refunds.send_demo_refund", create=True, side_effect=TimeoutError) as gateway:
            self.assertEqual(self.send(self.proposer, {"action": "submit"}, path).status_code, 202)
            pending = self.send(self.proposer, {"action": "reconcile"}, path)
            self.assertEqual(pending.status_code, 202)
            self.assertEqual(pending.json()["execution_status"], "awaiting_confirmation")
            self.assertEqual(gateway.call_count, 1)
            self.assertEqual(self.send(self.proposer, self.payload | {"amount_minor": 1}, key="extra").status_code, 409)
        result = self.send(self.proposer, {"action": "submit"}, path)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["execution_status"], "succeeded")

    def test_back_office_keeps_refund_review_scoped_to_selected_payment(self):
        office = "/office/finance/refunds/"
        scoped = f"{office}?payment={self.payment.pk}"
        other_order = Order.objects.create(user=self.buyer, total_minor=1800, idempotency_key="other-paid",
                                           payment_method="gopay", payment_status="test_paid")
        other_payment = GoPayPayment.objects.create(order=other_order, amount_minor=1800, status="committed",
                                                    provider_id="bc" * 16)
        other = self.send(self.proposer, self.payload | {"payment_id": str(other_payment.pk)}, key="other")
        self.assertEqual(other.status_code, 201)
        first = self.send(self.proposer, self.payload)
        self.assertEqual(first.status_code, 201)
        self.assertContains(self.client.get(office), other.json()["id"])
        self.assertContains(self.client.get(f"/office/finance/verification/{self.payment.pk}/"), f'href="{scoped}"')
        filtered = self.client.get(scoped)
        self.assertContains(filtered, first.json()["id"])
        self.assertNotContains(filtered, other.json()["id"])
        self.assertContains(filtered, f'name="payment_id" maxlength="36" value="{self.payment.pk}"')
        self.assertEqual(self.client.get(office, {"payment": "invalid"}).status_code, 404)
        created = self.client.post(scoped, {**self.payload, "amount_minor": 100, "flow": "propose", "key": "scoped"})
        self.assertRedirects(created, scoped)
        first_page = self.client.get(scoped + "&limit=1")
        self.assertContains(first_page, "Следующая страница")
        second_page = self.client.get(office + "?" + first_page.context["next_query"])
        self.assertContains(second_page, first.json()["id"])
        self.assertNotContains(second_page, other.json()["id"])
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(scoped).status_code, 403)

    def test_back_office_posts_simulated_execution_for_an_approved_case(self):
        path = self.approved_execution_path(600)
        office = "/office/finance/refunds/"
        case_id = path.split("/")[-2]
        self.client.force_login(self.proposer)
        response = self.client.post(office, {"flow": "execute", "id": case_id, "action": "submit"})
        self.assertRedirects(response, office)
        self.assertContains(self.client.get(office), "Выполнен на учебном стенде")
