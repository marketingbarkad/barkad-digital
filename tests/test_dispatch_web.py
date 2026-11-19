from django.contrib.auth import get_user_model
from django.test import TestCase

from commerce.models import StaffProfile


class DispatchWebTests(TestCase):
    def test_routes_and_supervised_picking_have_role_scoped_workspaces(self):
        for role, open_url, label in [("logist", "/office/delivery-plans/", "Маршруты"),
                                      ("warehouse", "/office/picking/", "Комплектация"),
                                      ("quality", "/office/picking/", "Проверка качества")]:
            user = get_user_model().objects.create_user(role)
            StaffProfile.objects.create(user=user, role=role)
            self.client.force_login(user)
            self.assertContains(self.client.get(open_url), label)
            other_url = "/office/picking/" if role == "logist" else "/office/delivery-plans/"
            self.assertEqual(self.client.get(other_url).status_code, 403)
