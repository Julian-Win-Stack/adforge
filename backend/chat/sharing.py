"""Sharing a video by link (spec #1330). The shop owner shares a video the Producer made in
their chat; anyone holding the link, with no account, can watch that one file. Whether its page
offers Download too is activity/shared_download.py's. The link's random code is the only thing
that opens it, and it opens nothing else."""

import mimetypes

from django.conf import settings
from django.contrib.auth import get_user
from django.db import transaction
from django.http import FileResponse, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_safe
from rest_framework import permissions, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.auth import signed_in
from activity import recording, shared_download, shared_question, staff_looks
from activity.models import Row
from adforge import file_store
from jobs import preview_copy

from .models import Attachment, Message, SharedVideo, sessions_visible_to

# Behind the cloud machine's Caddy, Django names the file in this header and Caddy sends it
# (deploy/Caddyfile), so phones get the byte ranges they need to play a video as it loads.
SHARED_FILE_HEADER = "X-Shared-File"


def watch_link(base: str, shared: SharedVideo) -> str:
    """The page a stranger opens, at the site's address `base`."""
    return f"{base.rstrip('/')}/watch/{shared.token}"


def video_address(token: str, *, preview: bool = False) -> str:
    """Where the link's video is. The preview copy has an address of its own only so that no
    browser plays or saves one it kept for the other; what is sent, `shared_file` decides."""
    return f"/shared/{token}/video.mp4{'?copy=preview' if preview else ''}"


@api_view(["POST", "DELETE"])
def share(request: Request, session_id: str, seq: int, position: int) -> Response:
    """Share a video the Producer made, giving back the link that already works for it, or
    stop its link. Anything but such a video in a chat the person may see is not found."""
    sessions = sessions_visible_to(signed_in(request))
    session = get_object_or_404(sessions, pk=session_id)
    with transaction.atomic():
        # One request at a time per video, so two presses can't make two links.
        video = get_object_or_404(
            Attachment.objects.select_for_update(),
            message__session=session,
            message__seq=seq,
            message__role=Message.Role.AGENT,
            position=position,
            kind=Attachment.Kind.VIDEO,
        )
        working = video.shared_links.filter(stopped_at__isnull=True).first()
        if request.method == "DELETE":
            if working is not None:
                working.stopped_at = timezone.now()
                working.save(update_fields=["stopped_at"])
            return Response(status=status.HTTP_204_NO_CONTENT)
        made = working is None
        if working is None:
            working = SharedVideo.objects.create(attachment=video, made_by=signed_in(request))
        elif working.made_by_id is None and session.owner == signed_in(request):
            # The app made it for the ready email. Now the shop shares its ad itself.
            working.made_by = signed_in(request)
            working.made_at = timezone.now()
            working.save(update_fields=["made_by", "made_at"])
    link = watch_link(settings.PUBLIC_APP_URL or request.build_absolute_uri("/"), working)
    return Response({"link": link}, status=status.HTTP_201_CREATED if made else status.HTTP_200_OK)


def working_link(token: str) -> SharedVideo:
    """The link's record while it works: not stopped, and its chat not hidden."""
    return get_object_or_404(
        SharedVideo.objects.select_related("attachment__message__session__owner", "made_by"),
        token=token,
        stopped_at__isnull=True,
        attachment__message__session__deleted_at__isnull=True,
    )


@api_view(["GET"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
def shared(request: Request, token: str) -> Response:
    """What the watch page needs, with no sign-in: where the video is, `download`, whether the
    page offers it (activity/shared_download.py), and, on a link from a
    staff account's session, `question`: what this viewer answered under it so far, if
    anything (activity/shared_question.py). Staff are asked too, afresh each time.
    Back from the card page (`?card=<its token>`), what it saved is kept first. `?at=chat` says
    the page is at a chat's address (activity/ready_mail.py:emailed_video).
    It is the page's one call, so it is also where an open of the link is recorded, with
    the viewer id the page sends as `?viewer=` (spec #1971). Staff's own looks are not
    recorded (activity/staff_looks.py)."""
    link = working_link(token)
    viewer = recording.viewer_id(request.query_params.get("viewer"))
    account = get_user(request._request)
    card_page = request.query_params.get("card")
    back = shared_download.back_from_card_page(card_page) if card_page else {}
    download = (
        shared_download.state(link, account, chat_address=request.query_params.get("at") == "chat")
        | back
    )
    preview = shared_download.plays_preview(link, account)
    page: dict[str, object] = {
        "video": video_address(token, preview=preview),
        "download": download,
    }
    staff = staff_looks.is_staff_look(request._request, viewer)
    if not staff:
        recording.record(
            Row.Kind.SHARED_OPENED,
            shared_video=link,
            user_agent=request.headers.get("User-Agent", ""),
            viewer=viewer,
        )
    if shared_question.asks(link):
        page["question"] = (
            shared_question.staff_state(link, account)
            if staff
            else shared_question.state(link, viewer, account)
        )
    return Response(page)


@require_safe
def shared_file(request: HttpRequest, token: str) -> HttpResponse | FileResponse:
    """The shared video itself, with no sign-in: the exact file the app keeps, or its preview
    copy (activity/shared_download.py:plays_preview), 503 until that is made."""
    link = working_link(token)
    key = link.attachment.file
    if shared_download.plays_preview(link, get_user(request)):
        key = preview_copy.settle_key(key)
        if not preview_copy.ready(key):
            return HttpResponse(status=503)
    if settings.SHARED_FILES_SENT_BY_CADDY:
        named = HttpResponse()
        named[SHARED_FILE_HEADER] = file_store.url(key)
        return named
    kind = mimetypes.guess_type(key)[0] or "video/mp4"
    return FileResponse(file_store.opened(key), content_type=kind)
