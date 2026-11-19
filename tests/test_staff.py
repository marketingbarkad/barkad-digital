from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from commerce.models import ApiSession, StaffProfile


API = "/api/v1"


class StaffTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.root = users.objects.create_superuser("root", password="Root-test-password")
        self.manager = users.objects.create_user("manager")
        self.registrar = users.objects.create_user("registrar")
        StaffProfile.objects.create(user=self.manager, role="manager")
        kind = ContentType.objects.get_for_model(StaffProfile)
        permission, _ = Permission.objects.get_or_create(content_type=kind, codename="manage_staffprofile",
                                                          defaults={"name":"Manage staff"})
        self.registrar.user_permissions.add(permission)

    def post(self, path, body, **headers):
        return self.client.post(API + path, body, content_type="application/json", **headers)

    def test_invitation_one_time_setup_and_deactivation_revoke_sessions(self):
        self.client.force_login(self.root)
        body = {"username":"new-expediter","name":"Сотрудник","role":"expediter","reason":"Старт смены"}
        response = self.post("/staff/invitations", body)
        self.assertEqual(response.status_code, 201, response.content)
        payload = response.json()
        employee = get_user_model().objects.get(username=body["username"])
        self.assertFalse(employee.is_active)
        self.assertFalse(employee.has_usable_password())
        self.assertNotContains(self.client.get(API + "/staff"), payload["activation_code"])
        self.client.logout()
        activate = {"code":payload["activation_code"],"password":"Strong-sample-Password42"}
        self.assertEqual(self.post("/staff/activate", activate).status_code, 200)
        self.assertEqual(self.post("/staff/activate", activate).status_code, 409)
        logged = self.post("/auth/login", {"username":body["username"],"password":activate["password"]})
        self.assertEqual(logged.status_code, 200, logged.content)
        token = logged.json()["token"]
        self.assertEqual(logged.json()["role"], "expediter")
        self.client.force_login(self.root)
        response = self.post(f"/staff/{employee.pk}/deactivate", {"version":2,"reason":"Окончание работы"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["status"], "inactive")
        self.assertFalse(ApiSession.objects.filter(user=employee).exists())
        self.assertEqual(self.client.get(API + "/me/contexts", HTTP_AUTHORIZATION="Bearer " + token).status_code, 401)
        history = self.client.get(API + f"/staff/{employee.pk}").json()["history"]
        self.assertEqual([event["action"] for event in history], ["invite", "activate", "deactivate"])

    def test_registrar_cannot_issue_manager_access_and_others_cannot_invite(self):
        body = {"username":"bad-target","role":"manager","name":"Проверка","reason":"Тест"}
        self.client.force_login(self.registrar)
        self.assertEqual(self.post("/staff/invitations", body).status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.post("/staff/invitations", {**body, "role":"courier"}).status_code, 403)
