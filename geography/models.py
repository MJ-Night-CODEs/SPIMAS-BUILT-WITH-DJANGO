"""Rwanda administrative geography."""
from django.db import models


class Province(models.TextChoices):
    KIGALI = "Kigali City", "Kigali City"
    EASTERN = "Eastern Province", "Eastern Province"
    NORTHERN = "Northern Province", "Northern Province"
    SOUTHERN = "Southern Province", "Southern Province"
    WESTERN = "Western Province", "Western Province"


class District(models.Model):
    name = models.CharField(max_length=100, unique=True)
    province = models.CharField(max_length=30, choices=Province.choices)
    class Meta:
        ordering = ["province", "name"]
    def __str__(self):
        return self.name


class Sector(models.Model):
    district = models.ForeignKey(District, on_delete=models.CASCADE, related_name="sectors")
    name = models.CharField(max_length=100)
    class Meta:
        ordering = ["district__name", "name"]
        constraints = [models.UniqueConstraint(fields=["district", "name"], name="unique_sector_per_district")]
    def __str__(self):
        return f"{self.name}, {self.district.name}"
