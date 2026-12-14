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


    def test_review_filter_applies_before_pagination_and_survives_saving(self):
        newer = GoPayDiscrepancy.objects.create(
            fingerprint="test-review-newer", order_ref="1" * 32, provider_id="test-review-newer",
            event="PAYMENT_COMMITTED", reason="amount_mismatch", amount_minor=990, expected_minor=1000,
        )
        self.client.force_login(self.reviewer)
        self.client.post(f"{self.register}discrepancies/{newer.pk}/review/", {"note": "Reviewed first"})

        query = "review=pending&q=test-review&limit=1"
        response = self.client.get(f"{self.register}?{query}")
        self.assertEqual([row["id"] for row in response.context["discrepancies"]], [self.discrepancy.pk])
        self.assertContains(response, 'name="review"')
        self.assertContains(response, f'{self.url}?{query.replace("&", "&amp;")}')
        reviewed = self.client.get(self.register, {"review": "reviewed", "limit": 1})
        self.assertEqual([row["id"] for row in reviewed.context["discrepancies"]], [newer.pk])
        self.assertEqual(self.client.get(self.register, {"review": "other"}).status_code, 400)

        response = self.client.post(f"{self.url}?{query}", {"note": "Reviewed second"}, follow=True)
        self.assertEqual(response.request["QUERY_STRING"], query)
        self.assertEqual(response.context["discrepancies"], [])


    def test_finance_summary_exports_filtered_test_aggregates_and_audits_access(self):
        from csv import DictReader
        from datetime import datetime
        from io import BytesIO, StringIO
        from unittest.mock import patch
        from zoneinfo import ZoneInfo

        from openpyxl import load_workbook

        from commerce.models import FreedomPayTestPayment, GoPayPayment, Order, ReportActivity

        timestamp = datetime(2026, 12, 14, 0, 15, tzinfo=ZoneInfo("Asia/Bishkek"))
        with patch("django.utils.timezone.now", return_value=timestamp):
            for index, status in enumerate(("committed", "committed", "failed")):
                order = Order.objects.create(user=self.observer, total_minor=1500, idempotency_key=f"summary-{index}")
                GoPayPayment.objects.create(order=order, status=status, amount_minor=1500,
                                            provider_id=f"private-provider-{index}")
            FreedomPayTestPayment.objects.create(provider_id="100", order_ref="private-reference",
                                                 status="success", amount_minor=5000)
        GoPayDiscrepancy.objects.filter(pk=self.discrepancy.pk).update(created_at=timestamp)
        self.client.force_login(self.reviewer)
        filters = {"from": "2026-12-14", "to": "2026-12-14", "limit": 1, "offset": 1}
        csv_url, xlsx_url = self.register + "export.csv", self.register + "export.xlsx"
        self.assertContains(self.client.get(self.register, filters), csv_url)
        response = self.client.get(csv_url, filters)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        text = response.content.decode("utf-8-sig")
        rows = list(DictReader(StringIO(text)))
        payments = {(r["provider"], r["status"]): (r["count"], r["amount_minor"]) for r in rows if r["section"] == "payments"}
        self.assertEqual(payments, {("gopay", "committed"): ("2", "3000"), ("gopay", "failed"): ("1", "1500"),
                                    ("freedompay", "success"): ("1", "5000")})
        discrepancy, = [r for r in rows if r["section"] == "discrepancies"]
        self.assertEqual((discrepancy["status"], discrepancy["review"], discrepancy["count"], discrepancy["amount_minor"]),
                         ("amount_mismatch", "pending", "1", ""))
        self.assertEqual({r["mode"] for r in rows}, {"test"})
        for private_value in ("private-provider", "private-reference", self.discrepancy.provider_id):
            self.assertNotIn(private_value, text)
        response = self.client.get(xlsx_url, filters | {"provider": "gopay", "q": "private-provider-0"})
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(BytesIO(response.content), read_only=True)
        headers, payment = workbook.active.values
        self.assertEqual(payment[headers.index("count")], 1)
        workbook.close()
        self.assertEqual(self.client.get(csv_url, {"provider": "invalid"}).status_code, 400)
        self.reviewer.user_permissions.clear()
        self.assertEqual(self.client.get(csv_url).status_code, 403)
        self.assertEqual(list(ReportActivity.objects.order_by("pk").values_list("dataset", "file_format", "filters")), [
            ("payment_verification", "csv", {"from": "2026-12-14", "to": "2026-12-14"}),
            ("payment_verification", "xlsx", {"from": "2026-12-14", "to": "2026-12-14", "provider": "gopay",
                                             "search_applied": True}),
        ])
