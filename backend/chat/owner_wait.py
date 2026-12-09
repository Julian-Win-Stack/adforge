"""What the shop owner waits for (spec #1475), worked out from the database for the chat
poll's X-Owner-Wait header, so the page can say how long the wait takes.

The ideas wait: a product page read started for the chat (the owner's link was taken), no
Ideas card was ever made in it, and no ad of it was picked."""

from typing import Any

from django.db.models import Q

from agents.models import COMPARE_PRODUCT_PAGES, ToolCall
from agents.plan_card import NO_PHOTO
from jobs.models import Job, PlanCard

from .models import Session

_READS = ("read_page", COMPARE_PRODUCT_PAGES)

# An ad is picked once it holds an accepted idea: a null idea, or one for a product option no
# photo shows, is still a draft (plan_card._draft_ads).
PICKED = (
    Q(chosen_plan__has_key="idea") & ~Q(chosen_plan__idea=None) & ~Q(chosen_plan__has_key=NO_PHOTO)
)


def for_poll(session: Session) -> dict[str, Any] | None:
    """What `session`'s owner waits for, as the header carries it, or None."""
    if (
        ToolCall.objects.filter(session=session, tool__in=_READS).exists()
        and not PlanCard.objects.filter(session=session).exists()
        and not Job.with_dropped.filter(PICKED, session=session).exists()
    ):
        return {"for": "ideas"}
    return None
