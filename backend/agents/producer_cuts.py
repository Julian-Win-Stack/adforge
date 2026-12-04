"""Choose which part of a saved clip plays in the joined ad."""

import math
from decimal import Decimal

from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

from jobs import ad_words, assembly, key_moment, work
from jobs.models import Job, ProducedItem, Scene

from .loop import Refused
from .models import ToolCall
from .producer_common import AdTool, _a_planned_job
from .producer_versions import assembly_inputs
from .scene_agent.keep_clip import CleanSeconds


class WindowChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scene: StrictInt = Field(description="The scene whose saved clip this range plays from.")
    start: StrictFloat | None = Field(
        default=None, description="Where the window starts inside the clip, in seconds."
    )
    length: StrictFloat | None = Field(
        default=None, description="How many seconds of the clip the window should play."
    )
    key_moment_seconds: CleanSeconds | None = Field(
        default=None,
        description="Start and end of the key moment on its kept clip. To mark it without "
        "changing the window, leave start and length null.",
    )


class SetCutWindows(AdTool):
    """Choose parts of already filmed clips, then give the ad's timeline. Changes only the
    named scenes' windows. An empty list reads the timeline. Assemble separately to show the ad.
    """

    name = "set_cut_windows"
    runs_while_paused = True

    windows: list[WindowChoice] = Field(default_factory=list)

    def run(self, call: ToolCall) -> str:
        if call.answer == "made" and call.result:
            return call.result
        job = _a_planned_job(call, ad=self.ad)
        with transaction.atomic():
            job = Job.with_dropped.select_for_update().get(pk=job.pk)
            expired = set(
                job.scenes.filter(cut_window__cleared=True).values_list("number", flat=True)
            )
            try:
                parts, music = assembly_inputs(job, music_required=False)
            except Refused as stopped:
                if not expired:
                    raise
                raise Refused("\n".join([*_clearing_notes(expired), str(stopped)])) from stopped
            by_number = {part.scene.number: part for part in parts}
            requested: dict[int, dict[str, float | int]] = {}
            key_window = None
            marked = []
            seen = set()
            for choice in self.windows:
                if choice.scene in seen:
                    raise Refused(f"give one cut window for scene {choice.scene}.")
                seen.add(choice.scene)
                if choice.scene not in by_number:
                    raise Refused(f"this ad has no scene {choice.scene}.")
                part = by_number[choice.scene]
                scene, clip = part.scene, part.clip
                if clip is None:
                    raise Refused(
                        f"scene {choice.scene} has no clip. Its text cut uses the planned length."
                    )
                clean = work.clip_time_range(scene.clean_seconds, clip.pk)
                if choice.key_moment_seconds is not None:
                    if scene.pk != job.key_moment_id:
                        raise Refused("Give key_moment_seconds only for the key moment scene.")
                    try:
                        start, end = key_moment.checked_mark(
                            choice.key_moment_seconds, clip.seconds, clean_seconds=clean
                        )
                    except key_moment.InvalidMark as invalid:
                        raise Refused(str(invalid)) from invalid
                    scene.key_moment_seconds = {"clip": clip.pk, "start": start, "end": end}
                    marked.append(scene)
                    if choice.start is None and choice.length is None:
                        continue
                window = _window_of(choice, clip, clean, opening=scene.pk == parts[0].scene.pk)
                if scene.pk == job.key_moment_id:
                    key_window = window
                    if (moment := work.clip_time_range(scene.key_moment_seconds, clip.pk)) and (
                        problem := key_moment.window_problem(
                            scene.number, moment, (window["start"], window["end"])
                        )
                    ):
                        raise Refused(problem)
                requested[choice.scene] = window

            changed = []
            for number, part in by_number.items():
                scene, clip = part.scene, part.clip
                if clip is None:
                    continue
                saved = scene.cut_window
                current = work.clip_window(scene, clip.pk)
                if saved is not None and current is None:
                    expired.add(number)
                final_window = requested.get(number, saved if current is not None else None)
                if final_window != saved:
                    scene.cut_window = final_window
                    changed.append(scene)
            try:
                timeline = work.ad_timeline(parts, music, job=job)
            except assembly.InvalidCutWindow as invalid:
                raise Refused("\n".join([*_clearing_notes(expired), str(invalid)])) from invalid
            if key_window is not None and (
                problem := work.key_moment_cut_problem(job, parts, timeline)
            ):
                raise Refused(
                    f"{problem} The requested window was clip seconds "
                    f"{key_window['start']:g} to {key_window['end']:g}."
                )
            Scene.objects.bulk_update(changed, ["cut_window"])
            Scene.objects.bulk_update(marked, ["key_moment_seconds"])
            reply = _clearing_notes(expired)
            ad = work.latest(job, ProducedItem.Kind.FINISHED_AD)
            if music is None:
                reply.append("Make the music before joining the ad.")
                if any(cut.clip is not None and not cut.sounded for cut in timeline.cuts):
                    reply.append(
                        "These are the current lengths. The cut ends can move to the beat."
                    )
            elif (
                ad is None
                or ad.made_from_id != music.pk
                or not timeline.matches(ad.cuts)
                or ad.music_beat_cuts != list(timeline.beat_cuts)
                or not work.same_music_ending(ad.music_ending, timeline.ending_record())
                or (ad.end_card or {}).get("words_page") != ad_words.layer_of(job.words_page)
            ):
                reply.append("The ad needs a new join. Call assemble_ad to show it.")
            if job.words_page and job.words_page["timings"] != ad_words.timings_of(timeline):
                reply.append(ad_words.TIMELINE_MOVED)
            reply.extend(timeline.describe())
            call.result = "\n".join(reply)
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
        return call.result


def _clearing_notes(numbers: set[int]) -> list[str]:
    return [
        f"Scene {number}'s previous cut window cleared because it has a new clip."
        for number in sorted(numbers)
    ]


def _window_of(
    choice: WindowChoice,
    clip: ProducedItem,
    clean: tuple[float, float] | None,
    *,
    opening: bool,
) -> dict[str, float | int]:
    if choice.start is None or choice.length is None:
        raise Refused("Give both start and length to choose a cut window.")
    seconds = clip.seconds
    if seconds is None:
        raise Refused(f"scene {choice.scene}'s clip has no measured length.")
    if math.isfinite(choice.start) and math.isfinite(choice.length):
        start = Decimal(str(choice.start))
        end = start + Decimal(str(choice.length))
        if 0 <= start < end <= Decimal(str(seconds)):
            _check_window_length(choice.scene, start, end, clean, opening=opening)
            return {"clip": clip.pk, "start": choice.start, "end": float(end)}
    raise Refused(
        f"Scene {choice.scene}'s clip is {seconds:g} seconds long. "
        f"Choose a positive window starting at or after 0 and ending by {seconds:g} seconds."
        + (f" Its clean seconds are {clean[0]:g} to {clean[1]:g}." if clean is not None else "")
    )


def _check_window_length(
    scene: int,
    start: Decimal,
    end: Decimal,
    clean: tuple[float, float] | None,
    *,
    opening: bool,
) -> None:
    if clean is not None:
        first, last = (Decimal(str(point)) for point in clean)
        if first - start > Decimal("0.1") or end - last > Decimal("0.1"):
            raise Refused(
                f"Scene {scene}'s cut must stay within its clean seconds {first:g} to {last:g}."
            )
        start, end = max(start, first), min(end, last)
    minimum = assembly.minimum_film_seconds(opening=opening)
    if end - start < Decimal(str(minimum)):
        raise Refused(f"Scene {scene}'s cut window must be at least {minimum:g} seconds long.")
