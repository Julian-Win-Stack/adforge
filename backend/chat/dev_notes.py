"""Dev notes (spec #1974): staff's one private note per chat, about its ads, with its own link.
Only staff answers carry it, and it is not a message, so the shop owner and the Producer never
see it. Each save remembers the ad and version on screen, so a later reader knows which video
the words are about. A thread holding the machine key reads the notes, with absolute links to
the note's page, the chat at that ad and version, the video, and its first scene's clip and
starting picture."""

from typing import Any
from urllib.parse import urlencode

from django.conf import settings
from django.core.validators import ProhibitNullCharactersValidator
from django.db import transaction
from django.db.models import QuerySet
from django.shortcuts import get_object_or_404
from rest_framework import permissions, serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.validators import ProhibitSurrogateCharactersValidator

from accounts.auth import signed_in
from adforge import file_store
from jobs.models import Job, ProducedItem

from .api import _session_for_view, made_on_stamp
from .models import ChatDevNote, DevNote, Session, sessions_visible_to
from .notes import MOST_NOTE_CHARACTERS


class NoteSerializer(serializers.Serializer[None]):
    """The chat's note, and what was on screen at the last typing: the ad by its number and its
    finished video by its version (null for an ad with none)."""

    ad = serializers.IntegerField(allow_null=True, default=None)
    version = serializers.IntegerField(allow_null=True, default=None)
    text = serializers.CharField(
        allow_blank=True,
        trim_whitespace=False,
        max_length=MOST_NOTE_CHARACTERS,
        validators=[ProhibitNullCharactersValidator(), ProhibitSurrogateCharactersValidator()],
    )


def _visible(request: Request) -> QuerySet[ChatDevNote]:
    return ChatDevNote.objects.filter(
        session__in=sessions_visible_to(signed_in(request))
    ).select_related("session__owner", "job", "finished")


def _base(request: Request) -> str:
    return (settings.PUBLIC_APP_URL or request.build_absolute_uri("/")).rstrip("/")


def _file_link(base: str, item: ProducedItem | None) -> str:
    if item is None or not item.file:
        return ""
    url = file_store.url(item.file)
    return url if url.startswith(("http://", "https://")) else f"{base}{url}"


def _clip(note: ChatDevNote) -> ProducedItem | None:
    """The clip of the video's first scene, or for an ad with no video, its newest clip."""
    clips = ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP).select_related("picture")
    if note.finished is not None:
        cuts = note.finished.cuts or []
        clip_id = cuts[0].get("clip") if cuts else None
        return clips.filter(pk=clip_id).first() if isinstance(clip_id, int) else None
    if note.job is None:
        return None
    return (
        clips.filter(job=note.job, scene__removed_at__isnull=True)
        .order_by("-created_at", "-pk")
        .first()
    )


def shown(note: ChatDevNote, request: Request) -> dict[str, Any]:
    """A note as staff and Claude threads read it. `ad`, `version`, `stamp` and the links are
    those of the video on screen at the last typing."""
    base = _base(request)
    session = note.session
    on_screen: dict[str, int] = {}
    if note.job is not None:
        on_screen["ad"] = note.job.number
        if note.finished is not None:
            on_screen["version"] = note.finished.version
    video = _file_link(base, note.finished)
    clip = _clip(note)
    chat = f"{base}/chats/{session.pk}"
    return {
        "id": str(session.pk),
        "machine": settings.MACHINE_NAME,
        "chat": {
            "id": str(session.pk),
            "name": session.name,
            "owner_email": session.owner.email if session.owner else None,
        },
        "ad": on_screen.get("ad"),
        "version": on_screen.get("version"),
        "text": note.text,
        "created_at": note.created_at.isoformat(),
        "updated_at": note.updated_at.isoformat(),
        "stamp": made_on_stamp(note.finished.made_on, note.finished.created_at)
        if note.finished
        else None,
        "links": {
            "page": f"{base}/dev-notes/{session.pk}",
            "chat": f"{chat}?{urlencode(on_screen)}" if on_screen else chat,
            "video": f"{video}#t=0" if video else "",
            "clip": _file_link(base, clip),
            "picture": _file_link(base, clip.picture if clip else None),
        },
    }


def _on_screen(
    session: Session, ad: int | None, version: int | None
) -> tuple[Job | None, ProducedItem | None]:
    """The ad and finished video a save names. One the chat doesn't have leaves both out: the
    words matter more than where they were typed."""
    job = None if ad is None else Job.objects.filter(session=session, number=ad).first()
    if job is None or version is None:
        return job, None
    finished = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD, version=version).first()
    return (job, finished) if finished else (None, None)


@api_view(["GET", "PUT"])
@permission_classes([permissions.IsAdminUser])
def session_dev_note(request: Request, session_id: str) -> Response:
    """{"note": the chat's dev note, null when it has none}. PUT {"text", "ad", "version"}:
    saves it, made the first time; blank text keeps the row but leaves the list."""
    session = _session_for_view(request, session_id)
    if request.method == "PUT":
        given = NoteSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        said = given.validated_data
        job, finished = _on_screen(session, said["ad"], said["version"])
        ChatDevNote.objects.update_or_create(
            session=session,
            defaults={
                "text": said["text"],
                "job": job,
                "finished": finished,
                "updated_by": signed_in(request),
            },
        )
    note = _visible(request).filter(session=session).first()
    return Response({"note": shown(note, request) if note else None})


@api_view(["GET"])
@permission_classes([permissions.IsAdminUser])
def dev_notes(request: Request) -> Response:
    """Every chat's dev note with text on this machine, newest first."""
    written = _visible(request).exclude(text__regex=r"^\s*$").order_by("-updated_at", "-pk")
    return Response([shown(note, request) for note in written])


@api_view(["GET", "DELETE"])
@permission_classes([permissions.IsAdminUser])
def dev_note(request: Request, session_id: str) -> Response:
    """GET: one chat's dev note, for its page and for a thread given its link. DELETE: removes
    it for good, with the chat's old notes it was made from, so no link opens it."""
    note = get_object_or_404(_visible(request), session=session_id)
    if request.method == "DELETE":
        with transaction.atomic():
            DevNote.objects.filter(job__session=note.session).delete()
            note.delete()
        return Response(status=204)
    return Response(shown(note, request))


@api_view(["GET"])
@permission_classes([permissions.IsAdminUser])
def old_dev_note(request: Request, old_id: int) -> Response:
    """A link from when notes were per scene or version: the note of that old note's chat."""
    old = get_object_or_404(DevNote.objects.select_related("job"), pk=old_id)
    note = get_object_or_404(_visible(request), session=old.job.session_id)
    return Response(shown(note, request))
