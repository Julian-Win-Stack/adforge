"""Tell the Producer how the current pictures relate to the owner's fix."""

import re

from django.db.models import Q
from django.utils import timezone

from chat.models import Message, Session
from jobs import card_versions, real_pictures
from jobs.models import ProducedItem, Scene
from jobs.picture_rules import PICTURE_FIX_FACTS

from .models import SystemNote

# Job and scene numbers are stored as positive small integers.
SCENE_NOTE = re.compile(
    r"^(?:Ad ([1-9]\d{0,4}), )?Scene ([1-9]\d{0,4}):", re.MULTILINE | re.IGNORECASE
)
_WHOLE_AD_NOTE = re.compile(r"^(?:Ad ([1-9]\d*), )?Whole ad:", re.MULTILINE | re.IGNORECASE)
_CLIP_FROM = "Scene {scene}'s current clip was filmed from starting picture {picture}"
_STARTING_PICTURE = "Scene {scene}'s current starting picture is {picture}"
_FROM_PHOTO = ", which was drawn starting from library photo {photo}"


def scene_note_numbers(message: Message) -> list[tuple[int, int]]:
    """The ad and scene number of each scene note in the owner's words."""
    return [
        (int(ad or message.step_ad or 1), int(scene))
        for ad, scene in SCENE_NOTE.findall(message.text)
    ]


def is_box_message(message: Message) -> bool:
    return message.role == Message.Role.USER and (
        getattr(message, "marked_video", None) is not None
        or SCENE_NOTE.search(message.text) is not None
        or _WHOLE_AD_NOTE.search(message.text) is not None
        or any(attachment.note_for_id is not None for attachment in message.attachments.all())
    )


def scene_line(scene: Scene) -> str:
    clip = card_versions.last_selected_clip(scene)
    picture = clip.picture if clip is not None else None
    if picture is not None:
        line = _CLIP_FROM
    elif (picture := scene.current_picture()) is not None:
        line = _STARTING_PICTURE
    else:
        return ""
    line = line.format(scene=scene.number, picture=picture.pk)
    if (photo := ((picture.sent or {}).get("form") or {}).get("start_from")) is not None:
        line += _FROM_PHOTO.format(photo=photo)
    return line + "."


def note_waiting(locked: Session) -> None:
    """Give the box-message facts just after the new asks, under the session lock."""
    boxes = [
        message
        for message in locked.messages.filter(
            role=Message.Role.USER,
            pasted_page=False,
            producer_given_at__isnull=True,
        )
        .select_related("marked_video")
        .prefetch_related("attachments", "marked_video__fixes")
        if is_box_message(message)
    ]
    waiting = locked.system_notes.filter(
        kind=SystemNote.Kind.PICTURE_FIX, read_at__isnull=True
    ).first()
    if not boxes or not (
        ProducedItem.objects.filter(
            job__in=locked.jobs.all(), kind=ProducedItem.Kind.STARTING_PICTURE
        )
        .exclude(file="")
        .exists()
    ):
        # A cut turn can leave an unread note for a message the owner then edited or removed.
        if waiting is not None:
            waiting.delete()
        return
    if waiting is not None and all(message.seq <= locked.producer_read_up_to for message in boxes):
        # On a worker restart, the read cursor can already be past this batch. Keep its
        # saved text and place so a response to the same conversation can be reused.
        return

    named = Q(pk__in=[])
    ad_numbers: set[int] = set()
    for message in boxes:
        for ad, scene in scene_note_numbers(message):
            named |= Q(job__number=ad, number=scene)
        ad_numbers.update(
            int(ad or message.step_ad or 1)
            for ad in _WHOLE_AD_NOTE.findall(message.text)
            if len(ad) <= 5
        )
        named |= Q(pk__in=[attachment.note_for_id for attachment in message.attachments.all()])
        if (video := getattr(message, "marked_video", None)) is not None:
            named |= Q(pk__in=[fix.scene_ref_id for fix in video.fixes.all()])
            ad_numbers.add(video.ad)
    scenes = (
        Scene.objects.filter(named, job__in=locked.jobs.all())
        .select_related("job")
        .order_by("job__number", "number")
    )
    lines = [line for scene in scenes if (line := scene_line(scene))]
    ad_numbers.update(scene.job.number for scene in scenes)
    ads = list(
        locked.jobs.filter(number__in=ad_numbers).select_related("product").order_by("number")
    )
    lines.append(PICTURE_FIX_FACTS)
    for job in ads:
        if listed := real_pictures.list_for(job):
            lines.append(f"Ad {job.number}. {listed}" if len(ads) > 1 else listed)
    text = "\n\n".join(lines)
    if waiting is None:
        SystemNote.objects.create(session=locked, kind=SystemNote.Kind.PICTURE_FIX, text=text)
    else:
        waiting.text = text
        waiting.created_at = timezone.now()
        waiting.save(update_fields=["text", "created_at"])
