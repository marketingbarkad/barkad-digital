from io import StringIO
from unittest.mock import patch
from xml.etree import ElementTree

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from commerce import nikita


@override_settings(BARKAD_NIKITA_ENABLED=False, BARKAD_NIKITA_LOGIN="mock-login",
                   BARKAD_NIKITA_PASSWORD="mock-private", BARKAD_NIKITA_SENDER="BARKAD")
class NikitaVerificationTests(SimpleTestCase):
    def test_account_check_does_not_require_sender_or_send_a_message(self):
        output = StringIO()
        reply = (b'<response xmlns="http://Giper.mobi/schema/Info"><status>0</status><state>0</state>'
                 b'<account>123.45</account><smsprice>0.50</smsprice></response>')
        with self.settings(BARKAD_NIKITA_SENDER=""), patch("commerce.provider_http.post", return_value=reply) as post:
            call_command("verify_nikita", stdout=output)
        host, path, body, _ = post.call_args.args
        self.assertEqual((host, path), ("smspro.nikita.kg", "/api/info"))
        root = ElementTree.fromstring(body)
        namespace = "{http://Giper.mobi/schema/Info}"
        self.assertEqual(root.tag, namespace + "info")
        self.assertEqual(root.findtext(namespace + "pwd"), "mock-private")
        self.assertIn("активен", output.getvalue())
        self.assertNotIn("123.45", output.getvalue())
        self.assertNotIn("mock-private", output.getvalue())

    def test_optional_gateway_check_always_marks_message_as_test(self):
        def gateway(host, path, body, headers):
            self.assertEqual(host, "smspro.nikita.kg")
            if path == "/api/info":
                return b'<response xmlns="http://Giper.mobi/schema/Info"><status>0</status><state>0</state></response>'
            self.assertEqual(path, "/api/message")
            root = ElementTree.fromstring(body)
            self.assertEqual(root.findtext("sender"), "BARKAD")
            self.assertEqual(root.findtext("test"), "1")
            self.assertEqual(root.findtext("phones/phone"), "996555010101")
            return f"<response><id>{root.findtext('id')}</id><status>11</status></response>".encode()

        output = StringIO()
        with patch("commerce.provider_http.post", side_effect=gateway) as post:
            call_command("verify_nikita", phone="+996555010101", stdout=output)
        self.assertEqual(post.call_count, 2)
        self.assertIn("11", output.getvalue())
        self.assertNotIn("996555010101", output.getvalue())

    def test_error_does_not_disclose_the_provider_body(self):
        reply = (b'<response xmlns="http://Giper.mobi/schema/Info"><status>2</status>'
                 b'<message>echoed mock-private</message></response>')
        with patch("commerce.provider_http.post", return_value=reply):
            with self.assertRaisesMessage(CommandError, "Неверная авторизация") as captured:
                call_command("verify_nikita", stdout=StringIO())
        self.assertNotIn("mock-private", str(captured.exception))

    def test_message_endpoint_accepts_a_namespaced_response_and_checks_the_echoed_id(self):
        payload = '<response xmlns="urn:mock-smspro"><status>{}</status><id>{}</id><phones>1</phones></response>'
        phone, reference = "+996555010101", "ref123"
        with patch("commerce.provider_http.post", return_value=payload.format("11", reference).encode()):
            self.assertEqual(nikita.test_message_status(phone, reference), "11")
        with patch("commerce.provider_http.post", return_value=payload.format("0", reference).encode()):
            self.assertTrue(nikita.send_code(phone, reference, "123456"))
        with patch("commerce.provider_http.post", return_value=payload.format("0", "other").encode()):
            self.assertFalse(nikita.send_code(phone, reference, "123456"))

    def test_missing_sender_and_malformed_phone_are_rejected_before_network(self):
        with self.settings(BARKAD_NIKITA_SENDER=""), patch("commerce.provider_http.post") as post:
            with self.assertRaisesMessage(CommandError, "BARKAD_NIKITA_SENDER"):
                call_command("verify_nikita", phone="+996555010101", stdout=StringIO())
            post.assert_not_called()
        with patch("commerce.provider_http.post") as post:
            with self.assertRaisesMessage(CommandError, "+996"):
                call_command("verify_nikita", phone="invalid", stdout=StringIO())
            post.assert_not_called()
