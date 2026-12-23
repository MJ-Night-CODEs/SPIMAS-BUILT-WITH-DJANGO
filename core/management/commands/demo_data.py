"""Add or remove sample data for a local demonstration. Every person, company and report here is invented."""
import sys
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import User
from accounts.sms import is_demo_mode
from accounts.staff_security import end_access
from audit.models import AuditLog
from budgets.models import Budget, Expenditure
from core.apps import PRODUCTION_MARK
from geography.models import District, Sector
from reports.models import Category, Report, ReportHistory
from workorders.models import Company, WorkOrder

PASSWORD = "Spimas-Demo-2026"  # Shared by all sample accounts, which only demo mode can create.
ADDED, REMOVED = "demo_data_added", "demo_data_removed"
CONFIRMATION = "remove demo data"
LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1"}
DELETE_ORDER = (Expenditure, Budget, WorkOrder, Report, Company, User)  # Rows that point to others go first.

# sector: (district, latitude, longitude)
PLACES = {
    "Kimironko": ("Gasabo", -1.9497, 30.1262), "Remera": ("Gasabo", -1.9577, 30.1089),
    "Gisozi": ("Gasabo", -1.9216, 30.0636), "Kacyiru": ("Gasabo", -1.9376, 30.0794),
    "Nyarugenge": ("Nyarugenge", -1.9490, 30.0588), "Nyamirambo": ("Nyarugenge", -1.9787, 30.0430),
    "Kicukiro": ("Kicukiro", -1.9707, 30.1034), "Kanombe": ("Kicukiro", -1.9687, 30.1650),
    "Gatenga": ("Kicukiro", -1.9897, 30.0890), "Muhoza": ("Musanze", -1.4997, 29.6347),
    "Gisenyi": ("Rubavu", -1.6950, 29.2630), "Ngoma": ("Huye", -2.5967, 29.7394), "Tumba": ("Huye", -2.6145, 29.7470),
    "Nyamabuye": ("Muhanga", -2.0833, 29.7550), "Kigabiro": ("Rwamagana", -1.9487, 30.4347),
    "Nyagatare": ("Nyagatare", -1.2978, 30.3256), "Nyamata": ("Bugesera", -2.1450, 30.0950),
    "Bwishyura": ("Karongi", -2.0640, 29.3560), "Kamembe": ("Rusizi", -2.4846, 28.9075),
}
ENGINEERS = {
    "Gasabo": "Diane Ingabire", "Nyarugenge": "Eric Habimana", "Kicukiro": "Claudine Mukamana", "Musanze": "Patrick Nsengimana",
    "Rubavu": "Solange Uwimana", "Huye": "Jean Bosco Ndayisaba", "Muhanga": "Chantal Nyirahabimana", "Rwamagana": "Olivier Mugisha",
    "Nyagatare": "Grace Umutoni", "Bugesera": "Fabrice Niyonzima", "Karongi": "Josiane Mukeshimana", "Rusizi": "Innocent Bizimana",
}
CITIZENS = ["Aline Uwase", "Emmanuel Hakizimana", "Vestine Mukandayisenga", "Samuel Iradukunda", "Yvonne Nyiransabimana", "Thierry Ntwari", "Esperance Uwamahoro", "Kevin Shema"]
# name, contact person, district, approved
COMPANIES = [
    ("Umuhanda Sample Works Ltd", "Alphonse Rukundo", "Gasabo", True), ("Ikiraro Demo Engineering Ltd", "Beatrice Mutesi", "Kicukiro", True),
    ("Amazi Sample Services Ltd", "Celestin Nkurunziza", "Huye", True), ("Inyubako Demo Builders Ltd", "Denise Kayitesi", "Rwamagana", True),
    ("Virunga Sample Contractors Ltd", "Fidele Munyaneza", "Musanze", True), ("Kivu Demo Construction Ltd", "Gloria Batamuliza", "Rubavu", False),
    ("Akagera Sample Roads Ltd", "Herve Gatete", "Nyagatare", False),
]
# days ago, sector, category, severity, how far the repair has got, company number, description
REPORTS = [
    (158, "Remera", "Road", "moderate", "resolved", 0, "Potholes across both lanes near the bus stop. Motorcycles swerve into oncoming traffic to avoid them."),
    (152, "Ngoma", "Water system", "critical", "resolved", 2, "The main pipe burst and the whole street has had no water for three days."),
    (147, "Muhoza", "Bridge", "moderate", "resolved", 4, "Two planks are missing on the footbridge that children use to reach school."),
    (143, "Nyamirambo", "Road", "minor", "rejected", None, "The road surface looks old and should be repainted."),
    (131, "Kicukiro", "Public building", "minor", "resolved", 3, "The ramp at the sector office is broken, so wheelchair users cannot get in."),
    (126, "Kigabiro", "School", "moderate", "resolved", 3, "The roof of two classrooms leaks and lessons stop whenever it rains."),
    (120, "Kimironko", "Road", "critical", "resolved", 0, "A deep hole opened beside the market road after heavy rain. Two people have already fallen."),
    (114, "Gisenyi", "Water system", "moderate", "resolved", 2, "The public tap near the bus park leaks day and night and the ground around it is flooded."),
    (104, "Nyamata", "Road", "moderate", "resolved", 0, "The drainage channel is blocked, so rainwater runs over the road and into houses."),
    (99, "Kacyiru", "Public building", "minor", "resolved", 3, "Several outside lights at the community hall no longer work and the entrance is dark at night."),
    (95, "Tumba", "Hospital", "critical", "resolved", 3, "The health centre waiting room ceiling is falling in. Patients now wait outside."),
    (91, "Bwishyura", "Road", "critical", "resolved", 1, "A landslide covers half of the road. Buses can pass only one at a time."),
    (87, "Nyagatare", "Water system", "moderate", "resolved", 2, "The borehole pump is broken and families walk four kilometres for water."),
    (82, "Gisozi", "Bridge", "critical", "resolved", 1, "The guard rail of the small bridge is gone on one side after a truck hit it."),
    (78, "Nyamabuye", "School", "minor", "rejected", None, "Please build a new football field for the school."),
    (73, "Kanombe", "Road", "moderate", "resolved", 0, "The speed bump has broken apart and loose concrete is lying in the road."),
    (68, "Kamembe", "Water system", "moderate", "resolved", 2, "Brown water comes from the taps in our neighbourhood every morning."),
    (64, "Nyarugenge", "Road", "moderate", "resolved", 0, "A manhole cover is missing on the pavement beside the main taxi stop."),
    (59, "Remera", "Water system", "minor", "resolved", 2, "Water leaks slowly from a pipe joint along the footpath and it is slippery."),
    (55, "Muhoza", "School", "moderate", "resolved", 4, "The school fence fell down and animals enter the playground."),
    (51, "Kimironko", "Bridge", "moderate", "completed", 1, "The footbridge over the drain shakes when people cross and one support has cracked."),
    (47, "Kigabiro", "Road", "moderate", "completed", 0, "The gravel washed away on the hill and cars get stuck when it rains."),
    (44, "Gatenga", "Water system", "critical", "completed", 2, "A sewage pipe is leaking into the stream behind the houses."),
    (41, "Ngoma", "Road", "minor", "progress", 0, "The road markings at the crossing near the school can no longer be seen."),
    (38, "Gisenyi", "Public building", "moderate", "progress", 3, "Broken windows at the market building let rain onto the stalls."),
    (35, "Kacyiru", "Road", "critical", "progress", 0, "The edge of the road has collapsed into the ditch on a sharp bend."),
    (32, "Nyamata", "School", "moderate", "progress", 3, "Four toilets at the primary school are blocked and cannot be used."),
    (29, "Nyamirambo", "Water system", "moderate", "progress", 2, "Water pressure is so low that houses on the hill get nothing until midnight."),
    (26, "Nyagatare", "Hospital", "critical", "progress", 3, "The health centre generator room is flooded, so there is no power when the grid fails."),
    (24, "Gisozi", "Road", "minor", "cancelled", 1, "Streetlights along the hill road have been off for two weeks."),
    (21, "Kicukiro", "Bridge", "moderate", "assigned", 1, "Concrete is falling from under the bridge and the steel bars are showing."),
    (19, "Bwishyura", "Water system", "minor", "assigned", 2, "The tap at the lakeside path does not close properly."),
    (17, "Remera", "School", "moderate", "assigned", 3, "A wall of the nursery school has a long crack that gets wider each week."),
    (15, "Kamembe", "Road", "critical", "assigned", 4, "Heavy trucks have broken the road near the border market and it floods every afternoon."),
    (13, "Kimironko", "Water system", "moderate", "review", None, "The water meter box is open and full of rubbish, and the pipe inside is leaking."),
    (11, "Nyamabuye", "Road", "critical", "review", None, "A large tree and soil block the road to the hospital after last night's storm."),
    (9, "Nyarugenge", "Public building", "minor", "rejected", None, "Sending this again because I was not sure that my first report arrived."),
    (8, "Kacyiru", "Road", "moderate", "review", None, "Deep potholes at the junction make cars stop suddenly in the morning traffic."),
    (6, "Muhoza", "Water system", "minor", "review", None, "The overflow pipe of the public tank drips onto the path."),
    (5, "Kanombe", "School", "critical", "submitted", None, "An electric cable hangs low over the school gate after the pole tilted."),
    (4, "Tumba", "Road", "moderate", "submitted", None, "The new drain has no cover and people fall into it at night."),
    (3, "Gisozi", "Water system", "critical", "submitted", None, "The main pipe burst this morning and water is running into the shops."),
    (2, "Kigabiro", "Bridge", "minor", "submitted", None, "The handrail on the footbridge is loose."),
    (1, "Remera", "Road", "moderate", "submitted", None, "Two large potholes appeared after the rain, just before the roundabout."),
    (0, "Kimironko", "Public building", "minor", "submitted", None, "The door of the public toilet near the taxi park is broken."),
]
REJECTIONS = {
    143: "This is normal wear. No repair is needed at the moment.",
    78: "This asks for a new facility, not a repair. Please contact the sector office.",
    9: "Duplicate of an earlier report.",
}
# days after the report, actor, report status, work order status, note
REVIEW = (1, "engineer", "under_review", None, "Location confirmed.")
ASSIGN = (3, "engineer", "assigned", "assigned", "")
START = (6, "company", "in_progress", "in_progress", "Work order in progress")
COMPLETE = (15, "company", "in_progress", "completed", "Work order completed")
STEPS = {
    "submitted": [], "review": [REVIEW], "rejected": [REVIEW, (2, "engineer", "rejected", None, "")],
    "assigned": [REVIEW, ASSIGN], "cancelled": [REVIEW, ASSIGN, (8, "company", "under_review", "cancelled", "Work order cancelled")],
    "progress": [REVIEW, ASSIGN, START], "completed": [REVIEW, ASSIGN, START, COMPLETE],
    "resolved": [REVIEW, ASSIGN, START, COMPLETE, (17, "engineer", "resolved", "completed", "Repair inspected on site and verified.")],
}
PROGRESS_NOTES = {
    "assigned": "", "cancelled": "Returned because our lifting equipment is not available this month.",
    "progress": "Site secured and materials delivered. Repair work has started.",
    "completed": "Repair finished. Ready for inspection.", "resolved": "Repair finished and the site was cleaned.",
}
# district, category, millions of RWF, status
BUDGETS = [
    ("Gasabo", "Road", 320, "approved"), ("Gasabo", "Bridge", 140, "approved"), ("Gasabo", "Water system", 95, "approved"),
    ("Nyarugenge", "Road", 180, "approved"), ("Kicukiro", "Road", 210, "approved"), ("Kicukiro", "Water system", 160, "approved"),
    ("Huye", "Hospital", 120, "approved"), ("Huye", "Water system", 110, "approved"), ("Rwamagana", "School", 75, "approved"),
    ("Karongi", "Road", 150, "approved"), ("Musanze", "School", 60, "approved"), ("Rubavu", "Water system", 85, "approved"),
    ("Nyagatare", "Hospital", 130, "pending"), ("Rusizi", "Road", 240, "pending"), ("Gasabo", "School", 90, "pending"),
    ("Bugesera", "School", 70, "revision"),
]
COST = {"minor": 3_400_000, "moderate": 17_200_000, "critical": 46_500_000}


class Command(BaseCommand):
    help = "Add sample reports, companies, work orders, budgets and accounts for a demo, or take them out with 'remove'."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["add", "remove"])
        parser.add_argument("--dry-run", action="store_true", help="remove: show what would be deleted, and stop.")
        parser.add_argument("--confirm", default="", help=f"remove: pass {CONFIRMATION!r} instead of typing it.")

    def handle(self, *args, action, **options):
        self.refuse_production()
        latest = AuditLog.objects.filter(action__in=(ADDED, REMOVED)).order_by("-pk").first()
        present = latest is not None and latest.action == ADDED
        if action == "add":
            if present:
                raise CommandError("The sample data is already there. Run 'demo_data remove' first to start again.")
            with transaction.atomic():
                self.add()
            return
        if not present:
            raise CommandError("There is no sample data to remove.")
        self.describe(self.plan())
        if options["dry_run"]:
            self.stdout.write("Dry run: nothing was changed.")
            return
        self.ask(options["confirm"])
        with transaction.atomic():
            self.remove()

    @staticmethod
    def refuse_production():
        """Three independent checks: the settings, the server address, and the mark inside the database."""
        if not is_demo_mode():
            raise CommandError("Sample data can only be added or removed in demo mode (AUTH_MODE=demo and DEBUG=True).")
        if connection.vendor != "sqlite" and connection.settings_dict.get("HOST", "") not in LOCAL_HOSTS:
            raise CommandError("This database is on another server. Sample data is only for a database on this computer.")
        if AuditLog.objects.filter(action=PRODUCTION_MARK).exists():
            raise CommandError("This database has been used in production. Sample data commands are blocked here.")

    def ask(self, answer):
        if not answer and sys.stdin.isatty():
            answer = input(f"This cannot be undone. Make a backup first. Type '{CONFIRMATION}' to continue: ")
        if answer.strip() != CONFIRMATION:
            raise CommandError(f"Not confirmed, so nothing was removed. Type '{CONFIRMATION}' when asked, or pass --confirm \"{CONFIRMATION}\".")

    # Add

    def add(self):
        districts = {district.name: district for district in District.objects.all()}
        categories = {category.name: category for category in Category.objects.all()}
        sectors = {(sector.district.name, sector.name): sector for sector in Sector.objects.select_related("district")}
        if (missing := {row[2] for row in REPORTS} - set(categories)) or any((place[0], name) not in sectors for name, place in PLACES.items()):
            raise CommandError(f"Run seed_geography, sync_sectors and seed_categories first. Missing categories: {sorted(missing) or 'none'}.")

        self.users, password = [], make_password(PASSWORD)
        engineers = {name: self.user(person, "engineer", password, email=f"demo.{name.lower()}@gov.rw", district=districts[name]) for name, person in ENGINEERS.items()}
        self.user("Marie Claire Uwera", "pac", password, email="demo.pac@parliament.gov.rw")
        minister = self.user("Theoneste Karangwa", "minister", password, email="demo.minister@mininfra.gov.rw")
        citizens = [self.user(name, "citizen", password, phone_number=f"+25078000010{n}") for n, name in enumerate(CITIZENS, 1)]
        companies = []
        for n, (name, contact, district, approved) in enumerate(COMPANIES, 1):
            # Companies have no sign-in page yet, so their accounts get no password.
            account = self.user(contact, "company", make_password(None), email=f"demo.company{n}@example.com", phone_number=f"+25078000020{n}", is_approved=approved)
            companies.append(Company.objects.create(is_demo=True, user=account, name=name, registration_number=f"DEMO-{1000 + n}", contact_person=contact,
                                                    phone=account.phone_number, district=districts[district], approved=approved))

        orders = defaultdict(list)
        for n, (days, sector, category, severity, stage, company, text) in enumerate(REPORTS):
            district, latitude, longitude = PLACES[sector]
            created = self.moment(days, 7, n)
            report = Report.objects.create(
                is_demo=True, submitted_by=citizens[n % len(citizens)], category=categories[category], district=districts[district], sector=sectors[district, sector],
                latitude=round(Decimal(str(latitude)) + Decimal(n % 5 - 2) / 2000, 6), longitude=round(Decimal(str(longitude)) + Decimal(n % 7 - 3) / 2000, 6),
                severity=severity, description=text,
            )
            self.history(report, report.submitted_by, "", "submitted", "Report submitted", created)
            order, updated = None, created
            for step, (after, actor, status, order_status, note) in enumerate(STEPS[stage], 1):
                # Recent reports move faster, so that nothing lies in the future.
                updated = self.moment(max(days - after, 1 if days else 0), 7 + step * 2, n)
                person = engineers[district] if actor == "engineer" else companies[company].user
                if status == "rejected":
                    note = report.rejection_reason = REJECTIONS[days]
                if order_status == "assigned":
                    order = WorkOrder.objects.create(is_demo=True, report=report, company=companies[company], assigned_by=person, progress_notes=PROGRESS_NOTES[stage])
                    WorkOrder.objects.filter(pk=order.pk).update(assigned_at=updated)
                elif order_status:
                    order.status = order_status
                    if status == "resolved":
                        order.verified_at = updated
                    elif order_status == "completed":
                        order.completed_at = updated
                    order.save(update_fields=["status", "completed_at", "verified_at"])
                self.history(report, person, report.status, status, note, updated)
                report.status, report.validated_by = status, engineers[district]
            report.save()
            Report.objects.filter(pk=report.pk).update(created_at=created, updated_at=updated)
            if order and order.completed_at:
                orders[district, category].append((order, COST[severity] + n * 85_000))

        budgets, year = [], timezone.localdate().year
        for district, category, millions, status in BUDGETS:
            approved = status == "approved"
            if Budget.objects.filter(district=districts[district], category=categories[category], fiscal_year=year).exists():
                continue  # Keep a budget that somebody already entered.
            budget = Budget.objects.create(is_demo=True, district=districts[district], category=categories[category], fiscal_year=year, allocated_amount=millions * 1_000_000,
                                           status=status, approved_by=minister if approved else None, released_at=timezone.localdate() - timedelta(days=170) if approved else None)
            budgets.append(budget.pk)
            for order, amount in orders[district, category] if approved else []:
                spent = Expenditure.objects.create(is_demo=True, budget=budget, work_order=order, spent_amount=amount)
                Expenditure.objects.filter(pk=spent.pk).update(recorded_at=timezone.localdate(order.completed_at))

        AuditLog.objects.create(action=ADDED, entity_type="system", new_value={"users": self.users, "budgets": budgets})
        self.stdout.write(self.style.SUCCESS(
            f"Added {len(REPORTS)} reports, {len(companies)} companies, {WorkOrder.objects.filter(company__in=companies).count()} work orders, {len(budgets)} budgets and {len(self.users)} accounts."))
        self.stdout.write(f"Password for the sample accounts: {PASSWORD}\n  Engineer: demo.gasabo@gov.rw\n  PAC:      demo.pac@parliament.gov.rw\n"
                          "  Minister: demo.minister@mininfra.gov.rw\n  Citizen:  0780000101")

    def user(self, name, role, password_hash, **fields):
        person = User(is_demo=True, full_name=name, role=role, password=password_hash, is_verified=True, password_changed_at=timezone.now(), **{"is_approved": True, **fields})
        person.save()
        self.users.append(person.pk)
        return person

    @staticmethod
    def moment(days, hour, n):
        """A working hour some days ago, never later than now."""
        day = timezone.localtime() - timedelta(days=days)
        return min(day.replace(hour=hour, minute=n * 13 % 60, second=0, microsecond=0), timezone.now())

    @staticmethod
    def history(report, actor, old, new, note, when):
        entry = ReportHistory.objects.create(report=report, actor=actor, from_status=old, to_status=new, note=note)
        ReportHistory.objects.filter(pk=entry.pk).update(created_at=when)

    # Remove. Only rows with is_demo=True are deleted. A sample row that a real row still needs is kept and retired.

    @staticmethod
    def plan():
        """For each table: the ids to delete, and the sample ids to keep because real records refer to them."""
        def demo(model):
            return model.objects.filter(is_demo=True)

        def ids(rows):
            return set(rows.values_list("pk", flat=True))

        keep = {Expenditure: set()}
        keep[WorkOrder] = ids(demo(WorkOrder).filter(expenditure__is_demo=False))
        keep[Budget] = ids(demo(Budget).filter(expenditures__is_demo=False))
        real_order = Q(work_orders__is_demo=False) | Q(work_orders__in=keep[WorkOrder])
        keep[Report], keep[Company] = ids(demo(Report).filter(real_order)), ids(demo(Company).filter(real_order))

        def staying(model):
            return model.objects.filter(Q(is_demo=False) | Q(pk__in=keep[model]))

        # Accounts stay when anything that stays names them, including the audit log.
        reports, orders = staying(Report), staying(WorkOrder)
        named = set(AuditLog.objects.values_list("actor", flat=True)) | set(staying(Company).values_list("user", flat=True))
        named |= set(reports.values_list("submitted_by", flat=True)) | set(reports.values_list("validated_by", flat=True))
        named |= set(orders.values_list("assigned_by", flat=True)) | set(staying(Budget).values_list("approved_by", flat=True))
        named |= set(ReportHistory.objects.filter(report__in=reports).values_list("actor", flat=True))
        keep[User] = ids(demo(User)) & named
        return {model: (ids(demo(model)) - keep[model], keep[model]) for model in DELETE_ORDER}

    def describe(self, plan):
        name, database = connection.vendor, connection.settings_dict["NAME"]
        self.stdout.write(f"Database: {database} ({name})")
        for model, (delete, keep) in plan.items():
            self.stdout.write(f"  {str(model._meta.verbose_name_plural).replace('companys', 'companies')}: delete {len(delete)} sample rows, keep {model.objects.filter(is_demo=False).count()} real rows"
                              + (f", retire {len(keep)} sample rows that real records refer to" if keep else ""))

    def remove(self):
        plan = self.plan()
        real = {model: set(model.objects.filter(is_demo=False).values_list("pk", flat=True)) for model in DELETE_ORDER}
        self.release_real_reports()
        for model, (delete, _) in plan.items():
            model.objects.filter(pk__in=delete, is_demo=True).delete()
        self.retire(plan)
        # Last safety net: any missing real row cancels the whole removal.
        for model, before in real.items():
            if before != set(model.objects.filter(is_demo=False).values_list("pk", flat=True)):
                raise CommandError(f"Stopped: real {model._meta.verbose_name_plural} would have been lost. Nothing was removed.")
        counts = {model._meta.model_name: {"deleted": len(delete), "retired": len(keep)} for model, (delete, keep) in plan.items()}
        AuditLog.objects.create(action=REMOVED, entity_type="system", new_value=counts)
        self.stdout.write(self.style.SUCCESS("Removed the sample data: " + ", ".join(f"{n['deleted']} {name}" for name, n in counts.items()) + "."))

    @staticmethod
    def release_real_reports():
        """A real report assigned to a sample company goes back to review, so that a real company can take it."""
        orders = WorkOrder.objects.filter(is_demo=False, company__is_demo=True).exclude(status=WorkOrder.Status.CANCELLED)
        for order in orders.exclude(report__status__in=Report.CLOSED_STATUSES).select_related("report"):
            WorkOrder.objects.filter(pk=order.pk).update(status=WorkOrder.Status.CANCELLED)
            ReportHistory.objects.create(report=order.report, from_status=order.report.status, to_status=Report.Status.UNDER_REVIEW, note="The sample company was removed.")
            Report.objects.filter(pk=order.report_id).update(status=Report.Status.UNDER_REVIEW)

    @staticmethod
    def retire(plan):
        """Nobody can use what is left, and its phone, email and number are free for the next 'add'."""
        for person in User.objects.filter(pk__in=plan[User][1]):
            person.is_active, person.is_approved, person.phone_number, person.email = False, False, None, f"removed-sample-{person.pk}@example.invalid"
            person.set_unusable_password()
            person.save()
            end_access(person)
        for company in Company.objects.filter(pk__in=plan[Company][1]):
            company.approved, company.registration_number = False, f"REMOVED-{company.pk}"
            company.save()
