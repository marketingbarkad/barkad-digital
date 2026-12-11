from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.test import Client, TestCase

from commerce.models import ApiSession, Order, Picking, StaffProfile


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

    def test_superuser_grants_and_revokes_warehouse_dispatch_with_audit(self):
        employee = get_user_model().objects.create_user('warehouse-employee')
        profile = StaffProfile.objects.create(user=employee, role='warehouse')
        url = f'/office/staff/{employee.pk}/'
        browser = Client()
        browser.force_login(employee)
        colleague = get_user_model().objects.create_user('warehouse-colleague')
        StaffProfile.objects.create(user=colleague, role='warehouse')
        order = Order.objects.create(user=self.registrar, idempotency_key='shift-access', request_hash='synthetic',
                                     total_minor=100, status='confirmed')
        task = Picking.objects.create(order=order)
        assignment = f'{API}/picking-tasks/{order.pk}/assign'
        assignment_data = {'version': task.version, 'assignee_id': colleague.pk}
        self.assertEqual(browser.post(assignment, assignment_data, content_type='application/json').status_code, 403)
        self.assertEqual(browser.get('/office/warehouse/analytics/').status_code, 403)
        self.client.force_login(self.root)
        self.assertContains(self.client.get(url), 'Полномочия старшего смены')
        change = {'action': 'picking_dispatch', 'access': 'grant', 'version': 1, 'reason': 'Назначен старшим'}
        self.assertRedirects(self.client.post(url, change), url)
        self.assertEqual(browser.get('/office/warehouse/analytics/').status_code, 200)
        assigned = browser.post(assignment, assignment_data, content_type='application/json')
        self.assertEqual(assigned.status_code, 200, assigned.content)
        task.refresh_from_db()
        self.assertEqual(task.assignee_id, colleague.pk)
        self.assertEqual(self.client.post(url, change).status_code, 409)
        self.assertRedirects(self.client.post(url, {**change, 'access': 'revoke', 'version': 2,
                                                    'reason': 'Завершение смены'}), url)
        self.assertEqual(browser.get('/office/warehouse/analytics/').status_code, 403)
        attempted = browser.post(assignment, {**assignment_data, 'version': task.version},
                                 content_type='application/json')
        self.assertEqual(attempted.status_code, 403)
        self.assertEqual(list(profile.changes.values_list('action', 'previous', 'current', 'actor_id', 'reason')), [
            ('picking_dispatch', 'not_granted', 'granted', self.root.pk, 'Назначен старшим'),
            ('picking_dispatch', 'granted', 'not_granted', self.root.pk, 'Завершение смены'),
        ])
        history = self.client.get(url)
        self.assertContains(history, 'Полномочия старшего смены изменены', count=2)
        self.assertContains(history, 'Завершение смены')

    def test_warehouse_dispatch_change_respects_role_status_and_group_access(self):
        users = get_user_model().objects
        employee = users.create_user('plain-picker')
        profile = StaffProfile.objects.create(user=employee, role='warehouse')
        url = f'/office/staff/{employee.pk}/'
        inactive = users.create_user('inactive-picker', is_active=False)
        StaffProfile.objects.create(user=inactive, role='warehouse')
        change = {'action': 'picking_dispatch', 'access': 'grant', 'version': 1, 'reason': 'Назначение'}
        self.client.force_login(self.registrar)
        self.assertNotContains(self.client.get(url), 'Полномочия старшего смены')
        self.assertEqual(self.client.post(url, change).status_code, 403)
        self.client.force_login(self.root)
        self.assertEqual(self.client.post(f'/office/staff/{self.manager.pk}/', change).status_code, 404)
        self.assertEqual(self.client.post(f'/office/staff/{inactive.pk}/', change).status_code, 409)
        self.assertEqual(self.client.post(url, {**change, 'reason': ''}).status_code, 400)
        self.assertEqual(self.client.post(url, {**change, 'access': 'admin'}).status_code, 400)
        group = Group.objects.create(name='Складская группа')
        group.permissions.add(Permission.objects.get(content_type__app_label='commerce', codename='dispatch_picking'))
        employee.groups.add(group)
        self.assertContains(self.client.get(url), 'Право действует через группу')
        self.assertEqual(self.client.post(url, {**change, 'access': 'revoke'}).status_code, 409)
        self.assertTrue(get_user_model().objects.get(pk=employee.pk).has_perm('commerce.dispatch_picking'))
        self.assertFalse(profile.changes.exists())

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

    def test_deactivation_blocks_existing_channels_and_opens_the_staff_audit(self):
        password = "Synthetic-Staff-Password42"
        self.manager.set_password(password)
        self.manager.save(update_fields=("password",))
        credentials = {"username": self.manager.username, "password": password}
        browser = Client()
        self.assertTrue(browser.login(**credentials))
        self.assertEqual(browser.get("/office/support/").status_code, 200)
        mobile_sessions = []
        for _ in range(2):
            response = self.post("/auth/login", credentials)
            self.assertEqual(response.status_code, 200, response.content)
            mobile_sessions.append({"HTTP_AUTHORIZATION": f"Bearer {response.json()['token']}"})
        self.assertEqual(self.client.get(API + "/me/contexts", **mobile_sessions[0]).status_code, 200)
        order = Order.objects.create(user=self.registrar, address="Учебный адрес", contact="", total_minor=8500,
                                     payment_method="cash_on_delivery", exchange_status="acknowledged",
                                     idempotency_key="at-12-order", request_hash="test")
        self.client.force_login(self.root)
        url = f"/office/staff/{self.manager.pk}/"
        result = self.client.post("/office/staff/", {
            "action": "deactivate", "employee": self.manager.pk, "version": 1, "reason": "Окончание смены по ТЗ",
        })
        self.assertEqual(result.status_code, 302)
        self.assertEqual(browser.get("/office/support/").status_code, 302)
        self.assertFalse(Client().login(**credentials))
        for headers in mobile_sessions:
            mobile_operation = Client().post(API + f"/orders/{order.pk}/actions",
                                             {"version": 1, "action": "confirm"},
                                             content_type="application/json", **headers)
            self.assertEqual(mobile_operation.status_code, 401)
        self.assertFalse(ApiSession.objects.filter(user=self.manager).exists())
        order.refresh_from_db()
        self.assertEqual(order.status, "accepted")
        self.assertEqual(order.version, 1)
        audit = self.client.get(API + f"/staff/{self.manager.pk}").json()["history"]
        self.assertEqual(len(audit), 1)
        self.assertEqual({key: audit[0][key] for key in ("action", "previous", "current", "actor", "reason")}, {
            "action": "deactivate", "previous": "active", "current": "inactive", "actor": "root",
            "reason": "Окончание смены по ТЗ",
        })
        self.assertRedirects(result, url, fetch_redirect_response=False)
        history = self.client.get(url)
        for label in ("Журнал доступа", "Доступ отключён", "Активен", "Отключён", "root", "Окончание смены по ТЗ"):
            self.assertContains(history, label)
        self.assertContains(self.client.get("/office/staff/"), f'href="{url}"')
        self.client.force_login(self.registrar)
        self.assertContains(self.client.get(url), "Окончание смены по ТЗ")
        ordinary_account = get_user_model().objects.create_user("outsider")
        self.client.force_login(ordinary_account)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertNotContains(self.client.get(url), "Окончание смены по ТЗ", status_code=403)

    def test_registrar_cannot_issue_manager_access_and_others_cannot_invite(self):
        body = {"username":"bad-target","role":"manager","name":"Проверка","reason":"Тест"}
        self.client.force_login(self.registrar)
        self.assertEqual(self.post("/staff/invitations", body).status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.post("/staff/invitations", {**body, "role":"courier"}).status_code, 403)
