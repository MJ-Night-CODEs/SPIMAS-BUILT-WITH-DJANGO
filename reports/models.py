from django.conf import settings
from django.db import models
from geography.models import District, Sector


class Category(models.Model):
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    def __str__(self): return self.name


class Tag(models.Model):
    """A label that describes the effect of a problem, such as "Blocks traffic". Administrators manage the list."""
    name = models.CharField(max_length=30, unique=True)
    class Meta: ordering = ["name"]
    def __str__(self): return self.name


class Report(models.Model):
    class Severity(models.TextChoices):
        MINOR = "minor", "Minor"
        MODERATE = "moderate", "Moderate"
        CRITICAL = "critical", "Critical"
    class Status(models.TextChoices):
        SUBMITTED = "submitted", "Submitted"
        UNDER_REVIEW = "under_review", "Under review"
        ASSIGNED = "assigned", "Assigned"
        IN_PROGRESS = "in_progress", "In progress"
        RESOLVED = "resolved", "Resolved"
        REJECTED = "rejected", "Rejected"
        WITHDRAWN = "withdrawn", "Withdrawn"  # by the citizen, before the review
    CLOSED_STATUSES = (Status.RESOLVED, Status.REJECTED, Status.WITHDRAWN)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="reports")
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    district = models.ForeignKey(District, on_delete=models.PROTECT)
    sector = models.ForeignKey(Sector, null=True, blank=True, on_delete=models.PROTECT)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    severity = models.CharField(max_length=12, choices=Severity.choices)
    description = models.CharField(max_length=500)
    photo = models.ImageField(upload_to="reports/%Y/%m/", blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.SUBMITTED)
    validated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="validated_reports")
    tags = models.ManyToManyField(Tag, related_name="reports", blank=True)
    rejection_reason = models.CharField(max_length=500, blank=True)
    is_demo = models.BooleanField(default=False, editable=False)  # Set only by the demo_data command.
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["district", "status", "severity"]), models.Index(fields=["created_at"])]
    def __str__(self): return f"Report #{self.pk}: {self.category}"
    def delete(self, *args, **kwargs): raise ValueError("Reports are never deleted. Use reports.services.withdraw_report().")

    @property
    def google_maps_url(self):
        if self.latitude is None or self.longitude is None:
            return ""
        return f"https://www.google.com/maps/search/?api=1&query={self.latitude},{self.longitude}"


class ReportHistory(models.Model):
    report = models.ForeignKey(Report, on_delete=models.CASCADE, related_name="history")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    from_status = models.CharField(max_length=16, blank=True)
    to_status = models.CharField(max_length=16)
    note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta: ordering = ["created_at"]

    @property
    def status_label(self):
        return dict(Report.Status.choices).get(self.to_status, self.to_status)


class ReportPhoto(models.Model):
    report = models.ForeignKey(Report, on_delete=models.CASCADE, related_name="photos")
    image = models.ImageField(upload_to="reports/evidence/%Y/%m/")
    caption = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
