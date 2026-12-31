"""What the ideas wait shows the shop owner (spec #1567): the steps of the chat's newest page
read, each with what the app has found so far, for GET /api/sessions/<id>/ideas-wait/.

Every value is what the app really has at the moment of asking: the facts the read saved as it
found them (agents/read_progress.py), the photos it kept and whether each is in the ad's
library. None means there is nothing to tell, and the page shows its plain working row."""

import io
import logging
from hashlib import sha256
from typing import Any, Literal
from urllib.parse import urlsplit

import PIL.Image
from PIL import ImageOps

from adforge import file_store
from agents import read_progress
from agents.models import COMPARE_PRODUCT_PAGES, STILL_READING, ToolCall
from agents.producer_page import ReadPage
from jobs.library import PagePhoto
from jobs.models import ProductPhoto

from . import owner_wait
from .models import Message, Session

logger = logging.getLogger(__name__)

type State = Literal["waiting", "active", "done"]

# The long side of a kept photo's small version, in pixels: the page shows it at 64.
SMALL_SIDE = 256
# The most option or colour names a chip lists before "…".
MOST_NAMES = 3


def for_session(session: Session) -> dict[str, Any] | None:
    """The ideas wait's steps for `session`, or None when there is nothing to tell: no ideas
    wait, or a newest read that isn't a single page read from its link, or one that failed."""
    if owner_wait.for_poll(session) is None:
        return None
    calls = ToolCall.objects.filter(
        session=session, tool__in=(ReadPage.name, COMPARE_PRODUCT_PAGES)
    ).order_by("-created_at", "-pk")
    call = calls.first()
    if call is None or call.tool != ReadPage.name:
        return None
    # A call answered while its page was still being read isn't the end of the read.
    finished = call.finished_at is not None and call.asked_about != STILL_READING
    if finished and call.answer != "made":
        return None
    if session.messages.filter(
        role=Message.Role.USER, pasted_page=True, seq__gt=call.read_up_to or 0
    ).exists():
        return None
    # The facts are kept with the call that started the read, which later ones wait for.
    for earlier in calls[1:]:
        if read_progress.facts_of(call) or earlier.asked_about != STILL_READING:
            break
        call = earlier
    facts = read_progress.facts_of(call)
    page_done = finished or bool(facts.get(read_progress.PAGE_DONE))
    text_done = finished or bool(facts.get(read_progress.TEXT_DONE))
    photos_done = finished or bool(facts.get(read_progress.PHOTOS_DONE))
    return {
        "page": {
            "state": _state(page_done, started=True),
            "site": _site(str(call.arguments.get("link", ""))),
            "name": str(facts.get(read_progress.NAME) or "") if page_done else "",
        },
        "text": {"state": _state(text_done, started=page_done), "facts": _chips(facts)},
        "photos": _photos(call, facts, started=page_done, done=photos_done),
        "ideas": {"state": _state(False, started=photos_done)},
        "card": session.ideas_card_words,
    }


def _state(done: bool, *, started: bool) -> State:
    if done:
        return "done"
    return "active" if started else "waiting"


def _site(link: str) -> str:
    host = urlsplit(link).hostname or ""
    return host.removeprefix("www.")


def _chips(facts: dict[str, Any]) -> list[str]:
    """Only facts the app read: the rating as it words it, the reviews it kept, and the
    colours or options the photo picker named."""
    chips = []
    if rating := str(facts.get(read_progress.RATING) or ""):
        chips.append(rating)
    if reviews := int(facts.get(read_progress.REVIEWS) or 0):
        chips.append(f"{reviews} {'review' if reviews == 1 else 'reviews'} read")
    options = list(facts.get(read_progress.OPTIONS) or [])
    colours = list(facts.get(read_progress.COLOURS) or [])
    if options:
        chips.append(_names(options, "option", "options"))
    elif colours:
        chips.append(_names(colours, "colour", "colours"))
    return chips[:3]


def _names(names: list[str], one: str, many: str) -> str:
    shown = ", ".join(names[:MOST_NAMES]) + (", …" if len(names) > MOST_NAMES else "")
    return f"{len(names)} {one if len(names) == 1 else many}: {shown}"


def _photos(call: ToolCall, facts: dict[str, Any], *, started: bool, done: bool) -> dict[str, Any]:
    kept = _kept_photos(call)
    picked = facts.get(read_progress.KEPT, facts.get(read_progress.PICKED))
    if picked is None and done:
        picked = len(kept)
    in_library = _in_library(call, kept)
    return {
        "state": _state(done, started=started),
        "on_page": facts.get(read_progress.ON_PAGE),
        "picked": picked,
        "shown": [
            {"url": file_store.url(small), "noted": photo.position in in_library}
            for photo in kept
            if (small := _small(photo)) is not None
        ],
    }


def _kept_photos(call: ToolCall) -> list[ProductPhoto]:
    if call.job is None:
        return []
    return list(
        ProductPhoto.objects.filter(
            product_id=call.job.product_id, from_video=None, from_customer=False
        )
        .exclude(source_url="")
        .order_by("position")
    )


def _in_library(call: ToolCall, kept: list[ProductPhoto]) -> set[int]:
    if call.job is None or not kept:
        return set()
    sources = call.job.product.library.values_list("source", flat=True)
    wanted = {photo.position: PagePhoto(photo=photo.position).model_dump() for photo in kept}
    found = list(sources)
    return {position for position, source in wanted.items() if source in found}


def _small(photo: ProductPhoto) -> str | None:
    """The key of a small version of `photo`, made the first time it is asked for; None when
    its file can't be read as a picture, as the page then shows one picture fewer."""
    name = f"small/{sha256(photo.file.encode()).hexdigest()[:24]}-{SMALL_SIDE}.jpg"
    try:
        return file_store.save_once(
            name, lambda: _smaller(file_store.read(photo.file)), whole=file_store.whole_picture
        )
    except OSError, ValueError, PIL.Image.DecompressionBombError:
        logger.warning("No small version of photo %s", photo.pk, exc_info=True)
        return None


def _smaller(data: bytes) -> bytes:
    with PIL.Image.open(io.BytesIO(data)) as opened:
        picture = ImageOps.exif_transpose(opened).convert("RGB")
    picture.thumbnail((SMALL_SIDE, SMALL_SIDE))
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=85)
    return out.getvalue()
