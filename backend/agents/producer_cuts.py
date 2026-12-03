"""Choose which part of a saved clip plays in the joined ad."""

import math
from decimal import Decimal

from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

from jobs import ad_words, assembly, work
from jobs.models import Job, ProducedItem, Scene

from .loop import Refused
from .models import ToolCall
from .producer_common import AdTool, _a_planned_job, _listed
from .producer_versions import assembly_inputs


class WindowChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scene: StrictInt = Field(description="The scene whose saved clip this range plays from.")
    start: StrictFloat = Field(description="Where the window starts inside the clip, in seconds.")
    length: StrictFloat = Field(description="How many seconds of the clip the window should play.")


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
            job = Job.objects.select_for_update().get(pk=job.pk)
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
            for choice in self.windows:
                if choice.scene in requested:
                    raise Refused(f"give one cut window for scene {choice.scene}.")
                if choice.scene not in by_number:
                    raise Refused(f"this ad has no scene {choice.scene}.")
                clip = by_number[choice.scene].clip
                if clip is None:
                    raise Refused(
                        f"scene {choice.scene} has no clip. Its text cut uses the planned length."
                    )
                requested[choice.scene] = _window_of(choice, clip)

            changed = []
            for number, part in by_number.items():
                scene, clip = part.scene, part.clip
                if clip is None:
                    continue
                saved = scene.cut_window
                current = work.clip_window(scene, clip.pk)
                if saved is not None and current is None:
                    expired.add(number)
                window = requested.get(number, saved if current is not None else None)
                if window != saved:
                    scene.cut_window = window
                    changed.append(scene)
            try:
                timeline = work.ad_timeline(parts, music, job=job)
            except assembly.InvalidCutWindow as invalid:
                raise Refused("\n".join([*_clearing_notes(expired), str(invalid)])) from invalid
            Scene.objects.bulk_update(changed, ["cut_window"])
            reply = _clearing_notes(expired)
            ad = work.latest(job, ProducedItem.Kind.FINISHED_AD)
            if music is None:
                reply.append("Make the music before joining the ad.")
                if not any(cut.sounded for cut in timeline.cuts) and any(
                    part.clip is not None for part in parts
                ):
                    reply.append(
                        "These are the current lengths. The cut ends can move to the beat."
                    )
            elif (
                ad is None
                or ad.made_from_id != music.pk
                or not timeline.matches(ad.cuts)
                or (ad.end_card or {}).get("words_page") != ad_words.layer_of(job.words_page)
            ):
                reply.append("The ad needs a new join. Call assemble_ad to show it.")
            if job.words_page and job.words_page["timings"] != ad_words.timings_of(timeline):
                reply.append(ad_words.TIMELINE_MOVED)
            reply.extend(timeline.describe())
            if self.windows and call.session.one_agent and job.key_moment_id is not None:
                for part, cut in zip(parts, timeline.cuts, strict=True):
                    clip = part.clip
                    if part.scene.pk != job.key_moment_id or clip is None or clip.seconds is None:
                        continue
                    if reminder := key_moment_trim(
                        cut.scene, start=cut.clip_start, end=cut.clip_end, length=clip.seconds
                    ):
                        reply.append(reminder)
                    break
            call.result = "\n".join(reply)
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
        return call.result


def _clearing_notes(numbers: set[int]) -> list[str]:
    return [
        f"Scene {number}'s previous cut window cleared because it has a new clip."
        for number in sorted(numbers)
    ]


def key_moment_trim(scene: int, *, start: float, end: float, length: float) -> str:
    """Advise from the picture actually kept, using seconds on the original clip."""
    left_out = []
    if start > 0:
        left_out.append(f"0 to {start:g}")
    # The timeline records cut ends to milliseconds, while the source duration is unrounded.
    if end < round(length, 3):
        left_out.append(f"{end:g} to {length:g}")
    if not left_out:
        return ""
    return (
        f"Scene {scene}'s key-moment clip keeps seconds {start:g} to {end:g} and leaves out "
        f"{_listed(left_out)}. Is the key moment inside the kept part?"
    )


def _window_of(choice: WindowChoice, clip: ProducedItem) -> dict[str, float | int]:
    seconds = clip.seconds
    if seconds is None:
        raise Refused(f"scene {choice.scene}'s clip has no measured length.")
    if math.isfinite(choice.start) and math.isfinite(choice.length):
        start = Decimal(str(choice.start))
        end = start + Decimal(str(choice.length))
        if 0 <= start < end <= Decimal(str(seconds)):
            return {"clip": clip.pk, "start": choice.start, "end": float(end)}
    raise Refused(
        f"Scene {choice.scene}'s clip is {seconds:g} seconds long. "
        f"Choose a positive window starting at or after 0 and ending by {seconds:g} seconds."
    )
