"""CRUD, permissions, validation, workflow, lists and documentation."""
import io

from django.test import override_settings
from PIL import Image

from audit.models import AuditLog
from reports.models import Category, Report, Tag
from workorders.models import WorkOrder

from .base import ApiTestBase

REPORTS, TAGS, CATEGORIES, ORDERS = "/api/v1/reports/", "/api/v1/tags/", "/api/v1/categories/", "/api/v1/workorders/"


def picture():
    file = io.BytesIO()
    Image.new("RGB", (4, 4)).save(file, "PNG")
    file.seek(0)
    file.name = "photo.png"
    return file


class ReportCrudTests(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.url = f"{REPORTS}{self.report.pk}/"

    def test_create_ignores_protected_fields(self):
        self.as_user(self.bosco)
        response = self.client.post(REPORTS, self.report_data(submitted_by=self.aline.pk, status="resolved", rejection_reason="x"))
        self.assertEqual(response.status_code, 201)
        report = Report.objects.get(pk=response.data["id"])
        self.assertEqual((report.submitted_by, report.status, report.rejection_reason), (self.bosco, "submitted", ""))
        self.assertEqual(report.history.count(), 1)
        self.assertTrue(AuditLog.objects.filter(action="report_submitted", entity_id=report.pk).exists())

    def test_create_with_a_photo(self):
        self.as_user(self.aline)
        response = self.client.post(REPORTS, self.report_data(photo=picture()), format="multipart")
        self.assertEqual(response.status_code, 201)
        self.assertIn("/media/reports/", response.data["photo"])

    def test_owner_reads_updates_and_withdraws(self):
        self.as_user(self.aline)
        self.assertEqual(self.client.get(self.url).data["category_name"], "Road")
        self.assertEqual(self.client.patch(self.url, {"severity": "critical"}).data["severity"], "critical")
        self.assertEqual(self.client.put(self.url, self.report_data(description="Replaced")).data["description"], "Replaced")
        self.assertEqual(self.client.put(self.url, {"description": "Incomplete"}).status_code, 400)
        self.assertEqual(self.client.delete(self.url).status_code, 204)
        self.assertEqual(self.client.get(self.url).data["status"], "withdrawn")

    def test_no_changes_once_the_review_started(self):
        Report.objects.filter(pk=self.report.pk).update(status="under_review")
        self.as_user(self.aline)
        for response in (self.client.patch(self.url, {"severity": "minor"}), self.client.delete(self.url), self.client.delete(f"{self.url}tags/")):
            self.assertEqual(response.status_code, 403)
            self.assertIn("already being handled", response.data["detail"])

    def test_sign_in_is_required(self):
        self.assertEqual(self.client.get(REPORTS).status_code, 401)
        self.assertEqual(self.client.post(REPORTS, self.report_data()).status_code, 401)

    def test_other_citizens_do_not_see_it(self):
        self.as_user(self.bosco)
        self.assertEqual(self.client.get(REPORTS).data["count"], 0)
        for method in (self.client.get, self.client.patch, self.client.delete):
            self.assertEqual(method(self.url).status_code, 404)

    def test_staff_read_but_do_not_edit(self):
        for user in (self.engineer, self.pac, self.minister, self.admin):
            self.as_user(user)
            self.assertEqual(self.client.get(self.url).status_code, 200)
            self.assertEqual(self.client.patch(self.url, {"description": "Hacked"}).status_code, 403)
            self.assertEqual(self.client.delete(self.url).status_code, 403)
            self.assertEqual(self.client.post(REPORTS, self.report_data()).status_code, 403)

    def test_engineer_sees_only_the_own_district(self):
        elsewhere = self.new_report(self.aline, district=self.huye)
        self.as_user(self.engineer)
        self.assertEqual(self.client.get(REPORTS).data["count"], 1)
        self.assertEqual(self.client.post(f"{REPORTS}{elsewhere.pk}/decision/", {"action": "review"}).status_code, 404)

    def test_validation_messages(self):
        self.as_user(self.aline)
        self.assertEqual(set(self.client.post(REPORTS, {}).data), {"category", "district", "severity", "description"})
        cases = {
            "category": 9999, "sector": self.tumba.pk, "severity": "huge", "description": "x" * 501,
            "latitude": 91, "tags": ["nope"], "photo": io.BytesIO(b"not an image"),
        }
        for field, value in cases.items():
            extra = {"longitude": 30} if field == "latitude" else {}
            response = self.client.post(REPORTS, self.report_data(**{field: value}, **extra), format="multipart")
            self.assertEqual((response.status_code, set(response.data)), (400, {field}), field)
        self.assertEqual(self.client.post(REPORTS, self.report_data(latitude=-1.9)).status_code, 400)
        self.assertEqual(Report.objects.count(), 1)


class WorkflowTests(ApiTestBase):
    def decide(self, user, **data):
        self.as_user(user)
        return self.client.post(f"{REPORTS}{self.report.pk}/decision/", data)

    def test_from_review_to_verified_repair(self):
        self.assertEqual(self.decide(self.engineer, action="review").data["status"], "under_review")
        self.assertEqual(self.decide(self.engineer, action="assign").status_code, 400)  # no company
        self.assertEqual(self.decide(self.engineer, action="assign", company=self.company.pk).data["status"], "assigned")
        order = f"{ORDERS}{WorkOrder.objects.get().pk}/"
        self.assertEqual(self.client.patch(order, {"status": "completed"}).status_code, 403)  # engineers only read
        self.as_user(self.admin)
        updated = self.client.patch(order, {"status": "completed", "evidence_photo": picture()}, format="multipart")
        self.assertEqual((updated.status_code, len(updated.data["evidence"])), (200, 1))
        self.assertIsNotNone(updated.data["completed_at"])
        self.assertEqual(self.decide(self.engineer, action="resolve").data["status"], "resolved")
        self.as_user(self.admin)
        self.assertEqual(self.client.patch(order, {"status": "started"}).status_code, 400)  # closed
        self.as_user(self.aline)
        history = self.client.get(f"{REPORTS}{self.report.pk}/history/").data
        self.assertEqual([row["to_status"] for row in history], ["under_review", "assigned", "in_progress", "resolved"])

    def test_wrong_people_and_wrong_steps(self):
        self.assertEqual(self.decide(self.aline, action="review").status_code, 403)
        self.assertEqual(self.decide(self.pac, action="review").status_code, 403)
        self.assertEqual(self.decide(self.engineer, action="resolve").status_code, 400)
        self.assertEqual(set(self.decide(self.engineer, action="reject").data), {"note"})
        self.assertEqual(self.decide(self.engineer, action="reject", note="Duplicate").data["rejection_reason"], "Duplicate")

    def test_unapproved_company_cannot_be_assigned(self):
        self.decide(self.engineer, action="review")
        self.company.approved = False
        self.company.save()
        self.assertEqual(set(self.decide(self.engineer, action="assign", company=self.company.pk).data), {"company"})

    def test_who_reads_companies_and_orders(self):
        for user, companies, orders in ((self.aline, 403, 403), (self.engineer, 200, 200), (self.pac, 403, 200), (self.admin, 200, 200)):
            self.as_user(user)
            self.assertEqual((self.client.get("/api/v1/companies/").status_code, self.client.get(ORDERS).status_code), (companies, orders), user)
        self.assertEqual(self.client.post(ORDERS, {}).status_code, 405)


class StaffOnlyTests(ApiTestBase):
    def test_anyone_reads_reference_data(self):
        for name in ("tags", "categories", "districts", "sectors"):
            self.assertEqual(self.client.get(f"/api/v1/{name}/").status_code, 200, name)

    def test_only_administrators_write_tags_and_categories(self):
        for url in (TAGS, CATEGORIES):
            self.client.credentials()
            self.assertEqual(self.client.post(url, {"name": "New"}).status_code, 401)
            for user in (self.aline, self.engineer, self.pac, self.minister):
                self.as_user(user)
                self.assertEqual(self.client.post(url, {"name": "New"}).status_code, 403)

    def test_administrator_crud(self):
        self.as_user(self.admin)
        created = self.client.post(TAGS, {"name": "Power cut"})
        self.assertEqual((created.status_code, created.data["report_count"]), (201, 0))
        url = f"{TAGS}{created.data['id']}/"
        self.assertEqual(self.client.put(url, {"name": "No power"}).data["name"], "No power")
        self.assertEqual(self.client.patch(url, {"name": "NO POWER"}).status_code, 200)
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(Tag.objects.count(), 2)
        self.assertEqual(AuditLog.objects.filter(entity_type="tag", actor=self.admin).count(), 4)

    def test_duplicates_are_refused_whatever_the_case(self):
        self.as_user(self.admin)
        self.assertEqual(set(self.client.post(TAGS, {"name": "FLOODING"}).data), {"name"})
        self.assertEqual(self.client.post(CATEGORIES, {"name": "road"}).status_code, 400)

    def test_category_in_use_is_kept(self):
        self.as_user(self.admin)
        self.assertEqual(self.client.delete(f"{CATEGORIES}{self.road.pk}/").status_code, 409)
        self.assertEqual(self.client.delete(f"{CATEGORIES}{self.bridge.pk}/").status_code, 204)
        self.assertTrue(Category.objects.filter(pk=self.road.pk).exists())

    def test_users_are_for_administrators(self):
        for user, code in ((self.aline, 403), (self.engineer, 403), (self.minister, 403), (self.admin, 200)):
            self.as_user(user)
            self.assertEqual(self.client.get("/api/v1/users/").status_code, code)
        self.assertEqual(self.client.get("/api/v1/users/?role=citizen").data["count"], 2)
        self.assertEqual(self.client.post("/api/v1/users/", {}).status_code, 405)


class VersionTests(ApiTestBase):
    def get(self, version, user):
        self.as_user(user)
        return self.client.get(f"/api/{version}/reports/{self.report.pk}/")

    def test_versions_differ_only_in_the_person(self):
        v1, v2 = self.get("v1", self.aline).data, self.get("v2", self.aline).data
        self.assertEqual(v1.pop("submitted_by"), "Aline Uwase")
        self.assertEqual(v2.pop("submitted_by"), {"id": self.aline.pk, "full_name": "Aline Uwase"})
        self.assertEqual(v1, v2)

    def test_v1_format_is_frozen(self):
        self.assertEqual(list(self.get("v1", self.aline).data), [
            "id", "submitted_by", "category", "category_name", "district", "district_name", "sector", "sector_name", "latitude",
            "longitude", "severity", "description", "photo", "tags", "status", "rejection_reason", "created_at", "updated_at"])

    def test_reporter_stays_anonymous_to_staff(self):
        for user in (self.engineer, self.pac, self.minister):
            self.assertEqual(self.get("v1", user).data["submitted_by"], "Community member")
            self.assertEqual(self.get("v2", user).data["submitted_by"], {"id": None, "full_name": "Community member"})
        self.assertEqual(self.get("v2", self.admin).data["submitted_by"]["id"], self.aline.pk)

    def test_v2_uses_the_same_security(self):
        self.assertEqual(self.client.post("/api/v2/reports/", self.report_data()).status_code, 401)
        self.assertEqual(self.get("v2", self.bosco).status_code, 404)
        created = self.client.post("/api/v2/reports/", self.report_data(submitted_by=self.aline.pk))
        self.assertEqual(created.data["submitted_by"], {"id": self.bosco.pk, "full_name": "Bosco Mugabo"})
        profile = self.client.post("/api/v2/profiles/", {"bio": "Hi"})
        self.assertEqual(profile.data["user"]["id"], self.bosco.pk)

    def test_unknown_version(self):
        self.assertEqual(self.client.get("/api/v3/tags/").status_code, 404)


class ListTests(ApiTestBase):
    def test_pages_of_10(self):
        for _ in range(11):
            self.new_report(self.aline)
        self.as_user(self.aline)
        first = self.client.get(REPORTS).data
        self.assertEqual((first["count"], len(first["results"]), first["previous"]), (12, 10, None))
        self.assertIn("page=2", first["next"])
        self.assertEqual(len(self.client.get(f"{REPORTS}?page=2").data["results"]), 2)
        self.assertEqual(len(self.client.get(f"{REPORTS}?page_size=12").data["results"]), 12)
        self.assertEqual(self.client.get(f"{REPORTS}?page=99").status_code, 404)

    def test_filters_search_and_ordering(self):
        other = self.new_report(self.aline, category=self.bridge, district=self.huye, severity="critical", status="resolved", description="Cracked beam")
        other.tags.add(self.flooding)
        self.as_user(self.aline)
        for query in (f"category={self.bridge.pk}", f"district={self.huye.pk}", "severity=critical", "status=resolved", "tag=Flooding", "search=beam", "search=bridge"):
            data = self.client.get(f"{REPORTS}?{query}").data
            self.assertEqual([row["id"] for row in data["results"]], [other.pk], query)
        ids = [row["id"] for row in self.client.get(f"{REPORTS}?ordering=created_at").data["results"]]
        self.assertEqual(ids, [self.report.pk, other.pk])

    def test_bad_filter_values_are_reported(self):
        self.as_user(self.aline)
        self.assertEqual(self.client.get(f"{REPORTS}?status=lost").status_code, 400)
        self.assertEqual(self.client.get("/api/v1/sectors/?district=abc").status_code, 400)

    def test_number_of_queries_does_not_grow_with_the_list(self):
        self.as_user(self.admin)
        for _ in range(9):
            self.new_report(self.aline, sector=self.remera).tags.add(self.flooding)
        with self.assertNumQueries(4):  # the user, the count, the reports, their tags
            self.client.get(REPORTS)
        with self.assertNumQueries(3):  # the user, the count, the accounts with their profiles
            self.client.get("/api/v1/users/")


class PlatformTests(ApiTestBase):
    def test_anonymous_limit(self):
        codes = [self.client.get("/api/v1/tags/").status_code for _ in range(61)]
        self.assertEqual(codes, [200] * 60 + [429])

    def test_documentation(self):
        page = self.client.get("/api/docs/")
        self.assertContains(page, "swagger-ui")
        self.assertNotContains(page, "cdn.")  # the security policy only allows local scripts
        self.assertContains(self.client.get("/api/docs/?script="), "SwaggerUIStandalonePreset")
        for url, version in (("/api/schema/", "v1"), ("/api/schema/v2/", "v2")):
            schema = self.client.get(url, HTTP_ACCEPT="application/json").json()
            self.assertIn(f"/api/{version}/reports/", schema["paths"])
            self.assertEqual(schema["components"]["securitySchemes"]["jwtAuth"]["scheme"], "bearer")
            self.assertIn({}, schema["paths"][f"/api/{version}/tags/"]["get"]["security"])
            self.assertIn("401", schema["paths"][f"/api/{version}/reports/"]["post"]["responses"])

    @override_settings(DEBUG=False)
    def test_unknown_address_answers_in_json(self):
        response = self.client.get("/api/v1/nothing/")
        self.assertEqual((response.status_code, response.json()), (404, {"detail": "Not found."}))
        self.assertIn("text/html", self.client.get("/nothing/")["Content-Type"])
