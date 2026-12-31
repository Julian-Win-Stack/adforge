"""Adding to a conversation. Every message in a session goes through here, so they are
always numbered in the order they become visible."""

from collections.abc import Mapping, Sequence
from typing import Literal, NamedTuple

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Count, Exists, F, Max, OuterRef, Q, QuerySet, Sum
from django.utils.text import Truncator

from gateway.types import Handoff
from jobs.models import ProducedItem, Scene

from .models import Attachment, Message, Passage, Session

# How long a session's name may be, once it is taken from the first message.
NAME_LENGTH = 80

# The result of the page panel's message once its pasted page is kept as the page.
PASTE_ACCEPTED = "accepted"


def next_change(session: Session) -> int:
    """The next poll revision. The caller holds the session lock until it is saved."""
    return (session.messages.aggregate(last=Max("change"))["last"] or 0) + 1


class ChatMessage(Handoff):
    """One message in the conversation with the shop owner as a model sees it."""

    by: Literal["user", "producer"]
    text: str


class AttachedFile(NamedTuple):
    """A file for a message to carry. It is already in the file store. `scene` is the
    number of the scene it is the starting picture or clip of, if any, and `version` the
    label of the scene version it is shown as, and `clip` the clip a video shows, so the
    chat can show what that clip was sent. `note_for` is the scene whose note an owner
    photo or video was sent with. `ad` is the ad it belongs to, when not the message's."""

    kind: Attachment.Kind
    file: str
    scene: int | None = None
    version: str = ""
    clip: ProducedItem | None = None
    note_for: Scene | None = None
    ad: int | None = None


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


def staff_sender(message: Message) -> User | None:
    """The staff account that sent this message, if one did. One from before `sent_by` was kept
    counts as the owner's."""
    return message.sent_by if message.sent_by and message.sent_by.is_staff else None


def not_by_staff(messages: str = "") -> Q:
    """The filter for messages `staff_sender` gives nobody for; `messages` is the way to them from
    the rows filtered, as "messages__"."""
    return Q(**{f"{messages}sent_by": None}) | Q(**{f"{messages}sent_by__is_staff": False})


def add(
    session: Session,
    *,
    role: Message.Role,
    text: str = "",
    first_reply: bool = False,
    level: Message.Level | None = None,
    carrying: Sequence[AttachedFile] = (),
    replying_to: Sequence[Passage] = (),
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
    wants_more_ads: bool = False,
    plan_card: int | None = None,
    answers_plan_card: int | None = None,
    other_product: int | None = None,
    sent_by: User | None = None,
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
    notice keeping one with too few photos `wants_more_photos`. A notice saying the free ad
    limit stopped an ad `wants_more_ads`. The producer's message showing
    a plan card names it, `plan_card`, and the shop owner's answer to one, `answers_plan_card`.
    A message about another product names it, `other_product`.
    An owner's message names the account it was sent from, `sent_by`: staff can write it too.
    A passage reply includes the owner's comments in its words and keeps the selected
    passages with their sources.

    Messages are numbered 1, 2, 3... per session. The session row is locked while
    numbering, so messages always become visible in number order. Without that, a poll
    could see #12 before #11 is saved, move its "since" marker past 11, and never show #11.
    For the same reason a message and its files are saved together: a poll that saw the
    message first would move past it and never show the picture.
    """
    text = text_with_comments(text, replying_to)
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=session.pk)
        if step is not None and step.ad is not None:
            ad = step.ad
        last = locked.messages.aggregate(last=Max("seq"))["last"] or 0
        message = Message.objects.create(
            session=locked,
            seq=last + 1,
            role=role,
            sent_by=sent_by,
            level=level or "",
            text=text,
            first_reply=first_reply,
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
            wants_more_ads=wants_more_ads,
            plan_card_id=plan_card,
            answers_plan_card_id=answers_plan_card,
            other_product_id=other_product,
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
        if replying_to:
            for passage in replying_to:
                passage.message = message
            Passage.objects.bulk_create(replying_to)
        # A user who started with only photos gets the name from the first words they type.
        if (
            role == Message.Role.USER
            and text
            and not locked.name
            and locked.name_source == Session.NameSource.FIRST_WORDS
        ):
            locked.name = name_from(text)
            locked.save(update_fields=["name"])
    return message


def text_with_comments(text: str, passages: Sequence[Passage]) -> str:
    return "\n\n".join(part for part in [*(passage.comment for passage in passages), text] if part)


def text_after_passages(text: str, passages: Sequence[Passage]) -> str:
    """Recover the chat box's own words from a passage reply's stored text."""
    return (
        text.removeprefix(text_with_comments("", passages)).removeprefix("\n\n") if passages else ""
    )


def _passage_reply_as_read(message: Message) -> str:
    passages = list(message.passages.all())
    if not passages:
        return message.text
    parts = ["The shop owner replied to parts of your earlier words."]
    for passage in passages:
        if passage.on_card:
            source = f"your Ideas card in message #{passage.source_number}"
        else:
            source = f"your message #{passage.source_number}"
            if passage.source is not None:
                opening = " ".join(passage.source.text.split())[:80]
                source += f' beginning "{opening}"'
        # A reply without a note is the quote alone.
        said = f"\nTheir comment: {passage.comment}" if passage.comment else ""
        parts.append(f'From {source}:\nYour words: "{passage.text}"{said}')
    if text := text_after_passages(message.text, passages):
        parts.append(text)
    return "\n\n".join(parts)


def _attachment_ad(attached: AttachedFile, ad: int | None) -> int | None:
    if attached.ad is not None:
        return attached.ad
    if attached.note_for is not None:
        return attached.note_for.job.number
    if attached.clip is not None:
        return attached.clip.job.number
    return ad


def as_read(message: Message, *, numbered: bool = False, numbered_ads: bool | None = None) -> str:
    """The message as an agent reads it: its words, then a note of the files it carries,
    since a model given the conversation can't see them. A message may carry only files.
    `numbered` numbers the shop owner's photos and videos through the chat, as "owner photo 3",
    so the producer can name each file and the scene of its note, as
    "owner video 3, sent with the Scene 2 note", naming the note's ad too ("Ad 2, Scene 2")
    when `numbered_ads`, or, left out, when the chat has more than one ad now. The Producer
    also reads each passage with its source and comment."""
    words = (
        _passage_reply_as_read(message)
        if numbered and message.role == Message.Role.USER
        else message.text
    )
    counts: dict[str, int] = {}
    for attachment in message.attachments.all():
        counts[attachment.kind] = counts.get(attachment.kind, 0) + 1
    if not counts:
        return words
    carried = [f"{count} {kind}{'s' if count != 1 else ''}" for kind, count in counts.items()]
    numbers_said = ""
    if numbered and message.role == Message.Role.USER:
        chat = chat_picture_numbers(message) if message.says_chat_pictures else {}
        named = [
            _with_their_notes(message, kind, name, numbered_ads=numbered_ads, chat=chat)
            if _sent_with_notes(message)
            else _numbered(name, _owner_files_before(message, kind) + 1, counts[kind])
            + as_chat_pictures(list(chat.values()) if kind == Attachment.Kind.PICTURE else [])
            for kind, name in ((Attachment.Kind.PICTURE, "photo"), (Attachment.Kind.VIDEO, "video"))
            if counts.get(kind)
        ]
        numbers_said = f": {' and '.join(named)}" if named else ""
    note = f"[Attached {' and '.join(carried)}{numbers_said}]"
    return f"{words}\n\n{note}" if words else note


def owner_photos(session: Session, *, through: int | None = None) -> dict[int, Attachment]:
    """The owner's available photos by the numbers the Producer was given."""
    return numbered_files(session, Attachment.Kind.PICTURE, through=through)


def chat_pictures(session: Session, *, through: int | None = None) -> dict[int, Attachment]:
    """Pictures posted by the owner or app, with stable numbers across withdrawals."""
    return numbered_files(session, Attachment.Kind.PICTURE, through=through, owner_only=False)


def with_chat_picture_numbers(
    session: Session, pictures: Sequence[Mapping[str, str]]
) -> list[dict[str, str]]:
    """`pictures`, as {"label", "key"}, each one that is a chat picture saying its number
    after its label, as "Starting picture 2 (chat picture 7)": the number make_picture takes
    (#1424). Called as a result is saved, after its picture is posted, so what is saved is
    what the Producer is given on every turn. A picture not in the chat keeps its label."""
    if not pictures:
        return []
    numbers: dict[str, int] = {}
    for number, posted in chat_pictures(session).items():
        numbers.setdefault(posted.file, number)
    labelled = []
    for picture in pictures:
        label = picture["label"]
        found = numbers.get(picture["key"])
        if found is not None and f"(chat picture {found})" not in label.casefold():
            label += as_chat_pictures([found])
        labelled.append({"label": label, "key": picture["key"]})
    return labelled


def owner_videos(session: Session, *, through: int | None = None) -> dict[int, Attachment]:
    """The owner's available videos by the numbers the Producer was given."""
    return numbered_files(session, Attachment.Kind.VIDEO, through=through)


def numbered_files(
    session: Session, kind: str, *, through: int | None = None, owner_only: bool = True
) -> dict[int, Attachment]:
    # A pending paste can be withdrawn even below the Producer's mark. Read the file
    # rows and the number reservations together under the sender's lock.
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=session.pk)
        return _numbered_files(locked, kind, through=through, owner_only=owner_only)


def _numbered_files(
    session: Session, kind: str, *, through: int | None, owner_only: bool
) -> dict[int, Attachment]:
    files = Attachment.objects.filter(message__session=session, kind=kind).select_related("message")
    if owner_only:
        files = files.filter(message__role=Message.Role.USER)
    if through is not None:
        files = files.filter(message__seq__lte=through)
    field = _removed_field(kind)
    reservations = iter(
        session.messages.filter(**{f"{field}__gt": 0}).order_by("seq").values_list("seq", field)
    )
    removed = next(reservations, None)
    gaps = 0
    numbered = {}
    for index, file in enumerate(files.order_by("message__seq", "position"), 1):
        while removed is not None and removed[0] < file.message.seq:
            gaps += removed[1]
            removed = next(reservations, None)
        if file.message.pasted_page and not file.message.pasted_page_result:
            # The page reader takes this separately. Keep its number even while pending.
            continue
        numbered[index + gaps] = file
    return numbered


def page_panel_wanted(session: Session) -> bool:
    """Whether the chat should show the page panel: the latest notice about it asked for it,
    as when the product page couldn't be read, no page has been read since, and no page the
    shop owner pasted after it has been kept."""
    return (
        Session.objects.filter(pk=session.pk).filter(page_panel_wanted_in(OuterRef("pk"))).exists()
    )


def page_panel_asks() -> QuerySet[Message]:
    """The notices asking for the page panel that nothing settled: no later notice about it
    nor a kept paste came after."""
    settled_later = Message.objects.filter(
        session_id=OuterRef("session_id"), seq__gt=OuterRef("seq")
    ).filter(Q(wants_pasted_page__isnull=False) | Q(pasted_page_result=PASTE_ACCEPTED))
    return Message.objects.filter(wants_pasted_page=True).exclude(Exists(settled_later))


def page_panel_wanted_in(session: OuterRef) -> Exists:
    """page_panel_wanted inside a query over sessions, `session` naming the session's id: a
    notice asked for the panel, and no later notice about it nor a kept paste came after."""
    return Exists(page_panel_asks().filter(session_id=session))


def _owner_files_before(message: Message, kind: str) -> int:
    """Count earlier owner file slots of this kind, including those withdrawn."""
    before = Message.objects.filter(
        session_id=message.session_id,
        role__in=[Message.Role.USER, Message.Role.WITHDRAWN],
        seq__lt=message.seq,
    ).annotate(kept=Count("attachments", filter=Q(attachments__kind=kind)))
    return before.aggregate(total=Sum(F("kept") + F(_removed_field(kind))))["total"] or 0


def _removed_field(kind: str) -> str:
    return "removed_pictures" if kind == Attachment.Kind.PICTURE else "removed_videos"


def _sent_with_notes(message: Message) -> bool:
    """Whether any file `message` carries was sent with a scene's note."""
    return any(attachment.note_scene is not None for attachment in message.attachments.all())


def chat_picture_numbers(message: Message) -> dict[int, int]:
    """The chat picture number of each picture `message` carries, by its attachment's id, in
    the order the message shows them: the numbers make_picture takes (#1424)."""
    if not any(each.kind == Attachment.Kind.PICTURE for each in message.attachments.all()):
        return {}
    numbers = {
        picture.pk: number
        for number, picture in chat_pictures(message.session, through=message.seq).items()
        if picture.message_id == message.pk
    }
    return dict(sorted(numbers.items(), key=lambda each: each[1]))


def as_chat_pictures(numbers: Sequence[int]) -> str:
    """Such as " (chat picture 3)", or " (chat pictures 3 and 4)"; nothing for none."""
    if not numbers:
        return ""
    listed = [str(number) for number in numbers]
    said = listed[0] if len(listed) == 1 else f"{', '.join(listed[:-1])} and {listed[-1]}"
    return f" (chat picture{'s' if len(listed) != 1 else ''} {said})"


def _with_their_notes(
    message: Message,
    kind: str,
    name: str,
    *,
    numbered_ads: bool | None = None,
    chat: Mapping[int, int] | None = None,
) -> str:
    """Each owner file of `kind`, numbered through the session, with its chat picture number
    when `chat` gives one, and with its note's scene."""
    first = _owner_files_before(message, kind) + 1
    files = [each for each in message.attachments.all() if each.kind == kind]
    if numbered_ads is None:
        numbered_ads = message.session.jobs.count() > 1
    multi = any(file.note_scene is not None for file in files) and numbered_ads
    labels = []
    for number, file in enumerate(files, start=first):
        label = f"owner {name} {number}"
        if chat and (picture := chat.get(file.pk)) is not None:
            label += as_chat_pictures([picture])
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
