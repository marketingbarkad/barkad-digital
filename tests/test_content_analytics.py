from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from commerce.models import ContentPage, ContentRevision, StaffProfile


class ContentAnalyticsTests(TestCase):
    url = "/office/content/analytics/"
    now = datetime(2026, 12, 14, 6, tzinfo=timezone.utc)

    def setUp(self):
        users = get_user_model().objects
        self.editor = users.create_user("content-editor")
        self.publisher = users.create_user("content-publisher")
        for user, permission in [(self.editor, "change_contentpage"), (self.publisher, "publish_contentpage")]:
            user.user_permissions.add(Permission.objects.get(content_type__app_label="commerce", codename=permission))
        self.director = users.create_user("content-director")
        StaffProfile.objects.create(user=self.director, role=StaffProfile.Role.DIRECTOR)
        self.buyer = users.create_user("content-buyer")

    def page(self, slug, language="ru", kind="page"):
        return ContentPage.objects.create(slug=slug, language=language, kind=kind, title=slug, body="Private draft")

    def release(self, page, version=2, action="publish", starts=None, ends=None, web=True, mobile=False):
        ContentRevision.objects.create(
            page=page, actor=self.publisher, version=version, action=action, title=page.title, body=page.body,
            starts_at=starts or self.now - timedelta(days=1), ends_at=ends, website=web, mobile=mobile,
        )

    def test_report_and_menu_follow_content_permissions(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.buyer)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        for user in (self.editor, self.publisher, self.director):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(self.url)
                self.assertContains(response, "Статистика контента")
                self.assertContains(response, f'href="{self.url}" aria-current="page"')
                self.assertIn("no-store", response.headers["Cache-Control"])

    def test_counts_follow_actual_publication_state_for_each_language_and_channel(self):
        active = self.page("live")
        self.release(active, mobile=True)
        self.release(active, version=3, starts=self.now + timedelta(seconds=1), web=False, mobile=True)
        self.release(self.page("ended"), ends=self.now)
        withdrawn = self.page("removed")
        self.release(withdrawn)
        self.release(withdrawn, version=3, action="withdraw", starts=self.now, web=False)
        self.release(self.page("future"), starts=self.now + timedelta(days=1))
        self.page("unpublished")
        self.release(self.page("partner", "ky", "b2b_offer"), web=False, mobile=True)
        self.client.force_login(self.editor)
        with patch("commerce.content.timezone.now", return_value=self.now):
            response = self.client.get(self.url)
        self.assertContains(response, "Акция для партнёров")
        self.assertNotContains(response, "Private draft")
        self.assertNotContains(response, self.publisher.username)
        rows = {(row["language"], row["kind"]): row for row in response.context["rows"]}
        self.assertEqual((rows["ru", "page"]["total"], rows["ru", "page"]["web"], rows["ru", "page"]["mobile"]), (5, 1, 1))
        self.assertEqual((rows["ky", "b2b_offer"]["total"], rows["ky", "b2b_offer"]["web"], rows["ky", "b2b_offer"]["mobile"]), (1, 0, 1))
