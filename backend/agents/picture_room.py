"""Keep the pictures of the Producer's requests under the size the AI model takes, where every
picture goes inside the request (Bedrock refuses one over 32 MB; spec #1745).

The pictures of a request are weighed as they are sent. When the next request would carry
more than `PRODUCER_PICTURES_MOST_MB`, pictures leave the conversation in the order `choose`
gives until at most `PRODUCER_PICTURES_LEFT_MB` is left: one big step, rarely, so Claude's
cached prefix is written again once per step and the conversation stays word for word the
same between steps. A last net then weighs the whole request: over `PRODUCER_REQUEST_MOST_MB`,
more leave, the pictures the Producer is about to read last. A picture leaves the places it
had then (`PictureLeft`), each saying so in one line with the free call that shows it again;
shown again later, it is shown at its new place. The shop's photos never leave. Where
pictures go by uploaded file, nothing leaves for room.

A picture whose file was deleted (old clip snapshots go every night, #1751) leaves the same
way before any turn, by file or inside the request: it can't be sent, and the call that
showed it shows it again, cut anew."""

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from django.conf import settings

from adforge import file_store
from chat import messages
from chat.models import Message, Session
from gateway import gateway
from gateway.anthropic_adapter import request_bytes, sends_pictures_inline
from gateway.models import ModelCall
from gateway.types import Happened, Image, Said, Shown, StepFinished, Summary, ToolUse
from jobs import clip_judge, notices
from jobs.models import ProducedItem, SceneStep
from jobs.picture_rules import with_picture_answer_detail

from . import picture_budget
from .models import PictureLeft

_MB = 1_000_000
_SOURCE = re.compile(r"(message|tool|step|note):([0-9]+)")
SEE_AGAIN = "Use read_ad, see, see_page or read_earlier_call to see a picture again."

# The groups pictures leave in (spec #1745), each oldest first: pictures shown once to check a
# result; drawings a newer one of the same scene replaced; other pictures; the newest drawing
# of a scene that has its clip, only down to `PRODUCER_PICTURES_CURRENT_MB`; the newest drawing
# of a scene still being made, only while the request is over the upper line; and, at the last
# net only, the pictures the Producer is about to read. "oldest" puts every picture that may
# leave in one group instead.
STAYS, JUDGED_ONCE, REPLACED, OTHER, CURRENT_DONE, CURRENT, NEW = range(7)
_LEAVING_ORDER = (JUDGED_ONCE, REPLACED, OTHER, CURRENT_DONE, CURRENT, NEW)
# Labels code gives a picture shown once to check a result: clip and ad frames, words-page
# previews, end-card previews and close frames.
_JUDGED_ONCE = re.compile(
    r"Frames? at|Words page|words at|End card|Close frame|Whole starting picture", re.IGNORECASE
)
_DRAWING = re.compile(r"starting picture|end picture", re.IGNORECASE)
_SCENE_ENDS = frozenset({"keep_clip", "give_up", "reuse_clip", "use_owner_footage"})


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
    floors: Mapping[int, int],
    group: Callable[[Happened, Shown], int],
) -> Leaving | None:
    """Which pictures of `conversation`, a request as it would be sent, leave so that it
    carries at most `most` picture bytes: none while it fits, otherwise group by group in
    `_LEAVING_ORDER` (`group`; STAYS never leaves), oldest first in each, each group only
    while more than its line in `floors` is left (a group with no line stays). A picture
    shown twice is weighed once."""
    shown: dict[str, tuple[Happened, Shown]] = {}
    for item in conversation:
        for picture in item.pictures:
            shown.setdefault(picture.key, (item, picture))
    weights = {key: weigh(picture) for key, (_, picture) in shown.items()}
    before = sum(weights.values())
    if before <= most:
        return None
    groups = {key: group(item, picture) for key, (item, picture) in shown.items()}
    left = before
    keys: list[str] = []
    for leaving in _LEAVING_ORDER:
        floor = floors.get(leaving)
        if floor is None:
            continue
        for key in shown:
            if left <= floor:
                break
            if groups[key] == leaving:
                keys.append(key)
                left -= weights[key]
    return Leaving(keys, before, left) if keys else None


@dataclass(frozen=True)
class Kinds:
    """What a chat's pictures are, to sort them into groups."""

    reading: set[str]
    owner_photos: set[str]
    scene_of: Callable[[Happened], tuple[int, int] | None]
    # Each scene's newest starting picture and newest end picture, by key: the scene it is in.
    current: dict[str, tuple[int, int]]
    finished: set[tuple[int, int]]

    @classmethod
    def of(
        cls,
        history: Sequence[Happened],
        rendered: Sequence[Happened],
        *,
        seen: set[str],
        owner_photos: set[str],
        scene_of: Callable[[Happened], tuple[int, int] | None],
    ) -> Kinds:
        newest: dict[tuple[tuple[int, int], bool], str] = {}
        finished: set[tuple[int, int]] = set()
        for item in history:
            if (scene := scene_of(item)) is not None:
                for picture in item.pictures:
                    if _DRAWING.search(picture.label) and not picture.label.startswith("Previous"):
                        # A scene's start and end are two pictures: a new end replaces no start.
                        newest[scene, "end picture" in picture.label.lower()] = picture.key
            if isinstance(item, ToolUse) and item.tool in _SCENE_ENDS:
                finished.add((item.arguments.get("ad") or 1, item.arguments.get("scene") or 0))
        return cls(
            reading={picture.key for item in rendered for picture in item.pictures} - seen,
            owner_photos=owner_photos,
            scene_of=scene_of,
            current={key: scene for (scene, _), key in newest.items()},
            finished=finished,
        )

    def group(self, item: Happened, picture: Shown) -> int:
        if is_shop_photo(item, picture, self.owner_photos):
            return STAYS
        if picture.key in self.reading:
            return NEW
        if settings.PRODUCER_PICTURES_LEAVE_ORDER == "oldest":
            return OTHER
        # By key first: a current drawing shown again under another label (a close frame's
        # whole picture) is still current.
        if (current := self.current.get(picture.key)) is not None:
            return CURRENT_DONE if current in self.finished else CURRENT
        if _JUDGED_ONCE.search(picture.label):
            return JUDGED_ONCE
        scene = self.scene_of(item)
        if scene is not None and _DRAWING.search(picture.label):
            return REPLACED
        return OTHER


def make_room(session: Session, history: Sequence[Happened], rendered: Sequence[Happened]) -> bool:
    """Before a Producer turn: when `rendered`, the request about to be sent from `history`,
    carries too many picture bytes, pictures leave it for good. Says whether any left: the
    caller renders the request again. Claude's thinking written before the step is left out
    from then on, since the conversation it was written after has changed. First, by file
    too, pictures whose file was deleted leave."""
    from .loop import _leave_thinking_through
    from .producer import PRODUCER
    from .producer_summary import with_summaries

    made = _missing_leave(session, history, rendered)
    if made:
        rendered = with_summaries(session, history)
    if not sends_pictures_inline():
        if made:
            _leave_thinking_through(session, history)
        return made

    # The pictures the Producer is about to read: those its previous turn wasn't shown.
    previous = (
        ModelCall.objects.filter(
            session=session, purpose="produce", outcome=ModelCall.Outcome.SUCCEEDED
        )
        .order_by("created_at", "pk")
        .values_list("images", flat=True)
        .last()
    )
    seen = {picture["key"] for picture in previous or ()}
    owner_photos = {photo.file for photo in messages.owner_photos(session).values()}
    scene_of = scenes_of_steps(session)
    if previous is not None:
        kinds = Kinds.of(history, rendered, seen=seen, owner_photos=owner_photos, scene_of=scene_of)
        if (step := choose_step(rendered, kinds, weigh=weigh)) is not None:
            _save(session, history, rendered, step.keys)
            _record(session, notices.PICTURES_LEFT_FOR_ROOM, step, Message.Level.INFO)
            rendered = with_summaries(session, history)
            made = True
    # The last net, on the whole request as it is sent: no turn can pass the model's limit.
    kinds = Kinds.of(history, rendered, seen=seen, owner_photos=owner_photos, scene_of=scene_of)
    words = request_bytes(rendered, PRODUCER.instructions, PRODUCER.tool_specs())
    room = int(settings.PRODUCER_REQUEST_MOST_MB * _MB) - words
    net = choose(
        rendered,
        weigh=weigh,
        most=room,
        floors=dict.fromkeys(_LEAVING_ORDER, room),
        group=kinds.group,
    )
    if net is not None:
        _save(session, history, rendered, net.keys)
        _record(session, notices.PICTURES_LEFT_AT_THE_NET, net, Message.Level.PROBLEM)
        made = True
    if made:
        _leave_thinking_through(session, history)
    return made


def _missing_leave(
    session: Session, history: Sequence[Happened], rendered: Sequence[Happened]
) -> bool:
    """The pictures of `rendered` whose file is no longer kept leave it; says whether any did."""
    keys = list(dict.fromkeys(picture.key for item in rendered for picture in item.pictures))
    # A snapshot still shown is marked used, so the nightly clean-up doesn't take it mid-turn.
    gone = [
        key
        for key in keys
        if not (
            file_store.used(key)
            if clip_judge.SNAPSHOT_NAMES.fullmatch(key)
            else file_store.exists(key)
        )
    ]
    if not gone:
        return False
    _save(session, history, rendered, gone)
    notices.record(
        session,
        notices.PICTURE_FILE_MISSING,
        f"{len(gone)} pictures left the Producer's conversation because their files were "
        f"deleted: {', '.join(gone)}.",
        Message.Level.INFO,
    )
    return True


def choose_step(
    rendered: Sequence[Happened], kinds: Kinds, *, weigh: Callable[[Shown], int]
) -> Leaving | None:
    """Which pictures leave `rendered`, the request about to be sent, in one step: none
    while it carries at most the upper line."""
    most = int(settings.PRODUCER_PICTURES_MOST_MB * _MB)
    down_to = int(settings.PRODUCER_PICTURES_LEFT_MB * _MB)
    return choose(
        rendered,
        weigh=weigh,
        most=most,
        floors={
            JUDGED_ONCE: down_to,
            REPLACED: down_to,
            OTHER: down_to,
            CURRENT_DONE: max(down_to, int(settings.PRODUCER_PICTURES_CURRENT_MB * _MB)),
            CURRENT: most,
        },
        group=kinds.group,
    )


def places_left(
    history: Sequence[Happened], rendered: Sequence[Happened], keys: Sequence[str]
) -> list[tuple[Happened, Shown]]:
    """Every place in view in `history` that each of `keys` leaves: its later "already shown"
    places too, so they don't show it instead."""
    gone = set(keys)
    in_view = {item.source_id for item in rendered}
    return [
        (item, picture)
        for item in history
        if item.source_id in in_view and _SOURCE.fullmatch(item.source_id or "")
        for picture in item.pictures
        if picture.key in gone
    ]


_LABEL_MOST = PictureLeft._meta.get_field("label").max_length or 500


def _save(
    session: Session, history: Sequence[Happened], rendered: Sequence[Happened], keys: list[str]
) -> None:
    places = places_left(history, rendered, keys)
    drawings = _drawings(session, {picture.key for _, picture in places})
    PictureLeft.objects.bulk_create(
        PictureLeft(
            session=session,
            source={kind: int(pk)},
            # A label is only kept for reading by people; a long one must not stop the chat.
            label=picture.label[:_LABEL_MOST],
            key=picture.key,
            again=drawings.get(picture.key) or _how_to_see_again(item),
        )
        for item, picture in places
        for kind, pk in [str(item.source_id).split(":")]
    )


def _drawings(session: Session, keys: set[str]) -> dict[str, str]:
    """The free call that shows each scene picture among `keys` again, by its card number."""
    rows = ProducedItem.objects.filter(
        job__session=session,
        file__in=keys,
        kind__in=(ProducedItem.Kind.STARTING_PICTURE, ProducedItem.Kind.END_PICTURE),
        scene__isnull=False,
    ).values_list("file", "kind", "job__number", "scene__number", "version")
    return {
        file: (
            "Call see with "
            + json.dumps({"what": kind, "ad": ad, "scene": scene, "number": number})
            + " to show it again."
        )
        for file, kind, ad, scene, number in rows
    }


def _record(session: Session, kind: notices.Kind, leaving: Leaving, level: Message.Level) -> None:
    notices.record(
        session,
        kind,
        f"{len(leaving.keys)} pictures left the Producer's conversation to keep its request "
        f"under the size limit: {leaving.before / _MB:.1f} MB of pictures before, "
        f"{leaving.after / _MB:.1f} MB after.",
        level,
    )


def weigh(picture: Shown) -> int:
    """A picture's bytes inside the request, as sent."""
    return gateway.inline_size(Image(label=picture.label, key=picture.key))


def scenes_of_steps(session: Session) -> Callable[[Happened], tuple[int, int] | None]:
    """The scene each of the session's scene step answers is about, as (ad, scene)."""
    scenes = {
        pk: (ad, scene)
        for pk, ad, scene in SceneStep.objects.filter(scene__job__session=session).values_list(
            "pk", "scene__job__number", "scene__number"
        )
    }

    def scene_of(item: Happened) -> tuple[int, int] | None:
        if isinstance(item, StepFinished) and item.scene_step_id is not None:
            return scenes.get(item.scene_step_id)
        return None

    return scene_of


def is_shop_photo(item: Happened, picture: Shown, owner_photos: set[str]) -> bool:
    """The shop's photos, as a saved summary's note carries them: its library pages and the
    owner's photos. The Producer checks every new scene against them."""
    from .producer_summary import _library_sheet_start

    return picture.key in owner_photos or _library_sheet_start(picture) is not None


def without_left(session: Session, history: Sequence[Happened]) -> list[Happened]:
    """`history` without the pictures that left it for room, each place saying so."""
    left: dict[str, dict[str, str]] = {}
    for source, key, again in PictureLeft.objects.filter(session=session).values_list(
        "source", "key", "again"
    ):
        ((kind, pk),) = source.items()
        left.setdefault(f"{kind}:{pk}", {})[key] = again
    return apply_left(history, left)


def apply_left(
    history: Sequence[Happened], left: Mapping[str, Mapping[str, str]]
) -> list[Happened]:
    """`history` without the pictures `left` by their place's source id, each place saying
    which left and how to see each again."""
    if not left:
        return list(history)
    kept: list[Happened] = []
    for item in history:
        keys = left.get(item.source_id or "")
        if keys and not isinstance(item, Summary):
            stay = [picture for picture in item.pictures if picture.key not in keys]
            gone = [picture for picture in item.pictures if picture.key in keys]
            if gone:
                again = list(dict.fromkeys(keys[picture.key] or SEE_AGAIN for picture in gone))
                item = _with_line(item, stay, [picture.label for picture in gone], again)
        kept.append(item)
    return kept


def _with_line(
    item: Said | ToolUse | StepFinished, stay: list[Shown], gone: list[str], again: list[str]
) -> Happened:
    line = left_line(gone, " ".join(again))
    if isinstance(item, ToolUse):
        return item.model_copy(
            update={"pictures": stay, "result": with_picture_answer_detail(item.result, line)}
        )
    text = (
        with_picture_answer_detail(item.text, line)
        if isinstance(item, StepFinished)
        else f"{item.text}\n{line}"
    )
    return item.model_copy(update={"pictures": stay, "text": text})


def left_line(labels: Sequence[str], again: str) -> str:
    """What the Producer is told, in place of pictures that left for room."""
    one = len(labels) == 1
    named = labels[0] if one else f"{', '.join(labels[:-1])} and {labels[-1]}"
    has = "has" if one else "have"
    return (
        f"{named} {has} left the conversation to save room: each request to the AI model has "
        f"a size limit, so older pictures leave. {again}"
    )


def _how_to_see_again(item: Happened) -> str:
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
