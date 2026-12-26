"""Sending a stored file to someone who isn't signed in, from an address under /shared/."""

import mimetypes
import re

from django.conf import settings
from django.http import FileResponse, HttpRequest, HttpResponse

from . import file_store

# Behind the cloud machine's Caddy, Django names the file in this header and Caddy sends it
# (deploy/Caddyfile), so phones get the byte ranges they need to play a video as it loads.
SHARED_FILE_HEADER = "X-Shared-File"
_RANGE = re.compile(r"bytes=(\d+)-(\d*)")


def send(request: HttpRequest, key: str) -> HttpResponse | FileResponse:
    """The stored file. Where there is no Caddy, Django sends it, with the one byte range a
    player asks for."""
    if settings.SHARED_FILES_SENT_BY_CADDY:
        named = HttpResponse()
        named[SHARED_FILE_HEADER] = file_store.url(key)
        return named
    kind = mimetypes.guess_type(key)[0] or "video/mp4"
    asked = _RANGE.fullmatch(request.headers.get("Range", ""))
    stored = file_store.opened(key)
    size = stored.size
    if asked is None or int(asked[1]) >= size:
        whole = FileResponse(stored, content_type=kind)
        whole["Accept-Ranges"] = "bytes"
        return whole
    first = int(asked[1])
    last = min(int(asked[2]), size - 1) if asked[2] else size - 1
    with stored:
        stored.seek(first)
        part = HttpResponse(stored.read(max(last - first + 1, 0)), status=206, content_type=kind)
    part["Accept-Ranges"] = "bytes"
    part["Content-Range"] = f"bytes {first}-{last}/{size}"
    return part
