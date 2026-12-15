from datetime import datetime, timedelta, timezone
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from PIL import Image

from commerce.models import Company, ContentPage, Membership, Site, StaffProfile


OFFICE = "/office/content/"
OFFERS = "/business/account/offers/"


class PartnerOfferTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.publisher = users.objects.create_superuser("offer-publisher")
        cls.editor = users.objects.create_user("offer-editor")
        cls.editor.user_permissions.add(Permission.objects.get(codename="change_contentpage"))
        cls.buyer = users.objects.create_user("offer-buyer")
        cls.consumer = users.objects.create_user("offer-consumer")
        cls.staff = users.objects.create_user("offer-staff")
        StaffProfile.objects.create(user=cls.staff, role="manager")
        company = Company.objects.create(name="Оптовый партнёр")
        cls.site = Site.objects.create(company=company, name="Торговая точка")
        Membership.objects.create(user=cls.buyer, site=cls.site)
        Membership.objects.create(user=cls.staff, site=cls.site)
        cls.foreign_site = Site.objects.create(company=Company.objects.create(name="Другой партнёр"), name="Чужая точка")

    def buyer_client(self):
        client = Client()
        client.force_login(self.buyer)
        return client

    def draft(self, **fields):
        self.client.force_login(self.editor)
        response = self.client.post(OFFICE, {
            "action": "draft", "kind": "b2b_offer", "language": "ru", "slug": "wholesale-offer",
            "title": "Предложение для магазинов", "body": "Партия от 50 кг. <Условия>", "indexable": "on",
        } | fields)
        self.assertEqual(response.status_code, 302)
        return ContentPage.objects.get(slug=fields.get("slug", "wholesale-offer"))

    def publish(self, offer, **fields):
        return self.client.post(OFFICE, {
            "action": "publish", "id": offer.pk, "version": offer.version, "channels": "web",
        } | fields)

    def test_back_office_publishes_a_snapshot_for_partners(self):
        offer = self.draft()
        buyer = self.buyer_client()
        self.assertContains(buyer.get(OFFERS), "Активных акций пока нет.")
        self.assertFalse(offer.indexable)
        self.assertEqual(self.publish(offer).status_code, 403)
        self.client.force_login(self.publisher)
        self.assertContains(self.client.get(OFFICE, {"page": offer.pk}), "Веб-кабинет партнёра")
        self.assertEqual(self.publish(offer, channels=["web", "unknown"]).status_code, 400)
        self.assertEqual(self.publish(offer).status_code, 302)
        offer.refresh_from_db()
        self.draft(id=offer.pk, version=offer.version, title="Следующая редакция")
        page = buyer.get(OFFERS, {"site": self.site.pk})
        self.assertContains(page, "Предложение для магазинов")
        self.assertContains(page, "&lt;Условия&gt;")
        self.assertNotContains(page, "Следующая редакция")
        self.assertContains(page, '<meta name="robots" content="noindex">')
        self.assertContains(page, f'/business/account/?site={self.site.pk}#partner-catalog')
        self.assertIn("no-store", page["Cache-Control"])

    def test_web_offers_show_active_total_and_paginate_for_the_selected_site(self):
        buyer = self.buyer_client()
        query = {"site": self.site.pk}
        empty = buyer.get(OFFERS, query)
        self.assertContains(empty, "Активных акций пока нет.")
        self.assertNotContains(empty, 'id="partner-active-offers-count"')

        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with patch("commerce.content.timezone.now", return_value=now):
            for i in range(14):
                offer = self.draft(slug=f"offer-{i:02}", title=f"Оптовая акция {i:02}")
                self.client.force_login(self.publisher)
                fields = {"starts_at": (now + timedelta(days=1)).isoformat()} if i == 13 else {}
                self.assertEqual(self.publish(offer, **fields).status_code, 302)
            first = buyer.get(OFFERS, query)
            second = buyer.get(OFFERS, query | {"page": 2})

        for page in (first, second):
            self.assertContains(page, '<p id="partner-active-offers-count">Всего активных акций: 13</p>', html=True)
            self.assertContains(page, f'/business/account/?site={self.site.pk}#partner-catalog')
            self.assertNotContains(page, "Оптовая акция 13")
        self.assertContains(first, "Оптовая акция 00")
        self.assertNotContains(first, "Оптовая акция 12")
        self.assertContains(first, f'href="{OFFERS}?site={self.site.pk}&amp;page=2#partner-active-offers" rel="next"')
        self.assertContains(second, "Оптовая акция 12")
        self.assertContains(second, f'href="{OFFERS}?site={self.site.pk}&amp;page=1#partner-active-offers" rel="prev"')

    def test_partner_navigation_checks_role_and_selected_point(self):
        self.assertEqual(self.client.get(OFFERS).status_code, 302)
        for user in (self.consumer, self.staff):
            self.client.force_login(user)
            self.assertEqual(self.client.get(OFFERS).status_code, 403)
        buyer = self.buyer_client()
        self.assertContains(buyer.get("/business/account/overview/", {"site": self.site.pk}),
                            f'href="{OFFERS}?site={self.site.pk}"')
        self.assertContains(buyer.get(OFFERS), f'href="{OFFERS}?site={self.site.pk}" aria-current="page"')
        self.assertEqual(buyer.get(OFFERS, {"site": self.foreign_site.pk}).status_code, 404)

    def test_schedule_and_image_follow_partner_visibility(self):
        self.client.force_login(self.publisher)
        buffer = BytesIO()
        Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
        image = self.client.post("/api/v1/content/assets", {
            "file": SimpleUploadedFile("offer.png", buffer.getvalue(), content_type="image/png"),
            "alt": "Обложка оптовой акции",
        }).json()
        offer = self.draft(image_id=image["id"])
        self.client.force_login(self.publisher)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        starts = now + timedelta(days=1)
        ends = starts + timedelta(days=1)
        buyer = self.buyer_client()
        guest = Client()
        with patch("commerce.content.timezone.now", return_value=now):
            self.assertEqual(self.publish(offer, starts_at=starts.isoformat(), ends_at=ends.isoformat()).status_code, 302)
            self.assertContains(buyer.get(OFFERS), "Активных акций пока нет.")
            self.assertEqual(buyer.get(image["url"]).status_code, 404)
        with patch("commerce.content.timezone.now", return_value=starts):
            self.assertContains(buyer.get(OFFERS), "Обложка оптовой акции")
            asset = buyer.get(image["url"])
            self.assertEqual(asset.status_code, 200)
            self.assertIn("no-store", asset["Cache-Control"])
            retail = Client()
            retail.force_login(self.consumer)
            for client in (guest, retail, buyer):
                self.assertEqual(client.get("/pages/ru/wholesale-offer/").status_code, 404)
                for channel in ("web", "mobile"):
                    public = client.get("/api/v1/content/public", {"kind": "b2b_offer", "channel": channel})
                    self.assertEqual(public.json()["items"], [])
            self.assertNotContains(guest.get("/sitemap.xml"), "wholesale-offer")
            for client in (guest, retail, self.client):
                self.assertEqual(client.get(image["url"]).status_code, 404)
        with patch("commerce.content.timezone.now", return_value=ends):
            self.assertContains(buyer.get(OFFERS), "Активных акций пока нет.")
            self.assertEqual(buyer.get(image["url"]).status_code, 404)
        with patch("commerce.content.timezone.now", return_value=starts + timedelta(hours=1)):
            offer.refresh_from_db()
            response = self.client.post(OFFICE, {"action": "withdraw", "id": offer.pk, "version": offer.version,
                                                 "reason": "Партия закончилась"})
            self.assertEqual(response.status_code, 302)
            self.assertContains(buyer.get(OFFERS), "Активных акций пока нет.")
            self.assertEqual(buyer.get(image["url"]).status_code, 404)

    def test_mobile_feed_and_cover_require_active_partner_access(self):
        from commerce.access import new_session
        from commerce.models import ContentImage

        image = ContentImage.objects.create(alt="Обложка", width=8, height=8, body=b"image", uploaded_by=self.publisher)
        offer = self.draft(image_id=image.pk)
        self.client.force_login(self.publisher)
        self.assertEqual(self.publish(offer).status_code, 302)
        offer.refresh_from_db()
        path = "/api/v1/partner/offers"
        auth = {"HTTP_AUTHORIZATION": f"Bearer {new_session(self.buyer)['token']}"}
        self.assertEqual(Client().get(path).status_code, 401)
        self.assertEqual(Client().get(path, **auth).json()["items"], [])
        self.assertEqual(self.publish(offer, channels=["web", "mobile"]).status_code, 302)

        response = Client().get(path, {"limit": 1}, **auth)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(Client().get(path, {"offset": 1}, **auth).json()["items"], [])
        item, = response.json()["items"]
        self.assertEqual(item["title"], offer.title)
        self.assertIsNone(item["ends_at"])
        media_path = item["image_url"] + "?channel=mobile"
        self.assertEqual(Client().get(media_path, **auth).status_code, 200)
        self.assertEqual(Client().get(media_path).status_code, 404)
        for user in (self.consumer, self.staff):
            other_auth = {"HTTP_AUTHORIZATION": f"Bearer {new_session(user)['token']}"}
            self.assertEqual(Client().get(path, **other_auth).status_code, 403)
            self.assertEqual(Client().get(media_path, **other_auth).status_code, 404)
        self.assertEqual(Client().get("/api/v1/content/public", {"channel": "mobile"}, **auth).json()["items"], [])
        Membership.objects.filter(user=self.buyer).update(active=False)
        self.assertEqual(Client().get(path, **auth).status_code, 403)
        self.assertEqual(Client().get(media_path, **auth).status_code, 404)
