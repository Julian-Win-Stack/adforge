"""Dev notes (spec #1974): staff's private notes on one spot of an ad, a scene of one finished
video or the whole ad, each with its own link. Only staff answers carry them, and they are not
messages, so the shop owner and the Producer never see them. A thread holding the machine key
reads them, with absolute links to the note's page, the chat at that spot, the video from the
scene's start, and the scene's clip and starting picture."""

from typing import Any
from urllib.parse import urlencode

from django.conf import settings
from django.core.validators import ProhibitNullCharactersValidator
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

from .api import _session_for_view, scene_spans
from .models import DevNote, sessions_visible_to
from .notes import MOST_NOTE_CHARACTERS


class SpotSerializer(serializers.Serializer[None]):
    """One spot's note: the ad by its number, the finished video by its version (null for an
    ad with none), the scene as numbered in that video (null for the whole ad), and the text."""

    ad = serializers.IntegerField(min_value=1)
    version = serializers.IntegerField(min_value=1, allow_null=True)
    scene = serializers.IntegerField(min_value=1, allow_null=True)
    text = serializers.CharField(
        allow_blank=True,
        trim_whitespace=False,
        max_length=MOST_NOTE_CHARACTERS,
        validators=[ProhibitNullCharactersValidator(), ProhibitSurrogateCharactersValidator()],
    )


def _written(notes: QuerySet[DevNote]) -> QuerySet[DevNote]:
    return (
        notes.exclude(text__regex=r"^\s*$")
        .select_related("job__session__owner", "finished")
        .order_by("-updated_at", "-pk")
    )


def _base(request: Request) -> str:
    return (settings.PUBLIC_APP_URL or request.build_absolute_uri("/")).rstrip("/")


def _file_link(base: str, item: ProducedItem | None) -> str:
    if item is None or not item.file:
        return ""
    url = file_store.url(item.file)
    return url if url.startswith(("http://", "https://")) else f"{base}{url}"


def _clip(note: DevNote) -> ProducedItem | None:
    """The clip the note's scene plays: the one cut into its video, or for an ad with no
    video, the scene's newest. A whole-ad note shows the video's first scene."""
    if note.finished is not None:
        cuts = note.finished.cuts or []
        cut = next(
            (one for one in cuts if note.scene is None or int(one["scene"]) == note.scene), None
        )
        clip_id = cut.get("clip") if cut else None
        if not isinstance(clip_id, int):
            return None
        return (
            ProducedItem.objects.filter(pk=clip_id, kind=ProducedItem.Kind.CLIP)
            .select_related("picture")
            .first()
        )
    clips = ProducedItem.objects.filter(
        job=note.job, kind=ProducedItem.Kind.CLIP, scene__removed_at__isnull=True
    )
    if note.scene is not None:
        clips = clips.filter(scene__number=note.scene)
    return clips.select_related("picture").order_by("-created_at", "-pk").first()


def stamp(finished: ProducedItem | None) -> dict[str, str] | None:
    """Where and from which code a finished video was made, and when; None before it was kept."""
    if finished is None or not finished.made_on:
        return None
    made = finished.made_on
    return {
        "machine": str(made.get("machine", "")),
        "branch": str(made.get("branch", "")),
        "commit": str(made.get("commit", "")),
        "at": finished.created_at.isoformat(),
    }


def shown(note: DevNote, request: Request) -> dict[str, Any]:
    """A note as staff and Claude threads read it."""
    base = _base(request)
    session = note.job.session
    ad = note.job.number
    version = note.finished.version if note.finished else None
    start: float | None = None
    end: float | None = None
    if note.finished is not None:
        spans = scene_spans(note.finished.cuts or [])
        if note.scene is None:
            start, end = 0.0, note.finished.seconds
        elif note.scene in spans:
            start, end = spans[note.scene]
    query: dict[str, int] = {"ad": ad}
    if version is not None:
        query["version"] = version
    if note.scene is not None:
        query["scene"] = note.scene
    video = _file_link(base, note.finished)
    if video:
        video = f"{video}#t={start or 0:g}"
    clip = _clip(note)
    return {
        "id": note.pk,
        "machine": settings.MACHINE_NAME,
        "chat": {
            "id": str(session.pk) if session else None,
            "name": session.name if session else "",
            "owner_email": session.owner.email if session and session.owner else None,
        },
        "ad": ad,
        "version": version,
        "scene": note.scene,
        "start": start,
        "end": end,
        "text": note.text,
        "created_at": note.created_at.isoformat(),
        "updated_at": note.updated_at.isoformat(),
        "stamp": stamp(note.finished),
        "links": {
            "page": f"{base}/dev-notes/{note.pk}",
            "chat": f"{base}/chats/{session.pk}?{urlencode(query)}" if session else "",
            "video": video,
            "clip": _file_link(base, clip),
            "picture": _file_link(base, clip.picture if clip else None),
        },
    }


@api_view(["GET", "PUT"])
@permission_classes([permissions.IsAdminUser])
def session_dev_notes(request: Request, session_id: str) -> Response:
    """GET: the chat's dev notes with text. PUT {"ad", "version", "scene", "text"}: saves the
    note of that spot, made the first time; blank text keeps the row but leaves the lists."""
    session = _session_for_view(request, session_id)
    if request.method == "GET":
        found = _written(DevNote.objects.filter(job__session=session))
        return Response([shown(note, request) for note in found])
    given = SpotSerializer(data=request.data)
    given.is_valid(raise_exception=True)
    spot = given.validated_data
    job = Job.objects.filter(session=session, number=spot["ad"]).first()
    if job is None:
        raise serializers.ValidationError({"ad": "This chat has no such ad."})
    finished = None
    if spot["version"] is not None:
        finished = job.produced.filter(
            kind=ProducedItem.Kind.FINISHED_AD, version=spot["version"]
        ).first()
        if finished is None:
            raise serializers.ValidationError({"version": "This ad has no such version."})
    note, _ = DevNote.objects.update_or_create(
        job=job,
        finished=finished,
        scene=spot["scene"],
        defaults={"text": spot["text"], "updated_by": signed_in(request)},
    )
    note = DevNote.objects.select_related("job__session__owner", "finished").get(pk=note.pk)
    return Response(shown(note, request))


def _visible(request: Request) -> QuerySet[DevNote]:
    return DevNote.objects.filter(job__session__in=sessions_visible_to(signed_in(request)))


@api_view(["GET"])
@permission_classes([permissions.IsAdminUser])
def dev_notes(request: Request) -> Response:
    """Every dev note with text on this machine, newest first."""
    return Response([shown(note, request) for note in _written(_visible(request))])


@api_view(["GET"])
@permission_classes([permissions.IsAdminUser])
def dev_note(request: Request, note_id: int) -> Response:
    """One dev note, for its page and for a thread given its link."""
    note = get_object_or_404(
        _visible(request).select_related("job__session__owner", "finished"), pk=note_id
    )
    return Response(shown(note, request))
