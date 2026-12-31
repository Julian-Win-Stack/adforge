"""The letter a shop answers a follow-up with (ticket #2021): which answer it stands for, kept on
its email, shown on the shop's Activity row and emailed to staff at once."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import OutreachMessage
from .newest_words import newest_words

# "A: Haven't had time to look yet", "A - ..."
_ANSWER = re.compile(r"^[ \t]*([A-H])(?:[:.)]|[ \t]+[-–—])[ \t]+(\S.*?)[ \t]*$", re.MULTILINE)
_THANKS = r"(?:many\s+)?(?:thanks?(?:\s+you)?(?:\s+(?:so|very)\s+much)?|thx|ty)"
# "Hi Julian,", also with the answer behind it on the same line.
_GREETING = re.compile(
    r"^\W*(?:hi|hello|hey|dear|good\s+(?:morning|afternoon|evening))\b(?:[ \t]+[^\W\d]+){0,2}[ \t]*"
    r"(?:[,!.:–—-]+\s*|$)",
    re.IGNORECASE,
)
# "b", "B.", "Option B", "(B)", "It's B", "B: the ads weren't good enough", "B - thanks!",
# "B thank you", "B for me". Not "E-mail me", "A video would be great" or "A and C".
_LETTER = re.compile(
    r"^\W*(?:(?:it['’]?s|it\s+is|(?:the\s+|my\s+)?answer(?:\s+is)?|option|letter)\W+)?"
    r"([a-h])(?:\W*$|(?:\s*[:.),!]+\s*|\s+[-–—]+\s+|\s+(?="
    + _THANKS
    + r"\b|please\b|for\s+(?:me|us)\b))(\S.*)$)",
    re.IGNORECASE,
)
_ANOTHER = re.compile(r"^(?:and\s+|or\s+|&\s*)?[a-h]\W*$", re.IGNORECASE)
_COURTESY = re.compile(rf"^(?:(?:{_THANKS}|please|for\s+(?:me|us))\b[\s,.!:–—-]*)+", re.IGNORECASE)
_SIGN_OFF = re.compile(
    rf"^\W*(?:{_THANKS}|cheers|regards|(?:best|kind|warm)(?:\s+(?:regards|wishes))?|sincerely"
    r"|sent\s+from\s+.{1,40}|get\s+outlook\s+for\s+\w+)\W*$",
    re.IGNORECASE,
)
# An older letter, read when its mailbox is connected, is kept but not emailed.
MAILED_WITHIN = timedelta(hours=24)


@dataclass(frozen=True)
class Letter:
    letter: str
    # The answer's words in the email it answers.
    says: str
    # Whatever else the shop wrote but a sign-off, its signature too: "C / Unsubscribe" and
    # "C / Tom" look alike, so the sorter reads them.
    more: str
    # Whether all of `more` looks like a signature.
    only_signed: bool


def answers(text: str) -> dict[str, str]:
    """The lettered answers an email offers, or none when it has fewer than two."""
    found = dict(_ANSWER.findall(newest_words(text)))
    return found if len(found) > 1 else {}


def read(message: OutreachMessage, known: Iterable[OutreachMessage] | None = None) -> Letter | None:
    """The letter this email from a shop answers with, if Julian's last email before it offered
    one. `known` are the emails of its thread, oldest first, when they are read already; others
    among them don't count."""
    if known is None:
        known = OutreachMessage.objects.filter(thread=message.thread_id).order_by("at", "pk")
    asked = None
    for email in known:
        is_julians = email.sender == OutreachMessage.Sender.JULIAN
        if is_julians and email.thread_id == message.thread_id and email.at < message.at:
            asked = email
    offered = answers(asked.text) if asked else {}
    lines = [line.strip() for line in newest_words(message.text).split("\n") if line.strip()]
    if offered and lines:
        lines[0] = _GREETING.sub("", lines[0])
        lines = [line for line in lines if line]
    found = _LETTER.match(lines[0]) if offered and lines else None
    if found is None or found[1].upper() not in offered or _ANOTHER.match(found[2] or ""):
        return None
    letter = found[1].upper()
    said = _COURTESY.sub("", found[2] or "").strip()
    # Their copy of the answer's own words, or of its start, says nothing more.
    if f"{_bare(offered[letter])} ".startswith(f"{_bare(said)} "):
        said = ""
    after = lines[1:]
    more = [line for line in [said, *after] if line and not _SIGN_OFF.match(line)]
    return Letter(letter, offered[letter], "\n".join(more), not said and _is_signature(after))


def keep(message: OutreachMessage) -> Letter | None:
    """Keep the letter this email answers with, and tell staff of it. None when it has none."""
    from activity import staff_mail  # activity reads this app.
    from activity.stuck_alerts import cut

    found = read(message)
    if found is None:
        return None
    message.letter, message.letter_says = found.letter, found.says[:300]
    message.save(update_fields=["letter", "letter_says"])
    if settings.ACTIVITY_ALERTS and message.at > timezone.now() - MAILED_WITHIN:
        thread = message.thread
        lines = [f"“{found.more}”"] if found.more else []
        if thread.open_url:
            lines.append(f"Open thread: {thread.open_url}")
        lines.append(f"Activity: {settings.PUBLIC_APP_URL.rstrip('/')}/activity")
        staff_mail.mail_once(
            None,
            "shop_letter",
            str(message.pk),
            subject=f"{cut(str(thread), 100)} answered: {cut(found.says, 100)}",
            lines=lines,
        )
    return found


def is_only_a_letter(
    message: OutreachMessage, known: Iterable[OutreachMessage] | None = None
) -> bool:
    """Whether the shop answered with a letter and nothing else but its signature."""
    found = read(message, known) if message.letter else None
    return found is not None and found.only_signed


def _bare(words: str) -> str:
    return re.sub(r"[\W_]+", " ", words.lower().replace("’", "'")).strip()


def _is_signature(lines: list[str]) -> bool:
    """Whether these lines are a sign-off, a name, and what stands under a name."""
    rest = [line for line in lines if not _SIGN_OFF.match(line) and re.search(r"\w", line)]
    return not rest or (
        _is_name(rest[0])
        and len(rest) <= 6
        and all(len(line.split()) <= 8 and "?" not in line for line in rest)
    )


def _is_name(line: str) -> bool:
    """ "Tom", "Tom Miller": the shop signed."""
    words = line.strip(" -–—,.").split()
    return 0 < len(words) <= 3 and all(word[0].isupper() and word.isalpha() for word in words)
