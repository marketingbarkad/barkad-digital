from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse


@override_settings(BARKAD_DEMO=True)
class DemoRoleTests(TestCase):
    def seed(self):
        with patch.dict("os.environ", {"BARKAD_DEMO_PASSWORD": "role-test-only-124"}):
            call_command("seed_demo", stdout=StringIO())

    def test_demo_seeds_distinct_accounts_for_web_workplaces(self):
        self.seed()
        for name, landing, forbidden in (
            ("demo-admin", "staff_office", "finance_documents"),
            ("demo-director", "office", "staff_office"),
            ("demo-quality", "picking_office", "finance_documents"),
            ("demo-finance", "finance_receivables", "staff_office"),
            ("demo-marketing", "marketing_office", "finance_documents"),
            ("demo-editor", "content_office", "staff_office"),
        ):
            with self.subTest(name=name):
                self.client.logout()
                account = get_user_model().objects.filter(username=name).first()
                self.assertIsNotNone(account)
                self.assertFalse(account.is_superuser)
                response = self.client.post(reverse("office_login"), {
                    "username": name, "password": "role-test-only-124",
                })
                self.assertRedirects(response, reverse(landing))
                self.assertEqual(self.client.get(reverse(forbidden)).status_code, 403)
                self.assertFalse(account.has_perm("commerce.manage_nikita"))
                self.assertFalse(account.has_perm("commerce.launch_campaign"))

    def test_reseeding_does_not_change_existing_password_or_restore_revoked_access(self):
        self.seed()
        account = get_user_model().objects.get(username="demo-editor")
        account.set_password("independent-local-password")
        account.save(update_fields=("password",))
        account.user_permissions.clear()
        self.seed()
        account.refresh_from_db()
        self.assertTrue(account.check_password("independent-local-password"))
        self.assertFalse(account.user_permissions.exists())
