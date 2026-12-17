"""The page's reports of what a person did (spec #1766, "Write API"), and staff's reading
of them ("Read API"). The write addresses hold none of the words privacy blockers match, or
a shop running one would send nothing, and answer 204 whatever was stored: recording never
changes what the person sees. The read endpoints are staff's, and the machine key's."""

from django.conf import settings
from django.shortcuts import get_object_or_404
from django.utils.dateparse import parse_datetime
from rest_framework import permissions, status
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from chat.models import SharedVideo

from . import recording, timeline


def _user_agent(request: Request) -> str:
    return str(request.headers.get("User-Agent", ""))


class Seen(APIView):
    """POST /api/seen/: a ping from the app's page saying it is open (or hidden), with the
    rows it queued. Any signed-in account; 120 calls a minute each."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "seen"

    def post(self, request: Request) -> Response:
        recording.page_report(request.user, request.data, _user_agent(request))
        return Response(status=status.HTTP_204_NO_CONTENT)


class SharedSeen(APIView):
    """POST /api/shared/<token>/seen/: plays and downloads on a shared video's page, with
    no sign-in and no CSRF, as the page's other call (chat/sharing.py:shared). A stopped or
    unknown link is not found. Nothing is kept when the browser is signed in as staff."""

    authentication_classes: list[type] = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "shared-seen"

    def post(self, request: Request, token: str) -> Response:
        link = get_object_or_404(
            SharedVideo.objects.select_related("attachment__message"),
            token=token,
            stopped_at__isnull=True,
            attachment__message__session__deleted_at__isnull=True,
        )
        if not recording.viewer_is_staff(request._request):
            recording.shared_report(link, request.data)
        return Response(status=status.HTTP_204_NO_CONTENT)


class Everyone(APIView):
    """GET /api/activity/: every shop with its twelve steps (staff and the machine key)."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        return Response(timeline.everyone())


class PersonTimeline(APIView):
    """GET /api/activity/<user id>/?before=&limit=: one shop's timeline, oldest first. A
    staff account or an unknown id is not found."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request, user_id: int) -> Response:
        person = get_object_or_404(timeline.shops(), pk=user_id)
        asked_before = request.query_params.get("before")
        before = parse_datetime(asked_before) if asked_before else None
        if asked_before and before is None:
            raise ValidationError({"before": "Give a time, as 2026-12-15T21:57:09Z."})
        asked_limit = request.query_params.get("limit", "")
        if asked_limit and not asked_limit.isdigit():
            raise ValidationError({"limit": "Give a whole number."})
        limit = int(asked_limit) if asked_limit else timeline.DEFAULT_LIMIT
        return Response(timeline.person_timeline(person, before=before, limit=limit))


class Links(APIView):
    """GET /api/activity/links/: sign-up links and shared videos, with their opens."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        return Response(timeline.links(settings.PUBLIC_APP_URL or request.build_absolute_uri("/")))
