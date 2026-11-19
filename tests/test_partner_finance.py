from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from commerce.models import Company, Membership, Order, Product, Site


API = "/api/v1"


@override_settings(BARKAD_1C_TOKEN="synthetic-accounting-adapter")
class PartnerFinanceTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.finance = users.objects.create_user("partner-finance")
        self.buyer = users.objects.create_user("partner-order")
        self.stranger = users.objects.create_user("other-finance")
        employer = Company.objects.create(name="Тестовый партнёр")
        self.site = Site.objects.create(company=employer, name="Точка")
        self.other_site = Site.objects.create(company=employer, name="Другая точка")
        self.finance_membership = Membership.objects.create(user=self.finance, site=self.site)
        self.other_membership = Membership.objects.create(user=self.stranger, site=self.other_site)
        Membership.objects.create(user=self.buyer, site=self.site)
        self.order = Order.objects.create(user=self.buyer, site=self.site, address="Бишкек", contact="",
                                          total_minor=600, payment_method="cash_on_delivery",
                                          idempotency_key="op", request_hash="hash")
        self.report = {"version": 3, "as_of": timezone.now().isoformat(), "debt_minor": 25000,
                       "overdue_minor": 697, "credit_limit_minor": 40000, "available_credit_minor": 15000}
        self.headers = {"HTTP_AUTHORIZATION": "Bearer synthetic-accounting-adapter"}
        self.snapshot = f"/integration/1c/finance/{self.site.pk}/balance"
        self.document = f"/integration/1c/finance/{self.site.pk}/documents"
        self.url = f"/partner/sites/{self.site.pk}/finance"

    def grant(self):
        self.finance_membership.finance_access = True
        self.finance_membership.save(update_fields=("finance_access",))
        self.other_membership.finance_access = True
        self.other_membership.save(update_fields=("finance_access",))

    def importer(self, path, payload, authorized=True):
        return self.client.post(API + path, payload, content_type="application/json",
                                **(self.headers if authorized else {}))

    def upload(self, version, status="available", pdf=True, **fields):
        data = {"external_id": "inv-32", "kind": "invoice", "number": "ДЕМО-32", "order_id": str(self.order.pk),
                "version": version, "status": status, "issued_on": "2026-11-18"} | fields
        if pdf:
            data["file"] = SimpleUploadedFile("draft.pdf", b"%PDF-1.4\n% demo\n%%EOF\n", "application/pdf")
        return self.client.post(API + self.document, data, **self.headers)

    def test_balance_is_scoped_to_explicit_finance_access_and_versioned(self):
        self.assertEqual(self.importer(self.snapshot, self.report, authorized=False).status_code, 401)
        self.grant()
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(API + self.url).status_code, 404)
        self.client.force_login(self.finance)
        empty = self.client.get(API + self.url)
        self.assertEqual(empty.status_code, 200, empty.content)
        self.assertIsNone(empty.json()["balance"])
        self.assertEqual(empty.json()["balance_status"], "unavailable")
        saved = self.importer(self.snapshot, self.report)
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(self.importer(self.snapshot, {**self.report, "version": 2, "debt_minor": 1000,
                                                     "available_credit_minor": 39000}).status_code, 200)
        self.assertEqual(self.importer(self.snapshot, {**self.report, "debt_minor": 26000}).status_code, 409)
        data = self.client.get(API + self.url).json()
        self.assertEqual(data["balance"]["debt_minor"], 25000)
        self.assertEqual(data["balance"]["currency"], "KGS")
        self.assertEqual(self.order.total_minor, 600)
        self.assertContains(self.client.get(f"/business/account/finance/?site={self.site.pk}"), "Задолженность")
        self.assertContains(self.client.get(f"/business/account/?site={self.site.pk}"), "Финансы и документы")
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(API + self.url).status_code, 404)

    def test_pdf_is_private_and_failed_revision_replaces_availability(self):
        self.grant()
        self.client.force_login(self.finance)
        forged = self.upload(1, order_id=str(Site.objects.first().pk))
        self.assertEqual(forged.status_code, 404)
        created = self.upload(1)
        self.assertEqual(created.status_code, 200, created.content)
        result = created.json()
        download = API + self.url + "/documents/" + result["id"] + "/file"
        file_response = self.client.get(download)
        self.assertEqual(file_response.status_code, 200)
        self.assertTrue(file_response.headers["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(file_response.headers["Cache-Control"], "no-store")
        self.assertTrue(file_response.content.startswith(b"%PDF-"))
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(download).status_code, 404)

        bad = self.upload(1, number="ДРУГОЙ")
        self.assertEqual(bad.status_code, 409)
        failure = self.upload(2, "failed", pdf=False)
        self.assertEqual(failure.status_code, 200, failure.content)
        self.client.force_login(self.finance)
        response = self.client.get(API + self.url)
        self.assertEqual(response.json()["documents"][0]["status"], "failed")
        self.assertEqual(self.client.get(download).status_code, 404)
        self.assertContains(self.client.get(f"/business/account/finance/?site={self.site.pk}"), "Ошибка формирования")
        self.assertEqual(self.upload(1).status_code, 200)
        self.assertEqual(self.client.get(download).status_code, 404)

    def test_finance_only_context_survives_ordering_suspension(self):
        self.grant()
        Site.objects.filter(pk=self.site.pk).update(active=False)
        Product.objects.create(external_id="p", sku="SKU", name="Демо", category="Хлеб", unit="уп.",
                               retail_price_minor=300, available=10)
        self.client.force_login(self.finance)
        result = self.client.get(API + "/me/contexts").json()
        self.assertEqual(result["role"], "partner")
        self.assertEqual(result["sites"], [])
        self.assertEqual([row["id"] for row in result["finance_sites"]], [str(self.site.pk)])
        self.assertEqual(self.client.get(API + self.url).status_code, 200)
        self.assertEqual(self.client.post(API + "/cart/quote", {"lines": [{"sku": "SKU", "quantity": 1}]},
                                          content_type="application/json").status_code, 400)
