from datetime import timedelta
from hashlib import md5
from io import StringIO
from os import environ
from urllib.parse import parse_qs, urlencode
from unittest.mock import patch
from xml.etree import ElementTree as xml

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import Client, SimpleTestCase, TestCase
from django.utils import timezone

from commerce.models import Company, FreedomPayTestPayment, GoPayPayment, Order, Site

from commerce import freedompay, provider_http

SECRET = "fixture-secret"


def signed_xml(script, **fields):
    values = [fields[key] for key in sorted(fields)]
    signature = md5(";".join([script, *values, SECRET]).encode(), usedforsecurity=False).hexdigest()
    root = xml.Element("response")
    for key, value in (fields | {"pg_sig": signature}).items():
        xml.SubElement(root, key).text = value
    return xml.tostring(root)


class FreedomPayTests(SimpleTestCase):
    def test_initialization_uses_kg_api_exact_som_amount_and_a_signed_test_request(self):
        merchant = freedompay.TestMerchant("734", SECRET)
        checkout = "https://customer.freedompay.kg/pay.html?customer=fixture"

        def gateway(host, path, body, headers):
            self.assertEqual((host, path), ("api.freedompay.kg", "/init_payment.php"))
            self.assertEqual(headers["Content-Type"], "application/x-www-form-urlencoded")
            fields = {key: values[0] for key, values in parse_qs(body.decode()).items()}
            self.assertEqual(fields["pg_amount"], "1500.01")
            self.assertEqual(fields["pg_currency"], "KGS")
            self.assertEqual(fields["pg_testing_mode"], "1")
            self.assertEqual(fields["pg_request_method"], "POST")
            self.assertEqual(fields["pg_order_id"], "order123")
            self.assertEqual(fields["pg_result_url"], "https://store.example/payments/freedompay/result")
            provided = fields.pop("pg_sig")
            values = [fields[key] for key in sorted(fields)]
            self.assertEqual(provided, md5(";".join(["init_payment.php", *values, SECRET]).encode(),
                                           usedforsecurity=False).hexdigest())
            return signed_xml("init_payment.php", pg_status="ok", pg_payment_id="42", pg_redirect_url=checkout,
                              pg_salt=fields["pg_salt"])

        with patch("commerce.provider_http.post", side_effect=gateway):
            self.assertEqual(merchant.start("order123", 150001, result_url="https://store.example/payments/freedompay/result",
                                            return_url="https://store.example/orders/order123"), ("42", checkout))

    def test_status_validates_signature_currency_amount_and_payment_identity(self):
        merchant = freedompay.TestMerchant("734", SECRET)
        status = {"pg_status": "ok", "pg_payment_id": "42", "pg_payment_status": "success", "pg_currency": "KGS",
                  "pg_amount": "1500.01", "pg_captured": "1", "pg_clearing_amount": "1500.01", "pg_salt": "responseSalt"}
        with patch("commerce.provider_http.post", return_value=signed_xml("get_status3.php", **status)) as post:
            self.assertEqual(merchant.status("42", 150001), "success")
        self.assertEqual(post.call_args.args[:2], ("api.freedompay.kg", "/get_status3.php"))
        for update in ({"pg_currency": "KZT"}, {"pg_amount": "1500.0101"}, {"pg_amount": "1500.02"},
                       {"pg_payment_id": "84"}):
            with patch("commerce.provider_http.post", return_value=signed_xml("get_status3.php", **(status | update))):
                with self.assertRaises(provider_http.ProviderUnavailable):
                    merchant.status("42", 150001)
        with patch("commerce.provider_http.post", return_value=signed_xml("init_payment.php", **status)):
            with self.assertRaises(provider_http.ProviderUnavailable):
                merchant.status("42", 150001)
        partial = status | {"pg_captured": "0"}
        with patch("commerce.provider_http.post", return_value=signed_xml("get_status3.php", **partial)):
            self.assertEqual(merchant.status("42", 150001), "authorized")

    def test_untrusted_checkout_link_is_rejected_even_if_signed(self):
        merchant = freedompay.TestMerchant("734", SECRET)
        response = signed_xml("init_payment.php", pg_status="ok", pg_payment_id="42", pg_salt="test",
                              pg_redirect_url="https://customer.freedompay.kg.evil.example/pay.html")
        with patch("commerce.provider_http.post", return_value=response):
            with self.assertRaises(provider_http.ProviderUnavailable):
                merchant.start("order123", 100, result_url="https://store.example/result",
                               return_url="https://store.example/orders/order123")


class VerifyFreedomPayTests(TestCase):
    credentials = {"BARKAD_FREEDOMPAY_TEST_MERCHANT_ID": "734", "BARKAD_FREEDOMPAY_TEST_SECRET": SECRET}

    def test_starts_an_isolated_test_payment_and_checks_the_same_payment(self):
        checkout = "https://customer.freedompay.kg/pay.html?customer=fixture"
        output = StringIO()
        responses = [
            signed_xml("init_payment.php", pg_status="ok", pg_payment_id="42", pg_redirect_url=checkout, pg_salt="test"),
            signed_xml("get_status3.php", pg_status="ok", pg_payment_id="42", pg_payment_status="success",
                       pg_currency="KGS", pg_amount="12.34", pg_captured="1", pg_clearing_amount="12.34",
                       pg_testing_mode="1", pg_salt="test"),
        ]
        with patch.dict(environ, self.credentials), patch("commerce.provider_http.post", side_effect=responses) as post:
            call_command("verify_freedompay", "start", "--amount-minor", "1234",
                         "--result-url", "https://staging.example/result", "--return-url", "https://staging.example/return",
                         stdout=output)
            call_command("verify_freedompay", "status", "--payment-id", "42", "--amount-minor", "1234", stdout=output)
        fields = parse_qs(post.call_args_list[0].args[2].decode())
        self.assertEqual(fields["pg_amount"], ["12.34"])
        self.assertEqual(fields["pg_testing_mode"], ["1"])
        self.assertEqual(fields["pg_result_url"], ["https://staging.example/result"])
        self.assertTrue(fields["pg_order_id"][0].startswith("barkad-test-"))
        self.assertIn("42", output.getvalue())
        self.assertIn(checkout, output.getvalue())
        self.assertIn("KGS", output.getvalue())
        self.assertIn("success", output.getvalue())
        self.assertNotIn(SECRET, output.getvalue())

    def test_rejects_missing_credentials_and_conceals_provider_details(self):
        with patch.dict(environ, dict.fromkeys(self.credentials, "")), patch("commerce.provider_http.post") as post:
            with self.assertRaisesMessage(CommandError, "BARKAD_FREEDOMPAY_TEST_MERCHANT_ID"):
                call_command("verify_freedompay", "status", "--payment-id", "42", "--amount-minor", "1234")
            post.assert_not_called()
        with patch.dict(environ, self.credentials), patch("commerce.provider_http.post", return_value=b"<raw>fixture-secret</raw>"):
            with self.assertRaisesMessage(CommandError, "Freedom Pay") as captured:
                call_command("verify_freedompay", "status", "--payment-id", "42", "--amount-minor", "1234")
        self.assertNotIn(SECRET, str(captured.exception))

    def test_finance_register_combines_providers_and_keeps_freedom_test_separate_from_orders(self):
        users = get_user_model()
        buyer = users.objects.create_user("private-login")
        company = Company.objects.create(name="ОсОО Учебный рынок")
        site = Site.objects.create(company=company, name="Центр")
        now = timezone.now()
        for key, order_site, seconds_ago in (("retail", None, 2), ("wholesale", site, 1)):
            order = Order.objects.create(user=buyer, site=order_site, address="Скрытый адрес", total_minor=1234,
                                         payment_method="gopay", idempotency_key=key, request_hash="hash")
            payment = GoPayPayment.objects.create(order=order, amount_minor=1234, provider_id=key, status="created")
            GoPayPayment.objects.filter(pk=payment.pk).update(created_at=now - timedelta(seconds=seconds_ago))

        checkout = "https://customer.freedompay.kg/pay.html?customer=fixture"
        initialization = signed_xml("init_payment.php", pg_status="ok", pg_payment_id="42",
                                    pg_redirect_url=checkout, pg_salt="test")
        verification = {"pg_status": "ok", "pg_payment_id": "42", "pg_payment_status": "success",
                        "pg_currency": "KGS", "pg_amount": "12.34", "pg_captured": "1",
                        "pg_clearing_amount": "12.34", "pg_testing_mode": "1", "pg_salt": "test"}
        responses = [initialization, signed_xml("get_status3.php", **(verification | {"pg_clearing_amount": "12.33"})),
                     signed_xml("get_status3.php", **(verification | {"pg_testing_mode": "0"})),
                     signed_xml("get_status3.php", **verification), signed_xml("get_status3.php", **verification)]
        route = "/api/v1/office/finance/verification"
        self.client.force_login(buyer)
        self.assertEqual(self.client.get(route).status_code, 403)
        self.client.force_login(users.objects.create_superuser("finance-operator"))
        output = StringIO()
        with patch.dict(environ, self.credentials), patch("commerce.provider_http.post", side_effect=responses):
            call_command("verify_freedompay", "start", "--amount-minor", "1234", "--result-url",
                         "https://staging.example/result", "--return-url", "https://staging.example/return", stdout=output)
            args = ("verify_freedompay", "status", "--payment-id", "42", "--amount-minor", "1234")
            for _ in range(2):
                with self.assertRaises(CommandError):
                    call_command(*args, stdout=output)
                pending, = self.client.get(route, {"provider": "freedompay"}).json()["payments"]
                self.assertEqual((pending["status"], pending["source"]), ("created", "create"))
            call_command(*args, stdout=output)
            confirmed, = self.client.get(route, {"provider": "freedompay"}).json()["payments"]
            call_command(*args, stdout=output)
            self.assertEqual(self.client.get(route, {"provider": "freedompay"}).json()["payments"], [confirmed])

        self.assertEqual((confirmed["status"], confirmed["source"], confirmed["order_id"], confirmed["currency"]),
                         ("success", "query", None, "KGS"))
        self.assertTrue(confirmed["order_ref"].startswith("barkad-test-"))
        self.assertEqual(list(Order.objects.values_list("payment_status", flat=True)), ["unpaid", "unpaid"])
        first = self.client.get(route, {"limit": 1}).json()
        second = self.client.get(route, {"limit": 1, "offset": first["next_offset"]}).json()
        third = self.client.get(route, {"limit": 1, "offset": second["next_offset"]}).json()
        self.assertEqual([page["payments"][0]["provider_id"] for page in (first, second, third)], ["42", "wholesale", "retail"])
        b2b, = self.client.get(route, {"channel": "b2b", "q": "Учебный", "method": "gopay"}).json()["payments"]
        self.assertEqual((b2b["provider_id"], b2b["channel"], b2b["method"]), ("wholesale", "b2b", "gopay"))
        for query in (str(order.pk), order.pk.hex, confirmed["order_ref"]):
            with self.subTest(query=query):
                match, = self.client.get(route, {"q": query}).json()["payments"]
                expected = "42" if query == confirmed["order_ref"] else "wholesale"
                self.assertEqual(match["provider_id"], expected)
        self.assertEqual(self.client.get(route, {"status": "success"}).json()["payments"], [confirmed])
        self.assertEqual(self.client.get(route, {"from": "2001-12-30", "to": "2001-12-31"}).json()["payments"], [])
        for filters in ({"provider": "unknown"}, {"channel": "other"}, {"from": "2026-02-31"},
                        {"from": "2026-11-27", "to": "2026-11-26"}):
            self.assertEqual(self.client.get(route, filters).status_code, 400)
        self.assertNotIn(checkout, self.client.get(route).content.decode())
        self.assertNotIn(buyer.username, self.client.get(route).content.decode())
        page = self.client.get("/office/finance/verification/")
        self.assertContains(page, "Freedom Pay")
        self.assertContains(page, "ОсОО Учебный рынок")
        self.assertContains(page, "Запрос статуса")


class FreedomPayResultTests(TestCase):
    url = "/api/v1/payments/freedompay/test/result"
    credentials = VerifyFreedomPayTests.credentials

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.payment = FreedomPayTestPayment.objects.create(provider_id="42", order_ref="barkad-test-fixture",
                                                            amount_minor=1234)

    def notify(self, *, updates=None, valid_signature=True):
        fields = {"pg_payment_id": "42", "pg_order_id": self.payment.order_ref, "pg_currency": "KGS",
                  "pg_amount": "12.34", "pg_result": "1", "pg_salt": "resultFixture", "new_field": "accepted"}
        fields.update(updates or {})
        signature = xml.fromstring(signed_xml("result", **fields)).findtext("pg_sig")
        fields["pg_sig"] = signature if valid_signature else "0" * 32
        return self.client.post(self.url, urlencode(fields), secure=True,
                                content_type="application/x-www-form-urlencoded")

    def gateway_status(self, **overrides):
        fields = {"pg_status": "ok", "pg_payment_id": "42", "pg_payment_status": "success", "pg_currency": "KGS",
                  "pg_amount": "12.34", "pg_captured": "1", "pg_clearing_amount": "12.34",
                  "pg_testing_mode": "1", "pg_salt": "statusFixture"}
        return signed_xml("get_status3.php", **(fields | overrides))

    def test_signed_callback_confirms_registered_test_payment_once(self):
        with patch.dict(environ, self.credentials), patch("commerce.provider_http.post",
                                                           return_value=self.gateway_status()) as gateway:
            response = self.notify()
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(xml.fromstring(response.content).findtext("pg_status"), "ok")
            repeated = self.notify()
            self.assertEqual(repeated.content, response.content)
            self.assertEqual(gateway.call_count, 1)
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.source), ("success", "callback"))
        self.assertFalse(Order.objects.exists())

    def test_invalid_notification_does_not_query_provider_or_update_payment(self):
        with patch.dict(environ, self.credentials), patch("commerce.provider_http.post") as gateway:
            self.assertEqual(self.notify(valid_signature=False).status_code, 403)
            for updates in ({"pg_order_id": "another-order"}, {"pg_currency": "KZT"}, {"pg_amount": "12.35"}):
                self.assertEqual(self.notify(updates=updates).status_code, 409)
            self.assertEqual(self.notify(updates={"pg_payment_id": "43"}).status_code, 404)
            gateway.assert_not_called()
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, "created")

    def test_provider_must_confirm_test_mode_and_final_result(self):
        responses = [self.gateway_status(pg_testing_mode="0"), self.gateway_status(pg_captured="0"),
                     self.gateway_status(pg_payment_status="error", pg_captured="0")]
        with patch.dict(environ, self.credentials), patch("commerce.provider_http.post", side_effect=responses):
            self.assertEqual(self.notify().status_code, 503)
            self.assertEqual(self.notify().status_code, 503)
            self.assertEqual(self.notify(updates={"pg_result": "0"}).status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.source), ("error", "callback"))
