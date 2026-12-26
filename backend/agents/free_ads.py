"""What the Producer and the shop owner are told about the free ad limit (spec #1535) when an
ad is asked for in words: the tools that start ads count them through accounts/ad_limit.py,
and at 0 left start nothing paid. The Ideas card tells the Producer the count first."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable

from accounts import ad_limit
from chat.models import Message, Session
from jobs import notices

NONE_LEFT = "this account has no ads left to start in this chat"
ASK_BUTTON = "The shop owner was shown an Ask for more ads button."
STILL_WORKS = "Changes to ads already started still work."
# The owner's notice; the stop box under it says why and carries the Ask for more ads button.
NOTICE = "I can't start another ad in this chat."
# What the Producer is told when a tool started no ad.
STOPPED = f"No ad was started: {NONE_LEFT}. {ASK_BUTTON} {STILL_WORKS}"
# Told in place of an earlier count once the account is in a month of the founding offer: shops
# read "unlimited", so the Producer gets no number to repeat (ticket #2110).
OPEN = "This account can now start more ads in this chat."


def stop(session: Session) -> None:
    """Tell the shop owner no ad can start here: one notice, with the stop box under it."""
    notices.post_notice(
        notices.product_for(session),
        notices.AD_LIMIT_REACHED,
        NOTICE,
        Message.Level.INFO,
        wants_more_ads=True,
    )


def stopped(session: Session) -> str:
    """Tell the owner, and give the Producer the fact: no ad was started."""
    stop(session)
    told(session)
    return STOPPED


def told(session: Session) -> bool:
    """The Producer is being told the chat's count now: a change staff made before needs no
    note of its own. Says whether staff had changed it. Call before reading the count."""
    cleared = Session.objects.filter(pk=session.pk, ads_count_changed=True).update(
        ads_count_changed=False
    )
    return cleared > 0


def which_to_make(session: Session, chosen: int, left: int) -> str:
    """The Producer's answer when the owner chose more ideas than the account can start: none
    was started, and it asks the owner which to make."""
    told(session)
    return (
        f"No ad was started: the owner chose {chosen} ideas, and this account can start "
        f"{_more(left)} in this chat. Ask the owner which {'one' if left == 1 else left} "
        f"to make."
    )


def _uncounted(limit: ad_limit.ChatLimit) -> bool:
    """In a month of the founding offer with ads left: the shop reads "unlimited"."""
    return limit.month is not None and limit.left > 0


def left_line(session: Session) -> str:
    """How many ads this account can still start in this chat, for the Ideas card tool's
    answer; empty while the chat isn't limited, or its owner reads "unlimited"."""
    told(session)
    limit = ad_limit.state(session)
    if limit is None or _uncounted(limit):
        return ""
    if limit.left <= 0:
        return (
            "This account can start no more ads in this chat. The shop owner sees an Ask for "
            f"more ads button. {STILL_WORKS}"
        )
    return f"This account can start {_more(limit.left)} in this chat."


def _more(left: int) -> str:
    return f"{left} more {'ad' if left == 1 else 'ads'}"


def now_line(session: Session, texts: Iterable[str]) -> str:
    """The count told again (#1607, ticket #1988): empty unless `texts`, the conversation's
    texts in order, told a count before. Then told when staff changed the account's free ads
    since the count was last told, up or down, 0 included; or when it rose above the last count
    told, as when a month of the founding offer began: that month is told once, with no number
    (OPEN), whatever count was told before. Ads the owner started themselves get no note: the
    tools that start them tell it."""
    last: float | None = None
    stopped_there = False
    for text in texts:
        for found in _TOLD.finditer(text):
            number = found.group("number")
            stopped_there = bool(found.group("which"))
            if found.group("open"):
                last = math.inf
            else:
                last = 0 if found.group("none") or number == "no" else int(number)
    if last is None:
        return ""
    # Taken before the count is read, so a change staff make meanwhile is told next turn.
    changed = told(session)
    if (limit := ad_limit.state(session)) is None:
        return ""
    news = changed or limit.left > last
    if _uncounted(limit):
        # which_to_make's count stands while the owner chooses among that many.
        return OPEN if last < math.inf and (news or not stopped_there) else ""
    if not news:
        return ""
    if limit.left <= 0:
        return "This account can start no more ads in this chat."
    return f"This account can now start {_more(limit.left)} in this chat."


# Every telling of the count: the Ideas card answer's line, a later count note, a month's note
# with no number, and a tool's answer that started nothing because no ad was left, or because
# the owner chose more ideas (`which`: which_to_make).
_TOLD = re.compile(
    r"(?P<which>ideas, and )?This account can (?:now )?start (?P<number>no|\d+) more ads?"
    r" in this chat"
    rf"|(?P<none>{re.escape(NONE_LEFT)})|(?P<open>{re.escape(OPEN)})",
    re.IGNORECASE,
)
