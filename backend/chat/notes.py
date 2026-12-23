"""Staff notes (#1749): one private text and any number of statuses per chat that only staff
read and write, for faults to fix later and where each chat stands. Nothing else the app answers
carries them, and they are not messages, so the shop owner and the Producer never see them.
Staff make the statuses themselves (`statuses`, `staff_status`) and can put them on folders
too (`folder_statuses`)."""

from typing import Any

from django.contrib.auth.models import User
from django.core.validators import ProhibitNullCharactersValidator
from django.db import transaction
from django.db.models import Count, Max, Q, QuerySet
from django.db.models.functions import Lower
from django.shortcuts import get_object_or_404
from rest_framework import permissions, serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.validators import ProhibitSurrogateCharactersValidator

from accounts.auth import signed_in
from outreach import chats as outreach_chats

from .api import _session_for_view
from .models import (
    MOST_STATUS_CHARACTERS,
    Session,
    StaffNote,
    StaffStatus,
    folders_of,
    sessions_visible_to,
)

# The two statuses the outreach reads and sets, by name (migration 0056): the ads of a chat
# with the first go in a draft to its shop, and Send changes it to the second.
READY_TO_SEND = "Ready to send"
ALREADY_SENT = "Already sent"

# Far more than a list of faults needs; keeps one runaway paste from filling a row.
MOST_NOTE_CHARACTERS = 100_000


class NoteSerializer(serializers.Serializer[None]):
    """Either key may be left out: what is left out stays as it was."""

    text = serializers.CharField(
        required=False,
        allow_blank=True,
        trim_whitespace=False,
        max_length=MOST_NOTE_CHARACTERS,
        validators=[ProhibitNullCharactersValidator(), ProhibitSurrogateCharactersValidator()],
    )
    # Ids, not checked one by one: an id another staff page just removed is dropped, so a
    # page that still shows it can keep saving.
    statuses = serializers.ListField(child=serializers.IntegerField(), required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if not attrs:
            raise serializers.ValidationError("Send text, statuses or both.")
        return attrs


def _shown(note: StaffNote | None) -> dict[str, Any]:
    if note is None:
        return {"text": "", "statuses": [], "updated_at": None}
    return {
        "text": note.text,
        "statuses": [one.pk for one in note.ordered_statuses()],
        "updated_at": note.updated_at.isoformat(),
    }


@api_view(["GET", "PUT"])
@permission_classes([permissions.IsAdminUser])
def session_note(request: Request, session_id: str) -> Response:
    """GET: this chat's note and statuses (StaffStatus ids), blank when it has none.
    PUT {"text", "statuses"}: saves what was sent; the statuses sent replace the chat's, and an
    empty list clears them."""
    session = _session_for_view(request, session_id)
    note = StaffNote.objects.filter(session=session).first()
    if request.method == "GET":
        return Response(_shown(note))
    was_ready = note is not None and ready_to_send(note)
    given = NoteSerializer(data=request.data)
    given.is_valid(raise_exception=True)
    changes = dict(given.validated_data)
    statuses = changes.pop("statuses", None)
    with transaction.atomic():
        note, _ = StaffNote.objects.update_or_create(
            session=session, defaults={**changes, "updated_by": signed_in(request)}
        )
        if statuses is not None:
            note.statuses.set(StaffStatus.objects.filter(pk__in=statuses))
            if ready_to_send(note) != was_ready:
                outreach_chats.ready_changed(session)
    return Response(_shown(note))


def ready_to_send(note: StaffNote) -> bool:
    """Whether the chat's ads wait to be sent to its shop."""
    names = {one.name.casefold() for one in note.ordered_statuses()}
    return READY_TO_SEND.casefold() in names and ALREADY_SENT.casefold() not in names


def ready_sessions() -> QuerySet[Session]:
    """Every chat that is ready_to_send and not hidden."""
    waiting = StaffNote.objects.filter(statuses__name__iexact=READY_TO_SEND).exclude(
        statuses__name__iexact=ALREADY_SENT
    )
    return Session.objects.filter(staff_note__in=waiting, deleted_at__isnull=True)


def mark_ready(session: Session) -> None:
    """The chat's ads are finished and wait to be sent to its shop, unless staff gave the chat
    a status: then that stays, alone."""
    with transaction.atomic():
        note, _ = StaffNote.objects.get_or_create(session=session)
        if note.statuses.exists():
            return
        note.statuses.add(_status(READY_TO_SEND, StaffStatus.Tone.BLUE))
        outreach_chats.ready_changed(session)


def _status(name: str, tone: StaffStatus.Tone) -> StaffStatus:
    """The status with this name, made again if staff removed it."""
    found = StaffStatus.objects.filter(name__iexact=name).first()
    if found is not None:
        return found
    last = StaffStatus.objects.aggregate(last=Max("position"))["last"] or 0
    return StaffStatus.objects.create(name=name, tone=tone, position=last + 1)


def mark_sent(session: Session, by: User | None) -> None:
    """The chat's ads went to the shop: Ready to send becomes Already sent, and its other
    statuses stay."""
    with transaction.atomic():
        sent = _status(ALREADY_SENT, StaffStatus.Tone.VIOLET)
        note, _ = StaffNote.objects.update_or_create(session=session, defaults={"updated_by": by})
        note.statuses.remove(*StaffStatus.objects.filter(name__iexact=READY_TO_SEND))
        note.statuses.add(sent)


@api_view(["GET"])
@permission_classes([permissions.IsAdminUser])
def notes(request: Request) -> Response:
    """Every visible chat whose note has text or a status, newest first, for an agent
    holding the machine key to read and fix. Statuses are given by name, in the menu's order."""
    written = (
        StaffNote.objects.filter(session__in=sessions_visible_to(signed_in(request)))
        .annotate(status_count=Count("statuses"))
        .exclude(Q(text__regex=r"^\s*$") & Q(status_count=0))
        .select_related("session__owner")
        .prefetch_related("statuses")
        .order_by("-updated_at")
    )
    return Response(
        [
            {
                "session": str(note.session_id),
                "name": note.session.name,
                "owner_email": note.session.owner.email if note.session.owner else None,
                "text": note.text,
                "statuses": [one.name for one in note.ordered_statuses()],
                "updated_at": note.updated_at.isoformat(),
            }
            for note in written
        ]
    )


class StatusSerializer(serializers.ModelSerializer[StaffStatus]):
    """A status's name is trimmed and may not be blank or another status's name in any
    letters. A new one left without a colour takes the first colour no status has."""

    name = serializers.CharField(max_length=MOST_STATUS_CHARACTERS)

    class Meta:
        model = StaffStatus
        fields = ["id", "name", "tone"]
        extra_kwargs = {"tone": {"required": False}}

    def validate_name(self, name: str) -> str:
        others = StaffStatus.objects.annotate(lower=Lower("name")).filter(lower=name.lower())
        if self.instance is not None:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            raise serializers.ValidationError("Another status has this name.")
        return name

    def create(self, validated_data: dict[str, Any]) -> StaffStatus:
        if "tone" not in validated_data:
            taken = set(StaffStatus.objects.values_list("tone", flat=True))
            free = [tone for tone in StaffStatus.Tone.values if tone not in taken]
            validated_data["tone"] = free[0] if free else StaffStatus.Tone.GREY
        last = StaffStatus.objects.aggregate(last=Max("position"))["last"]
        validated_data["position"] = 0 if last is None else last + 1
        return super().create(validated_data)


class StatusIdsSerializer(serializers.Serializer[None]):
    # Ids, not checked one by one: an id another staff page just removed is dropped.
    statuses = serializers.ListField(child=serializers.IntegerField())


@api_view(["PUT"])
@permission_classes([permissions.IsAdminUser])
def folder_statuses(request: Request, folder_id: str) -> Response:
    """PUT {"statuses": [ids]}: the folder's statuses become these; an empty list clears
    them. Answers the folder's statuses by id, in the menu's order."""
    found = get_object_or_404(folders_of(signed_in(request)), pk=folder_id)
    given = StatusIdsSerializer(data=request.data)
    given.is_valid(raise_exception=True)
    found.staff_statuses.set(StaffStatus.objects.filter(pk__in=given.validated_data["statuses"]))
    return Response({"statuses": [one.pk for one in found.staff_statuses.all()]})


@api_view(["GET", "POST"])
@permission_classes([permissions.IsAdminUser])
def statuses(request: Request) -> Response:
    """GET: every status staff can put on a chat, in order. POST {"name", "tone"?}: adds one
    at the end."""
    if request.method == "GET":
        return Response(StatusSerializer(StaffStatus.objects.all(), many=True).data)
    given = StatusSerializer(data=request.data)
    given.is_valid(raise_exception=True)
    given.save()
    return Response(given.data, status=status.HTTP_201_CREATED)


@api_view(["PATCH", "DELETE"])
@permission_classes([permissions.IsAdminUser])
def staff_status(request: Request, status_id: int) -> Response:
    """PATCH {"name"?, "tone"?}: renames or recolours a status. DELETE: removes it; the chats
    that had it keep their note and their other statuses."""
    found = get_object_or_404(StaffStatus, pk=status_id)
    if request.method == "DELETE":
        found.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    given = StatusSerializer(found, data=request.data, partial=True)
    given.is_valid(raise_exception=True)
    given.save()
    return Response(given.data)
