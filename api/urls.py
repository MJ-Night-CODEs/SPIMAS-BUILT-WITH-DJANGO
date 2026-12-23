"""Addresses below /api/<version>/."""
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import tokens, views
from .stepup import StepUpView

router = DefaultRouter()
router.register("users", views.UserViewSet, basename="user")
router.register("profiles", views.ProfileViewSet, basename="profile")
router.register("reports", views.ReportViewSet, basename="report")
router.register("tags", views.TagViewSet, basename="tag")
router.register("categories", views.CategoryViewSet, basename="category")
router.register("districts", views.DistrictViewSet, basename="district")
router.register("sectors", views.SectorViewSet, basename="sector")
router.register("companies", views.CompanyViewSet, basename="company")
router.register("workorders", views.WorkOrderViewSet, basename="workorder")

app_name = "api"
urlpatterns = [
    path("token/", tokens.TokenView.as_view(), name="token"),
    path("token/refresh/", tokens.RefreshView.as_view(), name="token_refresh"),
    path("step-up/", StepUpView.as_view(), name="step_up"),
    path("me/", views.me, name="me"),
    path("", include(router.urls)),
]
