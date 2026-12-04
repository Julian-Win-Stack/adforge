"""The Ideas card's go covers the first plan (#1181): a go ask the Producer writes right after
saving a first plan is removed before the owner sees it. The ask is false, since code nudges
the Producer on without waiting for an answer."""

from chat.models import Message, Session
from jobs import notices

from . import plan_card
from .go_asks import without_go_asks
from .models import REPLAN_GO


def drop_second_go(session: Session, says: str) -> str:
    """`says` without its go asks, when it follows a first plan saved since the owner last
    wrote, no ad waits on a replan's go and no Ideas card is open. Each removal is recorded."""
    # Imported here: the tasks module imports the Producer.
    from .tasks import _awaiting_replan_go

    plan = (
        session.tool_calls.filter(tool="write_plan", answer="made", job__isnull=False)
        .order_by("created_at", "pk")
        .select_related("job")
        .last()
    )
    if plan is None or plan.asked_about == REPLAN_GO or plan.job is None:
        return says
    if session.messages.filter(role=Message.Role.USER, created_at__gt=plan.created_at).exists():
        return says
    if plan_card.open_card(session) is not None:
        return says
    if any(_awaiting_replan_go(job, session) for job in session.jobs.all()):
        return says
    kept, removed = without_go_asks(says)
    for sentence in removed:
        notices.record(
            session,
            notices.SECOND_GO_REMOVED,
            f"Removed a go ask after the first plan: “{sentence}”",
            Message.Level.INFO,
            job=plan.job,
        )
    return kept
