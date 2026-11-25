from unittest.mock import patch
from xml.etree import ElementTree

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings


URL = "/office/settings/integrations/sms/nikita/"
CHALLENGE = "/api/v1/auth/challenges"


@override_settings(BARKAD_DEMO=False, SECURE_SSL_REDIRECT=False, SECRET_KEY="test-fixture-secret-for-nikita",
                   BARKAD_SMS_PROVIDER="nikita", BARKAD_NIKITA_ENABLED=True,
                   BARKAD_NIKITA_LOGIN="env-fixture", BARKAD_NIKITA_PASSWORD="env-fixture-password",
                   BARKAD_NIKITA_SENDER="ENV")
class NikitaAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("integration-admin")
        cls.shopper = get_user_model().objects.create_user("shopper")

    def setUp(self):
        self.client.force_login(self.admin)

    def save(self, **fields):
        values = {"version": 1, "sender": "BARKAD", "login": "panel-fixture",
                  "password": "fixture  /+&* secret", "enabled": "on"}
        return self.client.post(URL, values | fields)

    def gateway(self, expected):
        def reply(host, path, body, headers):
            self.assertEqual((host, path), ("smspro.nikita.kg", "/api/message"))
            data = ElementTree.fromstring(body)
            self.assertEqual((data.findtext("login"), data.findtext("pwd"), data.findtext("sender")), expected)
            self.assertIsNone(data.find("test"))
            return f"<response><id>{data.findtext('id')}</id><status>0</status><phones>1</phones></response>".encode()
        return reply

    def test_admin_credentials_are_write_only_and_used_for_otp(self):
        self.assertContains(self.client.get("/admin/"), "/office/settings/")
        self.assertContains(self.client.get("/office/settings/"), "/office/settings/integrations/")
        self.assertContains(self.client.get("/office/settings/integrations/"), "/office/settings/integrations/sms/")
        self.assertContains(self.client.get("/office/settings/integrations/sms/"), URL)
        self.assertEqual(self.save().status_code, 302)
        rendered = self.client.get(URL)
        self.assertContains(rendered, "Реквизиты сохранены")
        self.assertNotContains(rendered, "panel-fixture")
        self.assertNotContains(rendered, "fixture  /+&* secret")
        model = apps.get_model("commerce", "NikitaSettings")
        blob = bytes(model.objects.get(pk=1).ciphertext)
        self.assertNotIn(b"panel-fixture", blob)
        self.assertNotIn(b"fixture  /+&* secret", blob)
        with patch("commerce.provider_http.post", side_effect=self.gateway(
            ("panel-fixture", "fixture  /+&* secret", "BARKAD")
        )) as post:
            result = self.client.post(CHALLENGE, {"phone": "+996555011711"}, content_type="application/json")
        self.assertEqual(result.status_code, 200, result.content)
        self.assertNotIn("demo_code", result.json())
        self.assertEqual(post.call_count, 1)

    def test_disabled_saved_settings_take_precedence_and_reject_stale_changes(self):
        self.assertEqual(self.save().status_code, 302)
        self.assertEqual(self.save(version=2, login="", password="", enabled="").status_code, 302)
        self.assertEqual(self.save(version=2).status_code, 409)
        with patch("commerce.provider_http.post") as post:
            self.assertEqual(self.client.post(CHALLENGE, {"phone": "+996555011712"},
                                              content_type="application/json").status_code, 503)
        post.assert_not_called()
        self.assertEqual(self.save(version=3, login="", password="updated fixture").status_code, 302)
        with patch("commerce.provider_http.post", side_effect=self.gateway(
            ("panel-fixture", "updated fixture", "BARKAD")
        )):
            self.assertEqual(self.client.post(CHALLENGE, {"phone": "+996555011713"},
                                              content_type="application/json").status_code, 200)

    def test_panel_checks_saved_credentials_and_validates_test_sms_without_changing_settings(self):
        self.assertEqual(self.save(enabled="").status_code, 302)

        def reply(host, path, body, headers):
            self.assertEqual(host, "smspro.nikita.kg")
            payload = ElementTree.fromstring(body)
            namespace = payload.tag.split("}")[0] + "}" if "}" in payload.tag else ""
            self.assertEqual(payload.findtext(namespace + "login"), "panel-fixture")
            self.assertEqual(payload.findtext(namespace + "pwd"), "fixture  /+&* secret")
            if path == "/api/info":
                return f'<response xmlns="{namespace[1:-1]}"><status>0</status><state>0</state></response>'.encode()
            self.assertEqual(path, "/api/message")
            self.assertEqual(payload.findtext("test"), "1")
            return f"<response><id>{payload.findtext('id')}</id><status>11</status></response>".encode()

        with patch("commerce.provider_http.post", side_effect=reply) as post:
            response = self.client.post(URL, {"action": "verify", "phone": "+996555011711"}, follow=True)
        self.assertContains(response, "Nikita подтвердил тестовый запрос")
        self.assertNotContains(response, "panel-fixture")
        self.assertEqual(post.call_count, 2)
        model = apps.get_model("commerce", "NikitaSettings")
        record = model.objects.get(pk=1)
        self.assertEqual(record.version, 2)
        self.assertFalse(record.enabled)
        self.client.force_login(self.shopper)
        with patch("commerce.provider_http.post") as post:
            self.assertEqual(self.client.post(URL, {"action": "verify"}).status_code, 403)
            post.assert_not_called()

    def test_permission_and_csrf_protect_settings(self):
        self.client.force_login(self.shopper)
        self.assertEqual(self.client.get(URL).status_code, 403)
        self.assertEqual(self.save().status_code, 403)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.admin)
        self.assertEqual(protected.post(URL, {"version": 1}).status_code, 403)

    def test_public_demo_key_cannot_encrypt_credentials(self):
        with self.settings(SECRET_KEY="barkad-local-demo-key-not-for-production"):
            self.client.force_login(self.admin)
            response = self.save()
        self.assertEqual(response.status_code, 503)
        self.assertNotContains(response, "panel-fixture", status_code=503)
