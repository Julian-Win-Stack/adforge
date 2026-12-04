"""When a saved plan waits for the shop owner's go. The Ideas card's go covers an ad's first
plan, and the Producer's own rewrites of it before the owner writes again (#1181). Only a
rewrite after the owner has written about the planned ad waits for a new go."""

from chat.models import Message, Session
from jobs.models import Job

from .models import REPLAN_GO

# What starts making a replanned ad, once the owner has replied to it.
MAKING_A_REPLAN = (
    "run_planning_checks",
    "create_person",
    "create_music",
    "draw_scene_picture",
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
    """Leave a saved replan with the owner until the Producer starts making it after a reply."""
    replan = job.tool_calls.filter(asked_about=REPLAN_GO, answer="made").last()
    if replan is None:
        return False
    reply = session.messages.filter(
        role=Message.Role.USER, created_at__gt=replan.created_at
    ).first()
    return (
        reply is None
        or not job.tool_calls.filter(
            answer="made", created_at__gt=reply.created_at, tool__in=MAKING_A_REPLAN
        ).exists()
    )
