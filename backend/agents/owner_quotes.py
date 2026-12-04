"""Check the producer's quotes against the owner's own chat, keeping their sources."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from django.db.models import QuerySet

from chat.models import Message, Session


class QuoteNotFound(ValueError):
    def __init__(self, quote: str) -> None:
        self.quote = quote
        super().__init__("that text isn't in the owner's messages, quote it exactly")


@dataclass(frozen=True)
class CheckedQuote:
    text: str
    message: Message


def check_quotes(messages: Iterable[Message], quotes: Sequence[str]) -> list[CheckedQuote]:
    """Return every quote with its source, or refuse the whole set."""
    sources = [
        (message, _words(message.text))
        for message in messages
        if message.role == Message.Role.USER and not message.pasted_page
    ]
    checked = []
    for quote in quotes:
        words = _words(quote)
        source = next(
            (
                message
                for message, text in sources
                if words
                and any(text[start : start + len(words)] == words for start in range(len(text)))
            ),
            None,
        )
        if source is None:
            raise QuoteNotFound(quote)
        checked.append(CheckedQuote(quote, source))
    return checked


def check_session_quotes(
    session: Session, quotes: Sequence[str], *, through: int | None = None
) -> list[CheckedQuote]:
    return check_quotes(_said(session, through), quotes)


def is_owner_sentence(
    session: Session, quote: str, *, through: int, typed_only: bool = False
) -> bool:
    """Check a full sentence or standalone line, so a quote cannot drop a negation."""
    return bool(owner_sentence_sources(session, quote, through=through, typed_only=typed_only))


def owner_sentence_sources(
    session: Session, quote: str, *, through: int, typed_only: bool = False
) -> list[Message]:
    """The messages that contain the quote as a complete sentence of the owner's own."""
    messages = _said(session, through)
    if typed_only:
        messages = messages.filter(answers_plan_card__isnull=True)
    return [message for message in messages if message_has_owner_sentence(message, quote)]


def message_has_owner_sentence(message: Message, quote: str) -> bool:
    if message.role != Message.Role.USER or message.pasted_page:
        return False
    words = _words(quote.strip().rstrip(".!?"))
    return bool(words) and any(
        _words(sentence.strip().rstrip(".!?")) == words
        for sentence in re.split(r"(?<=[.!?])\s+|\r?\n[ \t]*\r?\n", message.text)
    )


def checked_owner_lines(
    session: Session, lines: Iterable[str], *, through: int | None = None
) -> set[str]:
    """Find the spoken lines that appear in owner messages the caller has read."""
    messages = list(_said(session, through))
    exact = set()
    for line in set(lines):
        try:
            check_quotes(messages, [line])
        except QuoteNotFound:
            continue
        exact.add(line)
    return exact


def _said(session: Session, through: int | None) -> QuerySet[Message]:
    said = session.messages.filter(role=Message.Role.USER, pasted_page=False).order_by("seq")
    if through is not None:
        said = said.filter(seq__lte=through)
    return said


def _words(text: str) -> list[str]:
    # Quotation marks are decoration; apostrophes inside words are part of those words.
    normalized = text.translate(str.maketrans("‘’", "''"))
    unquoted = normalized.translate(str.maketrans("", "", '"“”«»„‟‹›'))
    unquoted = re.sub(r"(?<!\w)'|'(?!\w)", "", unquoted)
    return re.findall(r"\w+(?:'\w+)*|[^\w\s]", unquoted.casefold())
