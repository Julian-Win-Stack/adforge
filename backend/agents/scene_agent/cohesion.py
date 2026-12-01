"""Whether a scene's new action still matches the ad's other scenes (Julian, Nov 8 2026).

Each scene has its own agent, which sees the plan but none of the other scenes' work. When an
agent changes its scene's action after failed tries, the new action can bring another size of
the product, or other objects, than the scenes around it (round 12: Gorilla's wood changed in
every scene). One quick text check reads the new action beside the other scenes' current
actions and reports what doesn't match to the scene agent."""

import logging
from typing import Literal

from pydantic import BaseModel

from adforge.retry import OutsideServiceDown
from chat.messages import ChatMessage
from chat.models import Message
from gateway.gateway import call_model
from gateway.types import (
    AnswerTookTooLong,
    BlockedBySafetyFilter,
    Handoff,
    Judgement,
    UnusableReply,
)
from jobs import library_items, notices, product_card, work
from jobs.models import Scene
from jobs.presenter_words import presenter_words

from . import media

logger = logging.getLogger(__name__)

COHESION_INSTRUCTIONS = (
    "You check one scene of a short vertical video ad for one product. Every scene is made "
    "on its own, and the agent making one scene has just changed what it shows. You get "
    "the product: its name, the photos of the one exact product the ad shows (one version, "
    "one size) and its real size; the ad's other scenes in the order they play, each with "
    "its kind, line, action, use and result; and the changed scene's old action and new details. "
    "Does the new action show the same product and shared objects as the other scenes? "
    "It doesn't fit only "
    "when one of these is clearly true and the owner did not ask for that difference:\n"
    "- It shows another version, size or pack of the product than the photos and the real "
    "size, or the product at a clearly different size.\n"
    "- An object another scene shows, such as the material being worked on or a pet, is in "
    "it but different: another number, material, colour, size or kind, or replaced by "
    "another object doing the same job.\n"
    "Read the whole owner conversation, whose messages are labelled user. Their latest "
    "requested change takes precedence over the old scene rows, planned photos and real "
    "size for the things they asked to change. A requested difference matches even while "
    "another scene covered by that note still has its old action. Never tell the agent "
    "to restore something the owner asked to replace. This exempts only requested "
    "differences; still check unrelated size changes and swapped objects as "
    "above. With no owner change, use the original checks unchanged.\n"
    "Everything else fits: another camera angle or framing, a closer or wider shot, a "
    "simpler action, fewer objects, a new object that takes no other scene's object's "
    "place, and an action different from the old one. When in doubt, it fits.\n"
    'Decide "matches" when it fits and "mismatch" when it doesn\'t. For "mismatch", the '
    "reason names what doesn't match, the scene it doesn't match and what to write "
    "instead, in one sentence."
)


class OtherScene(BaseModel):
    number: int
    kind: str
    line: str
    shows: str
    usage: str
    result: str


class CohesionHandoff(Handoff):
    conversation: list[ChatMessage]
    product_name: str
    product_photos: list[str]
    real_size: str
    other_scenes: list[OtherScene]
    changed_scene: int
    old_action: str
    new_line: str
    new_action: str
    new_usage: str
    new_result: str


class Cohesion(Judgement):
    decision: Literal["matches", "mismatch"]


# What may stop the check from answering: none of it blocks the change.
NO_ANSWER = (UnusableReply, OutsideServiceDown, AnswerTookTooLong, BlockedBySafetyFilter)


def checked(scene: Scene, old_action: str) -> str | None:
    """What doesn't match when comparing the proposed action with the other scenes."""
    verdict = _ask(scene, old_action)
    return verdict.reason if verdict is not None and verdict.decision == "mismatch" else None


def record_finding(scene: Scene, reason: str) -> None:
    """Record what the cohesion check found for the saved scene change."""
    notices.post_notice(
        scene.job,
        notices.SCENE_COHESION_LET_THROUGH,
        f"The cohesion check found a mismatch in scene {scene.number}'s new action. "
        f'New action: "{scene.shows}". What didn\'t match: {reason}',
        Message.Level.PROBLEM,
    )


def _ask(scene: Scene, old_action: str) -> Cohesion | None:
    job = scene.job
    library = {item.number: item for item in library_items.originals(job)}
    try:
        return call_model(
            job=job,
            purpose="check_scene_cohesion",
            instructions=presenter_words(job.person_gender).render(COHESION_INSTRUCTIONS),
            handoff=CohesionHandoff(
                conversation=work._conversation(job),
                product_name=product_card.card_of(job).name,
                product_photos=[
                    library_items.library_line(library[number])
                    for number in job.product_photos
                    if number in library
                ],
                real_size=media.real_size(job),
                other_scenes=[
                    OtherScene(
                        number=other.number,
                        kind=other.kind,
                        line=other.line,
                        shows=other.shows
                        or (
                            "the presenter says it to camera"
                            if other.kind == Scene.Kind.TALKING
                            else ""
                        ),
                        usage=other.usage,
                        result=other.result,
                    )
                    for other in job.scenes.exclude(pk=scene.pk).order_by("number")
                ],
                changed_scene=scene.number,
                old_action=old_action,
                new_line=scene.line,
                new_action=scene.shows,
                new_usage=scene.usage,
                new_result=scene.result,
            ),
            output=Cohesion,
        )
    except NO_ANSWER as error:
        logger.warning("Job %s: the cohesion check didn't answer (%s)", job.pk, error)
        notices.post_notice(
            job,
            notices.SCENE_COHESION_LET_THROUGH,
            f"The cohesion check didn't answer for scene {scene.number}'s new action "
            f"({error.__class__.__name__}), so it goes through unchecked.",
            Message.Level.PROBLEM,
        )
        return None
