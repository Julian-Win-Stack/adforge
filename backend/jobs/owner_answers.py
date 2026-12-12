"""Owner answers reach a scene agent through its checked producer note.

Photos are cleaned and labelled, videos watched, and their durable library identifiers are
handed to the same scene chat. Historical question rows keep their source record while their
answers are delivered to a new scene-agent run; the retired fixing loop is never resumed.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from chat.models import Attachment, Message
from jobs.notices import warnings_for_ad

from . import cut_out, library_items, notices, product_videos, reference_photos, watcher, work
from .job_locks import one_job_at_a_time
from .library import LibraryEntry, LookFrame, library_of, watch_of
from .models import Job, OwnerQuestion, ProductVideo, Scene, SceneStep
from .notices import post_notice

logger = logging.getLogger(__name__)


def resuming(step: SceneStep) -> bool:
    """Whether `step` is a clip step run again with the shop owner's answer to its fix's
    question (`answer`): a worker that stops while it runs leaves it to be run again."""
    return OwnerQuestion.objects.filter(
        agent_fix__step=step, agent_fix__is_scene_agent=True, answer__resumes=True
    ).exists()


def withdraw(scene: Scene) -> None:
    """Withdraw the scene's open question, not answered yet, as a change to the scene starts:
    a newer version moves past it. The chat says so, once."""
    for question in OwnerQuestion.objects.filter(
        scene=scene, answered_at__isnull=True, answer__isnull=True
    ):
        question.delete()
        post_notice(
            scene.job,
            notices.REPLY,
            f"I no longer need an answer to my question about scene {scene.number}'s clip: "
            "the scene is being changed.",
            Message.Level.INFO,
        )


def answered(step: SceneStep) -> bool:
    """Whether `step`'s fix was handed the shop owner's answer to its question."""
    return OwnerQuestion.objects.filter(agent_fix__step=step, answer__taken=True).exists()


@dataclass(frozen=True)
class Taken:
    """What the shop owner's files added to the library: the items, the videos kept and
    watched (a piece can be cut from their moments, look frames or not), a line for the
    agent on each file, including the exact notice for an unusable video."""

    added: list[LibraryEntry]
    watched: list[ProductVideo]
    said: list[str]


def into_the_library(
    job: Job,
    *,
    photos: Sequence[str],
    videos: Sequence[str],
    shows: str,
    cleaned_of: str,
    without_it: str,
) -> Taken:
    """Put the photos and videos the shop owner sent in the chat (file-store keys) into
    `job`'s library: each photo as the clean picture of only `cleaned_of` drawn from it
    (never the raw photo: CONTEXT "Reference photo"), labelled as kept to show `shows` (a
    clean picture needs no product-only version); each video kept and watched, its look
    frames added. A photo no clean picture passes for is said to the shop owner, and
    `without_it`, what happens without it, is logged. Run again, it adds nothing twice, pays
    for nothing twice and says nothing twice."""
    said: list[str] = []
    added: list[LibraryEntry] = []
    for key in photos:
        drawn = _clean_picture(job, key, cleaned_of, without_it)
        if isinstance(drawn, Unusable):
            said.append(f"Their photo isn't in the library: {drawn.why}.")
            continue
        item = library_items.add_owner_photo(job, key, drawn, shows)
        if item is None:
            # The labelling call's red notice told the shop owner.
            said.append("Their photo couldn't be labelled, so it isn't in the library.")
            continue
        added.append(item)
        said.append(f"Their photo is library item {library_items.library_line(item)}")
    watched, from_videos = _videos(job, videos, added)
    return Taken(added, watched, said + from_videos)


@dataclass(frozen=True)
class Unusable:
    """Why no clean picture could be drawn from a photo, for the agent."""

    why: str


def _clean_picture(job: Job, photo: str, cleaned_of: str, without_it: str) -> str | Unusable:
    """The clean picture of only `cleaned_of` drawn from the shop owner's photo at `photo`,
    a cut-out checked by the cut-out check (asked once) and drawn again when it fails, as
    the clean picture of their thing on a fix step is (work.clean_picture). Gives its key, or
    why none passed: the owner is told it cannot be used, and the server log says why
    and `without_it`, what happens without it. Run again, it
    pays for nothing already paid for and says nothing it said."""
    with one_job_at_a_time(work.CLEAN_PICTURE_LOCK, job):
        try:
            return cut_out.redraw_with_check(
                job,
                purpose="make_reference_photo_picture",
                prompt=reference_photos.clean_photo_of(cleaned_of),
                photo=photo,
                check=work.owner_photo_check(
                    job,
                    photo,
                    keep=cleaned_of,
                    named=f"the clean picture of {cleaned_of}",
                    photo_named="the shop owner's photo",
                ),
                unchecked_passes=True,
            )
        except cut_out.CutOutFailed as failed:
            why = failed.why()
    logger.warning(
        "No clean picture from the shop owner's photo %s: %s; %s", photo, why, without_it
    )
    text = "I couldn't make a usable picture from a photo you sent, so I'm going on without it."
    if all(warning["text"] != text for warning in warnings_for_ad(job)):
        post_notice(job, notices.OWNER_FILE_UNUSABLE, text, Message.Level.INFO)
    return Unusable(why)


def _unreadable_video(job: Job, file: str) -> str:
    """Explain one original upload once, and settle its scene-note obligation."""
    attachment = watcher.owner_video_attachment(job, file)
    if attachment is None:
        return "Their video couldn't be opened, so nothing from it was kept."
    name = watcher.owner_video_name(attachment, with_scene=False)
    if attachment.note_scene is not None:
        name += f", sent with your scene {attachment.note_scene} note,"
    text = f"{name} couldn't be opened, so nothing from it was kept. I'm carrying on without it."
    with transaction.atomic():
        # Lock the original attachment so concurrent retries explain this file once.
        Attachment.objects.select_for_update().get(pk=attachment.pk)
        if not attachment.message.session.messages.filter(
            role=Message.Role.NOTICE, text=text
        ).exists():
            post_notice(job, notices.OWNER_VIDEO_FAILURE, text, Message.Level.INFO)
        Attachment.objects.filter(pk=attachment.pk, settled_at__isnull=True).update(
            settled_at=timezone.now()
        )
    return f"Owner notice: {text}"


def _videos(
    job: Job, keys: Sequence[str], added: list[LibraryEntry]
) -> tuple[list[ProductVideo], list[str]]:
    """Keep and watch the videos the shop owner sent, and only those, adding their look
    frames to `added`. Gives the videos watched and what the agent is told of each."""
    kept: list[ProductVideo] = []
    watched: list[ProductVideo] = []
    said: list[str] = []
    for key in keys:
        video = product_videos.keep_owner_video(job, key)
        if video is None:
            said.append(_unreadable_video(job, key))
        else:
            kept.append(video)
    if kept:
        said += watcher.watch_videos(job, job.product.page_text, only=kept)
    for video in kept:
        video.refresh_from_db()
        watch = watch_of(video)
        if watch is None:
            why = video.thrown_out or "it couldn't be watched."
            said.append(f"Their video is left out of the library: {why}")
            continue
        frames = [
            item
            for item in library_of(job)
            if isinstance(item.source, LookFrame) and item.source.video == video.position
        ]
        added += frames
        moments = f"moments 1 to {len(watch.moments)}" if watch.moments else "no moment"
        looks = (
            f" Its look frames are library items {', '.join(str(each.number) for each in frames)}."
            if frames
            else ""
        )
        attachment = watcher.owner_video_attachment(job, video.file)
        filmed = (
            f" {watcher.as_filmed(attachment, watched=True, moments=bool(watch.moments))}"
            if attachment
            else ""
        )
        said.append(
            f"Their video is page video {video.position}, watched: {moments}.{looks}{filmed}"
        )
        watched.append(video)
    return watched, said


def items_said(items: Sequence[LibraryEntry]) -> str:
    """Such as "item 9", or "items 9 and 10"."""
    numbers = [str(item.number) for item in items]
    if len(numbers) == 1:
        return f"item {numbers[0]}"
    return f"items {', '.join(numbers[:-1])} and {numbers[-1]}"
