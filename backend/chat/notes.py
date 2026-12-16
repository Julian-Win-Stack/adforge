"""Staff notes (#1749): one private text per chat that only staff read and write, for
faults to fix later. Nothing else the app answers carries them, and they are not messages,
so the shop owner and the Producer never see them."""

from typing import Any

from django.core.validators import ProhibitNullCharactersValidator
from django.db.models import Q
from rest_framework import permissions, serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.validators import ProhibitSurrogateCharactersValidator

from accounts.auth import signed_in

from .api import _session_for_view
from .models import StaffNote, sessions_visible_to

# Far more than a list of faults needs; keeps one runaway paste from filling a row.
MOST_NOTE_CHARACTERS = 100_000


class NoteSerializer(serializers.Serializer[None]):
    text = serializers.CharField(
        allow_blank=True,
        trim_whitespace=False,
        max_length=MOST_NOTE_CHARACTERS,
        validators=[ProhibitNullCharactersValidator(), ProhibitSurrogateCharactersValidator()],
    )


def _shown(note: StaffNote | None) -> dict[str, Any]:
    if note is None:
        return {"text": "", "updated_at": None}
    return {"text": note.text, "updated_at": note.updated_at.isoformat()}


@api_view(["GET", "PUT"])
@permission_classes([permissions.IsAdminUser])
def session_note(request: Request, session_id: str) -> Response:
    """GET: this chat's note, blank when it has none. PUT {"text"}: saves it."""
    session = _session_for_view(request, session_id)
    if request.method == "GET":
        return Response(_shown(StaffNote.objects.filter(session=session).first()))
    given = NoteSerializer(data=request.data)
    given.is_valid(raise_exception=True)
    note, _ = StaffNote.objects.update_or_create(
        session=session,
        defaults={"text": given.validated_data["text"], "updated_by": signed_in(request)},
    )
    return Response(_shown(note))


@api_view(["GET"])
@permission_classes([permissions.IsAdminUser])
def notes(request: Request) -> Response:
    """Every visible chat's note that isn't blank, newest first, for an agent holding the
    machine key to read and fix."""
    written = (
        StaffNote.objects.filter(session__in=sessions_visible_to(signed_in(request)))
        .exclude(Q(text__regex=r"^\s*$"))
        .select_related("session__owner")
        .order_by("-updated_at")
    )
    return Response(
        [
            {
                "session": str(note.session_id),
                "name": note.session.name,
                "owner_email": note.session.owner.email if note.session.owner else None,
                "text": note.text,
                "updated_at": note.updated_at.isoformat(),
            }
            for note in written
        ]
    )
