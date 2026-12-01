"""Adding to a conversation. Every message in a session goes through here, so they are
always numbered in the order they become visible."""

from collections.abc import Sequence
from typing import Literal, NamedTuple

from django.db import transaction
from django.db.models import Max
from django.utils.text import Truncator

from gateway.types import Handoff
from jobs.models import ProducedItem, Scene

from .models import Attachment, Message, Session

# How long a session's name may be, once it is taken from the first message.
NAME_LENGTH = 80

# The result of the page panel's message once its pasted page is kept as the page.
PASTE_ACCEPTED = "accepted"


class ChatMessage(Handoff):
    """One message in the conversation with the shop owner as a model sees it."""

    by: Literal["user", "producer"]
    text: str


class AttachedFile(NamedTuple):
    """A file for a message to carry. It is already in the file store. `scene` is the
    number of the scene it is the starting picture or clip of, if any, and `version` the
    label of the scene version it is shown as, and `clip` the clip a video shows, so the
    chat can show what that clip was sent. `note_for` is the scene whose note an owner
    photo or video was sent with."""

    kind: Attachment.Kind
    file: str
    scene: int | None = None
    version: str = ""
    clip: ProducedItem | None = None
    note_for: Scene | None = None


class StepSignal(NamedTuple):
    """What a message says of a scene's starting picture or clip: that it started, was
    made, or ended with nothing made."""

    scene: int
    kind: Message.StepKind
    state: Message.StepState
    ad: int | None = None


class SuggestedNote(NamedTuple):
    """A note for the shop owner to send or change about scene `scene`, filling its card."""

    scene: int
    text: str


def add(
    session: Session,
    *,
    role: Message.Role,
    text: str = "",
    level: Message.Level | None = None,
    carrying: Sequence[AttachedFile] = (),
    ad: int | None = None,
    step: StepSignal | None = None,
    suggested: SuggestedNote | None = None,
    tries_of: int | None = None,
    chosen_clip: int | None = None,
    watch_clip: ProducedItem | None = None,
    owner_question: int | None = None,
    pasted_page: bool = False,
    pasted_page_result: str = "",
    wants_pasted_page: bool | None = None,
    wants_more_photos: bool = False,
    plan_card: int | None = None,
    answers_plan_card: int | None = None,
) -> Message:
    """Say something in a session, with any files it carries, and name the session from
    the first thing the user types. A notice carries its `level`; nothing else does. A
    message and its files can name the `ad` they belong to. A message about a scene's
    starting picture or clip carries its `step`, and one may
    suggest a note on a scene. One showing every
    try of a clip the judge failed names its clip step, `tries_of`, and the shop owner's tap
    on one of them names the try chosen, `chosen_clip`. A notice asking the owner to watch
    a clip names `watch_clip`, so it opens that exact clip on its scene card.
    The notice saying the fixing agent
    asked the shop owner a question names it, `owner_question`. A notice about the product page says
    whether it wants the page panel, `wants_pasted_page`. The page panel's message is a
    `pasted_page`; it and code's notice answering it carry the `pasted_page_result`, and a
    notice keeping one with too few photos `wants_more_photos`. The producer's message showing
    a plan card names it, `plan_card`, and the shop owner's answer to one, `answers_plan_card`.

    Messages are numbered 1, 2, 3... per session. The session row is locked while
    numbering, so messages always become visible in number order. Without that, a poll
    could see #12 before #11 is saved, move its "since" marker past 11, and never show #11.
    For the same reason a message and its files are saved together: a poll that saw the
    message first would move past it and never show the picture.
    """
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=session.pk)
        if step is not None and step.ad is not None:
            ad = step.ad
        last = locked.messages.aggregate(last=Max("seq"))["last"] or 0
        message = Message.objects.create(
            session=locked,
            seq=last + 1,
            role=role,
            level=level or "",
            text=text,
            step_ad=ad,
            step_scene=step.scene if step else None,
            step_kind=step.kind if step else "",
            step_state=step.state if step else "",
            suggested_note=suggested.text if suggested else "",
            suggested_note_scene=suggested.scene if suggested else None,
            tries_of_id=tries_of,
            chosen_clip_id=chosen_clip,
            watch_clip=watch_clip,
            owner_question_id=owner_question,
            pasted_page=pasted_page,
            pasted_page_result=pasted_page_result,
            wants_pasted_page=wants_pasted_page,
            wants_more_photos=wants_more_photos,
            plan_card_id=plan_card,
            answers_plan_card_id=answers_plan_card,
        )
        Attachment.objects.bulk_create(
            Attachment(
                message=message,
                position=position,
                kind=attached.kind,
                file=attached.file,
                ad=_attachment_ad(attached, ad),
                scene=attached.scene,
                version=attached.version,
                clip=attached.clip,
                note_scene=attached.note_for.number if attached.note_for else None,
                note_for=attached.note_for,
            )
            for position, attached in enumerate(carrying, start=1)
        )
        # A user who started with only photos gets the name from the first words they type.
        if role == Message.Role.USER and text and not locked.name:
            locked.name = name_from(text)
            locked.save(update_fields=["name"])
    return message


def _attachment_ad(attached: AttachedFile, ad: int | None) -> int | None:
    if attached.note_for is not None:
        return attached.note_for.job.number
    if attached.clip is not None:
        return attached.clip.job.number
    return ad


def as_read(message: Message, *, numbered: bool = False) -> str:
    """The message as an agent reads it: its words, then a note of the files it carries,
    since a model given the conversation can't see them. A message may carry only files.
    `numbered` numbers the shop owner's photos and videos through the chat, as "owner photo 3",
    so the producer can name each file and the scene of its note, as
    "owner video 3, sent with the Scene 2 note"; no other
    model is told, so what the judges read is as it was."""
    counts: dict[str, int] = {}
    for attachment in message.attachments.all():
        counts[attachment.kind] = counts.get(attachment.kind, 0) + 1
    if not counts:
        return message.text
    carried = [f"{count} {kind}{'s' if count != 1 else ''}" for kind, count in counts.items()]
    numbers_said = ""
    if numbered and message.role == Message.Role.USER:
        named = [
            _with_their_notes(message, kind, name)
            if _sent_with_notes(message)
            else _numbered(name, _owner_files_before(message, kind) + 1, counts[kind])
            for kind, name in ((Attachment.Kind.PICTURE, "photo"), (Attachment.Kind.VIDEO, "video"))
            if counts.get(kind)
        ]
        numbers_said = f": {' and '.join(named)}" if named else ""
    note = f"[Attached {' and '.join(carried)}{numbers_said}]"
    return f"{message.text}\n\n{note}" if message.text else note


def owner_photos(session: Session, *, up_to: int | None = None) -> list[Attachment]:
    """Every photo the shop owner attached in the chat, in the order sent: owner photo 1
    first. With `up_to`, only photos the reader had seen by that message sequence."""
    photos = Attachment.objects.filter(
        message__session=session,
        message__role=Message.Role.USER,
        kind=Attachment.Kind.PICTURE,
    )
    if up_to is not None:
        photos = photos.filter(message__seq__lte=up_to)
    return list(photos.order_by("message__seq", "position"))


def chat_pictures(session: Session, *, through: int | None = None) -> list[Attachment]:
    """Every picture attached in the chat, in the order shown, from the owner or the app."""
    pictures = Attachment.objects.filter(message__session=session, kind=Attachment.Kind.PICTURE)
    if through is not None:
        pictures = pictures.filter(message__seq__lte=through)
    return list(pictures.select_related("message").order_by("message__seq", "position"))


def owner_videos(session: Session) -> list[Attachment]:
    """Every video the shop owner attached in the chat, in the order sent: owner video 1
    first."""
    return list(
        Attachment.objects.filter(
            message__session=session,
            message__role=Message.Role.USER,
            kind=Attachment.Kind.VIDEO,
        ).order_by("message__seq", "position")
    )


def page_panel_wanted(session: Session) -> bool:
    """Whether the chat should show the page panel: the latest notice about it asked for it,
    as when the product page couldn't be read, no page has been read since, and no page the
    shop owner pasted after it has been kept."""
    latest = (
        session.messages.filter(wants_pasted_page__isnull=False)
        .order_by("-seq")
        .values_list("seq", "wants_pasted_page")
        .first()
    )
    if latest is None or not latest[1]:
        return False
    return not session.messages.filter(
        seq__gt=latest[0], pasted_page_result=PASTE_ACCEPTED
    ).exists()


def _owner_files_before(message: Message, kind: str) -> int:
    """How many files of `kind` the shop owner attached in the chat before `message`."""
    return Attachment.objects.filter(
        message__session_id=message.session_id,
        message__role=Message.Role.USER,
        message__seq__lt=message.seq,
        kind=kind,
    ).count()


def _sent_with_notes(message: Message) -> bool:
    """Whether any file `message` carries was sent with a scene's note."""
    return any(attachment.note_scene is not None for attachment in message.attachments.all())


def _with_their_notes(message: Message, kind: str, name: str) -> str:
    """Each owner file of `kind`, numbered through the session, with its note's scene."""
    first = _owner_files_before(message, kind) + 1
    files = [each for each in message.attachments.all() if each.kind == kind]
    multi = any(file.note_scene is not None for file in files) and message.session.jobs.count() > 1
    labels = []
    for number, file in enumerate(files, start=first):
        label = f"owner {name} {number}"
        if file.note_scene is not None:
            ad = f"Ad {file.ad or 1}, " if multi else ""
            label += f", sent with the {ad}Scene {file.note_scene} note"
        labels.append(label)
    return "; ".join(labels)


def owner_photo_number(photo: Attachment) -> int:
    """The number the chat gives the owner's photo, starting at one."""
    return _owner_file_number(photo)


def owner_video_number(video: Attachment) -> int:
    """The number the chat gives the owner's video, starting at one."""
    return _owner_file_number(video)


def _owner_file_number(file: Attachment) -> int:
    return (
        _owner_files_before(file.message, file.kind)
        + file.message.attachments.filter(kind=file.kind, position__lte=file.position).count()
    )


def _numbered(name: str, first: int, count: int) -> str:
    """Such as "owner photo 3", or "owner videos 1 and 2"."""
    numbers = [str(number) for number in range(first, first + count)]
    listed = numbers[0] if count == 1 else f"{', '.join(numbers[:-1])} and {numbers[-1]}"
    return f"owner {name}{'s' if count != 1 else ''} {listed}"


def name_from(text: str) -> str:
    """A session's name, taken from the first thing the user said."""
    return Truncator(" ".join(text.split())).chars(NAME_LENGTH)
