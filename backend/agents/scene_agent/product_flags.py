"""Product flags per shot (prototype, design thread "Get drawn products right in custom ads").

A product flag is the picture check failing a starting picture on its product
(`product_redraw.is_product_flag`). Counted per shot over the starting pictures made for it as
its plan stands: an edit_scene that changes the shot starts the count again. The first flag
tells the Producer the next try goes by a more exact way; from the second, a call that would
have the picture model draw or edit the product for the shot again is refused before anything
is paid, and filming a flagged picture of the shot needs a line naming the library photo that
proves the check wrong."""

from __future__ import annotations

from agents.loop import Refused
from agents.models import ToolCall
from chat.models import Message
from jobs import notices
from jobs.models import ProducedItem, Scene
from jobs.picture_rules import MORE_EXACT_WAYS

from . import product_redraw

SECOND_FLAG = 2
EDIT_SCENE = "edit_scene"
UNCHANGED_PLAN = "The plan already is as asked"

FIRST_FLAG_FACT = (
    "The check failed this picture on the product. Drawing or editing the same way again "
    "mostly gives the same fault, so the next try for this shot goes by a more exact way when "
    f"the shot has one, not another edit of this drawing. {MORE_EXACT_WAYS}"
)
TWO_WAYS = (
    "Two ways on: 1. change the shot in the plan with edit_scene: a view a real picture shows, "
    "the product smaller or shorter on screen, or the moment told without the product; 2. film "
    "the best picture so far, with check_wrong_proof on film naming the library photo that "
    "proves the check wrong, and why. Ways that keep the shop's real pixels stay open: "
    "use_shop_photo with crop, extend or draw_around, and the real product pasted into a scene "
    "(real_product_in_scene)."
)
SECOND_FLAG_FACT = (
    "This shot's pictures have now been failed on the product {count} times since its plan "
    "last changed. A new drawing, a drawing started from a photo or an edit that has the "
    f"picture model draw the product for this shot again is refused before anything is paid. "
    f"{TWO_WAYS}"
)
REFUSAL = (
    "Not drawn, nothing was charged. This shot's pictures were failed on the product {count} "
    f"times since its plan last changed, and another drawing mostly repeats the fault. {TWO_WAYS}"
)
PROOF_BLANK = (
    "Not filmed, nothing was charged. Starting picture {picture} was failed on the product, and "
    "this shot's pictures were failed on the product {count} times. To film it, give "
    "check_wrong_proof: the library photo that proves the check wrong, and why."
)


def _plan_changed_at(scene: Scene) -> object | None:
    """When an edit_scene last changed this shot, or None."""
    edit = (
        ToolCall.objects.filter(
            job=scene.job, tool=EDIT_SCENE, answer="made", arguments__scene=scene.number
        )
        .exclude(arguments__scene_plan=None)
        .exclude(result__startswith=UNCHANGED_PLAN)
        .order_by("-created_at")
        .first()
    )
    return None if edit is None else edit.created_at


def flagged(scene: Scene, up_to: ProducedItem | None = None) -> list[ProducedItem]:
    """The shot's starting pictures failed on the product since its plan last changed, up to
    `up_to` when given."""
    pictures = ProducedItem.objects.filter(
        scene=scene, kind=ProducedItem.Kind.STARTING_PICTURE, step__isnull=False
    ).select_related("step__tool_call")
    changed = _plan_changed_at(scene)
    if changed is not None:
        pictures = pictures.filter(step__tool_call__created_at__gt=changed)
    if up_to is not None:
        pictures = pictures.filter(pk__lte=up_to.pk)
    return [
        picture
        for picture in pictures
        if product_redraw.is_product_flag(picture.ruling) and not _kept_photo(picture)
    ]


def _kept_photo(picture: ProducedItem) -> bool:
    """A shop photo kept as the shot by use_shop_photo (crop, extend, draw around): its product
    is not drawn, so its flag does not count. A pasted picture's flag counts."""
    assert picture.step is not None
    call = picture.step.tool_call
    return call.tool == "use_shop_photo" and not call.arguments.get("real_product_in_scene")


def told(made: ProducedItem) -> str:
    """What a starting picture's answer adds when it is a product flag."""
    if made.scene is None or not product_redraw.is_product_flag(made.ruling):
        return ""
    count = len(flagged(made.scene, made))
    # Imported here: agents.part_fix_tool imports this module.
    from agents import part_fix_tool

    if part_fix_tool.is_part_fixed(made):
        # Fix 8: a product flag after the part fix = the shot changes.
        if count >= SECOND_FLAG:
            return f" {part_fix_tool.AFTER_PART_FIX_FLAG}" + SECOND_FLAG_FACT.format(count=count)
        return f" {part_fix_tool.AFTER_PART_FIX_FLAG}{TWO_WAYS}"
    if count >= SECOND_FLAG:
        return " " + SECOND_FLAG_FACT.format(count=count)
    if count != 1:
        return ""
    notices.post_once(
        made.job,
        notices.FIRST_PRODUCT_FLAG,
        f"Scene {made.scene.number}: starting picture {made.pk} is the shot's first product "
        "flag; told to try a more exact way next.",
    )
    # Imported here: jobs.real_pictures reaches the picture tools.
    from jobs import real_pictures

    listing = real_pictures.list_for(made.job)
    return (
        f" {FIRST_FLAG_FACT}"
        + part_fix_tool.first_flag_line(made)
        + (f"\n{listing}" if listing else "")
    )


def refuse_another_drawing(call: ToolCall, scene: Scene, tool: str) -> None:
    """Refuse a call that would have the picture model draw or edit the product for this shot
    again once its pictures were failed on the product twice."""
    count = len(flagged(scene))
    if count < SECOND_FLAG:
        return
    job, number = scene.job, scene.number

    def record() -> None:
        notices.post_notice(
            job,
            notices.THIRD_PRODUCT_DRAWING_REFUSED,
            f"Scene {number}: {tool} call {call.pk} refused, the shot's pictures were failed "
            f"on the product {count} times.",
            Message.Level.INFO,
            scene=number,
        )

    refusal = Refused(REFUSAL.format(count=count))
    refusal.after_rollback = record  # type: ignore[attr-defined]
    raise refusal


def require_proof_line(
    call: ToolCall, scene: Scene, picture: ProducedItem, proof: str | None
) -> None:
    """Filming a picture failed on the product, of a shot failed on the product twice, needs a
    line naming the library photo that proves the check wrong. A blank is refused; what is
    written is not judged."""
    if not product_redraw.is_product_flag(picture.ruling):
        return
    count = len(flagged(scene))
    if count < SECOND_FLAG:
        return
    written = " ".join((proof or "").split())
    if not written:
        raise Refused(PROOF_BLANK.format(picture=picture.pk, count=count))
    notices.post_notice(
        scene.job,
        notices.FLAGGED_PICTURE_FILMED_WITH_PROOF,
        f"Scene {scene.number}: film call {call.pk} films starting picture {picture.pk}, failed "
        f"on the product ({count} flags on the shot). Proof given: {written}",
        Message.Level.INFO,
        scene=scene.number,
    )
