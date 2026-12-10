"""What the Producer and the shop owner are told about the free ad limit (spec #1535) when an
ad is asked for in words: the tools that start ads count them through accounts/ad_limit.py,
and at 0 left start nothing paid. The Ideas card tells the Producer the count first."""

from __future__ import annotations

from collections.abc import Sequence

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
    return STOPPED


def not_started(session: Session, numbers: Sequence[int]) -> str:
    """Tell the owner, and give the Producer the ideas left out because no ad was left."""
    stop(session)
    if len(numbers) == 1:
        which = f"Idea {numbers[0]} was"
    else:
        which = f"Ideas {', '.join(map(str, numbers[:-1]))} and {numbers[-1]} were"
    return f"{which} not started: {NONE_LEFT}. {ASK_BUTTON}"


def left_line(session: Session) -> str:
    """How many ads this account can still start in this chat, for the Ideas card tool's
    answer; empty while the chat isn't limited."""
    limit = ad_limit.state(session)
    if limit is None:
        return ""
    if limit.left <= 0:
        return (
            "This account can start no more ads in this chat. The shop owner sees an Ask for "
            f"more ads button. {STILL_WORKS}"
        )
    ads = "ad" if limit.left == 1 else "ads"
    return f"This account can start {limit.left} more {ads} in this chat."
