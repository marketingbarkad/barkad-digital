from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from commerce import retail_rewards
from commerce.models import Delivery, Order, Outbox, Product, StaffProfile


OFFICE = "/office/marketing/referrals/"
BALANCE = "/api/v1/me/referrals"


class ReferralTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.admin = users.objects.create_superuser("referral-admin")
        self.owner = users.objects.create_user("customer:+996555011750")
        self.other = users.objects.create_user("customer:+996555011751")
        self.courier = users.objects.create_user("courier")
        self.manager = users.objects.create_user("manager")
        StaffProfile.objects.create(user=self.courier, role="courier")
        StaffProfile.objects.create(user=self.manager, role="manager")

    def post(self, path, body, key=None):
        return self.client.post("/api/v1" + path, body, content_type="application/json",
                                **({"HTTP_IDEMPOTENCY_KEY": key} if key else {}))

    def wallet(self, user=None):
        self.client.force_login(user or self.owner)
        result = self.client.get(BALANCE)
        self.assertEqual(result.status_code, 200, result.content)
        return result.json()

    def configure(self, **fields):
        self.client.force_login(self.admin)
        settings = {"version": 1, "reward_som": "50.00", "minimum_som": "100.00",
                    "enabled": "on", "spend_enabled": "on"}
        return self.client.post(OFFICE, settings | fields)

    def registration(self, phone, *, code=None, browser=False):
        self.client.logout()
        if browser:
            landing = self.client.get(f"/invite/{code}/")
            self.assertContains(landing, "Принять приглашение")
            joined = self.client.post(f"/invite/{code}/")
            self.assertEqual(joined.status_code, 302, joined.content)
        started = self.post("/auth/challenges", {"phone": phone})
        self.assertEqual(started.status_code, 200, started.content)
        body = started.json()
        verify = {"id": body["id"], "code": body["demo_code"]}
        if code and not browser:
            verify["referral_code"] = code
        if browser:
            # Obtain the CSRF cookie for the normal website login.
            self.client.get("/")
            response = self.client.post("/api/v1/auth/web-verify", verify, content_type="application/json",
                                        HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)
        else:
            response = self.post("/auth/verify", verify)
        self.assertEqual(response.status_code, 200, response.content)
        return get_user_model().objects.get(username="customer:" + phone)

    def delivered(self, buyer, key, amount, *, cash=False):
        status = "unpaid" if cash else "test_paid"
        method = "cash_on_delivery" if cash else "gopay"
        order = Order.objects.create(user=buyer, contact="", address="Демо", status="in_progress",
                                     payment_status=status, payment_method=method, total_minor=amount,
                                     pricing={"delivery_fee_minor": 0}, exchange_status="acknowledged",
                                     idempotency_key=key, request_hash="fixture")
        Outbox.objects.create(order=order, payload={"order_id": str(order.pk)})
        task = Delivery.objects.create(order=order, assignee=self.courier, status="in_transit")
        self.client.force_login(self.courier)
        result = self.post(f"/deliveries/{task.pk}/actions", {"action": "deliver", "version": 1,
                                                               "reason": "Доставлено"})
        self.assertEqual(result.status_code, 200, result.content)
        return order

    def test_both_channels_and_cash_confirmation_credit_once(self):
        initial = self.wallet()
        self.assertFalse(initial["enabled"])
        self.assertIsNone(initial["reward_minor"])
        self.assertIsNone(initial["minimum_minor"])
        self.assertEqual(self.configure(reward_som="", minimum_som="").status_code, 400)
        self.assertEqual(self.configure().status_code, 302)
        code = self.wallet()["code"]
        first = self.registration("+996555011752", code=code, browser=True)
        second = self.registration("+996555011753", code=code)
        self.delivered(first, "small", 9999)
        self.assertEqual(self.wallet()["balance_minor"], 0)
        self.delivered(first, "card", 10000)
        self.delivered(first, "another", 10000)
        unconfirmed = self.delivered(second, "cash", 15000, cash=True)
        self.assertEqual(self.wallet()["balance_minor"], 5000)
        self.client.force_login(self.admin)
        for _ in range(2):
            result = self.client.post(OFFICE, {"action": "confirm_cash", "order_id": unconfirmed.pk, "receipt": "QA-001"})
            self.assertEqual(result.status_code, 302, result.content)
        latest = self.wallet()
        self.assertEqual(latest["balance_minor"], 10000)
        self.assertEqual(latest["rewarded_count"], 2)
        self.assertNotIn(str(first.username), str(latest))
        self.assertEqual(self.wallet(self.other)["balance_minor"], 0)

    def test_wallet_uses_the_buyers_language_and_formats_som_without_javascript(self):
        self.assertEqual(self.configure().status_code, 302)
        self.wallet()
        self.client.post("/account/", {"flow": "language", "language": "ky"})
        page = self.client.get(reverse("referral_web_account"))
        self.assertContains(page, 'lang="ky"')
        self.assertContains(page, "Бонустарым")
        self.assertContains(page, "0,00 сом")
        self.assertContains(page, "50,00 сом")
        self.assertContains(page, "Операциялардын тарыхы")

    def test_existing_user_and_self_referral_do_not_earn(self):
        self.assertEqual(self.configure().status_code, 302)
        code = self.wallet()["code"]
        self.registration("+996555011751", code=code)
        self.registration("+996555011750", code=code)
        self.delivered(self.other, "existing", 10000)
        self.delivered(self.owner, "self", 10000)
        self.assertEqual(self.wallet()["balance_minor"], 0)

    def test_bonus_checkout_is_atomic_and_cancelled_unexported_order_restores_balance(self):
        self.assertEqual(self.configure().status_code, 302)
        friend = self.registration("+996555011754", code=self.wallet()["code"])
        earned = self.delivered(friend, "earning", 15000)
        earned.refresh_from_db()
        retail_rewards.after_delivery(earned)
        self.assertEqual(list(earned.bonus_entries.values_list("kind", "delta_minor")), [("reward", 5000)])
        self.assertEqual(self.wallet()["balance_minor"], 5000)
        Product.objects.create(name="Демо", sku="T", external_id="test-p", unit="шт.", category="Тест",
                               available=10, retail_price_minor=5000)
        self.client.force_login(self.owner)
        quoted = self.post("/cart/quote", {"lines": [{"sku": "T", "quantity": 1}], "bonus_minor": 5000})
        self.assertEqual(quoted.status_code, 200, quoted.content)
        self.assertEqual(quoted.json()["bonus_minor"], 5000)
        self.assertEqual(quoted.json()["total_minor"], 0)
        checkout = {"quote": quoted.json()["quote"], "contact": "+996555011750",
                    "address": "Учебный адрес", "payment_method": "cash_on_delivery"}
        placed = self.post("/orders", checkout, key="bonus-one")
        self.assertEqual(placed.status_code, 201, placed.content)
        order_id = placed.json()["id"]
        order = Order.objects.get(pk=order_id)
        self.assertEqual((order.payment_method, order.payment_status), ("bonuses", "paid"))
        self.assertEqual(self.post("/orders", checkout, key="bonus-one").status_code, 200)
        self.assertEqual(self.post("/orders", checkout, key="bonus-two").status_code, 409)
        self.assertEqual(self.wallet()["balance_minor"], 0)
        order_url = reverse("buyer_order", args=(order_id,))
        before = self.client.get(order_url)
        self.assertContains(before, "Списано бонусов")
        self.assertNotContains(before, "Возвращено бонусов")
        details = self.client.get(f"/api/v1/orders/{order_id}").json()
        self.assertEqual(details.get("bonus_payment"), {"spent_minor": 5000, "restored_minor": 0})

        request = self.post(f"/orders/{order_id}/cancel", {"version": 1, "reason": "Отмена"}, key="cancel-one")
        self.assertEqual(request.status_code, 202, request.content)
        self.client.force_login(self.manager)
        path = f"/cancellations/{request.json()['id']}/decision"
        fields = {"version": 1, "action": "cancel_local", "reason": "До выдачи 1С"}
        decision = self.post(path, fields)
        self.assertEqual(decision.status_code, 200, decision.content)
        self.assertEqual(self.post(path, fields).status_code, 409)
        wallet = self.wallet()
        self.assertEqual(wallet["balance_minor"], 5000)
        self.assertEqual([(row["kind"], row["delta_minor"]) for row in wallet["entries"]],
                         [("restore", 5000), ("spend", -5000), ("reward", 5000)])
        details = self.client.get(f"/api/v1/orders/{order_id}").json()
        self.assertEqual(details["bonus_payment"], {"spent_minor": 5000, "restored_minor": 5000})
        page = self.client.get(order_url)
        self.assertContains(page, "Списано бонусов")
        self.assertContains(page, "Возвращено бонусов")
        self.assertContains(page, "50,00 сом", count=2)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(order_url).status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/orders/{order_id}").status_code, 404)
