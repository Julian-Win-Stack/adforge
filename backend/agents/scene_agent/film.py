"""Film a scene picture and return the clip judge's answer."""

from typing import Any, ClassVar

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from pydantic import Field, model_validator

from agents import execution_boundary
from agents.loop import Refused, Tool, ToolResult
from agents.models import ToolCall
from agents.scene_forms import VideoForm, has_quoted_text, video_prompt
from chat.models import Message
from gateway.types import ClipFailed
from jobs import (
    clip_words,
    colours,
    cut_and_send,
    library,
    notices,
    scene_pictures,
    step_lines,
    work,
)
from jobs.models import AgentFix, AgentFixTry, Job, ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.owner_direction import keeps_exact_line
from jobs.pace import h3_planned_clip_seconds

from . import history, lifecycle, page_views
from . import still_shot as stills
from .draw_starting_picture import current_picture
from .make_end_picture import newest_for
from .photos import evidence_photos
from .reference import pieces_for


class Film(Tool):
    """Film a starting picture from this scene.
    Fill the video form after looking at the picture;
    read the clip's frames and judge's answer, then fix the picture or film again as needed.
    """

    name: ClassVar[str] = "film"
    form: VideoForm
    picture: int | None = Field(
        default=None,
        description="Starting picture ID from this scene; omit to use the current working picture.",
    )
    still_shot: stills.StillShot = Field(
        default=stills.NOT_STILL,
        description="Only for a planned still shot (a B-roll showcase with no hand, for a "
        'line about where the product fits or how it looks): "where it fits: pull back" or '
        '"how it looks: push in". Code then films it as a small camera move between the '
        "starting picture and a crop cut from it, around crop_x and crop_y: the crop is the "
        "first frame of a pull back and the last frame of a push in. Any end picture is not "
        "used. Write the camera move in the camera box and beats; nothing else moves.",
    )
    crop_x: int = Field(
        default=50,
        ge=0,
        le=100,
        description="Still shot only: the crop's centre, percent of the starting picture's "
        "width from its left edge: the product for a pull back, the detail the line names "
        "for a push in.",
    )
    crop_y: int = Field(
        default=50,
        ge=0,
        le=100,
        description="Still shot only: the crop's centre, percent of the starting picture's "
        "height from its top edge.",
    )

    @model_validator(mode="before")
    @classmethod
    def _read_saved_arguments(cls, arguments: Any) -> Any:
        if isinstance(arguments, dict):
            return history.tool_arguments(cls.name, arguments)
        return arguments

    def run(self, call: ToolCall) -> ToolResult:
        from . import current_run

        assert call.agent_fix is not None
        fixing = call.agent_fix
        scene = fixing.step.scene
        speaks = scene.sound != "music"
        row = fixing.tries.filter(tool_call=call).first()
        if row is None:
            window = current_run(fixing)
            if lifecycle.clips_used_up(window):
                raise Refused(lifecycle.CLIP_LIMIT_REACHED)
            # The old tool refused two choices before reservation. Keep that for saved calls.
            if (
                call.arguments.get("picture") is not None
                and call.arguments.get("closest_picture") is not None
            ):
                raise Refused("Choose one starting picture ID.")
            picture = starting_picture(call, self.picture)
            # Code's fixed lines are exempt; only the agent's form boxes are checked.
            boxes: list[str] = []
            for value in self.form.model_dump().values():
                boxes.extend(value if isinstance(value, list) else [value])
            if any(has_quoted_text(box) for box in boxes):
                raise Refused(
                    "The video form has quoted text. "
                    "On-screen words belong in the overlay: use hand_back; "
                    "code supplies the spoken line. "
                    "Rewrite the form before filming."
                )
            seconds = None
            if speaks:
                lifecycle._validate_line(scene.line, owner_exact=keeps_exact_line(scene))
            else:
                if scene.seconds is None:
                    raise Refused("The scene needs a planned duration before filming.")
                seconds = h3_planned_clip_seconds(scene.seconds)
            still = self.still_shot != stills.NOT_STILL
            if still and scene.kind != Scene.Kind.BROLL:
                raise Refused("Only a B-roll scene can be a planned still shot.")
            # A still shot's other end is a crop of the starting picture, never an end picture.
            end_picture = None if still else newest_for(picture)
            _note_a_judge_failed_pair(scene, picture, end_picture)
            execution_boundary.before_film(call, fixing, picture, end_picture)
            pieces = pieces_for(call, self.form)
            voice_words = work.voice_words(scene.job) if speaks else ""
            prompt = video_prompt(
                self.form,
                reference_mode=bool(pieces),
                end_picture=end_picture is not None or still,
                line=scene.line,
                voice_words=voice_words,
                kind=scene.kind,
                gender=scene.job.person_gender,
                hook=scene.number == 1,
                still_shot=self.still_shot,
                speech=speaks,
            )
            first_file = picture.file
            last_file = end_picture.file if end_picture is not None else None
            if still:
                first_file, last_file = stills.frames(
                    picture.file, self.still_shot, self.crop_x, self.crop_y
                )
            selected = evidence_photos(picture)
            # The clip judge gets the page views the picture was drawn and checked with.
            photos = [
                *(photo for photo in selected if photo.library_number is not None),
                *page_views.drawn_with(picture),
            ]
            colour = cut_and_send.planned_colour(scene)
            labels = page_views.judge_labels(scene.job, photos, colour, scene=scene.number)
            sent = library.SentList(
                colour=colour or colours.NONE,
                pictures=[
                    library.SentPicture(
                        image=number,
                        tier=3,
                        library_number=None,
                        drawn=work.drawn_for(scene.person_shown),
                        for_=None,
                        label=label,
                        file=file,
                    )
                    for number, (label, file) in enumerate(
                        [("Starting picture", first_file), ("End picture", last_file)],
                        1,
                    )
                ]
                if pieces and last_file
                else [],
                pieces=pieces,
                left_out=[],
                recolours=[],
                prompt=prompt,
                mode="reference" if pieces else "start_frame",
                starting_picture=library.StartingPicture(file=first_file),
                end_picture=library.StartingPicture(file=last_file) if last_file else None,
                failed_end_picture_id=(
                    end_picture.pk
                    if end_picture is not None
                    and (end_picture.ruling or {}).get("status") == "failed"
                    else None
                ),
                scene_run=window.pk,
                voice_words=voice_words,
                seconds=seconds,
                picture_photos=[
                    library.SentPicture(
                        image=number,
                        tier=library.PAGE_VIEW_TIER if photo.page_view else 2,
                        library_number=photo.library_number,
                        drawn=None,
                        for_=None,
                        label=label,
                        file=photo.file,
                    )
                    for number, (photo, label) in enumerate(zip(photos, labels, strict=True), 1)
                ],
            )
            row = submit_try(fixing, call, window, picture, prompt, sent)
        window = render_try(fixing, row, transcribe=speaks)
        return close_try(fixing, row, window)


def starting_picture(call: ToolCall, requested: int | None) -> ProducedItem:
    """Select a current starting picture from the scene, whatever its check reported."""
    assert call.agent_fix is not None
    scene = call.agent_fix.step.scene
    if requested is None:
        picture = current_picture(call)
        if picture is None:
            raise Refused("There is no starting picture yet; draw one first.")
    else:
        picture = scene.produced.filter(
            kind=ProducedItem.Kind.STARTING_PICTURE, pk=requested
        ).first()
        if picture is None:
            raise Refused("Name a starting picture from this scene.")
    if not scene_pictures.matches(picture, scene):
        raise Refused("The starting picture is out of date; draw a new picture.")
    return picture


def submit_try(
    fixing: AgentFix,
    call: ToolCall,
    window: SceneAgentRun,
    picture: ProducedItem,
    prompt: str,
    sent: library.SentList,
) -> AgentFixTry:
    """Keep a new clip try of `window` before it is paid for: its clip step, its row and one
    more of the run's clips used."""
    with transaction.atomic():
        reserved = SceneAgentRun.objects.filter(pk=window.pk, clips__lt=lifecycle.MOST_TRIES)
        if not reserved.update(clips=F("clips") + 1):
            raise Refused(lifecycle.CLIP_LIMIT_REACHED)
        step = lifecycle._try_step(
            fixing,
            call,
            SceneStep.Kind.CLIP,
            picture=picture,
            motion_prompt=prompt,
        )
        return AgentFixTry.objects.create(
            agent_fix=fixing,
            number=fixing.tries.count() + 1,
            tool_call=call,
            step=step,
            picture=picture,
            scene_row=lifecycle._row(fixing.step.scene),
            video_prompt=prompt,
            sent=sent.model_dump(mode="json"),
        )


def render_try(fixing: AgentFix, row: AgentFixTry, *, transcribe: bool) -> SceneAgentRun:
    """Make the try's clip, or take the one already made, and have it judged; with
    `transcribe`, its spoken words are read too. Whether it passes is kept on the row. Gives
    back the run that submitted it."""
    scene = fixing.step.scene
    assert row.step is not None and row.sent is not None
    step = row.step
    sent = library.SentList.model_validate(row.sent)
    assert sent.scene_run is not None
    window = SceneAgentRun.objects.get(pk=sent.scene_run)
    if row.clip is None:
        # Older workers could reserve a third try before making the provider request.
        # Recover clips already requested, but apply the new cap to unstarted renders.
        beyond_cap = (
            window.clips > lifecycle.MOST_TRIES
            and fixing.tries.filter(sent__scene_run=window.pk, number__lte=row.number).count()
            > lifecycle.MOST_TRIES
        )
        try:
            clip = step.produced.filter(kind=ProducedItem.Kind.CLIP).first()
            if clip is None:
                with step_lines.showing(
                    scene.job,
                    f"filming clip {row.number}",
                    scene_step=fixing.step,
                    detail=row.tool_call.why,
                ):
                    clip = work._make_clip(
                        step,
                        motion=row.video_prompt,
                        sent=sent,
                        new_render_refusal=lifecycle.CLIP_LIMIT_REACHED if beyond_cap else "",
                    )
        except Exception as error:
            # A render that failed, whatever stopped it, used up its try: the last one ends
            # the run by the cap, as a last try that failed its check does.
            _end_by_the_cap_after_its_last_try(fixing, window)
            if not isinstance(error, ClipFailed):
                raise
            if sent.end_picture is not None:
                text = f"H3 refused scene {scene.number}'s clip with an end picture: {error}"
                notices.post_notice(
                    scene.job, notices.END_PICTURE_CLIP_REFUSED, text, Message.Level.PROBLEM
                )
                raise Refused(text) from error
            raise
        ProducedItem.objects.filter(pk=clip.pk).update(remake=row.number, change=window.instruction)
        clip.refresh_from_db()
        transcript = work.transcribe_clip(step, clip) if transcribe else None
        if settings.QUALITY_CHECKS:
            if transcript is not None:
                clip_words.trim_leading_words(step, clip, transcript)
            if "verdict" not in (clip.ruling or {}):
                with step_lines.showing(
                    scene.job, f"checking clip {row.number}", scene_step=fixing.step
                ):
                    work._judge_clip(step, clip)
                clip.refresh_from_db()
        if transcript is not None:
            clip_words.record_pace(step, clip, transcript)
        row.clip = clip
        row.save(update_fields=["clip"])
        lifecycle._done(step)
    _note_failed_pictures(scene, row, sent)
    # Recompute saved tries from the clip judge, ignoring retired check verdicts.
    row.passed = lifecycle.passes(row)
    row.save(update_fields=["passed"])
    return window


def _note_failed_pictures(scene: Scene, row: AgentFixTry, sent: library.SentList) -> None:
    """Record the pictures that failed their check once their clip exists."""
    picture = row.picture
    failed_start = (
        picture.pk
        if picture is not None and (picture.ruling or {}).get("status") == "failed"
        else None
    )
    failed_end = sent.failed_end_picture_id
    if failed_start is None and failed_end is None:
        return
    assert row.clip_id is not None
    with transaction.atomic():
        locked = Job.objects.select_for_update().get(pk=scene.job_id)
        for number, label, kind in (
            (failed_start, "starting picture", notices.FAILED_STARTING_PICTURE_FILMED),
            (failed_end, "end picture", notices.FAILED_END_PICTURE_FILMED),
        ):
            if number is None:
                continue
            text = (
                f"Scene {scene.number}: filmed {label} {number} despite its failed check "
                f"(clip {row.clip_id})."
            )
            if all(warning.get("text") != text for warning in locked.warnings):
                notices.post_notice(locked, kind, text, Message.Level.PROBLEM, scene=scene.number)


def close_try(fixing: AgentFix, row: AgentFixTry, window: SceneAgentRun) -> ToolResult:
    """Under the job's lock: a passing try finishes the scene, a failed last try ends the run
    by the cap; what the agent is told about the try."""
    from . import current_run, finish

    scene = fixing.step.scene
    with transaction.atomic():
        Job.objects.select_for_update().get(pk=scene.job_id)
        # An in-flight clip belongs to the window that submitted it. A newer note
        # stays active, including when this old clip passed or used its last try.
        if current_run(fixing).pk != window.pk:
            return lifecycle._told(row)
        if row.passed:
            AgentFix.objects.filter(pk=fixing.pk).update(
                passed=row.clip, finished_at=timezone.now()
            )
            SceneAgentRun.objects.filter(pk=window.pk).update(finished_at=timezone.now())
            assert row.clip is not None
            work.finish_with_clip(scene, row.clip)
        elif lifecycle.clips_used_up(window):
            fixing.ended_by_cap = True
            fixing.save(update_fields=["ended_by_cap"])
            finish(fixing, lifecycle.ENDED_BY_CAP)
    return lifecycle._told(row)


def _note_a_judge_failed_pair(
    scene: Scene, picture: ProducedItem, end_picture: ProducedItem | None
) -> None:
    """Record filming `picture` with `end_picture` again when the clip judge failed the last
    clip filmed from that same pair (round 11: the same picture filmed again failed 5 of 6
    times). The scene agent is asked to change the second clip. The earlier refusal never
    fired in round 12 (Julian, Nov 9 2026, rules review). Only the clip judge's fail counts."""
    end_file = end_picture.file if end_picture is not None else None
    last = next(
        (
            each
            for each in AgentFixTry.objects.filter(
                agent_fix__step__scene_id=scene.pk, picture=picture, clip__isnull=False
            )
            .select_related("clip")
            .order_by("-created_at", "-pk")
            if ((each.sent or {}).get("end_picture") or {}).get("file") == end_file
        ),
        None,
    )
    if last is None or last.clip is None or (last.clip.ruling or {}).get("verdict") != "fail":
        return
    pair = f"starting picture {picture.pk}" + (
        f" with end picture {end_picture.pk}" if end_picture is not None else ""
    )
    notices.post_notice(
        scene.job,
        notices.SAME_PICTURE_FILMED_AGAIN,
        f"Scene {scene.number}: {pair} is filmed again though the clip judge failed its last "
        f"clip (try {last.number}).",
        Message.Level.PROBLEM,
        scene=scene.number,
    )


# Why a run ended when the video model made none of its tries.
NO_CLIP_RENDERED = "the video model couldn't make any of its {tries} tries."


def _end_by_the_cap_after_its_last_try(fixing: AgentFix, window: SceneAgentRun) -> None:
    """End `window`'s run by the cap when its last try is used and its run is still the
    scene's current one."""
    if lifecycle.clips_used_up(window):
        _end_by_the_cap(fixing, window, NO_CLIP_RENDERED.format(tries=window.clips))


def _end_by_the_cap(fixing: AgentFix, window: SceneAgentRun, no_clip: str) -> None:
    """End `window`'s run by the cap, its tries for the owner to pick from, when its run is
    still the scene's current one. With no clip made in this run, there are no tries of its
    to pick from: the run ends for `no_clip` and the scene waits instead."""
    from . import current_run, finish

    with transaction.atomic():
        Job.objects.select_for_update().get(pk=fixing.step.scene.job_id)
        if current_run(fixing).pk != window.pk:
            return
        if not fixing.tries.filter(clip__isnull=False, sent__scene_run=window.pk).exists():
            finish(fixing, no_clip)
            return
        fixing.ended_by_cap = True
        fixing.save(update_fields=["ended_by_cap"])
        finish(fixing, lifecycle.ENDED_BY_CAP)
