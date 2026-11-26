from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from commerce.models import GoPayDiscrepancy


class PaymentDiscrepancyReviewTests(TestCase):
    register = "/office/finance/verification/"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.reviewer = users.objects.create_user("payment-reviewer")
        cls.observer = users.objects.create_user("payment-observer")
        view = Permission.objects.get(content_type__app_label="commerce", codename="view_gopaypayment")
        change = Permission.objects.get(content_type__app_label="commerce", codename="change_gopaydiscrepancy")
        cls.reviewer.user_permissions.add(view, change)
        cls.observer.user_permissions.add(view)
        cls.discrepancy = GoPayDiscrepancy.objects.create(
            fingerprint="test-review", order_ref="0" * 32, provider_id="test-review", event="PAYMENT_COMMITTED",
            reason="amount_mismatch", amount_minor=900, expected_minor=1000,
        )
        cls.url = f"{cls.register}discrepancies/{cls.discrepancy.pk}/review/"

    def test_records_decision_once_and_preserves_both_original_amounts(self):
        self.client.force_login(self.reviewer)
        self.assertContains(self.client.get(self.register), self.url)
        self.assertEqual(self.client.post(self.url, {"note": "   "}).status_code, 400)
        note = "Сверено с учебным реестром провайдера"
        for _ in range(2):
            self.assertRedirects(self.client.post(self.url, {"note": note}), self.register)
        self.assertEqual(self.client.post(self.url, {"note": "Другое решение"}).status_code, 409)
        response = self.client.get(self.register)
        self.assertContains(response, note, count=1)
        self.assertContains(response, "payment-reviewer")
        self.discrepancy.refresh_from_db()
        self.assertEqual((self.discrepancy.amount_minor, self.discrepancy.expected_minor), (900, 1000))

    def test_observer_can_read_decision_but_cannot_write_it(self):
        self.client.force_login(self.observer)
        self.assertNotContains(self.client.get(self.register), self.url)
        self.assertEqual(self.client.post(self.url, {"note": "Запись"}).status_code, 403)
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.client.post(self.url, {"note": "Разбор завершён"})
        self.client.force_login(self.observer)
        self.assertContains(self.client.get(self.register), "Разбор завершён")
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.post(self.url.replace(f"/{self.discrepancy.pk}/", "/999999/"),
                                          {"note": "Запись"}).status_code, 404)
