import json
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase

from commerce.models import (
    AccountingDocument, AccountSnapshot, Company, DemoRefundReceipt, GoPayPayment, Order, RefundCase, Site,
)


def verify_sample(data):
    with TemporaryDirectory() as folder:
        path = Path(folder) / "sample.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        output = StringIO()
        call_command("verify_payment_reconciliation", str(path), stdout=output)
    return json.loads(output.getvalue())


def run_report(refs, rows, **overrides):
    return verify_sample({"currency": "KGS", "as_of": "2026-11-25T12:00:00+06:00",
                          "order_refs": [str(ref) for ref in refs], "payments": rows} | overrides)


class PaymentReconciliationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = get_user_model().objects.create_user("reconciliation-buyer")
        cls.payments = []
        for index in range(4):
            order = Order.objects.create(user=user, address="Бишкек", contact="", total_minor=1500,
                                         payment_method="gopay", payment_status="test_paid",
                                         idempotency_key=f"reconciliation-{index}", request_hash="test")
            cls.payments.append(GoPayPayment.objects.create(
                order=order, provider_id=f"{index + 1:032x}", amount_minor=1500, status="committed",
            ))

    def row(self, payment, **overrides):
        return {"order_ref": str(payment.order_id), "provider_id": payment.provider_id, "status": payment.status,
                "amount_minor": payment.amount_minor} | overrides

    def test_compares_both_sides_and_recheck_never_changes_financial_records(self):
        changed, missing, _, outside = self.payments
        external_only = uuid4()
        refs = [changed.order_id, missing.order_id, external_only]
        imported = [self.row(changed, amount_minor=1200, status="failed", provider_id="e" * 32),
                    self.row(missing, order_ref=str(external_only), provider_id="f" * 32)]
        before = list(GoPayPayment.objects.order_by("pk").values())
        report = run_report(refs, imported)
        rows = {row["order_ref"]: row for row in report["items"]}
        self.assertEqual(set(rows), {str(ref) for ref in refs})
        self.assertNotIn(str(outside.order_id), rows)
        difference = rows[str(changed.order_id)]
        self.assertEqual(difference["differences"], ["provider_id", "amount_minor", "status"])
        self.assertEqual(difference["backend"]["amount_minor"], 1500)
        self.assertEqual(difference["accounting"][0]["amount_minor"], 1200)
        self.assertEqual(rows[str(missing.order_id)]["result"], "missing_accounting")
        self.assertEqual(rows[str(external_only)]["result"], "missing_backend")
        repeated = run_report([changed.order_id], [self.row(changed)])
        self.assertEqual(repeated["items"][0]["result"], "matched")
        self.assertEqual(list(GoPayPayment.objects.order_by("pk").values()), before)
        self.assertEqual(Order.objects.filter(payment_status="test_paid").count(), 4)

    def test_does_not_pick_a_match_from_duplicate_order_or_provider_references(self):
        first, second, third, _ = self.payments
        report = run_report([first.order_id, second.order_id, third.order_id],
                                 [self.row(first), self.row(first, amount_minor=1300),
                                  self.row(second), self.row(third, provider_id=second.provider_id)])
        self.assertEqual([row["result"] for row in report["items"]], ["ambiguous"] * 3)
        self.assertEqual(len(report["items"][0]["accounting"]), 2)

    def test_rejects_malformed_and_out_of_scope_records(self):
        first, second, _, _ = self.payments
        for rows, overrides in (([self.row(second)], {}),
                                ([self.row(first, amount_minor=True)], {}),
                                ([self.row(first)], {"currency": "USD"}),
                                ([self.row(first)], {"as_of": "2026-11-25T12:00:00"})):
            with self.subTest(rows=rows, overrides=overrides), self.assertRaises(CommandError):
                run_report([first.order_id], rows, **overrides)


class RefundAndDocumentReconciliationTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("reconciliation-partner")
        company = Company.objects.create(name="Учебный партнёр")
        self.site = Site.objects.create(company=company, name="Бишкек")
        self.order = Order.objects.create(user=user, site=self.site, address="Бишкек", contact="", total_minor=1500,
                                          payment_method="gopay", idempotency_key="refund-docs", request_hash="test")
        payment = GoPayPayment.objects.create(order=self.order, provider_id="a" * 32, amount_minor=1500,
                                              status="committed")
        self.refund = RefundCase.objects.create(payment=payment, proposed_by=user, amount_minor=500,
                                                idempotency_key="refund-docs", execution_status="succeeded")
        DemoRefundReceipt.objects.create(case=self.refund, amount_minor=500)
        RefundCase.objects.create(payment=payment, proposed_by=user, amount_minor=300, idempotency_key="pending")
        self.document = AccountingDocument.objects.create(site=self.site, order=self.order, external_id="INVOICE-50")
        self.document.revisions.create(version=1, kind="invoice", number="OLD", status="available", payload=b"old")
        self.document.revisions.create(version=2, kind="invoice", number="CURRENT", status="withdrawn")
        self.external_refund = {"order_ref": str(self.order.pk), "case_id": str(self.refund.pk),
                                "amount_minor": 500, "status": "succeeded"}
        self.external_document = {"order_ref": str(self.order.pk), "site_id": str(self.site.pk),
                                  "external_id": self.document.external_id, "version": 2,
                                  "kind": "invoice", "number": "CURRENT", "status": "withdrawn"}

    def test_partial_refunds_and_latest_document_are_rechecked_without_writes(self):
        report = run_report([self.order.pk], [], refunds=[self.external_refund | {"amount_minor": 400}],
                                 documents=[self.external_document | {"version": 1, "status": "available"}])
        refund, = report["refunds"]
        document, = report["documents"]
        self.assertEqual(refund["differences"], ["amount_minor"])
        self.assertEqual(refund["backend"]["amount_minor"], 500)
        self.assertEqual(document["differences"], ["version", "status"])
        self.assertEqual(document["backend"]["version"], 2)
        self.assertNotIn("payload", document["backend"])
        corrected = run_report([self.order.pk], [], refunds=[self.external_refund],
                                    documents=[self.external_document])
        self.assertEqual(corrected["refunds"][0]["result"], "matched")
        self.assertEqual(corrected["documents"][0]["result"], "matched")
        self.refund.refresh_from_db()
        self.assertEqual(self.refund.execution_status, "succeeded")
        self.assertEqual(self.refund.demo_receipt.amount_minor, 500)
        self.assertEqual(self.document.revisions.get(version=2).status, "withdrawn")

    def test_missing_and_duplicate_rows_are_reported_per_identity(self):
        foreign_site = Site.objects.create(company=self.site.company, name="Другая точка")
        report = run_report([self.order.pk], [], refunds=[self.external_refund | {"case_id": str(uuid4())}],
                                 documents=[self.external_document, self.external_document,
                                            self.external_document | {"site_id": str(foreign_site.pk)}])
        self.assertCountEqual([row["result"] for row in report["refunds"]], ["missing_backend", "missing_accounting"])
        self.assertCountEqual([row["result"] for row in report["documents"]], ["ambiguous", "missing_backend"])
        empty = run_report([self.order.pk], [], documents=[])
        self.assertNotIn("refunds", empty)
        self.assertEqual(empty["documents"][0]["result"], "missing_accounting")

    def test_rejects_out_of_scope_refund_and_invalid_document_version(self):
        with self.assertRaisesMessage(CommandError, "вне списка order_refs"):
            run_report([self.order.pk], [], refunds=[self.external_refund | {"order_ref": str(uuid4())}])
        with self.assertRaisesMessage(CommandError, "documents[0].version"):
            run_report([self.order.pk], [], documents=[self.external_document | {"version": True}])


class BalanceReconciliationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = Company.objects.create(name="Учебная оптовая сеть")
        cls.first = Site.objects.create(company=company, name="Центр")
        cls.second = Site.objects.create(company=company, name="Север")
        cls.third = Site.objects.create(company=company, name="Юг")
        cls.fourth = Site.objects.create(company=company, name="Запад")
        cls.as_of = datetime(2026, 11, 25, 6, 0, tzinfo=timezone.utc)
        cls.amounts = {"debt_minor": 25000, "overdue_minor": 7000,
                       "credit_limit_minor": 40000, "available_credit_minor": 15000}
        AccountSnapshot.objects.create(site=cls.first, version=1, as_of=cls.as_of,
                                       amounts=cls.amounts | {"debt_minor": 26000})
        AccountSnapshot.objects.create(site=cls.first, version=2, as_of=cls.as_of, amounts=cls.amounts)
        AccountSnapshot.objects.create(site=cls.second, version=1, as_of=cls.as_of,
                                       amounts={"debt_minor": 0, "overdue_minor": 0})

    def row(self, site, **overrides):
        return {"site_id": str(site.pk), "version": 2, "as_of": "2026-11-25T12:00:00+06:00"} | self.amounts | overrides

    def report(self, sites, rows):
        return verify_sample({"currency": "KGS", "as_of": "2026-11-25T13:00:00+06:00",
                              "site_refs": [str(site.pk) for site in sites], "balances": rows})

    def test_compares_latest_snapshot_and_rechecks_without_changes(self):
        before = list(AccountSnapshot.objects.order_by("pk").values())
        report = self.report([self.first], [self.row(self.first, debt_minor=24000, credit_limit_minor=None)])
        result, = report["balances"]
        self.assertEqual(result["result"], "mismatch")
        self.assertEqual(result["differences"], ["debt_minor", "credit_limit_minor"])
        self.assertEqual(result["backend"]["version"], 2)
        self.assertEqual(result["accounting"][0]["debt_minor"], 24000)
        corrected = self.report([self.first], [self.row(self.first)])
        self.assertEqual(corrected["balances"][0]["result"], "matched")
        self.assertEqual(list(AccountSnapshot.objects.order_by("pk").values()), before)

    def test_zero_missing_snapshots_and_duplicates_remain_distinct(self):
        report = self.report([self.first, self.second, self.third, self.fourth], [
            self.row(self.first), self.row(self.first), self.row(self.third),
        ])
        rows = {row["site_id"]: row for row in report["balances"]}
        self.assertEqual(rows[str(self.first.pk)]["result"], "ambiguous")
        self.assertEqual(rows[str(self.second.pk)]["result"], "missing_accounting")
        self.assertEqual(rows[str(self.second.pk)]["backend"]["debt_minor"], 0)
        self.assertEqual(rows[str(self.third.pk)]["result"], "missing_backend")
        self.assertEqual(rows[str(self.fourth.pk)]["result"], "missing_both")
        self.assertIsNone(rows[str(self.fourth.pk)]["backend"])

    def test_combined_report_and_invalid_balance_values(self):
        ref = uuid4()
        combined = run_report([ref], [], site_refs=[str(self.first.pk)], balances=[self.row(self.first)])
        self.assertEqual(combined["items"][0]["result"], "missing_both")
        self.assertEqual(combined["balances"][0]["result"], "matched")
        for row, error in ((self.row(self.second), "вне списка site_refs"),
                           (self.row(self.first, overdue_minor=26000), "overdue_minor"),
                           (self.row(self.first, as_of="2026-11-25T12:00:00"), "as_of")):
            with self.subTest(row=row), self.assertRaisesMessage(CommandError, error):
                self.report([self.first], [row])
