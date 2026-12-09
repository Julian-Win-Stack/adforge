"""Prepare and show the pictures alongside the owner's marked fixes."""

import tempfile
from pathlib import Path

from django.db import transaction
from django.utils import timezone

from adforge import file_store
from gateway.gateway import UnreadableImage, check_readable
from gateway.types import Image, Shown
from jobs import notices
from jobs.marked_frames import Box, MarkedFrameError, mark_frame

from . import messages
from .marked_fix_text import FixDescription, VideoDescription, box_place, write_block
from .models import Attachment, MarkedFix, MarkedVideo, Message, Session


def prepare(video: MarkedVideo) -> None:
    """Render unfinished pictures in the turn worker and keep each fix's result once."""
    unfinished = list(
        video.fixes.filter(picture="", frames_failed=False).values_list("pk", flat=True)
    )
    if not unfinished:
        return
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "marked.mp4"
        try:
            file_store.copy_to(video.video_file, source)
        except OSError as error:
            _mark_failed(video, unfinished, error)
            return
        for fix_id in unfinished:
            try:
                _prepare_one(video, fix_id, source)
            except (MarkedFrameError, OSError) as error:
                _mark_failed(video, [fix_id], error)


def _prepare_one(video: MarkedVideo, fix_id: int, source: Path) -> None:
    with transaction.atomic():
        fix = MarkedFix.objects.select_for_update().get(pk=fix_id)
        if fix.picture or fix.frames_failed:
            return
        made = mark_frame(source, fix.at, [Box(**box) for box in fix.boxes])
        folder = f"marked-fixes/{video.message.session_id}/{fix.pk}"
        fix.picture = _keep(f"{folder}/whole.jpg", made.whole)
        fix.close_ups = [
            _keep(f"{folder}/close-up-{number}.jpg", crop)
            for number, crop in enumerate(made.close_ups, 1)
        ]
        # The composer may already have shown this message without any pictures.
        locked = Session.objects.select_for_update().get(pk=video.message.session_id)
        # The Producer has already advanced the read mark under this same lock.
        # A withdrawal that beat it prevented this work from being scheduled at all.
        changed = locked.messages.filter(pk=video.message_id, role=Message.Role.USER).update(
            change=messages.next_change(locked)
        )
        if changed:
            fix.width, fix.height = made.width, made.height
            fix.save(update_fields=["picture", "close_ups", "width", "height"])


def _mark_failed(video: MarkedVideo, fix_ids: list[int], error: Exception) -> None:
    # All these fixes name the same source. Keep every failed row and one warning for
    # that marked message, in the same transaction, even if workers overlap or restart.
    with transaction.atomic():
        MarkedVideo.objects.select_for_update().only("pk").get(pk=video.pk)
        warned = video.fixes.filter(frames_failed=True).exists()
        updated = video.fixes.filter(pk__in=fix_ids, picture="", frames_failed=False).update(
            frames_failed=True
        )
        if updated and not warned:
            notices.record(
                video.message.session,
                notices.MARKED_FIX_PICTURES_UNAVAILABLE,
                f"Could not prepare all marked pictures on {video.label} "
                f"from message {video.message.seq}: {error}",
                Message.Level.PROBLEM,
                job=video.job,
            )


def _keep(key: str, picture: bytes) -> str:
    return file_store.save_once(key, lambda: picture, whole=file_store.whole_picture)


def for_producer(video: MarkedVideo) -> tuple[str, list[Shown]]:
    """Keep the first rendered marked message, including any unavailable photos."""
    handoff = video.producer_handoff
    if handoff is None:
        prepare(video)
        text, groups = described(video)
        handoff = {
            "text": text,
            "pictures": [picture.model_dump() for group in groups.values() for picture in group],
        }
        stored = MarkedVideo.objects.filter(pk=video.pk, producer_handoff__isnull=True).update(
            producer_handoff=handoff
        )
        if not stored:
            video.refresh_from_db(fields=["producer_handoff"])
            handoff = video.producer_handoff
            assert handoff is not None
    return handoff["text"], [Shown(**picture) for picture in handoff["pictures"]]


def described(video: MarkedVideo) -> tuple[str, dict[int, list[Shown]]]:
    """Read frozen fix details and pictures in the same order as the formatted block."""
    fixes = list(video.fixes.prefetch_related("photos"))
    owner_numbers = (
        {
            photo.pk: number
            for number, photo in messages.owner_photos(
                video.message.session, through=video.message.seq
            ).items()
        }
        if any(fix.photos.all() for fix in fixes)
        else {}
    )
    # Each photo's chat picture number too, the number make_picture takes (#1424).
    chat_numbers = (
        {
            photo.pk: number
            for number, photo in messages.chat_pictures(
                video.message.session, through=video.message.seq
            ).items()
        }
        if owner_numbers
        else {}
    )
    descriptions = []
    pictures: dict[int, list[Shown]] = {}
    for fix in fixes:
        shown, unreadable = _pictures(video, fix, owner_numbers, chat_numbers)
        descriptions.append(_description(fix, shown, unreadable))
        pictures[fix.number] = shown
    text, order = write_block(
        VideoDescription(
            video.label, video.length, video.finished_ad, "" if video.newest else video.newest_label
        ),
        descriptions,
    )
    return text, {number: pictures[number] for number in order}


def _description(fix: MarkedFix, pictures: list[Shown], unreadable: list[int]) -> FixDescription:
    return FixDescription(
        number=fix.number,
        at=fix.at,
        words=fix.words,
        scene=fix.scene,
        scene_seconds=fix.scene_seconds,
        cut=(fix.cut_start, fix.cut_end)
        if fix.cut_start is not None and fix.cut_end is not None
        else None,
        boxes=tuple(
            _where(Box(**box), f" {letter}" if len(fix.boxes) > 1 else "", fix.width, fix.height)
            for letter, box in zip("ABC", fix.boxes, strict=False)
        ),
        pictures=tuple(picture.label for picture in pictures),
        frames_failed=fix.frames_failed,
        unreadable_photos=tuple(unreadable),
    )


def _where(box: Box, letter: str, width: int | None, height: int | None) -> str:
    place = box_place(box.x + box.w / 2, box.y + box.h / 2)
    if width is None or height is None:
        coordinates = f"x={box.x:.2%} y={box.y:.2%} w={box.w:.2%} h={box.h:.2%} of the picture"
    else:
        x, y, w, h = box.pixels(width, height)
        coordinates = f"x={x} y={y} w={w} h={h} of the {width}x{height} picture"
    return f"box{letter}, {place} ({coordinates})"


def _pictures(
    video: MarkedVideo,
    fix: MarkedFix,
    owner_numbers: dict[int, int],
    chat_numbers: dict[int, int] | None = None,
) -> tuple[list[Shown], list[int]]:
    name = f"Fix {fix.number}: "
    shown = [Shown(label=name + "whole picture", key=fix.picture)] if fix.picture else []
    for letter, key in zip("ABC", fix.close_ups, strict=False):
        label = f"close-up {letter}" if len(fix.close_ups) > 1 else "close-up"
        shown.append(Shown(label=name + label, key=key))
    unreadable = []
    for photo in fix.photos.all():
        number = owner_numbers.get(photo.pk)
        if number is None:
            continue
        chat = (chat_numbers or {}).get(photo.pk)
        said = f", chat picture {chat}" if chat is not None else ""
        caption = f"owner's photo (owner photo {number}{said})"
        image = Image(label=name + caption, key=photo.file)
        try:
            check_readable(image)
        except (UnreadableImage, OSError) as error:
            unreadable.append(number)
            _record_unreadable_photo(video, photo, number, error)
        else:
            shown.append(Shown(label=image.label, key=image.key))
    return shown, unreadable


def _record_unreadable_photo(
    video: MarkedVideo, photo: Attachment, number: int, error: Exception
) -> None:
    with transaction.atomic():
        settled = Attachment.objects.filter(pk=photo.pk, settled_at__isnull=True).update(
            settled_at=timezone.now()
        )
        if settled:
            notices.record(
                video.message.session,
                notices.MARKED_FIX_OWNER_PHOTO_UNREADABLE,
                f"Could not open owner photo {number} for marked fixes in "
                f"message {video.message.seq}: {error}",
                Message.Level.PROBLEM,
                scene=photo.note_scene,
                job=video.job,
            )
