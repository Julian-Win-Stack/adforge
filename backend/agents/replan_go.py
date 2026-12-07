"""When a saved replan waits on the shop owner. The Ideas card's go covers an ad's first plan
and the Producer's own rewrites of it before the owner writes again (#1181). A rewrite after
the owner has written is marked as a replan (`REPLAN_GO`) and needs no second go when it is the
change the owner asked for (#1375): the Producer carries on making it. It waits only while the
Producer has made nothing of it and the owner hasn't written since, as when the Producer asked
a question about it."""

from chat.models import Message, Session
from jobs.models import Job

from .models import REPLAN_GO

# What starts making a replanned ad.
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
    """Whether the ad's newest replan is left with the owner: nothing of it has been made since
    it was saved and the owner hasn't written since."""
    replan = job.tool_calls.filter(asked_about=REPLAN_GO, answer="made").last()
    if replan is None:
        return False
    since = replan.created_at
    if session.messages.filter(role=Message.Role.USER, created_at__gt=since).exists():
        return False
    return not job.tool_calls.filter(
        answer="made", created_at__gt=since, tool__in=MAKING_A_REPLAN
    ).exists()
