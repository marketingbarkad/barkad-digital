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

    def test_pdf_download_checks_requested_version_and_current_finance_access(self):
        self.grant()
        ready = self.upload(1).json()
        url = API + self.url + "/documents/" + ready["id"] + "/file"
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get(url, {"version": 1}).status_code, 200)
        self.assertEqual(self.upload(2, number="ДЕМО-33").status_code, 200)
        self.assertEqual(self.client.get(url, {"version": 1}).status_code, 404)
        self.assertEqual(self.client.get(url, {"version": 2}).status_code, 200)
        self.assertEqual(self.client.get(url, {"version": "invalid"}).status_code, 400)
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(url, {"version": 2}).status_code, 404)
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(url, {"version": 2}).status_code, 404)
        self.client.force_login(self.finance)
        self.assertEqual(self.upload(3, status="withdrawn", pdf=False).status_code, 200)
        self.assertEqual(self.client.get(url, {"version": 3}).status_code, 404)

    def test_document_filter_applies_to_latest_revisions_before_pagination(self):
        self.grant()
        original = self.upload(1).json()
        self.upload(1, external_id="invoice-older", number="СЧ-01")
        self.upload(2, kind="waybill", status="withdrawn", pdf=False, number="НК-32")
        self.client.force_login(self.finance)
        listing = self.client.get(API + self.url, {"kind": "invoice", "limit": 1}).json()
        self.assertEqual([row["number"] for row in listing["documents"]], ["СЧ-01"])
        self.assertIsNone(listing["next_offset"])
        self.assertIn({"value": "waybill", "label": "Накладная"}, listing["document_kinds"])
        waybills = self.client.get(API + self.url, {"kind": "waybill"}).json()["documents"]
        self.assertEqual([(row["id"], row["status"], row["download_path"]) for row in waybills],
                         [(original["id"], "withdrawn", None)])
        self.assertEqual(self.client.get(API + self.url, {"kind": "other"}).status_code, 400)
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(API + self.url, {"kind": "invoice"}).status_code, 404)

    def test_document_number_and_status_filter_current_revisions_before_paging(self):
        self.grant()
        self.client.force_login(self.finance)
        for response in (
            self.upload(1, number="СЧ.01"),
            self.upload(2, "withdrawn", pdf=False, number="СЧ.01"),
            self.upload(1, external_id="other", number="СЧ.02"),
            self.upload(1, external_id="third", number="СЧ.03"),
            self.upload(1, external_id="unrelated", number="СЧ-04"),
        ):
            self.assertEqual(response.status_code, 200, response.content)
        filters = {"kind": "invoice", "status": "available", "q": " сч. ", "limit": 1}
        first = self.client.get(API + self.url, filters).json()
        self.assertEqual(first["next_offset"], 1)
        second = self.client.get(API + self.url, {**filters, "offset": 1}).json()
        self.assertIsNone(second["next_offset"])
        self.assertCountEqual([row["number"] for row in first["documents"] + second["documents"]],
                              ["СЧ.02", "СЧ.03"])
        self.assertEqual(self.client.get(API + self.url, {"status": "unknown"}).status_code, 400)

        web = self.client.get("/business/account/finance/", {**filters, "site": self.site.pk})
        self.assertContains(web, 'name="q" value="сч."')
        self.assertContains(web, 'value="available" selected')
        self.assertContains(web, 'q=%D1%81%D1%87.&amp;status=available&amp;kind=invoice&amp;offset=1')
        self.assertNotContains(web, "СЧ.01")
        self.assertNotContains(web, "СЧ-04")
        self.assertContains(web, 'q=%D1%81%D1%87.&amp;status=available&amp;kind=waybill#finance-documents')
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(API + self.url, filters).status_code, 404)

    def test_document_period_filters_current_issue_date_and_keeps_other_filters(self):
        self.grant()
        self.client.force_login(self.finance)
        for response in (
            self.upload(1, number="INV-OLD", issued_on="2026-11-19"),
            self.upload(2, number="INV-OLD", issued_on="2026-11-21"),
            self.upload(1, external_id="start", number="INV-START", issued_on="2026-11-18"),
            self.upload(1, external_id="end", number="INV-END", issued_on="2026-11-20"),
            self.upload(1, external_id="outside", number="INV-BEFORE", issued_on="2026-11-17"),
            self.upload(1, "failed", pdf=False, external_id="undated", number="INV-NO-DATE", issued_on=""),
        ):
            self.assertEqual(response.status_code, 200, response.content)
        filters = {"q": "INV-", "kind": "invoice", "status": "available",
                   "issued_from": "2026-11-18", "issued_to": "2026-11-20"}
        api_url = API + self.url
        response = self.client.get(api_url, filters)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertCountEqual([doc["number"] for doc in response.json()["documents"]], ["INV-START", "INV-END"])
        earlier = self.client.get(api_url, {"issued_to": "2026-11-17"}).json()["documents"]
        self.assertEqual([doc["number"] for doc in earlier], ["INV-BEFORE"])
        for invalid in ({"issued_from": "2026-02-30"}, {"issued_from": "20261118"},
                        {"issued_from": "2026-11-21", "issued_to": "2026-11-20"}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.client.get(api_url, invalid).status_code, 400)

        web = self.client.get("/business/account/finance/", {**filters, "site": self.site.pk, "limit": 1})
        self.assertContains(web, 'name="issued_from" value="2026-11-18"')
        self.assertContains(web, 'name="issued_to" value="2026-11-20"')
        self.assertContains(web, 'issued_from=2026-11-18&amp;issued_to=2026-11-20&amp;kind=invoice&amp;offset=1')
        self.assertContains(web, 'issued_from=2026-11-18&amp;issued_to=2026-11-20&amp;kind=waybill#finance-documents')
        self.assertNotContains(web, 'INV-OLD')

    def test_finance_web_shows_document_range_and_wayfinding_for_the_selected_site(self):
        self.grant()
        for number in range(1, 4):
            created = self.upload(1, external_id=f"inv-{number}", number=f"УЧЕБНЫЙ-{number}")
            self.assertEqual(created.status_code, 200)
        self.client.force_login(self.finance)
        url = "/business/account/finance/"
        query = {"site": self.site.pk, "kind": "invoice", "q": "УЧЕБНЫЙ", "limit": 2}
        page = self.client.get(url, query)
        self.assertContains(page, 'aria-label="Разделы финансов и документов"')
        self.assertContains(page, '<a href="#finance-balance">Взаиморасчёты</a>', html=True)
        self.assertContains(page, "Показаны документы 1–2")
        self.assertContains(page, 'rel="next"')
        second = self.client.get(url, query | {"offset": 2})
        self.assertContains(second, "Показан документ 3")
        self.assertContains(second, 'rel="prev"')
        self.assertNotContains(second, 'rel="next"')
        order = self.client.get(url, query | {"order_id": self.order.pk})
        self.assertNotContains(order, 'href="#finance-balance"')
        self.assertContains(order, "Показаны документы 1–2")
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(url, query).status_code, 404)

    def test_web_shows_som_freshness_and_separate_pdf_status(self):
        self.grant()
        self.importer(self.snapshot, self.report | {"as_of": "2026-11-19T04:00:00Z", "credit_limit_minor": None})
        ready = self.upload(1).json()
        self.upload(1, status="failed", pdf=False, external_id="waybill-14", kind="waybill", number="НК-14")
        self.client.force_login(self.finance)
        url = "/business/account/finance/"
        page = self.client.get(url, {"site": self.site.pk, "kind": "invoice"})
        self.assertContains(page, "250,00 сом")
        self.assertContains(page, "6,97 сом")
        self.assertContains(page, '<time datetime="2026-11-19T10:00:00+06:00">19.11.2026 10:00</time>', html=True)
        self.assertNotContains(page, "Кредитный лимит")
        self.assertContains(page, "Копия доступна")
        self.assertContains(page, f'href="{ready["download_path"]}?version={ready["version"]}"')
        self.assertNotContains(page, "НК-14")
        failed = self.client.get(url, {"site": self.site.pk, "kind": "waybill"})
        self.assertContains(failed, "Ошибка формирования")
        self.assertNotContains(failed, "Скачать PDF")
        self.assertContains(self.client.get(url, {"site": self.site.pk, "kind": "act"}),
                            "Документов этого вида пока нет.")

    def test_web_download_uses_the_version_shown_in_the_registry(self):
        self.grant()
        self.client.force_login(self.finance)
        registry = "/business/account/finance/"
        first = self.upload(1, number="ДЕМО-01").json()
        first_link = first["download_path"] + "?version=1"
        page = self.client.get(registry, {"site": self.site.pk})
        self.assertContains(page, f'href="{first_link}"')
        self.assertEqual(self.client.get(first_link).status_code, 200)

        self.assertEqual(self.upload(2, number="ДЕМО-02").status_code, 200)
        self.assertEqual(self.client.get(first_link).status_code, 404)
        second_link = first["download_path"] + "?version=2"
        self.assertContains(self.client.get(registry, {"site": self.site.pk}), f'href="{second_link}"')
        self.assertEqual(self.client.get(second_link).status_code, 200)
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(second_link).status_code, 404)

    def test_document_links_to_order_only_with_ordering_access(self):
        self.grant()
        self.assertEqual(self.upload(1).status_code, 200)
        self.assertEqual(self.upload(1, external_id="statement", kind="statement", number="ACT-01",
                                     order_id="").status_code, 200)
        self.client.force_login(self.finance)
        web_url = f"/business/account/finance/?site={self.site.pk}"
        order_path = f"/business/account/orders/{self.order.pk}/"
        order_api = f"{API}/orders/{self.order.pk}"
        api_url = API + self.url
        docs = {row["number"]: row for row in self.client.get(api_url).json()["documents"]}
        self.assertEqual(docs["ДЕМО-32"].get("order_path"), order_path)
        self.assertIsNone(docs["ACT-01"].get("order_path"))
        web = self.client.get(web_url)
        self.assertContains(web, f'href="{order_path}"', count=1)
        self.assertContains(self.client.get(order_path), str(self.order.pk))
        self.assertEqual(self.client.get(order_api).status_code, 200)

        Site.objects.filter(pk=self.site.pk).update(active=False)
        docs = {row["number"]: row for row in self.client.get(api_url).json()["documents"]}
        self.assertIsNone(docs["ДЕМО-32"].get("order_path"))
        self.assertIsNotNone(docs["ДЕМО-32"]["download_path"])
        self.assertNotContains(self.client.get(web_url), order_path)
        self.assertEqual(self.client.get(order_api).status_code, 404)

    def test_order_opens_its_own_document_registry_only_with_finance_access(self):
        self.assertEqual(self.upload(1).status_code, 200)
        self.assertEqual(self.upload(1, external_id="unlinked", order_id="", number="NO-LINK").status_code, 200)
        other_order = Order.objects.create(user=self.buyer, site=self.other_site, address="Бишкек", contact="",
                                           total_minor=600, payment_method="cash_on_delivery",
                                           idempotency_key="other-order", request_hash="hash")
        order_api = f"{API}/orders/{self.order.pk}"
        order_web = f"/business/account/orders/{self.order.pk}/"
        registry = f"/business/account/finance/?site={self.site.pk}&order_id={self.order.pk}"
        self.client.force_login(self.buyer)
        self.assertIsNone(self.client.get(order_api).json().get("documents_path"))
        self.assertNotContains(self.client.get(order_web), "Документы заказа")
        self.assertEqual(self.client.get(registry).status_code, 403)

        self.grant()
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get(order_api).json().get("documents_path"), registry)
        self.assertContains(self.client.get(order_web), registry.replace("&", "&amp;"))
        archive = self.client.get(registry)
        self.assertContains(archive, "Документы заказа")
        self.assertContains(archive, "ДЕМО-32")
        self.assertNotContains(archive, "NO-LINK")
        self.assertContains(archive, f'name="order_id" value="{self.order.pk}"')
        self.assertContains(archive, f'order_id={self.order.pk}&amp;kind=invoice#finance-documents')
        self.assertNotContains(archive, 'Взаиморасчёты')
        response = self.client.get(API + self.url, {"order_id": self.order.pk})
        self.assertEqual([row["number"] for row in response.json()["documents"]], ["ДЕМО-32"])
        self.assertEqual(self.client.get(API + self.url, {"order_id": other_order.pk}).json()["documents"], [])
        self.assertEqual(self.client.get(API + self.url, {"order_id": "invalid"}).status_code, 400)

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

    def test_partner_navigation_preserves_selected_site_across_catalog_finance_and_order(self):
        self.grant()
        Membership.objects.create(user=self.finance, site=self.other_site, finance_access=True)
        self.client.force_login(self.finance)
        site = self.other_site.pk
        cabinet = f"/business/account/?site={site}"
        finance = f"/business/account/finance/?site={site}"
        order = Order.objects.create(user=self.finance, site_id=site, address="Бишкек", contact="",
                                     total_minor=600, payment_method="cash_on_delivery",
                                     idempotency_key="second-site", request_hash="hash")
        for path in (cabinet, finance, f"/business/account/orders/{order.pk}/"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertContains(response, 'aria-label="Разделы кабинета"')
                destination = "" if path == cabinet else cabinet
                self.assertContains(response, f'href="{destination}#partner-catalog"')
                self.assertContains(response, f'href="{destination}#partner-orders"')
                self.assertContains(response, f'href="{finance}"')

    def test_partner_navigation_links_only_to_a_site_with_finance_access(self):
        self.grant()
        Membership.objects.create(user=self.finance, site=self.other_site, finance_access=False)
        self.client.force_login(self.finance)
        response = self.client.get(f"/business/account/?site={self.other_site.pk}")
        self.assertContains(response, f'href="/business/account/finance/?site={self.site.pk}"')
        self.assertNotContains(response, f'href="/business/account/finance/?site={self.other_site.pk}"')
        self.client.force_login(self.buyer)
        self.assertNotContains(self.client.get(f"/business/account/?site={self.site.pk}"), "Финансы и документы")
