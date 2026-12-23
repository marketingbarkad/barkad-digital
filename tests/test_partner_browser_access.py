import json
import os
import subprocess
from pathlib import Path
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.urls import reverse

from commerce.models import AccountingDocument, AccountingDocumentRevision, Company, Membership, Order, Site


@skipUnless(os.environ.get("BARKAD_PLAYWRIGHT"), "Set BARKAD_PLAYWRIGHT to run browser acceptance")
class PartnerBrowserAccessTests(StaticLiveServerTestCase):
    def test_purchase_and_finance_workspaces_are_scoped_to_their_sites(self):
        password = "synthetic-partner-browser-password"
        users = get_user_model().objects
        buyer = users.create_user("qa-purchaser", password=password)
        finance = users.create_user("qa-finance", password=password)
        archive_finance = users.create_user("qa-archive-finance", password=password)
        company = Company.objects.create(name="Учебный партнёр")
        first = Site.objects.create(company=company, name="01 Север")
        second = Site.objects.create(company=company, name="02 Юг")
        archive = Site.objects.create(company=company, name="03 Архив", active=False)
        outsider = Site.objects.create(company=Company.objects.create(name="Другая организация"), name="04 Центр")
        for site in (first, second):
            Membership.objects.create(user=buyer, site=site)
        for site in (second, archive):
            Membership.objects.create(user=finance, site=site, finance_access=True)

        Membership.objects.create(user=archive_finance, site=archive, finance_access=True)

        fixtures = {}
        for key, site in (("first", first), ("second", second), ("archive", archive), ("outsider", outsider)):
            order = Order.objects.create(
                user=buyer, site=site, address=f"Учебный адрес {key}", total_minor=12000,
                payment_method="cash_on_delivery", idempotency_key=f"qa-access-{key}",
            )
            document = AccountingDocument.objects.create(site=site, order=order, external_id=f"qa-invoice-{key}")
            number = f"QA-INVOICE-{key.upper()}"
            AccountingDocumentRevision.objects.create(
                document=document, version=1, kind="invoice", number=number, status="available",
                payload=b"%PDF-1.4\n% synthetic test only\n%%EOF\n",
            )
            fixtures[key] = {
                "site": str(site.pk), "order": str(order.pk), "number": number,
                "orderPath": reverse("partner_order", kwargs={"order_id": order.pk}),
                "financePath": reverse("partner_finance", query={"site": site.pk}),
                "pdfPath": reverse(
                    "partner_document_download",
                    kwargs={"site_id": site.pk, "document_id": document.pk},
                    query={"version": 1},
                ),
            }

        script = Path(__file__).with_name("browser_partner_access.cjs")
        result = subprocess.run(
            ["node", str(script), self.live_server_url],
            input=json.dumps({"password": password, "sites": fixtures}),
            encoding="utf-8", capture_output=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
