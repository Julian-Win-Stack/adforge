"""Film a scene picture and return the clip judge's answer."""

from django.conf import settings
from django.db import transaction
from django.db.models import F

from agents.loop import Refused
from agents.models import ToolCall
from chat.models import Message
from gateway.types import ClipFailed
from jobs import (
    clip_words,
    library,
    notices,
    step_lines,
    work,
)
from jobs.models import AgentFix, AgentFixTry, Job, ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.notices import warnings_for_ad

from . import lifecycle, page_views, pieces, turn_sheet
from .photos import evidence_photos


def submit_try(
    fixing: AgentFix,
    call: ToolCall,
    window: SceneAgentRun,
    picture: ProducedItem | None,
    prompt: str,
    sent: library.SentList,
    *,
    background_step: SceneStep | None = None,
    clip_limit: int = lifecycle.MOST_TRIES,
) -> AgentFixTry:
    """Keep a new clip try of `window` before it is paid for: its clip step, its row and one
    more of the run's clips used."""
    with transaction.atomic():
        reserved = SceneAgentRun.objects.filter(pk=window.pk, clips__lt=clip_limit)
        if not reserved.update(clips=F("clips") + 1):
            raise Refused(lifecycle.CLIP_LIMIT_REACHED)
        step = lifecycle._try_step(
            fixing,
            call,
            SceneStep.Kind.CLIP,
            picture=picture,
            motion_prompt=prompt,
        )
        if background_step is not None:
            step.reference_photos.set(background_step.reference_photos.all())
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


def render_try(
    fixing: AgentFix,
    row: AgentFixTry,
    *,
    transcribe: bool,
    background_step: SceneStep | None = None,
    clip_limit: int = lifecycle.MOST_TRIES,
) -> SceneAgentRun:
    """Make the try's clip, or take the one already made, and have it judged; with
    `transcribe`, its spoken words are read too. Whether it passes is kept on the row. Gives
    back the run that submitted it."""
    scene = fixing.step.scene
    assert row.step is not None and row.sent is not None
    step = row.step
    reporting_step = background_step or fixing.step
    sent = library.SentList.model_validate(row.sent)
    assert sent.scene_run is not None
    window = SceneAgentRun.objects.get(pk=sent.scene_run)
    if row.clip is None:
        # Older workers could reserve a third try before making the provider request.
        # Recover clips already requested, but apply the new cap to unstarted renders.
        beyond_cap = (
            window.clips > clip_limit
            and fixing.tries.filter(sent__scene_run=window.pk, number__lte=row.number).count()
            > clip_limit
        )
        try:
            clip = step.produced.filter(kind=ProducedItem.Kind.CLIP).first()
            if clip is None:
                with step_lines.showing(
                    scene.job,
                    f"filming clip {row.number}",
                    scene_step=reporting_step,
                    detail="" if background_step is not None else row.tool_call.why,
                ):
                    clip = work._make_clip(
                        step,
                        motion=row.video_prompt,
                        sent=sent,
                        new_render_refusal=lifecycle.CLIP_LIMIT_REACHED if beyond_cap else "",
                    )
        except Exception as error:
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
                    scene.job, f"checking clip {row.number}", scene_step=reporting_step
                ):
                    work._judge_clip(step, clip)
                clip.refresh_from_db()
            turn_sheet.keep(scene.job, clip, sent)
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


def judge_picture_references(
    scene: Scene, picture: ProducedItem, colour: str
) -> list[library.SentPicture]:
    """The clip judge gets the real photos and page views used to draw the picture. Of a joined
    product, those of the pieces the picture shows, each with a real photo of its own."""
    photos = [
        *(photo for photo in evidence_photos(picture) if photo.library_number is not None),
        *page_views.drawn_with(picture),
    ]
    shown = pieces.shown_in(picture, photos)
    piece_of = {photo.file: one.name for one in shown for photo in one.photos}
    if shown:
        photos = pieces.only(scene, shown, photos)
    labels = page_views.judge_labels(scene.job, photos, colour, scene=scene.number)
    return [
        library.SentPicture(
            image=number,
            tier=library.PAGE_VIEW_TIER if photo.page_view else 2,
            library_number=photo.library_number,
            drawn=None,
            for_=None,
            label=label,
            file=photo.file,
            piece=piece_of.get(photo.file, ""),
        )
        for number, (photo, label) in enumerate(zip(photos, labels, strict=True), 1)
    ]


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
        locked = Job.with_dropped.select_for_update().get(pk=scene.job_id)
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
            if all(warning.get("text") != text for warning in warnings_for_ad(locked)):
                notices.post_notice(locked, kind, text, Message.Level.PROBLEM, scene=scene.number)


def note_a_judge_failed_pair(
    scene: Scene, picture: ProducedItem, end_picture: ProducedItem | None
) -> None:
    """Record filming `picture` with `end_picture` again when the clip judge failed the last
    clip filmed from that same pair (round 11: the same picture filmed again failed 5 of 6
    times). The Producer is asked to change the second clip. The earlier refusal never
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
