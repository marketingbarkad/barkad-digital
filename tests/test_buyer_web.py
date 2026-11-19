from django.test import Client, TestCase


class BuyerBrowserSessionTests(TestCase):
    def test_otp_grants_a_private_browser_session_only_with_csrf(self):
        browser = Client(enforce_csrf_checks=True)
        self.assertEqual(browser.get("/account/").status_code, 302)
        browser.get("/")
        csrf = browser.cookies["csrftoken"].value
        start = browser.post("/api/v1/auth/challenges", {"phone":"+996555001112"}, content_type="application/json")
        fields = {"id":start.json()["id"],"code":start.json()["demo_code"]}
        no_csrf = browser.post("/api/v1/auth/web-verify", fields, content_type="application/json")
        self.assertEqual(no_csrf.status_code, 403)
        accepted = browser.post("/api/v1/auth/web-verify", fields, content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(accepted.status_code, 200, accepted.content)
        self.assertNotIn("token", accepted.json())
        self.assertContains(browser.get("/account/"), "+996555001112")
        self.assertNotContains(browser.get("/sitemap.xml"), "/account/")
        self.assertEqual(browser.get("/account/logout/").status_code, 405)
        csrf = browser.cookies["csrftoken"].value
        self.assertRedirects(browser.post("/account/logout/", HTTP_X_CSRFTOKEN=csrf), "/")
        self.assertEqual(browser.get("/account/").status_code, 302)
