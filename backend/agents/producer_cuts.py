"""Choose which part of a saved clip plays in the joined ad."""

import math
from decimal import Decimal

from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field

from chat.models import Message
from jobs import ad_beats, ad_words, assembly, key_moment, notices, work
from jobs.models import Job, ProducedItem, Scene

from . import try_on
from .loop import Refused
from .models import ToolCall
from .producer_common import AdTool, _a_planned_job
from .producer_versions import assembly_inputs
from .scene_agent.keep_clip import CleanSeconds

WINDOW_KEY_MOMENT = (
    "The key-moment scene's window keeps at least 1 second of its marked moment "
    "(all of it if shorter)."
)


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
        description=f"Start and end on the kept clip where {key_moment.ON_SCREEN_ACTION}. "
        "To mark it without changing the window, leave start and length null.",
    )


class SetCutWindows(AdTool):
    """Choose parts of already filmed clips, then give the ad's timeline. Changes only the
    named scenes' windows. An empty list reads the timeline. Assemble separately to show the ad.
    """

    name = "set_cut_windows"
    runs_while_paused = True

    windows: list[WindowChoice] = Field(default_factory=list, description=WINDOW_KEY_MOMENT)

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
            fits: list[str] = []
            # The clothes ad's cuts are the Producer's alone: one that trims the key moment is
            # kept and said, not refused.
            clothes_ad = try_on.makes_try_on(job)
            trims: list[str] = []
            choices = {choice.scene: choice for choice in self.windows}
            if len(choices) < len(self.windows):
                fits.append("A scene named twice uses its last window.")
            for choice in choices.values():
                if choice.scene not in by_number:
                    raise Refused(f"this ad has no scene {choice.scene}.")
                part = by_number[choice.scene]
                scene, clip = part.scene, part.clip
                if clip is None:
                    fits.append(
                        f"Scene {choice.scene} has no clip, so its window was skipped. "
                        "Its text cut uses the planned length."
                    )
                    continue
                seconds = clip.seconds
                if seconds is None or not math.isfinite(seconds) or seconds <= 0:
                    raise Refused(f"scene {choice.scene}'s clip has no measured length.")
                clean = work.clip_time_range(scene.clean_seconds, clip.pk)
                if choice.key_moment_seconds is not None:
                    if scene.pk != job.key_moment_id:
                        fits.append(
                            f"Scene {choice.scene} is not the key moment, so its "
                            "key_moment_seconds were ignored."
                        )
                    else:
                        try:
                            (start, end), note = key_moment.fixed_mark(
                                choice.key_moment_seconds, seconds, clean_seconds=clean
                            )
                        except key_moment.InvalidMark as invalid:
                            raise Refused(str(invalid)) from invalid
                        scene.key_moment_seconds = {"clip": clip.pk, "start": start, "end": end}
                        marked.append(scene)
                        if note:
                            fits.append(note)
                    if choice.start is None and choice.length is None:
                        continue
                window, lines = _fitted_window(
                    choice,
                    clip.pk,
                    seconds,
                    clean,
                    minimum=assembly.minimum_film_seconds(
                        opening=scene.pk == parts[0].scene.pk, clothes_ad=clothes_ad
                    ),
                )
                fits.extend(lines)
                if scene.pk == job.key_moment_id:
                    key_window = window
                    if moment := work.clip_time_range(scene.key_moment_seconds, clip.pk):
                        cut = window["start"], window["end"]
                        if clothes_ad:
                            if fact := key_moment.trim_fact(scene.number, moment, cut):
                                trims.append(fact)
                        elif problem := key_moment.window_problem(scene.number, moment, cut):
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
            if (
                key_window is not None
                and not clothes_ad
                and (problem := work.key_moment_cut_problem(job, parts, timeline))
            ):
                raise Refused(
                    f"{problem} The requested window was clip seconds "
                    f"{key_window['start']:g} to {key_window['end']:g}."
                )
            Scene.objects.bulk_update(changed, ["cut_window"])
            Scene.objects.bulk_update(marked, ["key_moment_seconds"])
            if fits:
                notices.post_notice(
                    job, notices.CUT_WINDOWS_FITTED, "\n".join(fits), Message.Level.INFO
                )
            reply = [*_clearing_notes(expired), *fits, *trims]
            ad = work.latest(job, ProducedItem.Kind.FINISHED_AD)
            if music is None:
                reply.append("Make the music before joining the ad.")
                if any(cut.clip is not None and not cut.sounded for cut in timeline.cuts):
                    reply.append("These are the current lengths. The music does not move them.")
            elif (
                ad is None
                or ad.made_from_id != music.pk
                or not timeline.matches(ad.cuts)
                or ad.music_beat_cuts != []
                or not work.same_music_ending(ad.music_ending, timeline.ending_record())
                or (ad.end_card or {}).get("words_page") != ad_words.layer_of(job.words_page)
            ):
                reply.append("The ad needs a new join. Call assemble_ad to show it.")
            if job.words_page and job.words_page["timings"] != ad_words.timings_of(timeline):
                reply.append(ad_words.TIMELINE_MOVED)
            reply.extend(ad_beats.timeline_lines(timeline, music))
            call.result = "\n".join(reply)
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
        return call.result


def _clearing_notes(numbers: set[int]) -> list[str]:
    return [
        f"Scene {number}'s previous cut window cleared because it has a new clip."
        for number in sorted(numbers)
    ]


def _fitted_window(
    choice: WindowChoice,
    clip_id: int,
    seconds: float,
    clean: tuple[float, float] | None,
    *,
    minimum: float,
) -> tuple[dict[str, float | int], list[str]]:
    total = Decimal(str(seconds))
    first, last = Decimal(0), total
    if clean is not None:
        clean_start, clean_end = (Decimal(str(value)) for value in clean)
        first, last = max(first, clean_start), min(last, clean_end)
    where = (
        f"its clean seconds {float(first):g} to {float(last):g}"
        if clean is not None
        else f"its {seconds:g}-second clip"
    )

    notes = []
    start = first
    if choice.start is None or not math.isfinite(choice.start):
        problem = "missing" if choice.start is None else "non-finite"
        notes.append(
            f"Code set scene {choice.scene}'s {problem} window start to second {float(first):g}."
        )
    else:
        start = Decimal(str(choice.start))
    end = last
    if choice.length is None or not math.isfinite(choice.length):
        problem = "missing" if choice.length is None else "non-finite"
        notes.append(
            f"Code set scene {choice.scene}'s {problem} window length "
            f"to run to second {float(last):g}."
        )
    else:
        end = start + Decimal(str(choice.length))

    requested = start, end
    start, end = sorted(requested)
    start, end = max(first, start), min(last, end)
    if start >= end:
        start, end = first, last
    shortest = Decimal(str(minimum))
    short = end - start < shortest
    if short:
        end = min(last, start + shortest)
        start = max(first, end - shortest)
    if (start, end) != requested or short:
        notes.append(
            f"Scene {choice.scene}'s window plays clip seconds {float(start):g} to "
            f"{float(end):g}, fitted by code into {where}"
            + (f" and widened toward {minimum:g} seconds" if short else "")
            + "."
        )
    return {"clip": clip_id, "start": float(start), "end": float(end)}, notes
