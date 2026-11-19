from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.models import Audit, Company, Membership, Order, Site


PREFIX = "/api/v1/office/marketing"


class MarketingPlansTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.marketer = users.objects.create_superuser("marketer")
        self.russian = users.objects.create_user("customer:+996555011720")
        self.kyrgyz = users.objects.create_user("customer:+996555011721")
        self.partner = users.objects.create_user("customer:+996555011722")
        for person, lang in ((self.russian, "ru"), (self.kyrgyz, "ky"), (self.partner, "ru")):
            result = self.profile(person, lang, True, 1)
            self.assertEqual(result.status_code, 200, result.content)
        site = Site.objects.create(name="Учебная точка", company=Company.objects.create(name="Партнёр"))
        Membership.objects.create(site=site, user=self.partner)
        order = Order.objects.create(user=self.russian, contact="", address="Демо", total_minor=100,
                                     payment_method="cash_on_delivery", idempotency_key="order", request_hash="hash")
        Audit.objects.create(order=order, action="accept", current="accepted")

    def profile(self, user, language, allowed, version):
        self.client.force_login(user)
        return self.client.post("/api/v1/me/profile", {"version": version, "language": language,
                                                       "marketing_opt_in": allowed}, content_type="application/json")

    def post(self, path, payload):
        return self.client.post(PREFIX + path, payload, content_type="application/json")

    def test_draft_preview_recalculates_consent_without_listing_contacts(self):
        self.assertEqual(self.post("/segments", {"name": "Русский", "language": "ru"}).status_code, 403)
        self.client.force_login(self.marketer)
        segment = self.post("/segments", {"name": "Русский", "language": "ru"})
        self.assertEqual(segment.status_code, 201, segment.content)
        segment_id = segment.json()["id"]
        created = self.post("/campaigns", {"name": "Анонс", "segment_id": segment_id,
                                           "channel": "in_app", "message": "Новый каталог", "budget_minor": 8000})
        self.assertEqual(created.status_code, 201, created.content)
        campaign_id = created.json()["id"]
        self.assertEqual(created.json()["status"], "draft")
        preview_path = f"/campaigns/{campaign_id}/preview"
        first = self.post(preview_path, {"version": 1})
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(first.json()["audience_count"], 1)
        self.assertEqual(first.json()["criteria"]["language"], "ru")
        self.assertNotIn(b"+996", first.content)
        self.assertNotIn(b"customer:", first.content)

        self.assertEqual(self.profile(self.russian, "ru", False, 2).status_code, 200)
        notifications = self.client.get("/api/v1/notifications").json()["items"]
        self.assertEqual([event["event"] for event in notifications], ["accept"])
        self.client.force_login(self.marketer)
        second = self.post(preview_path, {"version": 1})
        self.assertEqual(second.json()["audience_count"], 0)
        history = self.client.get(PREFIX + f"/campaigns/{campaign_id}/previews").json()["items"]
        self.assertEqual([row["audience_count"] for row in history], [0, 1])
        self.assertContains(self.client.get("/office/marketing/"), "Анонс")

        amendment = self.post(f"/segments/{segment_id}", {"version": 1, "name": "Кыргызский", "language": "ky"})
        self.assertEqual(amendment.status_code, 200, amendment.content)
        self.assertEqual(self.post(f"/segments/{segment_id}", {"version": 1, "name": "Старая версия",
                                                               "language": "all"}).status_code, 409)
        newest = self.post(preview_path, {"version": 1})
        self.assertEqual(newest.json()["audience_count"], 1)
        self.assertEqual(newest.json()["criteria"]["language"], "ky")
        self.assertEqual(self.client.get(PREFIX + "/campaigns").json()["items"][0]["status"], "draft")
