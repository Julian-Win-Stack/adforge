"""Conversation and media readers, including historical clip records."""

import hashlib
import json
import math
import tempfile
from pathlib import Path
from typing import Any

from adforge import file_store
from agents.loop import Refused
from chat.models import Message
from gateway.types import (
    Happened,
    Image,
    Said,
    Shown,
    ToolUse,
)
from jobs import (
    auto_fix,
    clip_judge,
    frame_sheets,
    library,
    library_items,
    library_sheets,
    notices,
    product_card,
    product_options,
    scene_references,
)
from jobs.library import Moment
from jobs.models import (
    AgentFix,
    Job,
    ProducedItem,
    ProductVideo,
    Scene,
)
from jobs.notices import warnings_for_ad
from jobs.scene_paths import describe_choices
from jobs.sent_labels import PIECE_LABEL

REMINDER = "Answer with a tool call: a look, a move or give_up."


NOT_SHOWN = "(Its pictures aren't shown any more: look again to see them.)"


MOST_PICTURES = 50


SHOWN_LATER = "(Its pictures are shown where you opened it again, later.)"


LEFT_OUT_FOR = {
    tier: f"past the video model's {library.VIDEO_API_MOST_PICTURES} pictures, {what}"
    for tier, what in {
        1: "though it was the front look photo",
        2: "though it was a pick for the scene",
        3: "though it was the drawn picture",
        4: "another side photo",
    }.items()
}


DRAWN = {
    "person_in_room": "the drawn picture of the presenter in the ad's room",
    "room": "the drawn picture of the ad's room",
}


LIBRARY_SHARE = 0.5


def _said(said: list[dict[str, Any]], at: int | None) -> list[Happened]:
    """What the agent said before its tool call number `at` (None: after its last), with a
    reminder after a turn that called no tool."""
    happened: list[Happened] = []
    for each in [each for each in said if at is None or each["at"] == at]:
        said.remove(each)
        # Code's word to the agent, as when the producer carries a paused fix on, is the
        # user's; the rest is what the agent said.
        happened.append(Said(by=each.get("by", "agent"), text=each["text"] or "(nothing)"))
        if each["no_call"]:
            happened.append(Said(by="user", text=REMINDER))
    return happened


def _fit(
    conversation: list[Happened], *, reserved: int = 0, library_reserved: int = 0
) -> list[Happened]:
    """Fit pictures around the shared images reserved by the caller.

    Keep the newest visual response first, then at most the library's share, each
    look shown once on its newest copy. Older pictures fill the remaining room or
    are replaced by NOT_SHOWN; a large newest response may borrow a library slot.
    """
    room = MOST_PICTURES - reserved
    # The newest visual response stays in view, including a fresh draw after a film.
    newest = next(
        (
            each
            for each in reversed(conversation)
            if isinstance(each, ToolUse) and each.pictures and each.tool != "look_at_library"
        ),
        None,
    )
    if newest is not None and len(newest.pictures) <= room:
        room -= len(newest.pictures)
    else:
        newest = None
    library_room = max(0, min(_library_room() - library_reserved, room))
    seen: set[tuple[str, ...]] = set()
    kept: list[Happened] = []
    for each in reversed(conversation):
        if isinstance(each, ToolUse) and each.pictures and each.tool == "look_at_library":
            keys = tuple(picture.key for picture in each.pictures)
            if keys in seen:
                each = each.model_copy(
                    update={"pictures": [], "result": f"{each.result} {SHOWN_LATER}"}
                )
            elif len(keys) <= library_room:
                seen.add(keys)
                library_room -= len(keys)
                room -= len(keys)
            else:
                # Only when the room was made smaller since the look: never past MOST_PICTURES.
                each = each.model_copy(
                    update={"pictures": [], "result": f"{each.result} {NOT_SHOWN}"}
                )
        kept.append(each)
    fitted: list[Happened] = []
    for each in kept:
        if (
            isinstance(each, ToolUse)
            and each.pictures
            and each.tool != "look_at_library"
            and each is not newest
        ):
            if len(each.pictures) <= room:
                room -= len(each.pictures)
            else:
                each = each.model_copy(
                    update={"pictures": [], "result": f"{each.result} {NOT_SHOWN}"}
                )
        fitted.append(each)
    return list(reversed(fitted))


def _library_words(job: Job) -> str:
    """The ad's library as a text list, one line per item and no pictures, then each page
    video's moments: what look_at_library opens by number."""
    listed = library_items.library_text(job) or "(no items)"
    moments = [
        f"Page video {video.position}, moment {moment.number}, {moment.start:g} s to "
        f"{moment.end:g} s: {moment.happens} On screen: {moment.on_screen}"
        for video in job.product.videos.order_by("position")
        if (watch := library.watch_of(video)) is not None
        for moment in watch.moments
    ]
    return (
        "The ad's picture library, one line per item, which look_at_library opens by its "
        f"number:\n{listed}"
        + (
            "\n\nThe page videos' moments, which look_at_library opens by video and moment:\n"
            + "\n".join(moments)
            if moments
            else ""
        )
    )


def the_product(job: Job) -> str:
    """The shared Product card and this ad's product photos, at the top of a scene's context."""
    card = product_card.card_of(job)
    if not job.product_photos and not card.has_facts:
        return ""
    words = ["The product, the same in every scene of the ad:"]
    if card.name:
        words.append(f"Name: {card.name}.")
    if card.brand:
        words.append(f"Brand: {card.brand}.")
    if job.product_photos:
        words.append(f"Product photos: {items(job.product_photos)}.")
    if card.real_size:
        words.append(f"Product size: {card.size_words}.")
    if card.behaviour:
        words.append(f"How this product behaves: {card.behaviour}")
    return " ".join(words)


def real_size(job: Job) -> str:
    """The Product card's real size, marked when it is an estimate."""
    return product_card.card_of(job).size_words


def items(numbers: list[int]) -> str:
    return ("library item " if len(numbers) == 1 else "library items ") + ", ".join(
        str(number) for number in numbers
    )


def talking_facts(scene: Scene) -> list[str]:
    """The planned style, product state and packaging reference for a talking scene."""
    facts = []
    if scene.talking_style:
        facts.append(f"  talking style: {scene.talking_style}")
    if scene.product_state:
        facts.append(f"  product state: {scene.product_state}")
    if scene.packaging_photo is not None:
        facts.append(f"  packaging photo: library item {scene.packaging_photo}")
    return facts


def reference_facts(scene: Scene) -> list[str]:
    facts = []
    if scene.scene_pictures and (pictures := scene_references.tier_2(scene)):
        facts.append(
            "  its pictures: " + ", ".join(f"library item {p.number} ({p.for_})" for p in pictures)
        )
    if scene.excluded:
        facts.append(
            "  never sent for it (excluded): library item "
            + ", ".join(str(number) for number in scene.excluded)
        )
    return facts


def _scene_facts(scene: Scene) -> str:
    """The scene as the scene agent reads it in the whole plan."""
    if scene.on_screen:
        facts = [
            f"Scene {scene.number}",
            f"  {describe_choices(scene)}",
            f"  shows: {scene.shows}",
            f"  the saved person appears: {'yes' if scene.saved_person_in_shot else 'no'}",
        ]
        if scene.seconds is not None:
            facts.append(f"  planned length: {scene.seconds:g} s")
        if scene.start_photo is not None:
            facts.append(f"  starting photo: library item {scene.start_photo}")
        if scene.line:
            facts.append(f'  line: "{scene.line}"')
        if scene.owner_words:
            facts.append("  Owner’s checked words to keep: " + "\n".join(scene.owner_words))
        if scene.overlay:
            facts.append(f'  overlay: "{scene.overlay}" (code draws this on the finished ad)')
        return "\n".join([*facts, *reference_facts(scene)])
    facts = [f"Scene {scene.number}", f'  line: "{scene.line}"']
    facts.append(f"  scene kind: {scene.kind}")
    if scene.owner_words:
        facts.append("  Owner’s checked words to keep: " + "\n".join(scene.owner_words))
    if scene.part:
        facts.append(f"  part: {scene.part}")
    if scene.overlay:
        facts.append(f'  overlay: "{scene.overlay}" (code draws this on the finished ad)')
    if scene.kind_why:
        facts.append(f"  why this kind: {scene.kind_why}")
    if scene.kind == Scene.Kind.TALKING:
        facts += talking_facts(scene)
    if scene.shows:
        facts.append(f"  shows: {scene.shows}")
    if scene.shows or scene.kind == Scene.Kind.BROLL:
        facts += [
            f"  kind: {scene.broll_kind}; face: {scene.person_shown}",
            *([f"  how the product is used: {scene.usage}"] if scene.usage else []),
            *([f"  ends on: {scene.result}"] if scene.result else []),
        ]
    elif scene.kind == Scene.Kind.TALKING:
        facts.append("  the presenter says it to camera")
    return "\n".join([*facts, *reference_facts(scene)])


def sent_list_words(sent: library.SentList, whose: str = "the failed clip") -> str:
    """What a clip was sent, as a list in words: each picture with its library number and
    label, each piece with its video and moment, what was left out and why, and the prompt."""
    lines = [f"What {whose} was sent, every picture in {sent.colour}:"]
    if sent.end_picture is not None:
        lines.append(f"End picture: {sent.end_picture.file}")
    for picture in sent.pictures:
        named = (
            f"library item {picture.library_number}"
            if picture.library_number is not None
            else DRAWN[picture.drawn or "room"]
        )
        lines.append(
            f"Image {picture.image}: {named}. {picture.label}"
            + (f" (for {picture.for_})" if picture.for_ else "")
        )
    for piece in sent.pieces:
        cut = (
            ""
            if piece.trim is None
            else f", cut from its {piece.moment_start:g} s to {piece.moment_end:g} s because "
            f"{clip_judge.TRIMMED.get(piece.trim, piece.trim)}"
        )
        lines.append(
            f"Video {piece.number}: page video {piece.video}, moment {piece.moment}, "
            f"{piece.start:g} s to {piece.end:g} s{cut}. {PIECE_LABEL}"
        )
    for left in sent.left_out:
        named = (
            f"library item {left.library_number}"
            if left.library_number is not None
            else DRAWN[left.drawn or "room"]
        )
        lines.append(f"Left out: {named}. {left.label} ({LEFT_OUT_FOR[left.tier]})")
    lines += [
        f"Not sent: library item {left.library_number}. {left.label} (it shows a stranger's "
        "face that couldn't be changed to the presenter's, so no clip is sent it)"
        for left in sent.strangers_left_out
    ]
    lines += [
        f"Library item {each.of} couldn't be made {each.colour}, so it went as it was."
        for each in sent.recolours
        if each.outcome == "fell_back"
    ]
    lines.append(f"The prompt it was sent: {sent.prompt}")
    if sent.end_picture_reason:
        lines.append(f"Saved reason for the exact last frame: {sent.end_picture_reason}")
    return "\n".join(lines)


def judge_words(ruling: dict[str, Any] | None) -> str:
    """What the judge found, in words, for the agent."""
    if not ruling:
        return "No clip was judged."
    verdict = ruling.get("verdict", "not judged")
    lines = [f"The judge's verdict: {verdict}. Checks: {json.dumps(ruling.get('checks', {}))}."]
    if verdict == "fail":
        # A PRODUCT fail in its fixed form first, then every other failed check's faults.
        fixed_form = _product_faults(ruling)
        others = (
            {**ruling, "checks": {**ruling.get("checks", {}), "product": "pass"}}
            if fixed_form
            else ruling
        )
        lines += fixed_form + [
            f"- It found: {fault}" for fault in dict.fromkeys(auto_fix.faults(others))
        ]
    if ruling.get("detail_not_shown"):
        detail = str(ruling["detail_not_shown"]).strip().rstrip(".")
        lines.append(f"The judge left out one detail the references never show: {detail}.")
    motion = (ruling.get("answers") or {}).get("motion") or []
    if motion and isinstance(motion[0], dict):
        first = motion[0]
        look = first.get("look") or {}
        for field, label in (
            ("in_the_clip", "In the clip"),
            ("start", "At the start"),
            ("end", "At the end"),
        ):
            if look.get(field):
                lines.append(f"{label}: {look[field]}")
        if first.get("ordered_action"):
            lines.append(f"The action ordered: {first['ordered_action']}")
        if first.get("seen_action"):
            lines.append(f"What it saw happen: {first['seen_action']}")
        moments = (first.get("look") or {}).get("moments") or []
        if moments:
            lines.append(
                "Second by second: "
                + " ".join(f"{m['time']:g}s {m['what_happens']}" for m in moments)
            )
    return "\n".join(lines)


def _product_faults(ruling: dict[str, Any]) -> list[str]:
    """Each fault the judge's PRODUCT check failed the clip for, in its fixed form (#228's
    ProductVerdict): the reference it compared against, what the clip shows, what the real
    product shows, at which seconds, and the fault in product terms. None for a ruling with
    no PRODUCT fail, whose faults are said as found."""
    if (ruling.get("checks") or {}).get("product") != "fail":
        return []
    lines = []
    for answer in (ruling.get("answers") or {}).get("product") or []:
        if not answer or answer.get("verdict") != "fail":
            continue
        times = ", ".join(f"{t:g} s" for t in answer.get("fault_frame_times") or [])
        line = (
            f"- Compared against {answer.get('compared_against') or 'the references'}: the clip "
            f"shows {answer.get('clip_shows') or 'a fault'}; the real product shows "
            f"{answer.get('real_product_shows') or 'something else'}"
            + (f" (at {times})." if times else ".")
        )
        if answer.get("fault"):
            line += f" The fault: {answer['fault']}"
        if line not in lines:
            lines.append(line)
    return lines


def _frames(clip: ProducedItem, label: str) -> list[Shown]:
    """The clip's frames as the judge saw them for movement, FRAMES_PER_SECOND a second,
    joined 4 to a picture so a turn stays under MOST_PICTURES."""
    kept = ((clip.ruling or {}).get("pictures") or {}).get("frames")
    if not kept:
        kept = clip_judge.cut_pictures(clip.file, beside=0, sets=("frames",))["frames"]
    return _four_to_a_picture(kept, label)


# Julian, Dec 8 2026: "how about we just do 1 frames a second ?" (was the judge's 5): a new
# clip's frames were about a quarter of a full chat. `see` with what="clip" still shows 5.
NEW_CLIP_FRAMES_PER_SECOND = 1


def new_clip_frames(clip: ProducedItem, label: str) -> list[Shown]:
    """The frame nearest each whole second of a new clip, from its first frame, joined 4 to
    a picture: taken from the judge's kept frames when each is one frame, else cut now."""
    kept = ((clip.ruling or {}).get("pictures") or {}).get("frames")
    if kept and all(len(each["times"]) == 1 for each in kept):
        chosen = _each_second(kept)
    else:
        chosen = _cut_each_second(clip.file)
    return _four_to_a_picture(chosen, label)


def _each_second(kept: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Of single frames in order, the one nearest each whole second up to the last."""
    last = kept[-1]["times"][0]
    step = 1 / NEW_CLIP_FRAMES_PER_SECOND
    chosen: list[dict[str, Any]] = []
    for index in range(math.floor(last / step + 1e-6) + 1):
        nearest = min(kept, key=lambda each: abs(each["times"][0] - index * step))
        if not chosen or chosen[-1] is not nearest:
            chosen.append(nearest)
    return chosen


def _cut_each_second(clip: str) -> list[dict[str, Any]]:
    """The clip's frame nearest each whole second, cut now and kept in the file store under a
    name made from the clip and the time, so cutting it again gives the same keys."""
    with tempfile.TemporaryDirectory() as folder:
        video = Path(folder) / "clip.mp4"
        video.write_bytes(file_store.read(clip))
        frames = clip_judge.cut_frames(video, Path(folder) / "frames", NEW_CLIP_FRAMES_PER_SECOND)
        return [
            {
                "times": [time],
                "key": file_store.save_once(
                    f"new_clip_frame_{hashlib.sha256(f'{clip}@{time:g}'.encode()).hexdigest()[:32]}.jpg",
                    path.read_bytes,
                    whole=file_store.whole_picture,
                ),
            }
            for path, time in frames
        ]


def _four_to_a_picture(kept: list[dict[str, Any]], label: str) -> list[Shown]:
    """Frames, each with its times, joined 4 to a picture under a name made from them, so the
    same frames are the same picture on every turn."""
    sheets = frame_sheets.four_to_a_picture([(each["key"], each["times"]) for each in kept])
    return [
        Shown(label=image.label, key=image.key)
        for image in (sheet.image(f"{label}, ") for sheet in sheets)
    ]


def try_parts(
    fixing: AgentFix, number: int
) -> tuple[ProducedItem | None, dict[str, Any] | None] | None:
    """Try `number` of `fixing` as its clip and the judge's ruling on it, or None when it has
    no such try. Try 0 is the clip it fixes, with the ruling handed over."""
    if number == 0:
        earlier = fixing.first_clip
        return earlier, fixing.ruling or (earlier.ruling if earlier is not None else None)
    row = fixing.tries.filter(number=number).first()
    if row is None:
        return None
    return row.clip, row.clip.ruling if row.clip is not None else None


def try_shown(label: str, clip: ProducedItem | None) -> tuple[str, list[Image]]:
    """What a look at a try shows, and what code says of what its clip was sent: when its
    clip carries a sent list (spec #210 point 21), the pictures it was sent with their labels
    and each piece's frames, then the clip's frames; else the clip's frames, with nothing
    said."""
    sent = library.sent_list_of(clip) if clip is not None else None
    frames = [] if clip is None else _frames(clip, f"{label}, clip")
    clip_frames = [Image(label=each.label, key=each.key) for each in frames]
    if sent is not None:
        # Each piece's frames are joined as the clip's are, so a try's pictures leave room
        # for another's in MOST_PICTURES.
        pieces = [
            Image(label=each.label, key=each.key)
            for piece in sent.pieces
            for each in _four_to_a_picture(
                clip_judge.piece_frames(piece.file), f"{label}, Video {piece.number}"
            )
        ]
        return sent_list_words(sent, f"{label}'s clip"), [
            *clip_judge.sent_pictures(sent, label),
            *pieces,
            *clip_frames,
        ]
    return "", clip_frames


def _moment(job: Job, video: int, moment: int) -> tuple[ProductVideo, library.VideoWatch, Moment]:
    """Moment `moment` of page video `video`, with the video and what the watcher saw in it;
    refused when the library holds no such moment."""
    found = job.product.videos.filter(position=video).first()
    watch = library.watch_of(found) if found is not None and found.file else None
    if found is None or watch is None:
        raise Refused(f"there is no watched page video {video}.")
    moments = [each for each in watch.moments if each.number == moment]
    if not moments:
        raise Refused(f"page video {video} has no moment {moment}.")
    return found, watch, moments[0]


def _library_room() -> int:
    """How many of a turn's pictures may be library pictures the agent opened."""
    return int(MOST_PICTURES * LIBRARY_SHARE)


HOW_TO_CALL = "how-to-photos"
HOW_TO_IN_VIEW = "(This how-to photo is already in view: the app showed it at the start.)"


def uses_product(scene: Scene) -> bool:
    """Whether the plan shows a person using or wearing the product."""
    if scene.on_screen == "using":
        return True
    if scene.kind == Scene.Kind.BROLL:
        return scene.broll_kind == Scene.BrollKind.DOES_A_JOB or bool(scene.usage.strip())
    return scene.product_state == "in use"


def how_to_items(scene: Scene) -> list[library.LibraryEntry]:
    """The library's how-to photos when `scene` uses the product; else none."""
    if not uses_product(scene):
        return []
    usable = product_options.usable(scene.job, library.library_of(scene.job))
    return library_sheets.how_to_photos(usable)


def how_to_shown(scene: Scene) -> ToolUse | None:
    """The how-to photos put in front of the agent at the start of the scene, or None. More
    than the library's share of the turn's pictures leaves the agent no room to open others,
    which is posted for the developer."""
    items = how_to_items(scene)
    if not items:
        return None
    told = (
        f"Scene {scene.number}'s {len(items)} how-to photos take all {_library_room()} library "
        "pictures a turn may show: its agent can't open any other library picture."
    )
    if len(items) >= _library_room() and told not in (
        w["text"] for w in warnings_for_ad(scene.job)
    ):
        notices.post_notice(scene.job, notices.HOW_TO_FILL_THE_ROOM, told, Message.Level.INFO)
    return ToolUse(
        call_id=HOW_TO_CALL,
        tool="how_to_photos",
        arguments={},
        result="The page's how-to photos:\n"
        + "\n".join(f"Library item {library_items.library_line(item)}" for item in items),
        pictures=[
            Shown(label=f"Library item {item.number}: {item.label}", key=item.file)
            for item in items
        ],
    )
