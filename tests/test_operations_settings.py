import sqlite3
from contextlib import closing
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command, get_commands
from django.core.management.base import CommandError
from django.test import TestCase

from commerce.models import Company, StaffProfile


API = "/api/v1"


class OperationsSettingsTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.root = users.objects.create_superuser("root", password="test-root-password")
        self.manager = users.objects.create_user("manager")
        self.target = users.objects.create_user("recipient")
        self.third = users.objects.create_user("third")
        for user in (self.manager, self.target, self.third):
            StaffProfile.objects.create(user=user, role="manager")
        model = ContentType.objects.get_for_model(Company)
        permission, _ = Permission.objects.get_or_create(content_type=model, codename="bulk_transfer_company",
                                                          defaults={"name":"Bulk transfer"})
        self.manager.user_permissions.add(permission)
        self.company = Company.objects.create(name="Первый тест", manager=self.manager)
        self.other = Company.objects.create(name="Скрытая компания", manager=self.third)
        self.conflict = Company.objects.create(name="Изменённый объект", manager=self.manager)

    def post(self, path, body, **headers):
        return self.client.post(API + path, body, content_type="application/json", **headers)

    def test_bulk_transfer_preview_mixed_results_and_replay(self):
        self.client.force_login(self.manager)
        selection = [str(row.pk) for row in (self.company, self.other, self.conflict)]
        uri = "/crm/companies/bulk-transfer"
        preview = self.post(uri + "/preview", {"company_ids":selection,"manager_id":self.target.pk})
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertNotIn("Скрытая компания", str(preview.json()))
        self.assertEqual([row["status"] for row in preview.json()["items"]], ["eligible", "not_found", "eligible"])
        Company.objects.filter(pk=self.conflict.pk).update(version=2)
        fields = {"preview":preview.json()["preview"],"reason":"Смена распределения"}
        first = self.post(uri, fields, HTTP_IDEMPOTENCY_KEY="test-bulk")
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual([row["status"] for row in first.json()["items"]], ["applied","not_found","version_conflict"])
        self.assertEqual(first.json(), self.post(uri, fields, HTTP_IDEMPOTENCY_KEY="test-bulk").json())
        self.company.refresh_from_db()
        self.assertEqual(self.company.manager_id, self.target.pk)
        self.assertEqual(self.company.transfers.count(), 1)

    def test_public_settings_change_and_rollback_with_versioned_history(self):
        path = "/site/settings"
        public = self.client.get(API + path)
        self.assertEqual(public.status_code, 200, public.content)
        self.assertEqual(public.json()["display_name"], "Barkad Digital")
        self.client.force_login(self.manager)
        payload = {"version":1,"changes":{"display_name":"Barkad Test","support_email":"demo@example.test"},
                   "reason":"Временно для теста"}
        self.assertEqual(self.post("/office/settings", payload).status_code, 403)
        self.client.force_login(self.root)
        invalid = self.post("/office/settings", {**payload, "changes":{"secret_key":"no"}})
        self.assertEqual(invalid.status_code, 400)
        changed = self.post("/office/settings", payload)
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assertEqual(self.post("/office/settings", payload).status_code, 409)
        self.assertContains(self.client.get("/"), "demo@example.test")
        rolled = self.post("/office/settings/restore", {"version":2,"target_version":1,"reason":"Вернуть baseline"})
        self.assertEqual(rolled.status_code, 200, rolled.content)
        self.assertEqual(rolled.json()["version"], 3)
        self.assertEqual(self.client.get(API + path).json()["display_name"], "Barkad Digital")
        history = self.client.get(API + "/office/settings/history").json()["items"]
        self.assertEqual([row["action"] for row in history], ["restore","change"])

    def test_backup_verifies_a_restored_copy_and_never_overwrites(self):
        self.assertIn("verify_sqlite_backup", get_commands())
        with TemporaryDirectory() as directory:
            source = Path(directory) / "demo.sqlite3"
            target = Path(directory) / "snapshot.sqlite3"
            with closing(sqlite3.connect(source)) as db, db:
                db.execute("CREATE TABLE demo (id INTEGER PRIMARY KEY, name TEXT)")
                db.execute("INSERT INTO demo (name) VALUES ('Barkad')")
            output = StringIO()
            call_command("verify_sqlite_backup", str(source), str(target), stdout=output)
            self.assertIn("verified", output.getvalue())
            with closing(sqlite3.connect(target)) as db:
                self.assertEqual(db.execute("SELECT name FROM demo").fetchone(), ("Barkad",))
            with self.assertRaises(CommandError):
                call_command("verify_sqlite_backup", str(source), str(target), stdout=output)
