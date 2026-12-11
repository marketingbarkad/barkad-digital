import hashlib
import hmac
import json
from unittest.mock import patch
from xml.etree import ElementTree

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings

from commerce.models import Audit, GoPayPayment, Order, RefundCase


API = "/api/v1"


@override_settings(BARKAD_DEMO=False, BARKAD_SMS_PROVIDER="nikita", BARKAD_NIKITA_ENABLED=True,
                   BARKAD_NIKITA_LOGIN="mock-account", BARKAD_NIKITA_PASSWORD="mock-secret",
                   BARKAD_NIKITA_SENDER="BARKAD")
class NikitaTests(TestCase):
    def post(self, path, body):
        return self.client.post(API + path, body, content_type="application/json")

    def test_verified_gateway_acceptance_sends_code_without_exposing_it(self):
        self.assertContains(self.client.get(API + "/checkout/capabilities"), "cash_on_delivery")
        captured = {}

        def exchange(host, path, body, headers):
            self.assertEqual((host, path), ("smspro.nikita.kg", "/api/message"))
            root = ElementTree.fromstring(body)
            self.assertEqual(root.findtext("phones/phone"), "996555021101")
            self.assertEqual(root.findtext("sender"), "BARKAD")
            self.assertLessEqual(len(root.findtext("id")), 12)
            self.assertIsNone(root.find("test"))
            captured["code"] = root.findtext("text").split()[-1]
            return f"<response><id>{root.findtext('id')}</id><status>0</status><phones>1</phones></response>".encode()

        with patch("commerce.provider_http.post", side_effect=exchange) as send:
            result = self.post("/auth/challenges", {"phone":"+996555021101"})
            self.assertEqual(result.status_code, 200, result.content)
            self.assertNotIn("demo_code", result.json())
            self.assertEqual(self.post("/auth/challenges", {"phone":"+996555021101"}).status_code, 429)
            self.assertEqual(send.call_count, 1)
        confirmed = self.post("/auth/verify", {"id":result.json()["id"], "code":captured["code"]})
        self.assertEqual(confirmed.status_code, 200, confirmed.content)

    def test_gateway_error_is_safe_and_keeps_resend_throttle(self):
        self.assertEqual(self.client.get(API + "/checkout/capabilities").status_code, 200)
        start = "/auth/challenges"
        with patch("commerce.provider_http.post", return_value=b"<response><status>2</status></response>"):
            result = self.post(start, {"phone":"+996555021102"})
            self.assertEqual(result.status_code, 503)
            self.assertNotIn(b"mock-secret", result.content)
            self.assertEqual(self.post(start, {"phone":"+996555021102"}).status_code, 429)


@override_settings(BARKAD_DEMO=True, BARKAD_GOPAY_TEST_ENABLED=True, BARKAD_GOPAY_TEST_API_KEY="test-fixture",
                   BARKAD_GOPAY_TEST_SECRET="request-demo", BARKAD_GOPAY_WEBHOOK_SECRET="webhook-demo")
class GoPayTests(TestCase):
    def setUp(self):
        self.buyer = get_user_model().objects.create_user("customer:+996555021168")
        self.other = get_user_model().objects.create_user("other")
        self.order = Order.objects.create(user=self.buyer, address="Учебный адрес", contact="+996555021168",
                                          total_minor=12123, payment_method="gopay", idempotency_key="test",
                                          request_hash="hash")
        self.uri = f"/orders/{self.order.pk}/payment"
        self.payment_id = "ab" * 16
        self.client.force_login(self.buyer)

    def body(self, status="CREATED", **fields):
        return {"order_id":self.order.pk.hex,"amount":"121.23","payment_id":self.payment_id,
                "testing_mode":True, "status":status,
                "checkout_url":f"https://pay.gopay.kg/p/{self.payment_id}/"} | fields

    def provider_result(self, status="CREATED", **fields):
        return json.dumps({"status":"OK","code":"0000","data":self.body(status, **fields)}).encode()

    def request(self, path, data=None):
        return self.client.post(API + path, data or {}, content_type="application/json")

    def prepare(self):
        Order.objects.filter(pk=self.order.pk).update(exchange_status="acknowledged")

    def webhook(self, status, *, signature=True, nonce="abc", **fields):
        raw = json.dumps({"event":"payment." + status.lower(),"data":self.body(status, **fields)}).encode()
        digest = hmac.new(b"webhook-demo", nonce.encode() + b"\n" + raw + b"\n", hashlib.sha512).hexdigest().upper()
        return self.client.post(API + "/payments/gopay/events", raw, content_type="application/json",
                                HTTP_GOPAY_NONCE=nonce, HTTP_GOPAY_SIGNATURE=digest if signature else "bad")

    def test_payment_idempotency_signatures_and_mode_are_verified(self):
        self.assertContains(self.client.get(API + "/checkout/capabilities"), "gopay")
        denied = self.request(self.uri)
        self.assertEqual(denied.status_code, 409)
        self.prepare()

        def gateway(host, path, raw, headers):
            self.assertEqual((host, path), ("api.gopay.kg", "/v1/payments"))
            payload = json.loads(raw)
            self.assertEqual(payload["order_id"], self.order.pk.hex)
            self.assertEqual(payload["amount"], "121.23")
            self.assertTrue(payload["testing_mode"])
            self.assertNotIn("buyer", payload)
            buf = headers["GoPay-Nonce"].encode() + b"\n" + raw + b"\n"
            signature = hmac.new(b"request-demo", buf, hashlib.sha512).hexdigest().upper()
            self.assertEqual(headers["GoPay-Signature"], signature)
            return self.provider_result()

        with patch("commerce.provider_http.post", side_effect=gateway) as transport:
            first = self.request(self.uri)
            self.assertEqual(first.status_code, 201, first.content)
            self.assertEqual(self.request(self.uri).json()["id"], first.json()["id"])
            self.assertEqual(transport.call_count, 1)
        self.assertEqual(self.webhook("COMMITTED", signature=False).status_code, 401)
        self.assertEqual(self.webhook("COMMITTED", amount="0.01").status_code, 409)
        self.assertEqual(self.webhook("COMMITTED", testing_mode=False).status_code, 409)
        self.assertEqual(self.webhook("COMMITTED").status_code, 200)
        self.assertEqual(self.webhook("COMMITTED").status_code, 200)
        self.assertEqual(self.webhook("FAILED", nonce="xyz").status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, "test_paid")
        self.assertEqual(Audit.objects.filter(order=self.order, action="gopay_test_paid").count(), 1)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(API + self.uri).status_code, 404)

    def test_ambiguous_creation_is_queried_without_creating_again(self):
        self.assertEqual(self.client.get(API + "/checkout/capabilities").status_code, 200)
        self.prepare()
        with patch("commerce.provider_http.post", side_effect=TimeoutError) as transport:
            response = self.request(self.uri)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json()["status"], "unknown")
            self.assertEqual(self.request(self.uri).json()["status"], "unknown")
            self.assertEqual(transport.call_count, 1)
        with patch("commerce.provider_http.post", return_value=self.provider_result("COMMITTED")) as transport:
            result = self.request(self.uri + "/refresh")
            self.assertEqual(result.status_code, 200, result.content)
            self.assertEqual(result.json()["status"], "committed")
            self.assertEqual(transport.call_args.args[1], "/v1/payments/query")

    def test_finance_register_separates_signed_discrepancies_from_test_payments(self):
        self.prepare()
        with patch("commerce.provider_http.post", return_value=self.provider_result()):
            self.assertEqual(self.request(self.uri).status_code, 201)
        self.assertEqual(self.webhook("COMMITTED", signature=False).status_code, 401)
        self.assertEqual(self.webhook("COMMITTED", testing_mode=False).status_code, 409)
        for nonce in ("one", "two"):
            self.assertEqual(self.webhook("COMMITTED", nonce=nonce, amount="121.22").status_code, 409)
        self.assertEqual(self.webhook("COMMITTED", order_id="91" * 16).status_code, 404)
        self.assertEqual(self.webhook("COMMITTED").status_code, 200)
        path = "/office/finance/verification"
        self.assertEqual(self.client.get(API + path).status_code, 403)
        self.assertEqual(self.client.get(path + "/").status_code, 403)
        admin = get_user_model().objects.create_superuser("finance-admin")
        self.client.force_login(admin)
        response = self.client.get(API + path)
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(result["mode"], "test")
        self.assertEqual([(row["provider_id"], row["status"]) for row in result["payments"]],
                         [(self.payment_id, "committed")])
        self.assertEqual({row["reason"] for row in result["discrepancies"]}, {"amount_mismatch", "unknown_order"})
        self.assertEqual(len(result["discrepancies"]), 2)
        difference = next(row for row in result["discrepancies"] if row["reason"] == "amount_mismatch")
        self.assertEqual((difference["amount_minor"], difference["expected_minor"]), (12122, 12123))
        self.assertNotIn(self.buyer.username, response.content.decode())
        self.assertContains(self.client.get(path + "/"), "GoPay")

    def test_website_displays_only_the_validated_hosted_checkout(self):
        self.prepare()
        path = f"/account/orders/{self.order.pk}/"
        self.assertContains(self.client.get(path), "Открыть тестовую оплату GoPay")
        with patch("commerce.provider_http.post", return_value=self.provider_result()):
            self.assertRedirects(self.client.post(path, {"flow": "payment_start"}), path)
        self.assertContains(self.client.get(path), f"https://pay.gopay.kg/p/{self.payment_id}/")


    def finance_operator(self):
        user = get_user_model().objects.create_user("finance-reader")
        user.user_permissions.add(Permission.objects.get(content_type__app_label="commerce", codename="view_gopaypayment"))
        self.client.force_login(user)
        return user

    def test_payment_history_shows_verified_transitions_and_scoped_discrepancies(self):
        self.prepare()
        with patch("commerce.provider_http.post", return_value=self.provider_result()):
            created = self.request(self.uri)
        self.assertEqual(created.status_code, 201, created.content)
        payment_id = created.json()["id"]
        history_url = f"/office/finance/verification/{payment_id}/"
        self.assertEqual(self.webhook("COMMITTED", signature=False).status_code, 401)
        self.assertEqual(self.webhook("COMMITTED", testing_mode=False).status_code, 409)
        for nonce in ("mismatch-one", "mismatch-two"):
            self.assertEqual(self.webhook("COMMITTED", nonce=nonce, amount="121.22").status_code, 409)
        self.assertEqual(self.webhook("COMMITTED", order_id="91" * 16).status_code, 404)
        for nonce in ("commit-one", "commit-two"):
            self.assertEqual(self.webhook("COMMITTED", nonce=nonce).status_code, 200)
        self.assertEqual(self.webhook("FAILED", nonce="late-failure").status_code, 200)
        self.assertEqual(self.client.get(history_url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(history_url).status_code, 302)
        self.finance_operator()
        self.assertEqual(self.client.get("/office/finance/verification/00000000-0000-0000-0000-000000000000/").status_code, 404)
        register = self.client.get("/office/finance/verification/")
        self.assertContains(register, f'href="{history_url}"')
        history = self.client.get(history_url)
        payment = GoPayPayment.objects.get(pk=payment_id)
        self.assertContains(history, "Дата подтверждения")
        self.assertContains(history, "KGS")
        self.assertEqual(history.context["confirmed_at"], payment.status_changes.get(current="committed").happened_at)
        labels = ["Создание платежа начато", "Платёж создан", "Сумма расходится", "Платёж подтверждён"]
        for label in labels:
            self.assertContains(history, label, count=1)
        positions = [history.content.decode().index(label) for label in labels]
        self.assertEqual(positions, sorted(positions))
        for value in (payment_id, self.payment_id, str(self.order.pk), "12122", "12123", "Уведомление GoPay"):
            self.assertContains(history, value)
        for value in (self.order.contact, self.order.address, "webhook-demo", "91" * 16, "Платёж отклонён"):
            self.assertNotContains(history, value)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, "test_paid")

    def test_payment_history_shows_only_its_refunds_to_authorized_staff(self):
        payment = GoPayPayment.objects.create(order=self.order, amount_minor=self.order.total_minor,
                                              status="committed", provider_id=self.payment_id)
        other_order = Order.objects.create(user=self.buyer, total_minor=5000, idempotency_key="other-payment")
        other_payment = GoPayPayment.objects.create(order=other_order, amount_minor=5000)
        visible = RefundCase.objects.create(payment=payment, proposed_by=self.buyer, amount_minor=2500,
                                            reason="Причина в реестре возвратов", idempotency_key="scoped")
        unrelated = RefundCase.objects.create(payment=other_payment, proposed_by=self.buyer, amount_minor=500,
                                              reason="Другая заявка", idempotency_key="unrelated")
        operator = self.finance_operator()
        url = f"/office/finance/verification/{payment.pk}/"
        self.assertNotContains(self.client.get(url), str(visible.pk))
        operator.user_permissions.add(Permission.objects.get(content_type__app_label="commerce",
                                                             codename="view_refundcase"))
        history = self.client.get(url)
        self.assertContains(history, str(visible.pk))
        self.assertContains(history, "Ожидает согласования")
        self.assertNotContains(history, str(unrelated.pk))
        self.assertNotContains(history, visible.reason)

    def test_payment_history_shows_timeout_and_status_query_result(self):
        self.prepare()
        with patch("commerce.provider_http.post", side_effect=TimeoutError):
            created = self.request(self.uri)
        self.assertEqual(created.status_code, 202)
        payment_id = created.json()["id"]
        with patch("commerce.provider_http.post", return_value=self.provider_result("FAILED")):
            self.assertEqual(self.request(self.uri + "/refresh").status_code, 200)
        self.finance_operator()
        history = self.client.get(f"/office/finance/verification/{payment_id}/")
        self.assertContains(history, "Результат создания неизвестен")
        self.assertContains(history, "Платёж отклонён")
        self.assertIsNone(history.context["confirmed_at"])
        self.assertContains(history, "Запрос статуса GoPay")
        self.assertNotContains(history, "Платёж подтверждён")

    def test_payment_history_reuses_existing_confirmation_without_inventing_events(self):
        payment = GoPayPayment.objects.create(order=self.order, amount_minor=self.order.total_minor,
                                              status="committed", provider_id=self.payment_id)
        confirmation = self.order.audit.create(action="gopay_test_paid", previous="unpaid", current="test_paid")
        self.finance_operator()
        history = self.client.get(f"/office/finance/verification/{payment.pk}/")
        self.assertContains(history, "Платёж подтверждён", count=1)
        self.assertContains(history, "Аудит заказа")
        self.assertEqual(history.context["confirmed_at"], confirmation.happened_at)
        self.assertNotContains(history, "Уведомление GoPay")
        self.assertNotContains(history, "Платёж создан")
