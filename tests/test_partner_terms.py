from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.models import Company, CompanyNote, Membership, Site, StaffProfile


OFFICE = "/office/clients/"
TERMS = "/business/account/terms/"


class PartnerTermsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.manager = users.objects.create_user("terms-manager")
        cls.other_manager = users.objects.create_user("terms-other-manager")
        cls.director = users.objects.create_user("terms-director")
        for user, role in ((cls.manager, "manager"), (cls.other_manager, "manager"), (cls.director, "director")):
            StaffProfile.objects.create(user=user, role=role)
        cls.buyer = users.objects.create_user("terms-buyer")
        cls.company = Company.objects.create(name="Оптовый партнёр", manager=cls.manager)
        cls.north = Site.objects.create(company=cls.company, name="А. Север")
        cls.south = Site.objects.create(company=cls.company, name="Б. Юг")
        other = Company.objects.create(name="Чужая компания", manager=cls.other_manager)
        cls.foreign_site = Site.objects.create(company=other, name="Чужая точка")
        Membership.objects.create(user=cls.buyer, site=cls.north, finance_access=True)
        Membership.objects.create(user=cls.buyer, site=cls.south)
        CompanyNote.objects.create(company=cls.company, author=cls.manager, text="Скрытая служебная заметка")

    def save_terms(self, **changes):
        payload = {
            "action": "save_terms", "company": self.company.pk, "version": "1",
            "cooperation_terms": "Поставки по средам.\nУсловия оплаты по договору.",
            "return_terms": "Возврат согласуется по заказу. <черновик>",
        }
        return self.client.post(OFFICE, payload | changes)

    def test_manager_publishes_terms_to_all_company_points_and_keeps_internal_notes_private(self):
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(OFFICE, {"company": self.company.pk}), 'name="cooperation_terms"')
        self.assertRedirects(self.save_terms(), f"{OFFICE}?company={self.company.pk}#company-terms")
        self.client.force_login(self.buyer)
        for site in (self.north, self.south):
            with self.subTest(site=site):
                page = self.client.get(TERMS, {"site": site.pk})
                self.assertContains(page, "Поставки по средам.")
                self.assertContains(page, "Условия оплаты по договору.")
                self.assertContains(page, "&lt;черновик&gt;")
                self.assertNotContains(page, "Скрытая служебная заметка")
                self.assertContains(page, f'/business/account/?site={site.pk}#partner-orders')
                self.assertIn("no-store", page["Cache-Control"])

    def test_terms_are_empty_until_published_and_the_nav_preserves_point(self):
        self.client.force_login(self.buyer)
        overview = self.client.get("/business/account/overview/", {"site": self.south.pk})
        self.assertContains(overview, f'href="{TERMS}?site={self.south.pk}"')
        page = self.client.get(TERMS, {"site": self.south.pk})
        self.assertContains(page, "Условия сотрудничества пока не опубликованы.")
        self.assertContains(page, "Условия возврата пока не опубликованы.")
        self.assertNotContains(page, "/business/account/finance/")
        self.assertEqual(self.client.get(TERMS, {"site": self.foreign_site.pk}).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(TERMS).status_code, 302)

    def test_terms_section_links_and_actions_follow_the_selected_company(self):
        self.client.force_login(self.manager)
        self.assertEqual(self.save_terms().status_code, 302)
        second_company = self.foreign_site.company
        second_company.return_terms = "Возврат через менеджера второй компании."
        second_company.save(update_fields=["return_terms"])
        Membership.objects.create(user=self.buyer, site=self.foreign_site)

        self.client.force_login(self.buyer)
        first = self.client.get(TERMS, {"site": self.south.pk})
        second = self.client.get(TERMS, {"site": self.foreign_site.pk})
        for page, site in ((first, self.south), (second, self.foreign_site)):
            self.assertContains(page, 'aria-label="Разделы условий сотрудничества"')
            self.assertContains(page, '<a href="#partner-cooperation">Закупки и поставки</a>', html=True)
            self.assertContains(page, '<a href="#partner-returns">Возвраты</a>', html=True)
            self.assertContains(page, 'id="partner-cooperation" aria-labelledby="partner-cooperation-title"')
            self.assertContains(page, 'id="partner-returns" aria-labelledby="partner-returns-title"')
            for section in ("partner-catalog", "partner-orders", "partner-claims"):
                self.assertContains(page, f'href="/business/account/?site={site.pk}#{section}"')
        self.assertContains(first, "Возврат согласуется по заказу.")
        self.assertNotContains(first, second_company.return_terms)
        self.assertContains(second, second_company.return_terms)
        self.assertNotContains(second, "Возврат согласуется по заказу.")

    def test_only_scoped_manager_can_publish_and_stale_form_cannot_overwrite_terms(self):
        self.client.force_login(self.other_manager)
        self.assertEqual(self.save_terms().status_code, 404)
        self.client.force_login(self.director)
        self.assertEqual(self.save_terms().status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.save_terms(cooperation_terms="а" * 4001).status_code, 400)
        self.assertEqual(self.save_terms().status_code, 302)
        self.assertEqual(self.save_terms(cooperation_terms="Устаревшая версия").status_code, 409)
        self.company.refresh_from_db()
        self.assertIn("Поставки по средам.", self.company.cooperation_terms)
        self.assertEqual(self.company.version, 2)
        self.assertEqual(self.save_terms(version="2", cooperation_terms="", return_terms="").status_code, 302)
        self.client.force_login(self.buyer)
        self.assertContains(self.client.get(TERMS), "Условия сотрудничества пока не опубликованы.")

    def test_mobile_terms_follow_publication_and_purchase_membership(self):
        from django.test import Client

        from commerce.access import new_session

        def token(user):
            return {"HTTP_AUTHORIZATION": f"Bearer {new_session(user)['token']}"}

        def terms(site):
            return f"/api/v1/partner/sites/{site.pk}/terms"

        buyer = Client()
        auth = token(self.buyer)
        self.assertEqual(buyer.get(terms(self.north)).status_code, 401)
        response = buyer.get(terms(self.north), **auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["cooperation_terms"], "")
        self.client.force_login(self.manager)
        self.assertEqual(self.save_terms().status_code, 302)
        for site in (self.north, self.south):
            response = buyer.get(terms(site), **auth)
            self.assertEqual(response.json(), {
                "company": self.company.name, "site": site.name,
                "cooperation_terms": "Поставки по средам.\nУсловия оплаты по договору.",
                "return_terms": "Возврат согласуется по заказу. <черновик>",
            })
            self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(buyer.get(terms(self.foreign_site), **auth).status_code, 404)
        Membership.objects.create(user=self.manager, site=self.north)
        self.assertEqual(buyer.get(terms(self.north), **token(self.manager)).status_code, 403)
        self.assertEqual(self.save_terms(version="2", cooperation_terms="", return_terms="").status_code, 302)
        self.assertEqual(buyer.get(terms(self.north), **auth).json()["return_terms"], "")
        Membership.objects.filter(user=self.buyer, site=self.north).update(active=False)
        self.assertEqual(buyer.get(terms(self.north), **auth).status_code, 404)
