"""Keep the pictures of the Producer's requests under the size the AI model takes, where every
picture goes inside the request (Bedrock refuses one over 32 MB; spec #1745).

The pictures of a request are weighed as they are sent. When the next request would carry
more than `PRODUCER_PICTURES_MOST_MB`, the oldest pictures leave the conversation until at
most `PRODUCER_PICTURES_LEFT_MB` is left: one big step, rarely, so Claude's cached prefix is
written again once per step and the conversation stays word for word the same between steps.
A picture leaves the places it had then (`PictureLeft`), each saying so in one line; shown
again later, it is shown at its new place. The shop's photos and the answers the Producer is
about to read never leave. Where pictures go by uploaded file, nothing leaves."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from django.conf import settings

from chat import messages
from chat.models import Message, Session
from gateway import gateway
from gateway.anthropic_adapter import sends_pictures_inline
from gateway.models import ModelCall
from gateway.types import Happened, Image, Said, Shown, StepFinished, Summary, ToolUse
from jobs import notices

from . import picture_budget
from .models import PictureLeft

_MB = 1_000_000
_SOURCE = re.compile(r"(message|tool|step|note):([0-9]+)")
SEE_AGAIN = "Use read_ad, see, see_page or read_earlier_call to see a picture again."


@dataclass(frozen=True)
class Leaving:
    """The pictures that leave, by key, and the picture bytes of the request before and after."""

    keys: list[str]
    before: int
    after: int


def choose(
    conversation: Sequence[Happened],
    *,
    weigh: Callable[[Shown], int],
    most: int,
    down_to: int,
    stays: Callable[[Happened, Shown], bool],
) -> Leaving | None:
    """Which pictures of `conversation`, a request as it would be sent, leave so that it
    carries at most `most` picture bytes: none while it fits, otherwise the oldest that may
    leave until at most `down_to` is left. A picture shown twice is weighed once."""
    shown: dict[str, tuple[Happened, Shown]] = {}
    for item in conversation:
        for picture in item.pictures:
            shown.setdefault(picture.key, (item, picture))
    weights = {key: weigh(picture) for key, (_, picture) in shown.items()}
    before = sum(weights.values())
    if before <= most:
        return None
    left = before
    keys: list[str] = []
    for key, (item, picture) in shown.items():
        if left <= down_to:
            break
        if stays(item, picture):
            continue
        keys.append(key)
        left -= weights[key]
    return Leaving(keys, before, left) if keys else None


def make_room(session: Session, history: Sequence[Happened], rendered: Sequence[Happened]) -> bool:
    """Before a Producer turn: when `rendered`, the request about to be sent from `history`,
    carries too many picture bytes, the oldest pictures leave it for good. Says whether any
    left: the caller renders the request again. Claude's thinking written before the step
    is left out from then on, since the conversation it was written after has changed."""
    if not sends_pictures_inline():
        return False
    from .loop import _leave_thinking_through

    # The pictures the Producer is about to read: those its previous turn wasn't shown.
    previous = (
        ModelCall.objects.filter(
            session=session, purpose="produce", outcome=ModelCall.Outcome.SUCCEEDED
        )
        .order_by("created_at", "pk")
        .values_list("images", flat=True)
        .last()
    )
    if previous is None:
        return False
    owner_photos = {photo.file for photo in messages.owner_photos(session).values()}
    step = choose_step(
        history,
        rendered,
        seen={picture["key"] for picture in previous},
        owner_photos=owner_photos,
        weigh=weigh,
    )
    if step is None:
        return False
    leaving, places = step
    PictureLeft.objects.bulk_create(
        PictureLeft(session=session, source={kind: int(pk)}, label=picture.label, key=picture.key)
        for source_id, picture in places
        for kind, pk in [source_id.split(":")]
    )
    _leave_thinking_through(session, history)
    notices.record(
        session,
        notices.PICTURES_LEFT_FOR_ROOM,
        f"{len(leaving.keys)} pictures left the Producer's conversation to keep its request "
        f"under the size limit: {leaving.before / _MB:.1f} MB of pictures before, "
        f"{leaving.after / _MB:.1f} MB after.",
        Message.Level.INFO,
    )
    return True


def weigh(picture: Shown) -> int:
    """A picture's bytes inside the request, as sent."""
    return gateway.inline_size(Image(label=picture.label, key=picture.key))


def choose_step(
    history: Sequence[Happened],
    rendered: Sequence[Happened],
    *,
    seen: set[str],
    owner_photos: set[str],
    weigh: Callable[[Shown], int],
) -> tuple[Leaving, list[tuple[str, Shown]]] | None:
    """Which pictures leave `rendered`, the request about to be sent from `history`, when
    the previous request showed the pictures `seen`, and every place in `history` each leaves:
    its later "already shown" places too, so they don't show it instead."""
    reading = {picture.key for item in rendered for picture in item.pictures} - seen

    def stays(item: Happened, picture: Shown) -> bool:
        return picture.key in reading or is_shop_photo(item, picture, owner_photos)

    leaving = choose(
        rendered,
        weigh=weigh,
        most=int(settings.PRODUCER_PICTURES_MOST_MB * _MB),
        down_to=int(settings.PRODUCER_PICTURES_LEFT_MB * _MB),
        stays=stays,
    )
    if leaving is None:
        return None
    gone = set(leaving.keys)
    in_view = {item.source_id for item in rendered}
    places = [
        (str(item.source_id), picture)
        for item in history
        if item.source_id in in_view and _SOURCE.fullmatch(item.source_id or "")
        for picture in item.pictures
        if picture.key in gone
    ]
    return leaving, places


def is_shop_photo(item: Happened, picture: Shown, owner_photos: set[str]) -> bool:
    """The shop's own photos: its library pages and the owner's photos. The Producer checks
    every new scene against them."""
    from .producer_summary import _library_sheet_start

    return (
        picture.key in owner_photos
        or _library_sheet_start(picture) is not None
        or (isinstance(item, ToolUse) and item.tool in picture_budget.PAGE_TOOLS)
    )


def without_left(session: Session, history: Sequence[Happened]) -> list[Happened]:
    """`history` without the pictures that left it for room, each place saying so."""
    left: dict[str, set[str]] = {}
    for source, key in PictureLeft.objects.filter(session=session).values_list("source", "key"):
        ((kind, pk),) = source.items()
        left.setdefault(f"{kind}:{pk}", set()).add(key)
    return apply_left(history, left)


def apply_left(history: Sequence[Happened], left: dict[str, set[str]]) -> list[Happened]:
    """`history` without the pictures `left` by their place's source id, each place saying so."""
    if not left:
        return list(history)
    kept: list[Happened] = []
    for item in history:
        keys = left.get(item.source_id or "")
        if keys and not isinstance(item, Summary):
            stay = [picture for picture in item.pictures if picture.key not in keys]
            gone = [picture.label for picture in item.pictures if picture.key in keys]
            if gone:
                item = _with_line(item, stay, gone)
        kept.append(item)
    return kept


def _with_line(item: Said | ToolUse | StepFinished, stay: list[Shown], gone: list[str]) -> Happened:
    line = left_line(gone, _how_to_see_again(item))
    if isinstance(item, ToolUse):
        return item.model_copy(update={"pictures": stay, "result": f"{item.result}\n{line}"})
    return item.model_copy(update={"pictures": stay, "text": f"{item.text}\n{line}"})


def left_line(labels: Sequence[str], again: str) -> str:
    """What the Producer is told, in place of pictures that left for room."""
    one = len(labels) == 1
    named = labels[0] if one else f"{', '.join(labels[:-1])} and {labels[-1]}"
    has = "has" if one else "have"
    return (
        f"{named} {has} left the conversation to save room: each request to the AI model has "
        f"a size limit, so older pictures leave. {again}"
    )


def _how_to_see_again(item: Said | ToolUse | StepFinished) -> str:
    if isinstance(item, ToolUse):
        return picture_budget.recovery_hint(item)
    if isinstance(item, StepFinished) and item.scene_step_id is not None:
        return picture_budget.step_recovery_hint(item.scene_step_id)
    return SEE_AGAIN


def without_thinking(history: Sequence[Happened]) -> list[Happened]:
    """`history` with no thinking given back: what a request is after pictures left."""
    return [
        item.model_copy(update={"reasoning": []})
        if isinstance(item, ToolUse) and item.reasoning
        else item
        for item in history
    ]
