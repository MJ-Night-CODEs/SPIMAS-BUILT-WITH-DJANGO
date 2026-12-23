from django.conf import settings
from django.core.cache import cache
from django.test import override_settings
from django.core.files.base import File
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import User
from api.stepup import STAFF_ROLES, issue, plain_data
from geography.models import District, Sector
from reports.models import Category, Report, Tag
from workorders.models import Company

PASSWORD = "Very-Strong-Test-Password-89"


class ConfirmingClient(APIClient):
    """Confirms every staff change first, like an app does. core/test_acceptance.py tests what happens without it."""
    staff = None

    def _confirmed(self, method, path, data, extra):
        if self.staff:
            plain = plain_data({key: File(value) if hasattr(value, 'read') else value for key, value in (data or {}).items()})
            extra["HTTP_X_STEP_UP"] = issue(self.staff, method, path, plain, "127.0.0.1")[1]
        return extra

    def post(self, path, data=None, *args, **extra):
        return super().post(path, data, *args, **self._confirmed("POST", path, data, extra))

    def put(self, path, data=None, *args, **extra):
        return super().put(path, data, *args, **self._confirmed("PUT", path, data, extra))

    def patch(self, path, data=None, *args, **extra):
        return super().patch(path, data, *args, **self._confirmed("PATCH", path, data, extra))

    def delete(self, path, data=None, *args, **extra):
        return super().delete(path, data, *args, **self._confirmed("DELETE", path, data, extra))


@override_settings(STAFF_EMAIL_DOMAINS=["gov.rw"], STORAGES={**settings.STORAGES, "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"}})
class ApiTestBase(APITestCase):
    client_class = ConfirmingClient

    @classmethod
    def setUpTestData(cls):
        cls.gasabo = District.objects.create(name="Gasabo", province="Kigali City")
        cls.huye = District.objects.create(name="Huye", province="Southern Province")
        cls.remera = Sector.objects.create(name="Remera", district=cls.gasabo)
        cls.tumba = Sector.objects.create(name="Tumba", district=cls.huye)
        cls.road, cls.bridge = Category.objects.create(name="Road"), Category.objects.create(name="Bridge")
        cls.flooding, cls.traffic = Tag.objects.create(name="Flooding"), Tag.objects.create(name="Blocks traffic")
        cls.aline = cls.citizen("Aline Uwase", "+250788000001")
        cls.bosco = cls.citizen("Bosco Mugabo", "+250788000002")
        cls.engineer = cls.staff("Eric Engineer", "engineer", district=cls.gasabo)
        cls.pac = cls.staff("Paula Pac", "pac")
        cls.minister = cls.staff("Mia Minister", "minister")
        cls.admin = User.objects.create_superuser("Ada Admin", PASSWORD, email="admin@gov.rw")
        owner = User.objects.create_user("Owner", User.Role.COMPANY, PASSWORD, email="owner@build.rw", is_verified=True, is_approved=True)
        cls.company = Company.objects.create(user=owner, name="Build Ltd", registration_number="R1", contact_person="Owner", phone="0788000000", district=cls.gasabo, approved=True)
        cls.report = cls.new_report(cls.aline)

    @staticmethod
    def citizen(name, phone):
        return User.objects.create_user(name, User.Role.CITIZEN, PASSWORD, phone_number=phone, is_verified=True, is_approved=True)

    @staticmethod
    def staff(name, role, **extra):
        return User.objects.create_user(name, role, PASSWORD, email=f"{role}@gov.rw", is_verified=True, is_approved=True, **extra)

    @classmethod
    def new_report(cls, user, **extra):
        return Report.objects.create(**{"submitted_by": user, "category": cls.road, "district": cls.gasabo, "severity": "minor", "description": "Pothole", **extra})

    def setUp(self):
        cache.clear()  # reset the rate-limit counters

    def as_user(self, user):
        """Send this person's access token with every request. test_tokens.py covers the sign-in itself."""
        self.client.staff = user if user.role in STAFF_ROLES else None
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")

    def report_data(self, **extra):
        return {"category": self.road.pk, "district": self.gasabo.pk, "severity": "critical", "description": "Bridge is broken", **extra}
