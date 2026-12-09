"""Show the Producer pictures, frame sheets and the evidence that labels them."""

import hashlib
import io
import math
import re
import subprocess
import tempfile
from collections.abc import Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Literal, assert_never

import PIL.Image
from django.db.models import F
from pydantic import Field

from adforge import file_store
from chat import marked_fix_pictures
from chat.models import MarkedVideo, Message
from gateway.types import Image
from jobs import (
    assembly,
    clip_judge,
    frame_sheets,
    library,
    library_items,
    notices,
    owner_parts,
    scene_pictures,
    step_lines,
    work,
)
from jobs.models import AgentFix, Job, ProducedItem, Scene, SceneAgentRun

from . import page_for_producer, picture_budget
from .loop import Failed, Refused, ToolResult
from .models import ToolCall
from .producer_common import AdTool, _product_job, _the_ad
from .scene_agent.look_at_library import watched_moment
from .scene_agent.media import judge_words, try_parts, try_shown


def named(version: work.Version, current: int) -> str:
    return f"{version.label}{' (the current version)' if version.number == current else ''}"


# ---------------------------------------------------------------- a clip's frames


def clip_frames(clip: ProducedItem, named: str) -> list[Image]:
    return [
        Image(label=f"{named}, {clip_judge.frame_label(each['times'])}", key=each["key"])
        for each in frames(clip)
    ]


def frames(clip: ProducedItem) -> list[dict[str, Any]]:
    """The clip's frames as the judge was shown them for movement, kept on its ruling, or
    cut now for a clip it never judged."""
    kept = ((clip.ruling or {}).get("pictures") or {}).get("frames")
    if kept:
        return kept  # type: ignore[no-any-return]
    return clip_judge.cut_pictures(clip.file, beside=0, sets=("frames",))["frames"]


def fitted(pictures: Sequence[Image], most: int) -> list[Image]:
    """Join neighboring frames of each clip side by side until the answer fits.
    Keep the reference pictures separate and every frame time in order."""
    parts = _runs(pictures)
    runs = [part for frames, part in parts if frames]
    others = sum(len(part) for frames, part in parts if not frames)
    together = 1
    while together < max((len(run) for run in runs), default=1) and (
        others + sum(math.ceil(len(run) / together) for run in runs) > most
    ):
        together += 1
    return [
        shown
        for frames, part in parts
        for shown in (
            [_joined_frames(part[i : i + together]) for i in range(0, len(part), together)]
            if frames
            else part
        )
    ]


def _runs(pictures: Sequence[Image]) -> list[tuple[bool, list[Image]]]:
    """Consecutive frames of each clip, with other pictures in their own groups."""
    runs: list[tuple[bool, list[Image]]] = []
    of = None
    for picture in pictures:
        frame = FRAME_LABEL.fullmatch(picture.label)
        if frame is None:
            runs.append((False, [picture]))
            of = None
        elif of == frame["clip"]:
            runs[-1][1].append(picture)
        else:
            runs.append((True, [picture]))
            of = frame["clip"]
    return runs


# A frame's label, as `clip_frames` gives it: the clip, then the time of each frame in it.
FRAME_LABEL = re.compile(
    r"^(?P<clip>.*), Frames? at (?P<times>\d+(?:\.\d+)? s(?:, \d+(?:\.\d+)? s)*)"
    r"(?:, left to right)?$"
)


def _joined_frames(frames: list[Image]) -> Image:
    """`frames` of one clip as one picture, joined left to right, labelled with the time of
    each. Kept under a name made from the frames, so a later turn, or a restart, shows the
    same picture and a paid turn is replayed for free."""
    if len(frames) == 1:
        return frames[0]
    labels = [label for frame in frames if (label := FRAME_LABEL.fullmatch(frame.label))]
    assert len(labels) == len(frames), "each frame is labelled with its time"
    times = [
        float(time.removesuffix(" s")) for label in labels for time in label["times"].split(", ")
    ]
    keys = [frame.key for frame in frames]
    key = file_store.save_once(
        f"decider_frames_{hashlib.sha256(chr(10).join(keys).encode()).hexdigest()[:32]}.jpg",
        lambda: clip_judge.joined([PIL.Image.open(io.BytesIO(file_store.read(k))) for k in keys]),
        whole=file_store.whole_picture,
    )
    return Image(label=f"{labels[0]['clip']}, {clip_judge.frame_label(times)}", key=key)


# ---------------------------------------------------------------- a scene in words


def scene_facts(scene: Scene) -> str:
    """The scene as it stands, written by code: its kind, line and overlay, what it shows,
    the plan's pictures and video piece for it, its current clip's video prompt, a settled
    owner part, the shop owner's photos it uses and its versions."""
    versions = work.versions(scene)
    current = versions[-1] if versions else None
    # The overlay is read with the line it goes with.
    said = [f'Line: "{scene.line}"', *([f'Overlay: "{scene.overlay}"'] if scene.overlay else [])]
    if not scene.shows:
        facts = [f"Scene {scene.number}: the person talks to camera.", *said]
    else:
        kind = ", ".join(each for each in [scene.broll_kind, scene.person_shown] if each)
        facts = [
            f"Scene {scene.number}: shows the product{f' ({kind})' if kind else ''}.",
            *said,
            f"Shows: {scene.shows}",
            *([f"How the product is used: {scene.usage}"] if scene.usage else []),
            *([f"What it ends on: {scene.result}"] if scene.result else []),
            *(
                [
                    "Its pictures: "
                    + "; ".join(
                        f"library item {picture['number']} (for {picture['for']})"
                        for picture in scene.scene_pictures
                    )
                ]
                if scene.scene_pictures
                else []
            ),
            *(
                [f"Its video piece: video {scene.piece['video']}, moment {scene.piece['moment']}"]
                if scene.piece
                else []
            ),
        ]
        prompt = video_prompt(current.clip) if current and current.clip else ""
        if prompt:
            facts.append(f"The current clip's video prompt: {prompt}")
    part = owner_parts.owner_part(scene)
    if part is not None and owner_parts.picture_is_current(scene):
        facts.append(f"Its drawn part: {part.what}. {part.looks}")
    in_use = scene.photos_in_use().values_list("thing", flat=True)
    if in_use:
        facts.append(f"The shop owner's photos it uses: {', '.join(in_use)}")
    if current is not None:
        facts.append(
            "Versions: " + "; ".join(named(version, current.number) for version in versions)
        )
    return "\n".join(facts)


def video_prompt(clip: ProducedItem) -> str:
    """The prompt `clip` was made from: its sent list's, else its own or its step's."""
    sent = library.sent_list_of(clip)
    if sent is not None:
        return sent.prompt
    return clip.motion_prompt or (clip.step.motion_prompt if clip.step else "")


# ---------------------------------------------------------------- the Producer's see tool

type What = Literal[
    "clip",
    "version",
    "try",
    "person",
    "place",
    "library_item",
    "library",
    "starting_picture",
    "end_picture",
    "finished_ad",
    "marked_fixes",
]
_CARD_PICTURES = ("starting_picture", "end_picture")
_NUMBERED = ("version", "try", "library_item", *_CARD_PICTURES)
_SCENE_MEDIA = ("clip", "version", "try", "place", *_CARD_PICTURES)


class See(AdTool):
    """See pictures in your own conversation. Use clip for a scene's latest clip and its
    references, version for an earlier scene version, or try for a try of its latest fix
    (0 is the clip it fixes). Use starting_picture or end_picture for the numbered picture
    on a scene card, person for the presenter, place for a scene's place, library_item for a
    full-size library picture, or library for the numbered library sheets. Use
    finished_ad with the ad's number for the latest join, including its words and end card.
    """

    name = "see"
    runs_while_paused = True

    what: What
    scene: int | None = Field(
        description="The scene number for a clip, version, try, place or scene-card picture. "
        "For other pictures, name a scene only when its plan is relevant, or use null. "
        "Use null for a finished ad.",
    )
    number: int | None = Field(
        description="The version, try, library item or scene-card picture number. For library, "
        "the first library number to show, or null to start at 1. "
        "Null for clip, person, place and finished_ad, which uses the ad field.",
    )
    fix_number: int | None = None

    def while_working(self, call: ToolCall) -> AbstractContextManager[None]:
        if self.what == "finished_ad":
            finished = self._finished_ad_job(call)
            return step_lines.showing(finished, "Looking at the finished ad")
        action = _look_action(self.what, self.scene, self._view_number)
        if action is not None and (job := self._job(call)) is not None:
            scope = call.session if self._shared_library else job
            return step_lines.showing(scope, action)
        return super().while_working(call)

    @property
    def _view_number(self) -> int | None:
        return None if self.what in ("clip", "person", "place") else self.number

    @property
    def _shared_library(self) -> bool:
        return self.scene is None and self.what in ("library", "library_item")

    def _job(self, call: ToolCall) -> Job | None:
        return _product_job(call) if self._shared_library else _the_ad(call, self.ad)

    def _finished_ad_job(self, call: ToolCall) -> Job:
        job = self._job(call)
        if job is None:
            raise Refused("there is no ad yet. Join one before asking to see it.")
        return job

    def run(self, call: ToolCall) -> ToolResult:
        shown = self._show(call)
        changes = self._changes()
        return ToolResult("\n".join([shown.text, *changes]), shown.pictures) if changes else shown

    def _changes(self) -> list[str]:
        changes = []
        if self.fix_number is not None and self.what != "marked_fixes":
            changes.append("Code changed: fix_number was ignored; it is only for marked fixes.")
        if self.what == "finished_ad" and (self.scene is not None or self.number is not None):
            changes.append(
                "Code changed: scene and number were ignored; "
                "the finished ad is named by the ad box alone."
            )
        if self.number is not None and self._view_number is None:
            changes.append(
                "Code changed: number was ignored; "
                "the clip, the person and the place take no number."
            )
        return changes

    def _show(self, call: ToolCall) -> ToolResult:
        if self.what == "marked_fixes":
            return self._marked_fixes(call)
        if self.what == "finished_ad":
            return _finished_ad_shown(self._finished_ad_job(call))
        job = self._job(call)
        if job is None:
            raise Refused("there is no ad yet, so there are no pictures to see.")
        if self.what in _NUMBERED and self.number is None:
            raise Refused(
                "name the version, try, library item or scene-card picture by its number."
            )
        scene = _scene_of(job, self.scene, needed=self.what in _SCENE_MEDIA)
        if self.what == "library":
            first = 1 if self.number is None else max(1, self.number)
            library_page = page_for_producer.with_the_page(
                job, "The current library:", from_library_number=first
            )
            if self.number is not None and self.number < first:
                return ToolResult(
                    f"{library_page.text}\nCode changed: the library starts at 1.",
                    library_page.pictures,
                )
            return library_page
        title, shown, pictures = _what_is_shown(job, scene, self.what, self._view_number)
        parts = [f"Showing {title}.", shown]
        if scene is not None:
            parts.append(scene_facts(scene))
        return ToolResult("\n\n".join(parts), fitted(pictures, picture_budget.MOST_SEE_PICTURES))

    def _marked_fixes(self, call: ToolCall) -> ToolResult:
        if self.scene is not None or self.number is None or self.number < 1:
            raise Refused("name the owner's message with number, and leave scene empty.")
        video = (
            MarkedVideo.objects.filter(
                message__session=call.session,
                message__role=Message.Role.USER,
                message__seq=self.number,
                message__seq__lte=F("message__session__producer_read_up_to"),
            )
            .select_related("message__session")
            .first()
        )
        if video is None or (self.ad is not None and video.ad != self.ad):
            raise Refused(f"there are no marked fixes available from owner message {self.number}.")
        text, groups = marked_fix_pictures.described(video)
        if self.fix_number is not None:
            if self.fix_number not in groups:
                raise Refused(f"owner message {self.number} has no fix {self.fix_number}.")
            groups = {self.fix_number: groups[self.fix_number]}
        pictures: list[Image] = []
        for number, group in groups.items():
            if len(pictures) + len(group) <= picture_budget.MOST_SEE_PICTURES:
                pictures.extend(Image(label=picture.label, key=picture.key) for picture in group)
            else:
                text += f"\n{picture_budget.marked_fixes_hint(self.number, fix=number)}"
        return ToolResult(text, pictures)


class OneAgentSee(See):
    """See ad and library pictures, a scene's versions and tries, or a joined ad. To see a
    watched moment, use library with its video and moment numbers. For an older try, choose
    its scene run. Leave the run empty to see the latest and list earlier runs."""

    video: int | None = Field(default=None, description="Watched video number when using library.")
    scene_run: int | None = Field(default=None, description="Earlier scene run when using try.")

    def _changes(self) -> list[str]:
        changes = super()._changes()
        if self.scene_run is not None and self.what != "try":
            changes.append("Code changed: scene_run was ignored; it is only for a try.")
        return changes

    def _show(self, call: ToolCall) -> ToolResult:
        if self.video is not None:
            if self.what != "library" or self.number is None or self.scene_run is not None:
                raise Refused("For a watched moment choose library, with video and moment number.")
            job = self._job(call)
            if job is None:
                raise Refused("Read the product page before opening a video moment.")
            if self.scene is not None:
                _scene_of(job, self.scene, needed=False)
            return watched_moment(job, self.video, self.number)
        if self.what != "try":
            return super()._show(call)
        job = self._job(call)
        if job is None or self.number is None:
            raise Refused("Name the ad's scene and try number.")
        scene = _scene_of(job, self.scene, needed=True)
        assert scene is not None
        runs = ", ".join(
            map(
                str,
                SceneAgentRun.objects.filter(agent_fix__step__scene=scene)
                .order_by("id")
                .values_list("id", flat=True),
            )
        )
        try:
            title, shown, pictures = _try_of(scene, self.number, self.scene_run)
        except Refused as refused:
            if runs:
                raise Refused(f"{refused} Scene runs: {runs}.") from refused
            raise
        return ToolResult(
            f"Showing {title}.\n\n{shown}\n\nScene runs: {runs}.\n\n{scene_facts(scene)}",
            fitted(pictures, picture_budget.MOST_SEE_PICTURES),
        )


def _look_action(what: What, scene: int | None, number: int | None) -> str | None:
    if what == "library":
        target = "the library sheets"
    elif what == "person":
        target = "the presenter's portrait"
    elif what == "library_item" and number is not None:
        target = f"library item {number}"
    elif what in _SCENE_MEDIA and scene is not None:
        name = what.replace("_", " ")
        numbered = f" {number}" if number is not None else ""
        return f"Looking at scene {scene}'s {name}{numbered}"
    else:
        return None
    for_scene = f" for scene {scene}" if scene is not None else ""
    return f"Looking at {target}{for_scene}"


def _finished_ad_shown(job: Job) -> ToolResult:
    ad = work.latest(job, ProducedItem.Kind.FINISHED_AD)
    if ad is None:
        raise Refused(f"Ad {job.number} hasn't been joined yet. Join it before asking to see it.")
    title = f"Finished ad {job.number}, version {ad.version}"
    marks = _cut_marks(ad)
    try:
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "ad.mp4"
            file_store.copy_to(ad.file, video)
            seconds = ad.seconds or assembly.seconds_of(video)
            selected = _review_frames(
                seconds,
                [start for _, start, _ in marks],
                picture_budget.MOST_SEE_PICTURES,
                text_on_timeline=bool((ad.end_card or {}).get("words_page"))
                or any("clip" in cut and cut["clip"] is None for cut in ad.cuts),
            )
            frames = clip_judge.cut_frames(
                video, Path(folder) / "frames", assembly.FRAME_RATE, selected=selected
            )
            sheets = frame_sheets.four_to_a_picture(
                [(path, (time,)) for path, time in frames], cache_scope=ad.file
            )
            if not sheets:
                raise ValueError("the saved ad had no video frames")
    except (
        assembly.AssemblyFailed,
        OSError,
        RuntimeError,
        ValueError,
        subprocess.TimeoutExpired,
    ) as failed:
        notices.post_notice(
            job,
            notices.FINISHED_AD_FRAMES_UNAVAILABLE,
            f"Could not read frames from finished ad {job.number} v{ad.version}: {failed}",
            Message.Level.PROBLEM,
        )
        raise Failed(
            f"the saved video of ad {job.number} could not be opened for viewing."
        ) from failed

    return ToolResult(
        "\n".join(
            [
                f"{title}. {seconds:g} seconds.",
                "These frames carry no sound.",
                FINISHED_AD_FRAMES_LINE,
                *(f"{name}: {start:g} to {end:g} s" for name, start, end in marks),
            ]
        ),
        [sheet.image(f"{title}, ") for sheet in sheets],
    )


# Julian, Dec 8 2026: "how about we just do 1 frames a second ?" (was 5, the clip judge's
# rate): a look at the finished ad was about 80 frames, 15% of a full chat. Every clip was
# checked before the join, so this look only needs the order, the words and the end card.
FINISHED_AD_FRAMES_PER_SECOND = 1
FINISHED_AD_FRAMES_LINE = "The frames are one a second, plus the first frame of each cut."


def _cut_marks(ad: ProducedItem) -> list[tuple[str, float, float]]:
    marks = [(f"Scene {cut['scene']}", cut.get("start"), cut.get("end")) for cut in ad.cuts]
    if ad.end_card:
        marks.append(("End card", ad.end_card.get("start"), ad.end_card.get("end")))
    return [
        (name, start, end)
        for name, start, end in marks
        if isinstance(start, (int, float))
        and isinstance(end, (int, float))
        and 0 <= start < end
        and math.isfinite(end)
    ]


def _review_frames(
    seconds: float, cut_starts: list[float], most_sheets: int, *, text_on_timeline: bool
) -> list[int]:
    """Sample the saved ad, using the join's frame grid for cuts and the final frame."""

    def frame_at(second: float) -> int:
        return assembly.output_frames(0, second, text_on_timeline=text_on_timeline)

    last = max(0, frame_at(seconds) - 1)
    limit = most_sheets * frame_sheets.FRAMES_PER_SHEET
    landmarks = {0, last, *(min(last, frame_at(second)) for second in cut_starts)}
    if len(landmarks) >= limit:
        return _evenly(sorted(landmarks), limit)
    stride = assembly.FRAME_RATE // FINISHED_AD_FRAMES_PER_SECOND
    ordinary = [frame for frame in range(0, last, stride) if frame not in landmarks]
    return sorted(landmarks.union(_evenly(ordinary, limit - len(landmarks))))


def _evenly(items: list[int], most: int) -> list[int]:
    if len(items) <= most:
        return items
    return [items[round(index * (len(items) - 1) / max(most - 1, 1))] for index in range(most)]


def _scene_of(job: Job, number: int | None, *, needed: bool) -> Scene | None:
    if number is None:
        if needed:
            raise Refused("name the scene you want to see.")
        return None
    scene = job.scenes.filter(number=number).first()
    if scene is None:
        raise Refused(f"the ad has no scene {number}.")
    return scene


def _what_is_shown(
    job: Job, scene: Scene | None, what: What, number: int | None
) -> tuple[str, str, list[Image]]:
    """Name the selected media and return its words and pictures."""
    # Each of these views selects its own media before this point.
    assert what != "library" and what != "finished_ad" and what != "marked_fixes"
    if what == "clip" or what == "version":
        assert scene is not None
        return _version_shown(scene, number)
    if what == "person":
        return _person_shown(job)
    if what == "place":
        assert scene is not None
        return _place_shown(scene)
    assert number is not None, "the tool validated the number"
    if what == "library_item":
        return _library_item_shown(job, number)
    if what == "try":
        assert scene is not None
        return _try_of(scene, number)
    if what == "starting_picture" or what == "end_picture":
        assert scene is not None
        return _scene_picture_shown(scene, what, number)
    assert_never(what)


def _scene_picture_shown(
    scene: Scene, kind: scene_pictures.PictureKind, number: int
) -> tuple[str, str, list[Image]]:
    picture = scene_pictures.numbered(scene, kind, number)
    name = kind.replace("_", " ")
    if picture is None:
        raise Refused(f"Scene {scene.number} has no {name} {number}.")
    title = f"Scene {scene.number}, {name} {number}"
    return (
        title,
        "The full-size picture from the scene card.",
        [Image(label=title, key=picture.file)],
    )


def _library_item_shown(job: Job, number: int) -> tuple[str, str, list[Image]]:
    found = [each for each in library.library_of(job) if each.number == number]
    if not found:
        raise Refused(f"there is no library item {number}.")
    [item] = found
    return (
        f"library item {number}",
        f"Library item {library_items.library_line(item)}",
        [Image(label=f"Library item {item.number}: {item.label}", key=item.file)],
    )


def _person_shown(job: Job) -> tuple[str, str, list[Image]]:
    portrait = work.latest(job, ProducedItem.Kind.PORTRAIT)
    if portrait is None:
        raise Refused("the person hasn't been made yet.")
    named = f"The presenter's portrait, version {portrait.version}"
    return "the presenter's portrait", f"{named}.", [Image(label=named, key=portrait.file)]


_PLACE_DRAWN = {"person_in_room": "the presenter in it", "room": "the room alone"}


def _place_shown(scene: Scene) -> tuple[str, str, list[Image]]:
    """Show the scene's saved place, including a room selected for a direct draw."""
    drawn, place = work.scene_place(scene, scene.person_shown)
    if place is None and scene.place_id is not None:
        place = scene.produced.filter(
            pk=scene.place_id, job_id=scene.job_id, kind=ProducedItem.Kind.SCENE_ROOM
        ).first()
        if place is not None:
            drawn = "room"
    whose = "its own" if scene.place_id is not None else "the ad's"
    named = f"Scene {scene.number}'s picture of {whose} place ({_PLACE_DRAWN[drawn]})"
    if place is None:
        raise Refused(f"scene {scene.number}'s picture of {whose} place isn't drawn yet.")
    return f"scene {scene.number}'s place", f"{named}.", [Image(label=named, key=place.file)]


def _try_of(
    scene: Scene, number: int, scene_run: int | None = None
) -> tuple[str, str, list[Image]]:
    """Try `number` of the scene's newest fix, as the fixing agent looks at it: what its
    clip was sent and its frames, with the judge's words; try 0 is the clip it fixes."""
    fixes = AgentFix.objects.filter(step__scene=scene)
    if scene_run is not None:
        fixes = fixes.filter(scene_runs__id=scene_run)
    fixing = fixes.order_by("id").last()
    if fixing is None:
        if scene_run is not None:
            raise Refused(
                f"Scene {scene.number} has no run {scene_run}. Choose a run of this scene."
            )
        raise Refused(f"scene {scene.number} has had no fix, so it has no tries.")
    parts = try_parts(fixing, number)
    if parts is None:
        raise Refused(f"scene {scene.number}'s newest fix has tries 0 to {fixing.tries.count()}.")
    clip, ruling = parts
    label = f"Scene {scene.number}, try {number}"
    sent, shown = try_shown(label, clip)
    if sent:
        said = f"What its clip was sent, then the clip's frames. {sent}"
    else:
        said = "The frames of its clip." if clip is not None else ""
        if clip is not None and (prompt := video_prompt(clip)):
            said += f" The clip's video prompt: {prompt}"
    if not shown:
        raise Refused(f"scene {scene.number}'s try {number} has no pictures to show.")
    return (
        f"scene {scene.number}, try {number}"
        + (f" of run {scene_run}" if scene_run is not None else " of its newest fix"),
        f"{said} {judge_words(ruling)}".strip(),
        shown,
    )


def _version_shown(scene: Scene, number: int | None) -> tuple[str, str, list[Image]]:
    """Show a numbered version or, without a number, the latest version with a clip."""
    versions = work.versions(scene)
    if not versions:
        raise Refused(f"scene {scene.number} has nothing made yet.")
    if number is None:
        version = next((each for each in reversed(versions) if each.clip is not None), None)
        if version is None:
            raise Refused(f"scene {scene.number} has no filmed clip yet.")
    else:
        if not 1 <= number <= len(versions):
            raise Refused(f"scene {scene.number} has versions 1 to {len(versions)}, not {number}.")
        version = versions[number - 1]
    current = versions[-1].number
    title = f"scene {scene.number}, {named(version, current)}"
    label = f"Scene {scene.number}, {named(version, current)}"
    clip = version.clip
    sent = library.sent_list_of(clip) if clip is not None else None
    said: list[str] = []
    pictures: list[Image] = []
    if sent is not None:
        said += [
            f"What its clip was sent, then the clip. {clip_judge.references_said(sent)}",
            f"The prompt it was sent: {sent.prompt}",
        ]
        pictures += clip_judge.references_shown(sent, label)
    else:
        if version.picture is not None:
            said.append("Its starting picture, then the clip made from it.")
            pictures.append(Image(label=f"{label}, starting picture", key=version.picture.file))
        if clip is not None and (prompt := video_prompt(clip)):
            said.append(f"The clip's video prompt: {prompt}")
    if clip is None:
        said.append("It has no clip yet.")
    else:
        said.append(
            f"The clip's frames, {clip_judge.FRAMES_PER_SECOND} a second, each labelled with its "
            f"time. {judge_words(clip.ruling)}"
        )
        pictures += clip_frames(clip, f"Scene {scene.number}, clip of {named(version, current)}")
    if not pictures:
        raise Refused(f"scene {scene.number}'s {version.label} has no pictures to show yet.")
    return title, " ".join(said), pictures
