"""The bench's one API call (ticket #1598): a chat as a set, for `bench_fetch`."""

from django.conf import settings
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.request import Request
from rest_framework.response import Response

from bench import download, sets
from chat.models import Session


@api_view(["GET"])
@permission_classes([permissions.IsAdminUser])
def bench_set(request: Request, session_id: str) -> Response | FileResponse:
    """The chat as the set `bench_save` writes, in one tar archive. `?clips=0` leaves video
    files out; `?while_working=1` takes a chat that is still working, read in one snapshot.
    Staff only (the machine key acts as staff), and only where shop owners don't use the
    app (no AD_LIMIT_FROM, as bench.safety checks); a working chat is refused with the reason."""
    if settings.AD_LIMIT_FROM:
        # A machine that serves shop owners never hands out a chat's rows (the owner's
        # account included), whoever asks.
        raise Http404
    session = get_object_or_404(Session, pk=session_id)
    try:
        packed = download.archive(
            str(session.pk),
            clips=request.query_params.get("clips", "1") != "0",
            while_working=request.query_params.get("while_working") == "1",
        )
    except sets.Refused as refused:
        return Response({"detail": str(refused)}, status=status.HTTP_409_CONFLICT)
    return FileResponse(
        packed,
        as_attachment=True,
        filename=f"bench-set-{session.pk}.tar",
        content_type="application/x-tar",
    )
