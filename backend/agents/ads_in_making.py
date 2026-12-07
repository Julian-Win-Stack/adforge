"""Which ads of a chat are being made, and the Ideas card's lock while they are.

The Ideas card only starts new ads. Shown or answered while an ad is being made, the shop
owner reads it as changing that ad and starts ads they never wanted, so no card is shown
then, and an open one is closed.
"""

from datetime import timedelta

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from chat import messages
from chat.models import Session
from jobs.models import Job, PlanCard, ProducedItem, Scene, SceneStep

from .models import PLAN_DETAIL, ToolCall

# An ad with no work for this long and no finished video (given up, failed or left) no
# longer counts as being made, so the chat can start another ad.
QUIET = timedelta(minutes=30)
# A draft whose chosen option has no photo is still waiting on the owner's choice.
NO_PHOTO = "option_without_photos"


def being_made(session: Session) -> list[int]:
    """The numbers of the ads being made: each one the owner gave the go for that has a plan
    or anything made, no finished video, and work running or done in the last `QUIET`."""
    recent = timezone.now() - QUIET
    steps = SceneStep.objects.filter(scene__job_id=OuterRef("pk"))
    made = ProducedItem.objects.filter(job_id=OuterRef("pk"))
    started = (
        Q(status__in=(Job.Status.PLANNED, Job.Status.READY_TO_RENDER))
        | Exists(Scene.with_removed.filter(job_id=OuterRef("pk")))
        | Exists(made)
    )
    working = (
        Exists(steps.filter(status=SceneStep.Status.RUNNING))
        | Exists(steps.filter(Q(started_at__gt=recent) | Q(finished_at__gt=recent)))
        | Exists(made.filter(created_at__gt=recent))
        | Exists(ToolCall.objects.filter(job_id=OuterRef("pk"), finished_at__gt=recent))
    )
    return list(
        session.jobs.filter(chosen_plan__isnull=False)
        .exclude(chosen_plan__has_key=NO_PHOTO)
        # A saved draft can have plan details before the owner chooses an idea.
        .exclude(
            chosen_plan__has_key=PLAN_DETAIL,
            chosen_plan__idea__isnull=True,
            chosen_plan__owner_idea__isnull=True,
        )
        .exclude(Exists(made.filter(kind=ProducedItem.Kind.FINISHED_AD)))
        .filter(started & working)
        .order_by("number")
        .values_list("number", flat=True)
    )


def in_words(numbers: list[int]) -> str:
    """Such as "ad 2 is" or "ads 1 and 3 are"."""
    if len(numbers) == 1:
        return f"ad {numbers[0]} is"
    listed = ", ".join(str(number) for number in numbers[:-1])
    return f"ads {listed} and {numbers[-1]} are"


def close_open_card(locked: Session) -> PlanCard | None:
    """Close the chat's open Ideas card once an ad is being made, so the owner's page folds
    it on its next poll, and give back the card it closed. The caller holds the Session lock.
    Older Plan cards (no "buy") choose for the one ad and stay as they are."""
    card = locked.plan_cards.filter(answered_at=None, replaced_at=None).last()
    if card is None or "buy" not in card.card or not being_made(locked):
        return None
    card.replaced_at = timezone.now()
    card.save(update_fields=["replaced_at"])
    shown = locked.messages.filter(plan_card=card).first()
    if shown is not None:
        shown.change = messages.next_change(locked)
        shown.save(update_fields=["change"])
    return card
