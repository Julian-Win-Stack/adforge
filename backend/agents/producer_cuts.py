"""Choose which part of a saved clip plays in the joined ad."""

import math
from decimal import Decimal

from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field

from jobs import ad_words, assembly, key_moment, work
from jobs.models import Job, ProducedItem, Scene

from .loop import Refused
from .models import ToolCall
from .producer_common import AdTool, _a_planned_job
from .producer_versions import assembly_inputs
from .scene_agent.keep_clip import CleanSeconds


class WindowChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scene: int = Field(description="The scene whose saved clip this range plays from.")
    start: float | None = Field(
        default=None, description="Where the window starts inside the clip, in seconds."
    )
    length: float | None = Field(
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

    windows: list[WindowChoice] = Field(
        default_factory=list,
        description="The key-moment scene's window keeps at least 1 second of its marked "
        "moment (all of it if shorter).",
    )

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
            code_changed: list[str] = []
            # A scene named twice plays its last window.
            choices = {choice.scene: choice for choice in self.windows}
            if len(choices) < len(self.windows):
                code_changed.append("A scene named twice uses its last window.")
            for choice in choices.values():
                if choice.scene not in by_number:
                    raise Refused(f"this ad has no scene {choice.scene}.")
                part = by_number[choice.scene]
                scene, clip = part.scene, part.clip
                if clip is None:
                    code_changed.append(
                        f"Scene {choice.scene} has no clip, so its window was skipped. Its text "
                        "cut uses the planned length."
                    )
                    continue
                clean = work.clip_time_range(scene.clean_seconds, clip.pk)
                if choice.key_moment_seconds is not None and scene.pk != job.key_moment_id:
                    code_changed.append(
                        f"Scene {choice.scene} is not the key moment, so its key_moment_seconds "
                        "were ignored."
                    )
                elif choice.key_moment_seconds is not None:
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
                window, notes = _window_of(
                    choice, clip, clean, opening=scene.pk == parts[0].scene.pk
                )
                code_changed.extend(notes)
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
            reply = [*_clearing_notes(expired), *code_changed]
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
) -> tuple[dict[str, float | int], list[str]]:
    """The window to save, fitted by code into the clip and its clean seconds, with a line
    for each change code made."""
    seconds = clip.seconds
    if seconds is None:
        raise Refused(f"scene {choice.scene}'s clip has no measured length.")
    total = Decimal(str(seconds))
    first, last = (
        (Decimal(str(clean[0])), Decimal(str(clean[1])))
        if clean is not None
        else (Decimal(0), total)
    )
    given_start = choice.start if choice.start is not None and math.isfinite(choice.start) else None
    given_length = (
        choice.length if choice.length is not None and math.isfinite(choice.length) else None
    )
    start = Decimal(str(given_start)) if given_start is not None else first
    end = start + Decimal(str(given_length)) if given_length is not None else last
    asked = (start, end)
    start, end = sorted((start, end))
    start, end = max(start, first, Decimal(0)), min(end, last, total)
    if start >= end:
        start, end = first, last
    minimum = Decimal(str(assembly.minimum_film_seconds(opening=opening)))
    short = end - start < minimum
    if short:
        # Widen inside the clean stretch when there is room: later first, then earlier.
        end = min(last, start + minimum)
        start = max(first, end - minimum)
    notes = []
    if (start, end) != asked:
        where = (
            f"its clean seconds {first:g} to {last:g}"
            if clean is not None
            else f"its {seconds:g}-second clip"
        )
        notes.append(
            f"Scene {choice.scene}'s window plays clip seconds {start:g} to {end:g}, fitted by "
            f"code into {where}"
            + (f" and widened toward {minimum:g} seconds" if short else "")
            + "."
        )
    return {"clip": clip.pk, "start": float(start), "end": float(end)}, notes
