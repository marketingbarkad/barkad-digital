from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from commerce.models import AccountingDocument, Company, Membership, Order, Site, StaffProfile


@override_settings(BARKAD_1C_TOKEN="test-office-document-import")
class OfficeDocumentsTests(TestCase):
    url = "/office/finance/documents/"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.finance = users.objects.create_user("document-controller")
        cls.finance.user_permissions.add(Permission.objects.get(
            content_type__app_label="commerce", codename="view_accountingdocument",
        ))
        cls.partner = users.objects.create_user("document-partner")
        cls.site = Site.objects.create(company=Company.objects.create(name="Альфа"), name="Север")
        cls.other_site = Site.objects.create(company=Company.objects.create(name="Бета"), name="Юг")
        Membership.objects.create(user=cls.partner, site=cls.site, finance_access=True)
        cls.order = Order.objects.create(user=cls.partner, site=cls.site, address="Бишкек", contact="",
                                         total_minor=500, payment_method="cash_on_delivery",
                                         idempotency_key="fin-doc", request_hash="hash")

    def publish(self, version, *, status="available", kind="invoice", number="DOC-100", other=False):
        site = self.other_site if other else self.site
        reference = "external-other" if other else "external-test"
        data = {"external_id": reference, "version": version, "kind": kind, "status": status,
                "number": number, "issued_on": "2026-11-18"}
        if not other:
            data["order_id"] = str(self.order.pk)
        if status == "available":
            data["file"] = SimpleUploadedFile(f"copy-{version}.pdf", self.pdf(version), "application/pdf")
        response = self.client.post(f"/api/v1/integration/1c/finance/{site.pk}/documents", data,
                                    HTTP_AUTHORIZATION="Bearer test-office-document-import")
        self.assertEqual(response.status_code, 200, response.content)
        return AccountingDocument.objects.get(site=site, external_id=reference).pk

    @staticmethod
    def pdf(version):
        return f"%PDF-1.4\n% training version {version}\n%%EOF\n".encode()

    def test_register_search_and_filters_apply_to_latest_revision_before_pagination(self):
        self.publish(1, number="OLD-100")
        self.publish(2, status="failed")
        self.publish(1, kind="waybill", number="DOC-200", other=True)
        self.client.force_login(self.finance)
        self.assertRedirects(self.client.get("/office/"), self.url)
        response = self.client.get(self.url, {"q": "DOC", "company": "Альфа", "site": "Север",
                                             "kind": "invoice", "status": "failed", "limit": 1})
        self.assertContains(response, "DOC-100")
        self.assertContains(response, "Ошибка формирования")
        self.assertNotContains(response, "DOC-200")
        for filters in ({"q": "OLD-100"}, {"q": "DOC-100", "status": "available"},
                        {"q": "DOC-100", "kind": "waybill"}, {"q": "DOC-100", "site": "Юг"},
                        {"q": "DOC-100", "company": "Бета"}):
            with self.subTest(filters=filters):
                self.assertContains(self.client.get(self.url, filters), "Документы не найдены")
        self.assertEqual(self.client.get(self.url, {"status": "invalid"}).status_code, 400)
        self.assertEqual(self.client.get(self.url, {"kind": "invalid"}).status_code, 400)
        paged = self.client.get(self.url, {"q": "DOC", "limit": 1})
        page_two = self.client.get(self.url + "?" + paged.context["next_query"])
        self.assertContains(page_two, "DOC-100")

    def test_history_and_download_use_the_current_published_status(self):
        self.publish(1, status="failed", number="ERR-100")
        document = self.publish(2)
        page = f"{self.url}{document}/"
        file = page + "file/"
        self.client.force_login(self.finance)
        response = self.client.get(page)
        for value in ("DOC-100", "ERR-100", "Ошибка формирования", str(self.order.pk), "external-test", file):
            self.assertContains(response, value)
        download = self.client.get(file)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.content, self.pdf(2))
        self.assertEqual(download.headers["Content-Type"], "application/pdf")
        self.assertIn("attachment", download.headers["Content-Disposition"])
        self.assertIn("no-store", download.headers["Cache-Control"])
        self.publish(3, status="failed")
        self.assertEqual(self.client.get(file).status_code, 404)
        self.publish(4, status="withdrawn")
        self.publish(2)
        withdrawn = self.client.get(page)
        self.assertContains(withdrawn, "Отозван")
        self.assertNotContains(withdrawn, file)
        self.assertEqual(self.client.get(file).status_code, 404)

    def test_print_preview_uses_only_current_pdf_and_same_permissions_as_download(self):
        document = self.publish(1, kind="waybill")
        self.publish(2, kind="waybill")
        page = f"{self.url}{document}/"
        preview = page + "preview/"
        self.assertEqual(self.client.get(preview).status_code, 302)
        self.client.force_login(self.partner)
        self.assertEqual(self.client.get(preview).status_code, 403)

        self.client.force_login(self.finance)
        detail = self.client.get(page)
        self.assertContains(detail, f'href="{preview}"')
        self.assertContains(detail, "Открыть PDF для печати")
        response = self.client.get(preview)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, self.pdf(2))
        self.assertEqual(response.headers["Content-Type"], "application/pdf")
        self.assertTrue(response.headers["Content-Disposition"].startswith("inline;"))
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertTrue(self.client.get(page + "file/").headers["Content-Disposition"].startswith("attachment;"))

        for version, status in ((3, "failed"), (4, "withdrawn")):
            with self.subTest(status=status):
                self.publish(version, status=status, kind="waybill")
                self.assertNotContains(self.client.get(page), preview)
                self.assertEqual(self.client.get(preview).status_code, 404)

    def test_document_links_to_partner_and_order_only_with_matching_access(self):
        document = self.publish(1)
        standalone = self.publish(1, other=True)
        page = f"{self.url}{document}/"
        order_url = reverse("sales_order", args=[self.order.pk])
        partner_url = reverse("crm_office", query={"company": self.site.company_id})
        users = get_user_model().objects
        owner = users.create_user("assigned-document-manager")
        colleague = users.create_user("other-document-manager")
        director = users.create_user("document-director")
        for manager in (owner, colleague):
            StaffProfile.objects.create(user=manager, role="manager")
            manager.user_permissions.set(self.finance.user_permissions.all())
        StaffProfile.objects.create(user=director, role="director")
        Company.objects.filter(pk=self.site.company_id).update(manager=owner)

        for user in (owner, director):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(page)
                for url in (order_url, partner_url):
                    self.assertContains(response, f'href="{url}"')
                    self.assertEqual(self.client.get(url).status_code, 200)
        other_partner = reverse("crm_office", query={"company": self.other_site.company_id})
        self.assertContains(self.client.get(f"{self.url}{standalone}/"), f'href="{other_partner}"')

        for user in (self.finance, colleague):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(page)
                self.assertContains(response, "Альфа")
                self.assertContains(response, str(self.order.pk))
                self.assertNotContains(response, f'href="{partner_url}"')
                self.assertNotContains(response, f'href="{order_url}"')

    def test_staff_permission_is_required_for_list_detail_and_file(self):
        document = self.publish(1)
        page = f"{self.url}{document}/"
        self.assertEqual(self.client.get(page + "file/").status_code, 302)
        self.client.force_login(self.partner)
        for url in (self.url, page, page + "file/"):
            response = self.client.get(url)
            self.assertNotContains(response, "DOC-100", status_code=403)
        self.client.force_login(self.finance)
        missing = f"{self.url}deadbeef-0000-4000-8000-000000000000/"
        for url in (missing, missing + "file/"):
            self.assertEqual(self.client.get(url).status_code, 404)
