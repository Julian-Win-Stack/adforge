"""The Ideas card's go covers the first plan (#1181): a go ask the Producer writes with or
right after a first plan is removed before the owner sees it. The ask is false, since code
nudges the Producer on without waiting for an answer."""

from collections.abc import Sequence

from chat.models import Message, Session
from jobs import notices
from jobs.models import Job

from . import plan_card
from .go_asks import without_go_asks
from .replan_go import awaiting_replan_go, owner_wrote_since_first_plan


def drop_second_go(session: Session, says: str, tools: Sequence[str]) -> str:
    """`says` without its go asks while the ad's plan is still its first: one is saved or is
    being written in this turn (`tools`), and the owner hasn't written since the first was
    saved. Not while an Ideas card is open or an ad waits on a replan's go. Each removal is
    recorded."""
    planned = session.tool_calls.filter(tool="write_plan", answer="made", job__isnull=False)
    latest = planned.order_by("created_at", "pk").select_related("job").last()
    if latest is None and "write_plan" not in tools:
        return says
    # Once the owner has written since the first plan, a plan is a replan with its own go.
    if latest and latest.job and owner_wrote_since_first_plan(latest.job, session):
        return says
    if plan_card.open_card(session) is not None:
        return says
    jobs = session.jobs.order_by("number")
    if any(awaiting_replan_go(job, session) for job in jobs):
        return says
    kept, removed = without_go_asks(says)
    ad: Job | None = latest.job if latest is not None else jobs.last()
    for sentence in removed:
        notices.record(
            session,
            notices.SECOND_GO_REMOVED,
            f"Removed a go ask after the first plan: “{sentence}”",
            Message.Level.INFO,
            job=ad,
        )
    return kept
