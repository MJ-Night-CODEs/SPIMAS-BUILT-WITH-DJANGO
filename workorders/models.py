from django.conf import settings
from django.db import models
from reports.models import Report
from geography.models import District


class Company(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="company")
    name = models.CharField(max_length=150)
    registration_number = models.CharField(max_length=50, unique=True)
    contact_person = models.CharField(max_length=100)
    phone = models.CharField(max_length=20)
    district = models.ForeignKey(District, on_delete=models.PROTECT)
    approved = models.BooleanField(default=False)
    is_demo = models.BooleanField(default=False, editable=False)  # Set only by the demo_data command.
    def __str__(self): return self.name


class WorkOrder(models.Model):
    class Status(models.TextChoices):
        ASSIGNED = "assigned", "Assigned"
        STARTED = "started", "Started"
        IN_PROGRESS = "in_progress", "In progress"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"
    report = models.ForeignKey(Report, on_delete=models.PROTECT, related_name="work_orders")
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="work_orders")
    assigned_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ASSIGNED)
    progress_notes = models.TextField(blank=True)
    assigned_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    is_demo = models.BooleanField(default=False, editable=False)  # Set only by the demo_data command.
    class Meta:
        constraints = [models.UniqueConstraint(fields=["report"], condition=~models.Q(status="cancelled"), name="one_active_order_per_report")]
        ordering = ["-assigned_at"]


class Evidence(models.Model):
    order = models.ForeignKey(WorkOrder, on_delete=models.CASCADE, related_name="evidence")
    image = models.ImageField(upload_to="workorders/evidence/%Y/%m/")
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
