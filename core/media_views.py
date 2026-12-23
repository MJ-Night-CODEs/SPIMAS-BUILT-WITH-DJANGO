"""Uploaded photos, only for people who may see the report or work order they belong to."""
from django.core.files.storage import default_storage
from django.db.models import Q
from django.http import FileResponse, Http404
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from reports.services import visible_reports
from workorders.services import visible_work_orders


@extend_schema(exclude=True)
class PhotoView(APIView):
    """An API view, because apps send a token here and the website sends its session cookie."""
    permission_classes = [IsAuthenticated]
    versioning_class = None
    throttle_classes = []  # One page can show many photos.

    def get(self, request, path):
        # Only names stored in the database are opened, so a crafted path cannot reach other files.
        if not (visible_reports(request.user).filter(Q(photo=path) | Q(photos__image=path)).exists()
                or visible_work_orders(request.user).filter(evidence__image=path).exists()):
            raise Http404
        try:
            response = FileResponse(default_storage.open(path))
        except FileNotFoundError:
            raise Http404 from None
        response["Cache-Control"] = "private, max-age=300"
        return response
