"""JSON formats. Fields are always listed by name, so a new model field is never exposed by accident.

Classes ending in V2 are the only differences in version 2: people are objects instead of names.
"""
from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.validators import UniqueValidator

from accounts.models import Profile, User
from geography.models import District, Sector
from reports.forms import DecisionForm
from reports.models import Category, Report, ReportHistory, Tag
from reports.validators import validate_photo_size
from workorders.models import Company, Evidence, WorkOrder

from .permissions import is_system_admin

HIDDEN_REPORTER = "Community member"  # The same words as the website's report page.


class PersonSerializer(serializers.ModelSerializer):
    """How version 2 shows a person."""
    class Meta:
        model = User
        fields = ["id", "full_name"]


# Reference data

class DistrictSerializer(serializers.ModelSerializer):
    class Meta:
        model = District
        fields = ["id", "name", "province"]


class SectorSerializer(serializers.ModelSerializer):
    district_name = serializers.CharField(source="district.name", read_only=True)

    class Meta:
        model = Sector
        fields = ["id", "name", "district", "district_name"]


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name", "description"]
        extra_kwargs = {"name": {"validators": [UniqueValidator(Category.objects.all(), "This category already exists.", "iexact")]}}


class TagSerializer(serializers.ModelSerializer):
    report_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Tag
        fields = ["id", "name", "report_count"]
        extra_kwargs = {"name": {"validators": [UniqueValidator(Tag.objects.all(), "This tag already exists.", "iexact")]}}


# One-to-one: user and profile

class ProfileSerializer(serializers.ModelSerializer):
    user = serializers.CharField(source="user.full_name", read_only=True)

    class Meta:
        model = Profile
        fields = ["id", "user", "bio", "location", "birth_date", "updated_at"]
        read_only_fields = ["updated_at"]

    def validate_birth_date(self, value):
        if value and value > timezone.localdate():
            raise serializers.ValidationError("The birth date cannot be in the future.")
        return value

    def validate(self, attrs):
        if self.instance is None and Profile.objects.filter(user=self.context["request"].user).exists():
            raise serializers.ValidationError("You already have a profile. Update it instead.")
        return attrs


class ProfileSerializerV2(ProfileSerializer):
    user = PersonSerializer(read_only=True)


class NestedProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = Profile
        fields = ["id", "bio", "location", "birth_date"]


class UserSerializer(serializers.ModelSerializer):
    """For the account owner and for administrators only."""
    district = serializers.CharField(source="district.name", read_only=True, default=None)
    profile = NestedProfileSerializer(read_only=True, allow_null=True)

    class Meta:
        model = User
        fields = ["id", "full_name", "role", "email", "phone_number", "district", "is_active", "is_verified", "created_at", "profile"]
        read_only_fields = fields


# One-to-many and many-to-many: reports

class ReportSerializer(serializers.ModelSerializer):
    """Version 1: `submitted_by` is a name. It comes from the signed-in user, never from the request body."""
    submitted_by = serializers.SerializerMethodField()
    category_name = serializers.CharField(source="category.name", read_only=True)
    district_name = serializers.CharField(source="district.name", read_only=True)
    sector_name = serializers.CharField(source="sector.name", read_only=True, default=None)
    tags = serializers.SlugRelatedField(many=True, slug_field="name", queryset=Tag.objects.all(), required=False)

    class Meta:
        model = Report
        fields = ["id", "submitted_by", "category", "category_name", "district", "district_name", "sector", "sector_name",
                  "latitude", "longitude", "severity", "description", "photo", "tags", "status", "rejection_reason",
                  "created_at", "updated_at"]
        read_only_fields = ["status", "rejection_reason", "created_at", "updated_at"]
        extra_kwargs = {
            "photo": {"validators": [validate_photo_size]},
            "latitude": {"min_value": -90, "max_value": 90}, "longitude": {"min_value": -180, "max_value": 180},
        }

    def reporter(self, report):
        """The reporter, or None for readers who may not know who it is."""
        reader = self.context["request"].user
        return report.submitted_by if report.submitted_by_id == reader.pk or is_system_admin(reader) else None

    @extend_schema_field(serializers.CharField)
    def get_submitted_by(self, report):
        person = self.reporter(report)
        return person.full_name if person else HIDDEN_REPORTER

    def validate(self, attrs):
        def value(name):
            return attrs[name] if name in attrs else getattr(self.instance, name, None)
        errors = {}
        sector, district = value("sector"), value("district")
        if sector and district and sector.district_id != district.pk:
            errors["sector"] = "Choose a sector in the selected district."
        if (value("latitude") is None) != (value("longitude") is None):
            errors["latitude"] = "Send latitude and longitude together."
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class HiddenPersonSerializer(serializers.Serializer):
    id = serializers.IntegerField(allow_null=True)
    full_name = serializers.CharField()


class ReportSerializerV2(ReportSerializer):
    """Version 2: `submitted_by` is an object. Everything else comes from version 1."""
    @extend_schema_field(HiddenPersonSerializer)
    def get_submitted_by(self, report):
        person = self.reporter(report)
        return PersonSerializer(person).data if person else {"id": None, "full_name": HIDDEN_REPORTER}


class ReportHistorySerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(read_only=True)

    class Meta:
        model = ReportHistory
        fields = ["id", "from_status", "to_status", "status_label", "note", "created_at"]
        read_only_fields = fields


class ReportTagsSerializer(serializers.Serializer):
    """The links between one report and its tags."""
    count = serializers.IntegerField(read_only=True)
    tags = serializers.SlugRelatedField(many=True, slug_field="name", queryset=Tag.objects.all())


class DecisionSerializer(serializers.Serializer):
    """The next step for a report: review, reject (needs a note), assign (needs a company) or resolve."""
    action = serializers.ChoiceField(choices=list(dict(sum(DecisionForm.ACTIONS.values(), [])).items()))
    company = serializers.PrimaryKeyRelatedField(queryset=Company.objects.filter(approved=True), required=False)
    note = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")

    def validate(self, attrs):
        if attrs["action"] == "assign" and not attrs.get("company"):
            raise serializers.ValidationError({"company": "Choose a company to assign this report."})
        if attrs["action"] == "reject" and not attrs["note"]:
            raise serializers.ValidationError({"note": "Write a note that explains why the report is rejected."})
        return attrs


class ReportFilterSerializer(serializers.Serializer):
    """Query parameters of the report list. Bad values give a 400 instead of being ignored."""
    status = serializers.ChoiceField(choices=Report.Status.choices, required=False)
    severity = serializers.ChoiceField(choices=Report.Severity.choices, required=False)
    category = serializers.IntegerField(required=False, min_value=1, help_text="Category id")
    district = serializers.IntegerField(required=False, min_value=1, help_text="District id")
    tag = serializers.CharField(required=False, help_text="Tag name")


class SectorFilterSerializer(serializers.Serializer):
    district = serializers.IntegerField(required=False, min_value=1, help_text="District id")


class UserFilterSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=User.Role.choices, required=False)


class WorkOrderFilterSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=WorkOrder.Status.choices, required=False)
    report = serializers.IntegerField(required=False, min_value=1, help_text="Report id")


# Repairs

class CompanySerializer(serializers.ModelSerializer):
    district_name = serializers.CharField(source="district.name", read_only=True)

    class Meta:
        model = Company
        fields = ["id", "name", "district", "district_name", "approved"]
        read_only_fields = fields


class EvidenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Evidence
        fields = ["id", "image", "note", "created_at"]
        read_only_fields = fields


class WorkOrderSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source="report.category.name", read_only=True)
    district_name = serializers.CharField(source="report.district.name", read_only=True)
    company_name = serializers.CharField(source="company.name", read_only=True)
    evidence = EvidenceSerializer(many=True, read_only=True)
    evidence_photo = serializers.ImageField(write_only=True, required=False, validators=[validate_photo_size], help_text="Adds one photo of the work")

    class Meta:
        model = WorkOrder
        fields = ["id", "report", "category_name", "district_name", "company", "company_name", "status", "progress_notes",
                  "evidence", "evidence_photo", "assigned_at", "completed_at", "verified_at"]
        read_only_fields = ["report", "company", "assigned_at", "completed_at", "verified_at"]
