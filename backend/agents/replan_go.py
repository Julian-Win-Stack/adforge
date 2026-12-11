"""When a saved replan waits on the shop owner. The Ideas card's go covers an ad's first plan
and the Producer's own rewrites of it before the owner writes again (#1181). A rewrite after
the owner has written is marked as a replan (`REPLAN_GO`) and needs no second go when it is the
change the owner asked for (#1375): the Producer carries on making it in the same turn. Until
the Producer starts making it, the replan is left with the owner, as when the Producer asked a
question about it: no Nudge pushes it on, even after an owner reply such as "wait", since only
the Producer can tell whether that reply was a go."""

from chat.models import Message, Session
from jobs.models import Job

from .models import REPLAN_GO

# What starts making a replanned ad.
MAKING_A_REPLAN = (
    "run_planning_checks",
    "create_person",
    "create_music",
    "draw_scene_picture",
    "draw_product_shots",
    "film",
    "start_scene_agent",
    "pass_note",
    "assemble_ad",
)


def owner_wrote_since_first_plan(job: Job, session: Session) -> bool:
    """Whether the owner has written since the ad's first plan was saved."""
    first = job.tool_calls.filter(tool="write_plan", answer="made").order_by("created_at").first()
    return first is not None and (
        session.messages.filter(role=Message.Role.USER, created_at__gt=first.created_at).exists()
    )


def awaiting_replan_go(job: Job, session: Session) -> bool:
    """Whether the ad's newest replan is left with the owner: nothing of it has been made since
    it was saved."""
    replan = job.tool_calls.filter(asked_about=REPLAN_GO, answer="made").last()
    if replan is None:
        return False
    return not job.tool_calls.filter(
        answer="made", created_at__gt=replan.created_at, tool__in=MAKING_A_REPLAN
    ).exists()
