"""PROTOTYPE product-fault fix (Dec 16 2026, never merged): the facts, boxes and answers of
its five changes, kept in one place so the rebuild can read them in one file.

1. Plan box per product shot: which photo shows the product THIS way (plan_form).
2. A shot that names such a photo is drawn STARTING from it (product_shots.draw_shot).
3. Two think points: the plan box shows_unseen (its answer here), the video box asks_unseen
   with a one-time pause (one_agent_filming).
4. When a fix is due: TELL (owner message note, failed check answers), then ASK the box
   same_picture_reason when the same picture is used again.
5. At delivery the list of shots the think points flagged goes back to the agent, which
   writes one line to the owner."""

import os
import re
from datetime import UTC, datetime
from typing import Any

from django.utils import timezone

# Owner messages written before this are never given the fix note, so a copied old chat's
# earlier conversation reads as it did.
PROTO_START = datetime(2026, 12, 17, 0, 0, tzinfo=UTC)
FIX_DUE_KIND = "fix_due"
UNSEEN_KEY = "proto_unseen"
# Off only to run the old tests, which fill no new box.
REQUIRE_BOXES = os.environ.get("PROTO_REQUIRE_BOXES", "1") == "1"

# --- change 4: tell, then ask ---------------------------------------------------------------

FIX_FACTS = (
    "The fault is mostly in the starting picture. The same picture mostly gives the same "
    "result, and new words alone mostly don't fix it. Three ways to change the pictures: a "
    "new starting picture (drawn again from another photo or with another description), a "
    "new start + end picture, or change the shot itself in the plan with edit_scene. You "
    "choose which."
)
FIX_DUE_NOTE = (
    "If the shop owner's message above asks to fix how the product or a shot looks: change "
    "the pictures, not only the words. " + FIX_FACTS
)
CHECK_FAILED_TELL = (
    "\nThe app's check found this wrong, so a fix is due: change the pictures, not only the "
    "words. " + FIX_FACTS
)
SAME_PICTURE_REASON_HELP = (
    "Only when you film again from a starting picture this scene was already filmed from, "
    "or draw a shot again from the same photo it was drawn from: why will the same picture "
    "give a different result? Blank otherwise."
)
FILM_ASK = (
    "Scene {scene} was already filmed from this same starting picture. " + FIX_FACTS + " To "
    "film from this same picture anyway, fill same_picture_reason: why will the same picture "
    "give a different result? Nothing was filmed and no try was used."
)
DRAW_ASK = (
    "Scene {scene} was already drawn starting from library photo {photo}. " + FIX_FACTS + " "
    "To draw from the same photo anyway, fill same_picture_reason: why will the same picture "
    "give a different result? Nothing was drawn and no try was used."
)

# --- change 2: start from the photo -----------------------------------------------------------

START_LINE = (
    "Image 1: the shop's own photo of this product being used. This is the moment to draw: "
    "start from this photo. Keep how the product is used in it: the hand or body pose, where "
    "the product sits against the hand, body or thing, which way round it is, how big it is "
    "against them, and which part of it is hidden. Repaint the person, clothes, room and "
    "light as this shot says, and the product's colour as the product photos show it."
)
START_KEEP_ONLY = (
    "Take from image 1 only the moment: the pose and the product's place and size against "
    "the person or thing. Do not copy its printed words, background, colour or light unless "
    "this shot asks for them."
)
ON_PRODUCT_LINE = "What touches, holds or lies on the product: {on_product}"

# --- change 3: think points -----------------------------------------------------------------

UNSEEN_FACT = (
    "Nobody in the chain knows how that looks: no photo or video shows it, so the picture "
    "model and the video model will invent it."
)
NOT_IN_PICTURE_HELP = (
    "What does the product do or show in this video that its starting picture does not show? "
    "Opened, lifted out, turned to another side, something taken out of it or coming out of "
    'it. Name it in a few words, or write "nothing" if the video keeps to what the starting '
    "picture shows."
)


def says_nothing(named: str | None) -> bool:
    """A naming box answered "nothing" (or the like). Code never judges the words beyond this."""
    return (named or "").strip().strip(".!").lower() in {"nothing", "none", "no", "n/a", ""}


def names_unseen(named: str | None) -> bool:
    """A naming box that names something no photo or starting picture shows."""
    return named is not None and not says_nothing(named)


FILM_PAUSE = (
    'Not filmed, this once: for scene {scene} you named "{named}" in not_in_picture. '
    "The starting picture doesn't show it, so nobody in the chain knows how that looks: "
    "the video model will invent it. To change it: film an action that keeps to what the "
    "starting picture shows, draw a new starting picture that shows it from a photo, "
    "change the shot in the plan with edit_scene, or hide that part. Sending a film call "
    "for this scene again films it as it is. Nothing was paid and no try was used."
)


def shows_product(plan: Any) -> bool:
    """Whether a planned scene (plan_form.FreeScenePlan) shows the product."""
    return (
        not getattr(plan, "text_only", False)
        and getattr(plan, "product_motion", None) != "not shown"
        and getattr(plan, "owner_video", None) is None
    )


# Plan and draw calls saved before the photo_this_way and same_picture_reason boxes existed
# (before this prototype build) are not refused a blank one when run again after a restart.
BOXES_SINCE = datetime(2026, 12, 17, 4, 0, tzinfo=UTC)


def saved_before_boxes(call: Any) -> bool:
    created = getattr(call, "created_at", None)
    return created is not None and created < BOXES_SINCE


def blank_boxes(number: int, plan: Any, call: Any = None) -> list[str]:
    """The photo_this_way box left blank on a new scene that shows the product. Only a blank
    is refused; what is written is never judged."""
    if not REQUIRE_BOXES or not shows_product(plan) or saved_before_boxes(call):
        return []
    if plan.photo_this_way is None:
        return [
            f"Scene {number}: the photo_this_way box is blank. Give the library number of "
            "the photo that shows the product the way this shot does (used, worn, held, open, "
            'next to a person or thing), or "none".'
        ]
    return []


def unknown_photo(job: Any, number: int, plan: Any) -> tuple[Any, str]:
    """A photo_this_way number that is not among the ad's library originals is saved as
    "none"; the line says so for the answer's "Code changed:" part."""
    from jobs import library_items

    chosen = getattr(plan, "photo_this_way", None)
    if not isinstance(chosen, int):
        return plan, ""
    if chosen in {item.number for item in library_items.originals(job)}:
        return plan, ""
    return plan.model_copy(update={"photo_this_way": "none"}), (
        f"Scene {number}: photo_this_way {chosen} is not in the ad's library, so it was "
        'saved as "none".'
    )


def sides_sentence(job: Any) -> str:
    """The product description's "Sides the photos show" sentence, or ""."""
    from jobs.models import Product

    look = (
        Product.objects.filter(pk=job.product_id).values_list("product_look", flat=True).first()
        or ""
    )
    found = re.search(r"Sides the photos show: (.*?)(?= Anything else: |$)", look, re.S)
    return f'The product description says: "{found.group(1).strip()}"' if found else ""


def unseen_answer(job: Any, flagged: list[tuple[int, Any]]) -> str:
    """The plan answer's lines for the scenes whose shows_unseen is yes, and their record
    for change 5."""
    if not flagged:
        return ""
    _record(
        job,
        [
            {
                "kind": "plan",
                "scene": number,
                "shows": plan.shows,
                "reason": (plan.not_in_any_photo or "").strip(),
            }
            for number, plan in flagged
        ],
    )
    sides = sides_sentence(job)
    lines = []
    for number, plan in flagged:
        named = (plan.not_in_any_photo or "").strip()
        lines.append(
            f'\n\nScene {number}: you named "{named}" as shown in no photo (its '
            f"not_in_any_photo box). {UNSEEN_FACT} Nothing is made yet, so changing it now is "
            "free: change the shot or what happens in it with edit_scene, or hide that part. "
            "You may also keep it as it is."
        )
    if sides:
        lines.append(f"\n{sides}")
    return "".join(lines)


def record_film_pause(job: Any, scene: int, description: str, named: str) -> None:
    _record(job, [{"kind": "video", "scene": scene, "shows": description, "reason": named}])


def _record(job: Any, entries: list[dict[str, Any]]) -> None:
    from jobs.models import Job

    fresh = Job.with_dropped.get(pk=job.pk)
    plan = dict(fresh.chosen_plan or {})
    at = timezone.now().isoformat()
    plan[UNSEEN_KEY] = [*plan.get(UNSEEN_KEY, []), *({**each, "at": at} for each in entries)]
    Job.with_dropped.filter(pk=job.pk).update(chosen_plan=plan)


def delivery_note(job: Any) -> str:
    """Change 5: at delivery, the shots the think points flagged, and the ask to tell the
    owner in one line which photo would make each real. Code never posts the line."""
    from jobs.models import Job

    fresh = Job.with_dropped.get(pk=job.pk)
    entries = [
        each for each in (fresh.chosen_plan or {}).get(UNSEEN_KEY, []) if not each.get("told")
    ]
    if not entries:
        return ""
    current = {scene.number: scene for scene in fresh.scenes.all()}
    lines = []
    for each in entries:
        now = current.get(each["scene"])
        still = (
            "it is still in the ad as planned"
            if now is not None and now.shows == each["shows"]
            else "it was changed or left out since"
        )
        why = f'; what no photo shows: "{each["reason"]}"' if each.get("reason") else ""
        what = "the plan" if each["kind"] == "plan" else "a video request"
        lines.append(f'- Scene {each["scene"]} in {what}: "{each["shows"]}" ({still}{why}).')
    plan = dict(fresh.chosen_plan or {})
    plan[UNSEEN_KEY] = [{**each, "told": True} for each in plan.get(UNSEEN_KEY, [])]
    Job.with_dropped.filter(pk=job.pk).update(chosen_plan=plan)
    return (
        "\n\nShots in this ad that showed the product in a way no photo or video shows:\n"
        + "\n".join(lines)
        + "\nIn your message to the shop owner with this ad, write one line for each shot you "
        "left out, changed or kept anyway because of this, naming the photo that would make "
        'it real, for example: "I left out the unboxing because no photo shows the tube open. '
        "Send one and I'll add it.\" No question, no waiting."
    )


# --- change 4 tell on owner messages ---------------------------------------------------------


def note_fix_due(locked: Any) -> None:
    """Give the fix note after owner messages the Producer is about to read for the first
    time, once the chat has a picture made: code doesn't decide whether a message asks for a
    fix, so the note says "if"."""
    from django.db.models import Q

    from agents.loop import owner_messages_since
    from agents.models import SystemNote
    from jobs.models import ProducedItem

    # Only a message that carries marked fixes (the app writes them as "Fixes on ..." /
    # "Fixes for ..."). The app's own failed check is told at the step's answer instead.
    if not (
        owner_messages_since(locked, PROTO_START)
        .filter(seq__gt=locked.producer_read_up_to)
        .filter(
            Q(marked_video__isnull=False)
            | Q(text__startswith="Fixes on ")
            | Q(text__startswith="Fixes for ")
        )
        .exists()
    ):
        return
    if not ProducedItem.objects.filter(
        job__session=locked, kind=ProducedItem.Kind.STARTING_PICTURE
    ).exists():
        return
    waiting = locked.system_notes.filter(kind=FIX_DUE_KIND, read_at__isnull=True)
    if not waiting.update(created_at=timezone.now()):
        SystemNote.objects.create(session=locked, kind=FIX_DUE_KIND, text=FIX_DUE_NOTE)
