"""Keep pictures in a Producer request within the model's limit.

Bedrock's limit is by megabytes (spec #1745). GPT uses picture counts (spec #1817).
Pictures leave in the order `choose` gives. Each step removes several pictures at once so
the cache is written again once per step. A last net checks the whole request and takes new
pictures after older ones. The shop's photos stay unless the GPT request cannot fit them all.
A picture leaves the places it had then (`PictureLeft`), each saying which free call shows
it again. Showing it again later puts it at its new place. Where pictures go by uploaded
file, nothing leaves for room.

A picture whose file was deleted (old clip snapshots go every night, #1751) leaves the same
way before any turn, by file or inside the request: it can't be sent, and the call that
showed it shows it again, cut anew."""

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction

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
# of a scene that has its clip, only down to the current-drawing line; the newest drawing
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
    """The pictures that leave, by key, and the request's picture weight before and after."""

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
    fixed_weight: int = 0,
) -> Leaving | None:
    """Which pictures of `conversation`, a request as it would be sent, leave so that it
    carries at most `most` picture weight: none while it fits, otherwise group by group in
    `_LEAVING_ORDER` (`group`), oldest first in each, each group only while more than its
    line in `floors` is left. STAYS has a floor only at the GPT last net and leaves last.
    A picture shown twice is weighed once. Producer rendering keeps only the first copy
    of each picture before the gateway sends it."""
    shown: dict[str, tuple[Happened, Shown]] = {}
    for item in conversation:
        for picture in item.pictures:
            shown.setdefault(picture.key, (item, picture))
    weights = {key: weigh(picture) for key, (_, picture) in shown.items()}
    before = fixed_weight + sum(weights.values())
    if before <= most:
        return None
    groups = {key: group(item, picture) for key, (item, picture) in shown.items()}
    left = before
    keys: list[str] = []
    for leaving in (*_LEAVING_ORDER, STAYS):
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
    carries too many pictures or picture bytes, pictures leave it for good. Says whether any
    left: the caller renders the request again. Thinking written before the step is left out
    from then on, since the conversation it was written after has changed. First, by file
    too, pictures whose file was deleted leave."""
    from .producer import PRODUCER
    from .producer_summary import with_summaries

    made = _missing_leave(session, history, rendered)
    if made:
        rendered = with_summaries(session, history)
    by_count = gateway.producer_model(session).startswith("gpt-")
    if not by_count and not sends_pictures_inline():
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
    weigh_picture = _one_picture if by_count else weigh
    if previous is not None:
        kinds = Kinds.of(history, rendered, seen=seen, owner_photos=owner_photos, scene_of=scene_of)
        step = choose_step(rendered, kinds, weigh=weigh_picture, by_count=by_count)
        if step is not None:
            _save(session, history, rendered, step.keys, by_count=by_count)
            _record(session, notices.PICTURES_LEFT_FOR_ROOM, step, Message.Level.INFO, by_count)
            rendered = with_summaries(session, history)
            made = True
    # The last net, on the whole request as it is sent: no turn can pass the model's limit.
    kinds = Kinds.of(history, rendered, seen=seen, owner_photos=owner_photos, scene_of=scene_of)
    if by_count:
        room = settings.PRODUCER_PICTURES_MOST_COUNT
    else:
        words = request_bytes(rendered, PRODUCER.instructions, PRODUCER.tool_specs())
        room = int(settings.PRODUCER_REQUEST_MOST_MB * _MB) - words
    floors = dict.fromkeys(_LEAVING_ORDER, room)
    if by_count:
        # Even the shop's photos can fill a GPT request by themselves. Keep all that fit.
        floors[STAYS] = room
    net = choose(
        rendered,
        weigh=weigh_picture,
        most=room,
        floors=floors,
        group=kinds.group,
        fixed_weight=_compaction_weight(rendered) if by_count else 0,
    )
    if net is not None:
        _save(session, history, rendered, net.keys, by_count=by_count)
        _record(session, notices.PICTURES_LEFT_AT_THE_NET, net, Message.Level.PROBLEM, by_count)
        made = True
    return made


def _missing_leave(
    session: Session, history: Sequence[Happened], rendered: Sequence[Happened]
) -> bool:
    """The pictures of `rendered` whose file is no longer kept leave it; says whether any did."""
    gone = _missing_keys(rendered)
    if not gone:
        return False
    _save(session, history, rendered, gone)
    _notice_missing(session, gone)
    return True


def without_missing_compaction_pictures(
    session: Session, history: Sequence[Happened]
) -> Sequence[Happened]:
    """Keep the cut of a saved compaction input when a picture file has since expired."""
    gone = _missing_keys(history)
    if not gone:
        return history
    removed = set(gone)
    rendered: list[Happened] = []
    for item in history:
        if not isinstance(item, Summary) and (
            labels := [picture.label for picture in item.pictures if picture.key in removed]
        ):
            stay = [picture for picture in item.pictures if picture.key not in removed]
            item = _with_line(item, stay, labels, [_how_to_see_again(item, set(), by_count=True)])
        rendered.append(item)
    _notice_missing(session, gone)
    return without_thinking(rendered)


def _missing_keys(history: Sequence[Happened]) -> list[str]:
    keys = dict.fromkeys(picture.key for item in history for picture in item.pictures)
    # A snapshot still shown is marked used, so the nightly clean-up doesn't take it mid-turn.
    return [
        key
        for key in keys
        if not (
            file_store.used(key)
            if clip_judge.SNAPSHOT_NAMES.fullmatch(key)
            else file_store.exists(key)
        )
    ]


def _notice_missing(session: Session, gone: Sequence[str]) -> None:
    notices.record(
        session,
        notices.PICTURE_FILE_MISSING,
        f"{len(gone)} pictures left the Producer's conversation because their files were "
        f"deleted: {', '.join(gone)}.",
        Message.Level.INFO,
    )


def _compaction_weight(rendered: Sequence[Happened]) -> int:
    return sum(item.compaction_picture_count for item in rendered if isinstance(item, Summary))


def choose_step(
    rendered: Sequence[Happened],
    kinds: Kinds,
    *,
    weigh: Callable[[Shown], int],
    by_count: bool = False,
) -> Leaving | None:
    """Which pictures leave `rendered`, the request about to be sent, in one step: none
    while it carries at most the upper line."""
    if by_count:
        most = settings.PRODUCER_PICTURES_MOST_COUNT
        down_to = settings.PRODUCER_PICTURES_LEFT_COUNT
        current = settings.PRODUCER_PICTURES_CURRENT_COUNT
    else:
        most = int(settings.PRODUCER_PICTURES_MOST_MB * _MB)
        down_to = int(settings.PRODUCER_PICTURES_LEFT_MB * _MB)
        current = int(settings.PRODUCER_PICTURES_CURRENT_MB * _MB)
    return choose(
        rendered,
        weigh=weigh,
        most=most,
        floors={
            JUDGED_ONCE: down_to,
            REPLACED: down_to,
            OTHER: down_to,
            CURRENT_DONE: max(down_to, current),
            CURRENT: most,
        },
        group=kinds.group,
        fixed_weight=_compaction_weight(rendered) if by_count else 0,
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
    session: Session,
    history: Sequence[Happened],
    rendered: Sequence[Happened],
    keys: list[str],
    *,
    by_count: bool = False,
) -> None:
    from .loop import _as_given, _leave_thinking_through

    # Summary recovery notes join the rendered request outside the raw history. Use their
    # original pictures too, so a duplicate on a note cannot take a removed picture's place.
    sources = {item.source_id for item in history}
    recovery = {
        item.system_note_id
        for item in rendered
        if isinstance(item, StepFinished)
        and item.system_note_id is not None
        and item.source_id not in sources
    }
    if recovery:
        notes = session.system_notes.filter(pk__in=recovery)
        history = [*history, *(_as_given(note) for note in notes)]
    places = places_left(history, rendered, keys)
    drawings = _drawings(session, {picture.key for _, picture in places})
    rows = [
        PictureLeft(
            session=session,
            source={kind: int(pk)},
            # A label is only kept for reading by people; a long one must not stop the chat.
            label=picture.label[:_LABEL_MOST],
            key=picture.key,
            again=drawings.get(picture.key) or _how_to_see_again(item, recovery, by_count),
        )
        for item, picture in places
        for kind, pk in [str(item.source_id).split(":")]
    ]
    # Later workers must replay the picture removals and the reasoning boundary together.
    with transaction.atomic():
        PictureLeft.objects.bulk_create(rows)
        _leave_thinking_through(session, history)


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


def _record(
    session: Session, kind: notices.Kind, leaving: Leaving, level: Message.Level, by_count: bool
) -> None:
    amount = (
        f"{leaving.before} pictures before, {leaving.after} pictures after"
        if by_count
        else f"{leaving.before / _MB:.1f} MB of pictures before, {leaving.after / _MB:.1f} MB after"
    )
    notices.record(
        session,
        kind,
        f"{len(leaving.keys)} pictures left the Producer's conversation to keep its request "
        f"under the size limit: {amount}.",
        level,
    )


def _one_picture(_: Shown) -> int:
    return 1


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


def left_by_place(session: Session) -> dict[str, dict[str, str]]:
    """The removed picture keys and recovery calls by conversation source id."""
    left: dict[str, dict[str, str]] = {}
    for source, key, again in PictureLeft.objects.filter(session=session).values_list(
        "source", "key", "again"
    ):
        ((kind, pk),) = source.items()
        left.setdefault(f"{kind}:{pk}", {})[key] = again
    return left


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


def _how_to_see_again(item: Happened, recovery: set[int], by_count: bool) -> str:
    if isinstance(item, ToolUse):
        return picture_budget.recovery_hint(item)
    if isinstance(item, StepFinished):
        if item.scene_step_id is not None:
            return picture_budget.step_recovery_hint(item.scene_step_id)
        if item.system_note_id is not None and (by_count or item.system_note_id in recovery):
            call_id = f"{picture_budget.SYSTEM_NOTE_PICTURES}{item.system_note_id}"
            return picture_budget.saved_pictures_hint(call_id)
    return SEE_AGAIN


def without_thinking(history: Sequence[Happened]) -> list[Happened]:
    """`history` with no thinking given back: what a request is after pictures left."""
    return [
        item.model_copy(update={"reasoning": []})
        if isinstance(item, ToolUse) and item.reasoning
        else item
        for item in history
    ]
