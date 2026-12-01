"""Choose which part of a saved clip plays in the joined ad."""

import math
from decimal import Decimal

from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

from jobs import assembly, work
from jobs.models import Job, ProducedItem, Scene

from .loop import Refused
from .models import ToolCall
from .producer_common import AdTool, _a_planned_job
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
            Job.objects.select_for_update().get(pk=job.pk)
            expired = set(
                job.scenes.filter(cut_window__cleared=True).values_list("number", flat=True)
            )
            try:
                clips, music = assembly_inputs(job, music_required=False)
            except Refused as stopped:
                if not expired:
                    raise
                raise Refused("\n".join([*_clearing_notes(expired), str(stopped)])) from stopped
            by_number: dict[int, tuple[Scene, ProducedItem]] = {}
            for clip, _ in clips:
                assert clip.scene is not None
                by_number[clip.scene.number] = (clip.scene, clip)
            requested: dict[int, dict[str, float | int]] = {}
            for choice in self.windows:
                if choice.scene in requested:
                    raise Refused(f"give one cut window for scene {choice.scene}.")
                if choice.scene not in by_number:
                    raise Refused(f"this ad has no scene {choice.scene}.")
                _, clip = by_number[choice.scene]
                requested[choice.scene] = _window_of(choice, clip)

            changed = []
            for number, (scene, clip) in by_number.items():
                saved = scene.cut_window
                current = work.clip_window(scene, clip.pk)
                if saved is not None and current is None:
                    expired.add(number)
                window = requested.get(number, saved if current is not None else None)
                if window != saved:
                    scene.cut_window = window
                    changed.append(scene)
            try:
                timeline = work.ad_timeline(clips, music)
            except assembly.InvalidCutWindow as invalid:
                raise Refused("\n".join([*_clearing_notes(expired), str(invalid)])) from invalid
            Scene.objects.bulk_update(changed, ["cut_window"])
            reply = _clearing_notes(expired)
            ad = work.latest(job, ProducedItem.Kind.FINISHED_AD)
            if music is None:
                reply.append("Make the music before joining the ad.")
                if not any(cut.sounded for cut in timeline.cuts):
                    reply.append(
                        "These are the current lengths. The cut ends can move to the beat."
                    )
            elif ad is None or ad.made_from_id != music.pk or not timeline.matches(ad.cuts):
                reply.append("The ad needs a new join. Call assemble_ad to show it.")
            reply.extend(timeline.adjustments)
            reply.extend(text for _, text in timeline.notices)
            length = timeline.music_seconds
            if length is not None and 0 < length < timeline.seconds:
                reply.append(
                    f"The saved music lasts {length:g} seconds. It will be repeated to cover "
                    f"all {timeline.seconds:g} seconds through the end card."
                )
            reply.extend(
                f"Scene {cut.scene} uses clip seconds {cut.clip_start:g} to {cut.clip_end:g}. "
                f"In the ad it plays from {cut.start:g} to {cut.end:g}."
                for cut in timeline.cuts
            )
            reply.append(
                f"End card starts at {timeline.end_card_start:g}. "
                f"The ad is {timeline.seconds:g} seconds long."
            )
            call.result = "\n".join(reply)
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
        return call.result


def _clearing_notes(numbers: set[int]) -> list[str]:
    return [
        f"Scene {number}'s previous cut window cleared because it has a new clip."
        for number in sorted(numbers)
    ]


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
