"""One-to-one, one-to-many and many-to-many, in the database and through the API."""
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import Profile
from reports.models import Report, Tag

from .base import ApiTestBase

PROFILES = "/api/v1/profiles/"


class ProfileTests(ApiTestBase):
    def create(self, user, **data):
        return Profile.objects.create(user=user, **data)

    def test_database_allows_one_profile_per_user(self):
        profile = self.create(self.aline, location="Karongi")
        self.assertEqual(self.aline.profile, profile)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create(self.aline)

    def test_create_takes_the_owner_from_the_token(self):
        self.as_user(self.bosco)
        response = self.client.post(PROFILES, {"bio": "Teacher", "location": "Huye", "birth_date": "1999-05-01", "user": self.aline.pk})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["user"], "Bosco Mugabo")
        self.assertEqual(Profile.objects.get().user, self.bosco)

    def test_second_profile_is_refused(self):
        self.create(self.aline)
        self.as_user(self.aline)
        self.assertEqual(self.client.post(PROFILES, {"bio": "Again"}).status_code, 400)
        self.assertEqual(Profile.objects.count(), 1)

    def test_put_patch_and_delete_own_profile(self):
        url = f"{PROFILES}{self.create(self.aline, bio='Old').pk}/"
        self.as_user(self.aline)
        self.assertEqual(self.client.patch(url, {"location": "Musanze"}).data["bio"], "Old")
        self.assertEqual(self.client.put(url, {"bio": "New", "location": "Rubavu"}).data["location"], "Rubavu")
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.aline.refresh_from_db()  # the account stays

    def test_other_people_cannot_see_or_change_it(self):
        url = f"{PROFILES}{self.create(self.aline, bio='Private').pk}/"
        for user in (self.bosco, self.engineer, self.minister):
            self.as_user(user)
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.patch(url, {"bio": "Hacked"}).status_code, 404)
            self.assertEqual(self.client.delete(url).status_code, 404)
            self.assertEqual(self.client.get(PROFILES).data["count"], 0)
        self.assertEqual(Profile.objects.get().bio, "Private")

    def test_administrator_manages_profiles(self):
        url = f"{PROFILES}{self.create(self.aline).pk}/"
        self.as_user(self.admin)
        self.assertEqual(self.client.patch(url, {"bio": "Checked"}).status_code, 200)
        self.assertEqual(Profile.objects.get().user, self.aline)

    def test_validation(self):
        self.as_user(self.aline)
        response = self.client.post(PROFILES, {"birth_date": timezone.localdate() + timedelta(days=1), "location": "x" * 101})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.data), {"birth_date", "location"})

    def test_me_nests_the_profile_and_hides_secrets(self):
        self.as_user(self.aline)
        self.assertIsNone(self.client.get("/api/v1/me/").data["profile"])
        self.create(self.aline, location="Karongi")
        data = self.client.get("/api/v1/me/").data
        self.assertEqual(data["profile"]["location"], "Karongi")
        self.assertFalse({"password", "mfa_secret", "national_id", "last_totp_step"} & set(data))

    def test_deleting_a_user_deletes_the_profile(self):
        self.create(self.bosco)
        self.bosco.delete()
        self.assertEqual(Profile.objects.count(), 0)


class OneToManyTests(ApiTestBase):
    def test_one_user_has_many_reports_newest_first(self):
        second = self.new_report(self.aline)
        self.assertEqual(list(self.aline.reports.all()), [second, self.report])
        self.assertEqual(Report.objects.filter(submitted_by__full_name="Aline Uwase").count(), 2)

    def test_one_district_has_many_sectors(self):
        data = self.client.get(f"/api/v1/sectors/?district={self.gasabo.pk}").data
        self.assertEqual([row["name"] for row in data["results"]], ["Remera"])


class ManyToManyTests(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.url = f"/api/v1/reports/{self.report.pk}/tags/"
        self.as_user(self.aline)

    def test_both_sides_in_the_database(self):
        other = self.new_report(self.bosco)
        self.report.tags.add(self.flooding, self.traffic)
        other.tags.add(self.flooding)
        self.assertEqual(self.report.tags.count(), 2)
        self.assertEqual(set(self.flooding.reports.all()), {self.report, other})
        self.flooding.delete()
        self.assertEqual(self.report.tags.count(), 1)
        self.assertEqual(Report.objects.count(), 2)

    def test_add_set_remove_clear_and_count(self):
        self.assertEqual(self.client.post(self.url, {"tags": ["Flooding"]}).data, {"count": 1, "tags": ["Flooding"]})
        self.assertEqual(self.client.post(self.url, {"tags": ["Flooding", "Blocks traffic"]}).data["count"], 2)
        self.assertEqual(self.client.delete(f"{self.url}{self.flooding.pk}/").data, {"count": 1, "tags": ["Blocks traffic"]})
        self.assertEqual(self.client.put(self.url, {"tags": ["Flooding"]}).data["tags"], ["Flooding"])
        self.assertEqual(self.client.get(self.url).data["count"], 1)
        self.assertEqual(self.client.delete(self.url).data["count"], 0)
        self.assertEqual(Tag.objects.count(), 2)  # only the links are gone

    def test_unknown_tags(self):
        self.assertEqual(self.client.post(self.url, {"tags": ["nope"]}).status_code, 400)
        self.assertEqual(self.client.delete(f"{self.url}{self.flooding.pk}/").status_code, 404)

    def test_only_the_reporter_changes_the_links(self):
        for user, code in ((self.bosco, 404), (self.engineer, 403), (self.pac, 403), (self.admin, 403)):
            self.as_user(user)
            self.assertEqual(self.client.put(self.url, {"tags": []}).status_code, code)

    def test_write_and_read_tags_with_a_report(self):
        created = self.client.post("/api/v1/reports/", self.report_data(tags=["Flooding", "Blocks traffic"]), format="json")
        self.assertEqual(created.status_code, 201)
        self.assertEqual(sorted(created.data["tags"]), ["Blocks traffic", "Flooding"])
        url = f"/api/v1/reports/{created.data['id']}/"
        self.assertEqual(len(self.client.patch(url, {"description": "Still broken"}, format="json").data["tags"]), 2)
        self.assertEqual(self.client.patch(url, {"tags": []}, format="json").data["tags"], [])

    def test_tag_list_counts_its_reports(self):
        self.report.tags.add(self.flooding)
        rows = {row["name"]: row["report_count"] for row in self.client.get("/api/v1/tags/").data["results"]}
        self.assertEqual(rows, {"Blocks traffic": 0, "Flooding": 1})
