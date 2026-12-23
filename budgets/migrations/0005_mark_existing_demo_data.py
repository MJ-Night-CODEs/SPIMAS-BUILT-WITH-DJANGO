"""Mark the sample rows that an earlier `demo_data add` created. Its audit entry lists the accounts and budgets."""
from django.db import migrations
from django.utils import timezone


def mark(apps, schema_editor):
    def rows(app, model):
        return apps.get_model(app, model).objects.using(schema_editor.connection.alias)

    entry = rows("audit", "AuditLog").filter(action__in=("demo_data_added", "demo_data_removed")).order_by("-pk").first()
    if entry is None or entry.action != "demo_data_added":
        return
    # Everything was created in one transaction just before the entry. Anything newer was entered by a person.
    users, added = entry.new_value["users"], entry.created_at
    rows("accounts", "User").filter(pk__in=users, created_at__lte=added).update(is_demo=True)
    rows("workorders", "Company").filter(user__in=users, registration_number__startswith="DEMO-").update(is_demo=True)
    rows("reports", "Report").filter(submitted_by__in=users, created_at__lte=added).update(is_demo=True)
    orders = rows("workorders", "WorkOrder").filter(report__is_demo=True, company__is_demo=True, assigned_at__lte=added)
    rows("workorders", "WorkOrder").filter(pk__in=list(orders.values_list("pk", flat=True))).update(is_demo=True)
    budgets = entry.new_value["budgets"]
    rows("budgets", "Budget").filter(pk__in=budgets).update(is_demo=True)
    spent = rows("budgets", "Expenditure").filter(budget__in=budgets, work_order__is_demo=True, recorded_at__lte=timezone.localdate(added))
    rows("budgets", "Expenditure").filter(pk__in=list(spent.values_list("pk", flat=True))).update(is_demo=True)


class Migration(migrations.Migration):
    dependencies = [
        ("budgets", "0004_security_audit"), ("accounts", "0010_security_audit"), ("reports", "0004_security_audit"),
        ("workorders", "0002_security_audit"), ("audit", "0002_security_audit"),
    ]
    operations = [migrations.RunPython(mark, migrations.RunPython.noop)]
