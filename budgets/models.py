from django.conf import settings
from django.db import models
from geography.models import District
from reports.models import Category
from workorders.models import WorkOrder


class Budget(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REVISION = "revision", "Revision requested"
    district = models.ForeignKey(District, on_delete=models.PROTECT)
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    fiscal_year = models.PositiveSmallIntegerField()
    allocated_amount = models.DecimalField(max_digits=14, decimal_places=2)
    released_at = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    is_demo = models.BooleanField(default=False, editable=False)  # Set only by the demo_data command.


class Expenditure(models.Model):
    budget = models.ForeignKey(Budget, on_delete=models.PROTECT, related_name="expenditures")
    work_order = models.ForeignKey(WorkOrder, null=True, blank=True, on_delete=models.PROTECT)
    spent_amount = models.DecimalField(max_digits=14, decimal_places=2)
    recorded_at = models.DateField(auto_now_add=True)
    is_demo = models.BooleanField(default=False, editable=False)  # Set only by the demo_data command.
