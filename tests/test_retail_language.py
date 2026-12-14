from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from commerce.models import Claim, CustomerProfile, Order, OrderLine, PhoneChallenge, Product


class RetailLanguageTests(TestCase):
    def sign_in(self, browser, phone):
        challenge = browser.post("/api/v1/auth/challenges", {"phone": phone},
                                 content_type="application/json").json()
        return browser.post("/api/v1/auth/web-verify", {
            "id": challenge["id"], "code": challenge["demo_code"],
        }, content_type="application/json", HTTP_X_CSRFTOKEN=browser.cookies["csrftoken"].value)

    def test_checkout_exposes_localized_phone_sign_in_steps(self):
        for language, title, edit in (
            ("ru", "Вход по телефону", "Изменить номер"),
            ("ky", "Телефон аркылуу кирүү", "Номерди өзгөртүү"),
        ):
            with self.subTest(language=language):
                response = Client().get("/", {"language": language})
                self.assertContains(response, 'aria-labelledby="buyer-sign-in-title"')
                self.assertContains(response, f'<h4 id="buyer-sign-in-title">{title}</h4>', html=True)
                self.assertContains(response, f'<button id="change-sign-in-phone" type="button">{edit}</button>', html=True)
                self.assertContains(response, 'autocomplete="one-time-code"')

    def test_checkout_title_names_the_section_in_both_languages(self):
        for language, title in (("ru", "Оформление заказа"), ("ky", "Буйрутманы тариздөө")):
            with self.subTest(language=language):
                response = self.client.get("/", {"language": language})
                self.assertContains(response, 'aria-labelledby="checkout-title"')
                self.assertContains(response, f'<h3 id="checkout-title">{title}</h3>')
                self.assertContains(response, 'id="payment-method"')

    def test_guest_language_reaches_product_and_persists_after_new_buyer_signs_in(self):
        browser = Client(enforce_csrf_checks=True)
        product = Product.objects.create(external_id="locale-sku", sku="L001", name="Манты",
                                         category="Манты", unit="уп.", retail_price_minor=12000)
        home = browser.get("/?language=ky")
        self.assertContains(home, 'lang="ky"')
        self.assertContains(home, "Товарды издөө")
        self.assertContains(home, "Жеткирүү дареги")
        self.assertContains(browser.get(f"/products/{product.pk}/"), "Каталогдон көрүү")
        result = self.sign_in(browser, "+996555015301")
        self.assertEqual(result.json()["language"], "ky")
        self.assertContains(browser.get("/account/"), "Буйрутмаларым")
        self.assertContains(browser.get("/"), "Себет")
        PhoneChallenge.objects.filter(phone="+996555015301").update(
            issued_at=timezone.now() - timedelta(minutes=2))
        fresh = Client(enforce_csrf_checks=True)
        fresh.get("/")
        self.assertEqual(self.sign_in(fresh, "+996555015301").json()["language"], "ky")
        self.assertContains(fresh.get("/account/"), 'lang="ky"')

    def test_existing_preference_wins_at_login_and_switch_does_not_modify_consent(self):
        user = get_user_model().objects.create_user("customer:+996555015302")
        profile = CustomerProfile.objects.create(user=user, language="ru", name="Айжан", marketing_opt_in=True)
        browser = Client(enforce_csrf_checks=True)
        browser.get("/?language=ky")
        self.assertEqual(self.sign_in(browser, "+996555015302").json()["language"], "ru")
        self.assertContains(browser.get("/"), 'lang="ru"')
        data = {"flow": "language", "language": "ky", "next": "https://other.example/"}
        self.assertEqual(browser.post("/account/", data).status_code, 403)
        csrf = browser.cookies["csrftoken"].value
        self.assertRedirects(browser.post("/account/", data, HTTP_X_CSRFTOKEN=csrf), "/account/")
        profile.refresh_from_db()
        self.assertEqual((profile.language, profile.name, profile.marketing_opt_in), ("ky", "Айжан", True))
        self.assertFalse(profile.consents.exists())
        self.assertContains(browser.get("/account/"), "Буйрутмаларым")
        self.assertContains(browser.get("/?language=de"), 'lang="ky"')
        self.assertContains(Client().get("/?language=de"), 'lang="ru"')

    def test_new_mobile_buyer_can_keep_the_language_selected_before_otp(self):
        response = self.client.post("/api/v1/auth/challenges", {"phone": "+996555015303"},
                                    content_type="application/json")
        challenge = response.json()
        result = self.client.post("/api/v1/auth/verify", {
            "id": challenge["id"], "code": challenge["demo_code"], "language": "ky",
        }, content_type="application/json").json()
        self.assertEqual(result["language"], "ky")
        self.assertEqual(self.client.get("/api/v1/me/contexts",
                                        HTTP_AUTHORIZATION="Bearer " + result["token"]).json()["language"], "ky")

    def test_existing_buyer_without_preferences_keeps_the_first_language_selected(self):
        user = get_user_model().objects.create_user("customer:+996555015304")
        self.assertFalse(CustomerProfile.objects.filter(user=user).exists())
        browser = Client(enforce_csrf_checks=True)
        browser.get("/?language=ky")
        self.assertEqual(self.sign_in(browser, "+996555015304").json()["language"], "ky")
        self.assertEqual(CustomerProfile.objects.get(user=user).language, "ky")

    def test_explicit_russian_choice_is_also_saved_as_a_profile_preference(self):
        browser = Client(enforce_csrf_checks=True)
        browser.get("/?language=ru")
        self.assertEqual(self.sign_in(browser, "+996555015305").json()["language"], "ru")
        self.assertEqual(CustomerProfile.objects.get(user__username="customer:+996555015305").language, "ru")

    def test_buyer_account_navigation_links_to_each_localized_section(self):
        user = get_user_model().objects.create_user("customer:+996555015307")
        profile = CustomerProfile.objects.create(user=user)
        self.client.force_login(user)
        for language, menu, orders in (
            ("ru", "Разделы кабинета", "Мои заказы"),
            ("ky", "Кабинеттин бөлүмдөрү", "Буйрутмаларым"),
        ):
            with self.subTest(language=language):
                profile.language = language
                profile.save(update_fields=["language"])
                response = self.client.get("/account/")
                self.assertContains(response, f'aria-label="{menu}"')
                self.assertContains(response, f'<a href="#orders">{orders}</a>', html=True)
                for section in ("orders", "notifications", "profile", "addresses", "favorites"):
                    self.assertContains(response, f'href="#{section}"', count=1)
                    self.assertContains(response, f'id="{section}" aria-labelledby="{section}-title"')
                self.assertContains(response, 'action="/account/logout/"')

    def test_order_details_separate_tracking_and_summary_in_both_languages(self):
        user = get_user_model().objects.create_user("customer:+996555015308")
        profile = CustomerProfile.objects.create(user=user)
        order = Order.objects.create(user=user, status="fulfilled", total_minor=12000,
                                     address="Чүй 12", payment_method="cash_on_delivery",
                                     idempotency_key="order-summary", request_hash="test")
        product = Product.objects.create(external_id="summary-product", sku="SUM01", name="Манты",
                                         retail_price_minor=6000)
        OrderLine.objects.create(order=order, product=product, sku=product.sku, name=product.name,
                                 unit="уп.", unit_price_minor=6000, quantity=2, held=False)
        self.client.force_login(user)
        for language, title, total in (
            ("ru", "Состав заказа", "Итого по заказу"),
            ("ky", "Буйрутманын курамы", "Буйрутманын жалпы суммасы"),
        ):
            with self.subTest(language=language):
                profile.language = language
                profile.save(update_fields=["language"])
                response = self.client.get(f"/account/orders/{order.pk}/")
                self.assertContains(response, 'aria-labelledby="tracking-title"')
                self.assertContains(response, 'aria-labelledby="buyer-order-items-title"')
                self.assertContains(response, f'<h2 id="buyer-order-items-title">{title}</h2>', html=True)
                self.assertContains(response, total)
                self.assertContains(response, "120,00 сом")
                self.assertContains(response, "Чүй 12")
                self.assertContains(response, f'href="/?repeat={order.pk}#basket-title"')

    def test_order_details_localize_order_and_claim_states(self):
        user = get_user_model().objects.create_user("customer:+996555015306")
        CustomerProfile.objects.create(user=user, language="ky")
        product = Product.objects.create(external_id="locale-claim", sku="LC01", name="Манты",
                                         category="Манты", unit="уп.", retail_price_minor=12000)
        order = Order.objects.create(user=user, status="fulfilled", total_minor=12000,
                                     contact="+996555015306", address="Чүй 10", payment_method="cash_on_delivery",
                                     idempotency_key="ky-order", request_hash="test")
        line = OrderLine.objects.create(order=order, product=product, sku=product.sku, name=product.name,
                                        unit=product.unit, unit_price_minor=12000, quantity=1, held=False)
        Claim.objects.create(user=user, line=line, quantity=1, reason="Сыноо", status="reviewing",
                             idempotency_key="ky-claim")
        self.client.force_login(user)
        history = self.client.get("/account/")
        self.assertContains(history, f'<a href="/account/orders/{order.pk}/">{order.pk}</a>', html=True)
        self.assertContains(history, '<span class="retail-state" data-state="fulfilled">Аткарылды</span>', html=True)
        self.assertContains(history, "120,00 сом")
        details = self.client.get(f"/account/orders/{order.pk}/")
        self.assertContains(details, "Аткарылды")
        self.assertContains(details, "Каралууда")
