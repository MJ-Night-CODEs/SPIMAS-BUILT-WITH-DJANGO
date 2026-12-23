"""API endpoints. Versions 1 and 2 share these views, so they always share the same security rules."""
from django.db import IntegrityError, transaction
from django.db.models import Count, ProtectedError
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from accounts.models import Profile, User
from core.admin_views import record
from geography.models import District, Sector
from reports.models import Category, Report, Tag
from reports.services import InvalidDecision, ReportLocked, decide_report, edit_report, record_submission, visible_reports, withdraw_report
from workorders.models import Company, WorkOrder
from workorders.services import WorkOrderClosed, save_work_order, visible_work_orders

from . import permissions as perms
from . import serializers as s

SIGNED_IN = [IsAuthenticated, perms.PacIsReadOnly]


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = "conflict"


def filters_from(request, serializer_class):
    """Validated query parameters."""
    serializer = serializer_class(data=request.query_params)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


class VersionedMixin:
    """Use `serializer_class_v2` for /api/v2/."""
    serializer_class_v2 = None

    def get_serializer_class(self):
        if self.request and self.request.version == "v2" and self.serializer_class is type(self).serializer_class:
            return self.serializer_class_v2
        return super().get_serializer_class()


# Accounts

@extend_schema(tags=["account"], summary="Your account and profile", responses=s.UserSerializer)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def me(request, version):
    """The signed-in person's own account, with the one-to-one profile nested inside (null until it is created)."""
    return Response(s.UserSerializer(request.user, context={"request": request}).data)


@extend_schema(tags=["account"])
@extend_schema_view(list=extend_schema(parameters=[s.UserFilterSerializer]))
class UserViewSet(viewsets.ReadOnlyModelViewSet):
    """All accounts. Administrators only."""
    queryset = User.objects.select_related("district", "profile").order_by("-created_at", "-pk")
    serializer_class = s.UserSerializer
    permission_classes = [perms.IsSystemAdmin]
    search_fields = ["full_name", "email", "phone_number"]
    ordering_fields = ["full_name", "created_at"]

    def get_queryset(self):
        return super().get_queryset().filter(**filters_from(self.request, s.UserFilterSerializer))


@extend_schema(tags=["account"])
class ProfileViewSet(VersionedMixin, viewsets.ModelViewSet):
    """Profiles (one-to-one). You see and change your own; administrators see all. Other profiles answer 404."""
    queryset = Profile.objects.select_related("user").order_by("pk")
    serializer_class = s.ProfileSerializer
    serializer_class_v2 = s.ProfileSerializerV2
    permission_classes = [*SIGNED_IN, perms.IsProfileOwnerOrAdmin]

    def get_queryset(self):
        profiles = super().get_queryset()
        return profiles if perms.is_system_admin(self.request.user) else profiles.filter(user=self.request.user)

    def perform_create(self, serializer):
        try:
            with transaction.atomic():
                serializer.save(user=self.request.user)
        except IntegrityError:  # Two requests at the same moment: the database keeps one.
            raise ValidationError({"non_field_errors": ["You already have a profile. Update it instead."]}) from None


# Public reference data

@extend_schema(tags=["reference data"])
class DistrictViewSet(viewsets.ReadOnlyModelViewSet):
    """The 30 districts. Public."""
    queryset = District.objects.all()
    serializer_class = s.DistrictSerializer
    permission_classes = [AllowAny]
    search_fields = ["name", "province"]


@extend_schema(tags=["reference data"])
@extend_schema_view(list=extend_schema(parameters=[s.SectorFilterSerializer]))
class SectorViewSet(viewsets.ReadOnlyModelViewSet):
    """Sectors, usually filtered with ?district=. Public."""
    queryset = Sector.objects.select_related("district")
    serializer_class = s.SectorSerializer
    permission_classes = [AllowAny]
    search_fields = ["name"]

    def get_queryset(self):
        return super().get_queryset().filter(**filters_from(self.request, s.SectorFilterSerializer))


class AdminManagedViewSet(viewsets.ModelViewSet):
    """Anyone reads; administrators write, and every change goes to the audit log."""
    search_fields = ["name"]
    entity = ""

    def get_permissions(self):
        return [AllowAny()] if self.action in ("list", "retrieve") else [perms.IsSystemAdmin()]

    def perform_create(self, serializer):
        item = serializer.save()
        record(self.request, f"{self.entity}_created", self.entity, item.pk, new={"name": item.name})

    def perform_update(self, serializer):
        old = serializer.instance.name
        item = serializer.save()
        record(self.request, f"{self.entity}_updated", self.entity, item.pk, old={"name": old}, new={"name": item.name})

    def perform_destroy(self, instance):
        pk = instance.pk
        try:
            with transaction.atomic():
                instance.delete()
        except ProtectedError:
            raise Conflict(f"{instance.name} is used by other records, so it cannot be removed.") from None
        record(self.request, f"{self.entity}_deleted", self.entity, pk, old={"name": instance.name})


@extend_schema(tags=["reference data"])
@extend_schema_view(destroy=extend_schema(responses={204: None, 409: OpenApiResponse(description="Used by reports or budgets")}))
class CategoryViewSet(AdminManagedViewSet):
    """Kinds of infrastructure. Public to read, administrators write."""
    queryset = Category.objects.order_by("name")
    serializer_class = s.CategorySerializer
    entity = "category"


@extend_schema(tags=["reference data"])
class TagViewSet(AdminManagedViewSet):
    """Report tags (many-to-many). Public to read, administrators write. Deleting a tag keeps its reports."""
    queryset = Tag.objects.annotate(report_count=Count("reports")).order_by("name")
    serializer_class = s.TagSerializer
    entity = "tag"


# Reports

@extend_schema(tags=["reports"])
@extend_schema_view(
    list=extend_schema(parameters=[s.ReportFilterSerializer]),
    update=extend_schema(summary="Edit a report", description="Only the reporter, and only while the status is `submitted`. Otherwise 403. Changes go to the audit log."),
    partial_update=extend_schema(summary="Edit some fields", description="Only the reporter, and only while the status is `submitted`. Otherwise 403. Changes go to the audit log."),
    destroy=extend_schema(summary="Withdraw a report", description="Sets the status to `withdrawn`. The record is never deleted and can still be read. Only the reporter, and only while the status is `submitted`. Otherwise 403.", responses={204: OpenApiResponse(description="Withdrawn")}),
)
class ReportViewSet(VersionedMixin, viewsets.ModelViewSet):
    """Infrastructure reports: one user has many reports, and reports and tags are many-to-many.

    Citizens see their own reports, engineers those of their district, and national staff all of them.
    A report outside that range answers 404. The reporter can edit or withdraw a report until its review starts. Reports are never deleted.
    Only the reporter and administrators see who submitted it.
    """
    queryset = Report.objects.none()  # For the documentation; get_queryset() decides.
    serializer_class = s.ReportSerializer
    serializer_class_v2 = s.ReportSerializerV2
    permission_classes = [*SIGNED_IN, perms.ReportPermission]
    search_fields = ["description", "category__name", "district__name"]
    ordering_fields = ["created_at", "updated_at"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return self.queryset
        reports = visible_reports(self.request.user).select_related("sector").prefetch_related("tags")
        if self.action == "list":
            wanted = filters_from(self.request, s.ReportFilterSerializer)
            if "tag" in wanted:
                wanted["tags__name"] = wanted.pop("tag")
            reports = reports.filter(**wanted)
        return reports

    def _change(self, change, *args):
        """The service checks the policy again on the locked row, because a review may have just started."""
        try:
            return change(*args)
        except ReportLocked as exc:
            raise PermissionDenied(str(exc)) from exc

    @transaction.atomic
    def perform_create(self, serializer):
        record_submission(serializer.save(submitted_by=self.request.user), self.request.user)

    def perform_update(self, serializer):
        self._change(edit_report, serializer.instance, self.request, serializer.save)

    def perform_destroy(self, instance):
        self._change(withdraw_report, instance, self.request)

    @extend_schema(summary="Status history", responses=s.ReportHistorySerializer(many=True))
    @action(detail=True, pagination_class=None, filter_backends=[])
    def history(self, request, **kwargs):
        return Response(s.ReportHistorySerializer(self.get_object().history.all(), many=True).data)

    @extend_schema(summary="Decide the next step", request=s.DecisionSerializer)
    @action(detail=True, methods=["post"], permission_classes=[*SIGNED_IN, perms.CanDecideReports])
    def decision(self, request, **kwargs):
        """Engineers, ministers and administrators review, reject, assign or resolve a report."""
        report = self.get_object()
        form = s.DecisionSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        try:
            decide_report(report, actor=request.user, request=request, **form.validated_data)
        except InvalidDecision as exc:
            raise ValidationError({"action": [str(exc)]}) from exc
        return Response(self.get_serializer(self.get_object()).data)

    # Many-to-many: one address per relationship, one method per operation.

    def _change_tags(self, request, change):
        report = self.get_object()
        self._change(edit_report, report, request, lambda: change(report))
        names = list(report.tags.values_list("name", flat=True))
        return Response({"count": len(names), "tags": names})

    def _submitted_tags(self, request):
        form = s.ReportTagsSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        return form.validated_data["tags"]

    @extend_schema(summary="List and count the tags", responses=s.ReportTagsSerializer)
    @action(detail=True, pagination_class=None, filter_backends=[])
    def tags(self, request, **kwargs):
        report = self.get_object()
        return Response({"count": report.tags.count(), "tags": [tag.name for tag in report.tags.all()]})

    @extend_schema(summary="Add tags", request=s.ReportTagsSerializer, responses=s.ReportTagsSerializer)
    @tags.mapping.post
    def add_tags(self, request, **kwargs):
        new = self._submitted_tags(request)
        return self._change_tags(request, lambda report: report.tags.add(*new))

    @extend_schema(summary="Replace all tags", request=s.ReportTagsSerializer, responses=s.ReportTagsSerializer)
    @tags.mapping.put
    def set_tags(self, request, **kwargs):
        new = self._submitted_tags(request)
        return self._change_tags(request, lambda report: report.tags.set(new))

    @extend_schema(operation_id="reports_tags_clear", summary="Remove all tags", responses={200: s.ReportTagsSerializer})
    @tags.mapping.delete
    def clear_tags(self, request, **kwargs):
        return self._change_tags(request, lambda report: report.tags.clear())

    @extend_schema(operation_id="reports_tags_remove", summary="Remove one tag", responses={200: s.ReportTagsSerializer})
    @action(detail=True, methods=["delete"], url_path=r"tags/(?P<tag_id>\d+)")
    def remove_tag(self, request, tag_id=None, **kwargs):
        return self._change_tags(request, lambda report: report.tags.remove(get_object_or_404(report.tags, pk=tag_id)))


# Repairs

@extend_schema(tags=["repairs"])
class CompanyViewSet(viewsets.ReadOnlyModelViewSet):
    """Approved companies, for the staff who assign repairs. Administrators also see those waiting for approval."""
    queryset = Company.objects.select_related("district").order_by("name")
    serializer_class = s.CompanySerializer
    permission_classes = [IsAuthenticated, perms.CanReadCompanies]
    search_fields = ["name", "district__name"]

    def get_queryset(self):
        companies = super().get_queryset()
        return companies if perms.is_system_admin(self.request.user) else companies.filter(approved=True)


@extend_schema(tags=["repairs"])
@extend_schema_view(list=extend_schema(parameters=[s.WorkOrderFilterSerializer]))
class WorkOrderViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    """Repairs. An "assign" decision creates a work order, so there is no POST. Accountability also rules out DELETE."""
    queryset = WorkOrder.objects.none()
    serializer_class = s.WorkOrderSerializer
    permission_classes = [*SIGNED_IN, perms.WorkOrderPermission]
    ordering_fields = ["assigned_at", "completed_at"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return self.queryset
        orders = visible_work_orders(self.request.user)
        return orders.filter(**filters_from(self.request, s.WorkOrderFilterSerializer)) if self.action == "list" else orders

    def perform_update(self, serializer):
        order, data = serializer.instance, serializer.validated_data
        order.status = data.get("status", order.status)
        order.progress_notes = data.get("progress_notes", order.progress_notes)
        try:
            save_work_order(order, actor=self.request.user, evidence=data.get("evidence_photo"), request=self.request)
        except WorkOrderClosed as exc:
            raise ValidationError({"status": [str(exc)]}) from exc
