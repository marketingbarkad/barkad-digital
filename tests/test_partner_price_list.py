from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import TestCase
from openpyxl import load_workbook
from pypdf import PdfReader

from commerce.access import new_session
from commerce.models import Company, Membership, Product, Site, SitePrice


class PartnerPriceListTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.buyer = users.objects.create_user("buyer")
        cls.other_buyer = users.objects.create_user("other-buyer")
        cls.staff = users.objects.create_user("staff", is_staff=True)
        company = Company.objects.create(name="Партнёр А")
        cls.first = Site.objects.create(company=company, name="Север")
        cls.second = Site.objects.create(company=company, name="Юг")
        cls.other = Site.objects.create(company=Company.objects.create(name="Партнёр Б"), name="Центр")
        for user, site in ((cls.buyer, cls.first), (cls.buyer, cls.second),
                           (cls.other_buyer, cls.other), (cls.staff, cls.first)):
            Membership.objects.create(user=user, site=site)
        product = Product.objects.create(sku="=A1", external_id="p1", name="Үй мантысы", unit="уп.",
                                         retail_price_minor=52000, available=0)
        for site, amount, multiple in ((cls.first, 18050, 2), (cls.second, 19200, 3), (cls.other, 20200, 4)):
            SitePrice.objects.create(site=site, product=product, amount_minor=amount, multiple=multiple)
        inactive = Product.objects.create(sku="INACTIVE", external_id="p2", name="Архив", active=False,
                                          retail_price_minor=52000)
        SitePrice.objects.create(site=cls.first, product=inactive, amount_minor=50000)
        Product.objects.create(sku="RETAIL", external_id="p3", name="Только розница", retail_price_minor=52000)

    def export(self, site, file_format):
        return self.client.get(f"/business/account/{site.pk}/price-list/{file_format}/")

    def test_excel_uses_selected_site_and_keeps_numeric_prices_and_literal_skus(self):
        self.client.force_login(self.buyer)
        for site, price, multiple in ((self.first, 180.50, 2), (self.second, 192, 3), (self.other, 202, 4)):
            with self.subTest(site=site):
                if site == self.other:
                    self.client.force_login(self.other_buyer)
                response = self.export(site, "xlsx")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Type"],
                                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.assertIn("attachment", response["Content-Disposition"])
                self.assertIn("no-store", response["Cache-Control"])
                book = load_workbook(BytesIO(response.content))
                sheet = book.active
                rows = list(sheet.values)
                self.assertIn((site.company.name, site.name), [row[:2] for row in rows])
                self.assertEqual(rows[-1], ("=A1", "Үй мантысы", "уп.", price, multiple, multiple))
                self.assertEqual(sheet.cell(len(rows), 1).data_type, "s")
                self.assertEqual(sheet.max_row, 3)

    def test_pdf_and_excel_include_all_rows_and_pdf_repeats_headings(self):
        products = Product.objects.bulk_create([
            Product(sku=f"ZZ-{number:03}", external_id=f"bulk-{number}", name=f"Товар {number}",
                    unit="кг", retail_price_minor=12345) for number in range(105)
        ])
        SitePrice.objects.bulk_create([
            SitePrice(site=self.first, product=product, amount_minor=12345) for product in products
        ])
        self.client.force_login(self.buyer)
        pdf = self.export(self.first, "pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertIn("no-store", pdf["Cache-Control"])
        self.assertIn("attachment", pdf["Content-Disposition"])
        pages = [page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages]
        self.assertGreater(len(pages), 1)
        self.assertTrue(all("Артикул" in page for page in pages))
        for label in ("Партнёр А", "Север", "Үй мантысы", "180,50"):
            self.assertIn(label, pages[0])
        self.assertIn("ZZ-104", pages[-1])
        xlsx = self.export(self.first, "xlsx")
        self.assertEqual(load_workbook(BytesIO(xlsx.content)).active.max_row, 108)

    def test_download_requires_partner_membership_for_the_exact_active_site(self):
        self.assertEqual(self.export(self.first, "pdf").status_code, 302)
        self.client.force_login(self.buyer)
        for file_format in ("xlsx", "pdf"):
            self.assertEqual(self.export(self.other, file_format).status_code, 404)
        self.second.active = False
        self.second.save(update_fields=["active"])
        self.assertEqual(self.export(self.second, "xlsx").status_code, 404)
        self.assertEqual(self.export(self.first, "csv").status_code, 404)
        self.assertEqual(self.client.post(f"/business/account/{self.first.pk}/price-list/pdf/").status_code, 405)
        self.client.force_login(self.staff)
        self.assertEqual(self.export(self.first, "pdf").status_code, 403)

    def test_catalog_links_download_the_selected_sites_complete_price_list(self):
        self.client.force_login(self.buyer)
        response = self.client.get("/business/account/", {"site": self.second.pk, "q": "ничего"})
        for file_format in ("xlsx", "pdf"):
            self.assertContains(response, f'href="/business/account/{self.second.pk}/price-list/{file_format}/"')

    def test_mobile_pdf_uses_partner_session_and_exact_active_site(self):
        def get(site, user=None):
            headers = {"Authorization": f"Bearer {new_session(user)['token']}"} if user else {}
            return self.client.get(f"/api/v1/partner/sites/{site.pk}/price-list/pdf", headers=headers)

        self.assertEqual(get(self.first).status_code, 401)
        self.assertEqual(get(self.other, self.buyer).status_code, 404)
        self.assertEqual(get(self.first, self.staff).status_code, 403)
        response = get(self.second, self.buyer)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("no-store", response["Cache-Control"])
        text = PdfReader(BytesIO(response.content)).pages[0].extract_text()
        for value in ("Юг", "Үй мантысы", "192,00"):
            self.assertIn(value, text)
        self.assertNotIn("180,50", text)
        self.assertNotIn("Архив", text)
        self.second.active = False
        self.second.save(update_fields=["active"])
        self.assertEqual(get(self.second, self.buyer).status_code, 404)
