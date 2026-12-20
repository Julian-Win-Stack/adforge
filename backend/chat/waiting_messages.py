"""Changes to an owner's message, serialized against the readers of that message."""

from datetime import datetime

from django.db import transaction
from django.db.models import Q, QuerySet

from adforge import file_store
from jobs import notices
from jobs.library import available_library
from jobs.models import OwnerQuestion, SceneAgentRun

from .messages import name_from, next_change
from .models import Attachment, MarkedVideo, Message, Session

ALREADY_READ = "The agent has already read this message. Send a new message."
PASSAGE_NOT_EDITABLE = "A reply to selected text can't be edited. Remove it and send it again."
FIXES_NOT_EDITABLE = "Marked fixes can't be edited. Remove the message and send them again."


def can_change(message: Message, locked: Session) -> bool:
    """Check editability with the Session lock already held."""
    waiting = (
        not message.pasted_page_result
        if message.pasted_page
        else message.seq > locked.producer_read_up_to
    )
    if (
        not waiting
        or message.sent_now_at is not None
        or message.taken_by_code
        or message.answers_plan_card_id is not None
        or message.chosen_clip_id is not None
    ):
        return False
    if SceneAgentRun.objects.filter(
        agent_fix__step__tool_call__session=locked, quotes__contains=[{"message_id": message.pk}]
    ).exists():
        return False
    questions = OwnerQuestion.objects.filter(scene__job__session=locked, answer__isnull=False)
    if message.text.strip() and _in_historical_answer(message, locked, questions):
        return False
    files = list(message.attachments.all())
    if any(file.settled_at is not None for file in files):
        return False
    if not files:
        return True
    keys = [file.file for file in files]
    # Covers earlier workers' handoffs which did not record that they took the message.
    answers = Q()
    originals = Q()
    for file in files:
        field = "photos" if file.kind == Attachment.Kind.PICTURE else "videos"
        answers |= Q(**{f"answer__{field}__contains": [file.file]})
        originals |= Q(source__original=file.file)
    return not (
        questions.filter(answers).exists()
        or any(
            job.product.photos.filter(file__in=keys, from_customer=False).exists()
            or job.product.videos.filter(file__in=keys).exists()
            or available_library(job.product).filter(Q(file__in=keys) | originals).exists()
            for job in locked.jobs.all()
        )
    )


def _in_historical_answer(
    message: Message, session: Session, questions: QuerySet[OwnerQuestion]
) -> bool:
    """Recover old answer membership from the complete, ordered words after the question."""
    for question in questions.filter(asked_at__lt=message.created_at):
        answer = question.answer or {}
        words = answer.get("words") or ""
        if message.text.strip() not in words:
            continue
        replies = session.messages.filter(role=Message.Role.USER, created_at__gt=question.asked_at)
        if question.answered_at is not None:
            replies = replies.filter(created_at__lte=question.answered_at)
        remaining = words
        included = False
        for pk, text in replies.order_by("seq").values_list("pk", "text"):
            part = text.strip()
            if not part:
                continue
            included = included or pk == message.pk
            if part == remaining:
                if included:
                    return True
                break
            if not remaining.startswith(f"{part}\n"):
                break
            remaining = remaining[len(part) + 1 :]
    return False


def edit(message: Message, locked: Session, text: str) -> None:
    """Change only the message's words. The caller holds the Session lock."""
    old_text = message.text
    message.text = text
    message.change = next_change(locked)
    message.save(update_fields=["text", "change"])
    _refresh_automatic_name(locked, message.seq, old_text)


def withdraw(message: Message, locked: Session) -> None:
    """Clear the message, leaving its number and file-number reservations behind."""
    old_text = message.text
    files = list(message.attachments.all())
    message.removed_pictures = sum(file.kind == Attachment.Kind.PICTURE for file in files)
    message.removed_videos = sum(file.kind == Attachment.Kind.VIDEO for file in files)
    message.role = Message.Role.WITHDRAWN
    message.text = ""
    message.trace_id = ""
    message.change = next_change(locked)
    message.save(
        update_fields=["role", "text", "trace_id", "change", "removed_pictures", "removed_videos"]
    )
    message.attachments.all().delete()
    message.passages.all().delete()
    MarkedVideo.objects.filter(message=message).delete()
    _refresh_automatic_name(locked, message.seq, old_text)
    if files:
        transaction.on_commit(lambda: _remove_files(locked, [file.file for file in files]))


def take_pasted_page(message: Message) -> Message | None:
    """Take the latest words for a paste before doing its outside work, even on restart."""
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=message.session_id)
        found = locked.messages.filter(
            pk=message.pk, role=Message.Role.USER, pasted_page=True, pasted_page_result=""
        ).first()
        if found is not None and not found.taken_by_code:
            found.taken_by_code = True
            found.save(update_fields=["taken_by_code"])
        return found


def read_for_check(
    session: Session, *, until: datetime | None = None, owner_only: bool = False
) -> list[Message]:
    """Give a planner or check a snapshot of the chat and hold any waiting words it took."""
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=session.pk)
        roles = [Message.Role.USER] if owner_only else [Message.Role.USER, Message.Role.AGENT]
        since = locked.messages.filter(role__in=roles, pasted_page=False)
        if until is not None:
            since = since.filter(created_at__lte=until)
        if not owner_only:
            since = since.prefetch_related("attachments")
        said = list(since)
        mark_taken(locked, said)
    return said


def mark_taken(session: Session, said: list[Message]) -> None:
    """Hold the waiting messages taken by a side reader, with the Session lock held."""
    pending = [
        message.pk
        for message in said
        if message.role == Message.Role.USER
        and not message.taken_by_code
        and message.seq > session.producer_read_up_to
    ]
    if pending:
        session.messages.filter(pk__in=pending).update(taken_by_code=True)


def name_if_automatic(locked: Session, name: str) -> None:
    """Give the session `name` while it still has the automatic one, made from the owner's
    first words (or blank before any), never over a name the owner typed or a copy's name.
    The caller holds the Session lock."""
    if _is_first_words_name(locked, _first_words(_said(locked))):
        locked.name = name
        locked.name_source = Session.NameSource.PRODUCT
        locked.save(update_fields=["name", "name_source"])


def name_for_idea(locked: Session, title: str, more_ideas: int) -> None:
    """Add the first accepted idea to the automatic name with the session lock held."""
    if locked.name_source != Session.NameSource.PRODUCT and not _is_first_words_name(
        locked, _first_words(_said(locked))
    ):
        return
    title = " ".join(title.split())
    if len(title) > 40:
        head = title[:41]
        title = head.rpartition(" ")[0] or title[:40]
    if title:
        suffix = f" + {more_ideas} more" if more_ideas else ""
        locked.name = f"{locked.name} · {title}{suffix}" if locked.name else f"{title}{suffix}"
    locked.name_source = Session.NameSource.IDEA
    locked.save(update_fields=["name", "name_source"])


def _is_first_words_name(session: Session, first_words: str) -> bool:
    return session.name_source == Session.NameSource.FIRST_WORDS and session.name == name_from(
        first_words
    )


def _said(session: Session) -> QuerySet[Message]:
    return session.messages.filter(role=Message.Role.USER).exclude(text="")


def _first_words(said: QuerySet[Message]) -> str:
    return said.order_by("seq").values_list("text", flat=True).first() or ""


def _refresh_automatic_name(session: Session, seq: int, before: str) -> None:
    said = _said(session)
    other = said.exclude(seq=seq).order_by("seq").values_list("seq", "text").first()
    previous = before if before and (other is None or seq < other[0]) else other[1] if other else ""
    if _is_first_words_name(session, previous):
        session.name = name_from(_first_words(said))
        session.save(update_fields=["name"])


def _remove_files(session: Session, keys: list[str]) -> None:
    for key in keys:
        # A copied chat can share the same file-store key.
        if Attachment.objects.filter(file=key).exists():
            continue
        try:
            file_store.delete(key)
        except OSError as error:
            notices.record(
                session,
                notices.WITHDRAWN_FILE_NOT_REMOVED,
                f"A file from a withdrawn message could not be removed: {error}",
                Message.Level.PROBLEM,
            )
