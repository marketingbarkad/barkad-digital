from hashlib import md5
from io import StringIO
from os import environ
from urllib.parse import parse_qs
from unittest.mock import patch
from xml.etree import ElementTree as xml

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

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
                  "pg_amount": "1500.01", "pg_captured": "1", "pg_salt": "responseSalt"}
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


class VerifyFreedomPayTests(SimpleTestCase):
    credentials = {"BARKAD_FREEDOMPAY_TEST_MERCHANT_ID": "734", "BARKAD_FREEDOMPAY_TEST_SECRET": SECRET}

    def test_starts_an_isolated_test_payment_and_checks_the_same_payment(self):
        checkout = "https://customer.freedompay.kg/pay.html?customer=fixture"
        output = StringIO()
        responses = [
            signed_xml("init_payment.php", pg_status="ok", pg_payment_id="42", pg_redirect_url=checkout, pg_salt="test"),
            signed_xml("get_status3.php", pg_status="ok", pg_payment_id="42", pg_payment_status="success",
                       pg_currency="KGS", pg_amount="12.34", pg_captured="1", pg_salt="test"),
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
