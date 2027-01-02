"""Share links to each ad's newest finished video in a chat, for staff to paste into the
emails that send shops their ads (#1755)."""

import uuid
from collections.abc import Iterable
from datetime import datetime

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import permissions
from rest_framework.decorators import api_view, permission_classes
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.auth import signed_in
from jobs.models import ProducedItem

from .models import Attachment, Message, Session, SharedVideo, sessions_visible_to
from .sharing import watch_link


def newest_ad_files(sessions: Iterable[Session]) -> dict[uuid.UUID, list[str]]:
    """Per chat, the file of each ad's newest finished video (highest version, then highest
    pk, as `chat.marked_fixes.prepare` picks), in ad-number order. Dropped ads and ads with no
    finished video are left out, and so are chats with none. One query for all chats."""
    finished = (
        ProducedItem.objects.filter(
            job__session__in=list(sessions),
            job__dropped_at__isnull=True,
            kind=ProducedItem.Kind.FINISHED_AD,
            scene__isnull=True,
        )
        .exclude(file="")
        .order_by("job__session_id", "job__number", "job__created_at", "job_id", "version", "pk")
        .values_list("job__session_id", "job_id", "file")
    )
    newest: dict[uuid.UUID, dict[uuid.UUID, str]] = {}
    for session_id, job_id, key in finished:
        # Ordered oldest version first, so the last one seen per ad is its newest.
        newest.setdefault(session_id, {})[job_id] = key
    return {session_id: list(ads.values()) for session_id, ads in newest.items()}


def shared_videos(session: Session, made_by: User | None) -> list[SharedVideo]:
    """The working share link of each ad's newest video, in ad-number order, made now for a
    video not shared yet. An ad whose video the chat never showed has no link."""
    links = []
    for key in newest_ad_files([session]).get(session.pk, []):
        with transaction.atomic():
            # The video as the Producer showed it in the chat; one share at a time, as
            # chat.sharing.share does, so two clicks can't make two links.
            shown = (
                Attachment.objects.select_for_update()
                .filter(
                    message__session=session,
                    message__role=Message.Role.AGENT,
                    kind=Attachment.Kind.VIDEO,
                    file=key,
                )
                .order_by("-message__seq", "-position")
                .first()
            )
            if shown is None:
                continue
            links.append(_working_link(shown, made_by))
    return links


def newest_shown(
    session: Session, ads: Iterable[uuid.UUID], *, until: datetime | None = None
) -> dict[uuid.UUID, Attachment]:
    """For each of these ads, the newest of its finished videos that the chat has shown (by
    `until`, when given), with its message. An ad whose finished videos the
    chat has not shown yet is left out."""
    ad_of = dict(
        ProducedItem.objects.filter(
            job__in=list(ads), kind=ProducedItem.Kind.FINISHED_AD, scene__isnull=True
        )
        .exclude(file="")
        .values_list("file", "job_id")
    )
    shown = (
        Attachment.objects.filter(
            message__session=session,
            message__role=Message.Role.AGENT,
            kind=Attachment.Kind.VIDEO,
            file__in=list(ad_of),
        )
        .select_related("message")
        .order_by("message__seq", "position")
    )
    if until is not None:
        shown = shown.filter(message__created_at__lte=until)
    # Ordered oldest first, so the last one seen per ad is its newest.
    return {ad_of[video.file]: video for video in shown}


def link_made_by_app(video: Attachment) -> SharedVideo:
    """The video's working share link, made now if it has none. No maker is saved on one the
    app makes, so it never counts as the shop sharing its ad."""
    with transaction.atomic():
        return _working_link(Attachment.objects.select_for_update().get(pk=video.pk), None)


def link_unless_stopped(video: Attachment) -> SharedVideo | None:
    """As link_made_by_app, but None for a video someone stopped sharing, until it is shared
    again."""
    with transaction.atomic():
        locked = Attachment.objects.select_for_update().get(pk=video.pk)
        links = locked.shared_links.all()
        if links.exists() and not links.filter(stopped_at__isnull=True).exists():
            return None
        return _working_link(locked, None)


def _working_link(shown: Attachment, made_by: User | None) -> SharedVideo:
    """Call it with the attachment locked, so two calls can't make two links."""
    working = shown.shared_links.filter(stopped_at__isnull=True).first()
    return working or SharedVideo.objects.create(attachment=shown, made_by=made_by)


@api_view(["POST"])
@permission_classes([permissions.IsAdminUser])
def copy_ad_links(request: Request, session_id: str) -> Response:
    """Staff: the share link of each ad's newest video in the chat, in ad-number order, made
    now for any not shared yet (#1755)."""
    session = get_object_or_404(sessions_visible_to(signed_in(request)), pk=session_id)
    base = settings.PUBLIC_APP_URL or request.build_absolute_uri("/")
    shared = shared_videos(session, signed_in(request))
    return Response({"links": [watch_link(base, one) for one in shared]})
