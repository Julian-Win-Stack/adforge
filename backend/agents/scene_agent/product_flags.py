"""Count a shot's product flags against its current plan."""

from datetime import datetime

from django.db import transaction
from django.utils.dateparse import parse_datetime

from agents.loop import Refused
from agents.models import ToolCall
from chat.models import Message
from jobs import draw_around, key_moment, notices
from jobs.models import Job, ProducedItem, Scene
from jobs.picture_rules import FIRST_FLAG_FACT as FIRST_FLAG_FACT
from jobs.picture_rules import SECOND_FLAG_FACT as SECOND_FLAG_FACT
from jobs.picture_rules import TWO_WAYS as TWO_WAYS
from jobs.plan_form import restoring_archived_plan

from .product_redraw import is_product_flag

SECOND_FLAG = 2
REFUSAL = (
    "Not drawn, nothing was charged. This shot's pictures were failed on the product "
    "{count} times since its plan last changed, and another drawing mostly repeats the fault. "
    f"{TWO_WAYS}"
)
PROOF_BLANK = (
    "Not filmed, nothing was charged. Starting picture {picture} was failed on the product, "
    "and this shot's pictures were failed on the product {count} times. To film it, give "
    "check_wrong_proof: the library photo that proves the check wrong, and why."
)
PROOF_BOX = (
    "Only to film a picture the check failed on the product when this shot's pictures were "
    "failed on the product twice since its plan last changed: which library photo proves "
    "the check wrong, and why."
)


class ProductFlagRefused(Refused):
    def __init__(self, scene: Scene, text: str, kind: notices.Kind, record: str) -> None:
        self.scene = scene
        self.kind = kind
        self.record = record
        super().__init__(text)

    def record_after_rollback(self) -> None:
        notices.post_notice(
            self.scene.job,
            self.kind,
            self.record,
            Message.Level.INFO,
            scene=self.scene.number,
        )


def drawing_limit(scene: Scene) -> int:
    if restoring_archived_plan() or key_moment.replaying_archived_clip():
        return 0
    return len(flagged(scene))


def refuse_another_drawing(call: ToolCall, scene: Scene, count: int) -> None:
    if count >= SECOND_FLAG:
        raise ProductFlagRefused(
            scene,
            REFUSAL.format(count=count),
            notices.THIRD_PRODUCT_DRAWING_REFUSED,
            f"Scene {scene.number}: {call.tool} call {call.pk} refused, the shot's pictures "
            f"were failed on the product {count} times.",
        )


def require_proof_line(
    call: ToolCall, scene: Scene, picture: ProducedItem, proof: str | None
) -> None:
    if not is_product_flag(picture.ruling):
        return
    count = drawing_limit(scene)
    if count < SECOND_FLAG:
        return
    written = (proof or "").strip()
    if not written:
        raise ProductFlagRefused(
            scene,
            PROOF_BLANK.format(picture=picture.pk, count=count),
            notices.FLAGGED_PICTURE_PROOF_BLANK,
            f"Scene {scene.number}: film call {call.pk} gave no proof for flagged picture "
            f"{picture.pk} after {count} product flags.",
        )
    notices.post_notice(
        scene.job,
        notices.FLAGGED_PICTURE_FILMED_WITH_PROOF,
        f"Scene {scene.number}: film call {call.pk} uses flagged picture {picture.pk} "
        f"after {count} product flags. Proof given: {written}",
        Message.Level.INFO,
        scene=scene.number,
    )


def _started_at(picture: ProducedItem) -> datetime:
    # The owner's product-only redo is newer work that keeps the step with the original recipe.
    started = (picture.sent or {}).get("product_flag_started_at")
    if isinstance(started, str) and (parsed := parse_datetime(started)) is not None:
        return parsed
    return picture.step.started_at if picture.step is not None else picture.created_at


def _counted(picture: ProducedItem) -> bool:
    if not is_product_flag(picture.ruling):
        return False
    from .new_place_photo import HOW as PASTED

    sent = picture.sent or {}
    if sent.get("redrawn_from"):
        return True
    if sent.get("reused_from"):
        return False
    how = (sent.get("form") or {}).get("how")
    if how == PASTED:
        return True
    if how in ("cropped", "extended", draw_around.HOW):
        return False
    if picture.step is None or picture.step.tool_call.tool != "use_shop_photo":
        return True
    return bool(picture.step.tool_call.arguments.get("real_product_in_scene"))


def flagged(scene: Scene, up_to: ProducedItem | None = None) -> list[ProducedItem]:
    """The current plan's counted starting pictures, in the order the shot got them."""
    pictures = scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).select_related(
        "step__tool_call"
    )
    # Before this timestamp was stored, edit_scene answers identified shots only by
    # their then-current numbers. An insertion or removal can give that number to another shot.
    changed = scene.last_shot_edit_at
    if changed is not None:
        pictures = pictures.filter(created_at__gt=changed)
    if up_to is not None:
        pictures = pictures.filter(version__lte=up_to.version)
    return [
        picture
        for picture in pictures.order_by("version", "pk")
        if (changed is None or _started_at(picture) > changed) and _counted(picture)
    ]


def told(made: ProducedItem, *, after_part_repair: bool = False) -> str:
    """The words appended to the answer for a shot's counted flag."""
    if made.scene_id is None or not _counted(made):
        return ""

    from jobs import real_pictures

    with transaction.atomic():
        job = Job.with_dropped.select_for_update().get(pk=made.job_id)
        scene = Scene.objects.get(pk=made.scene_id)
        pictures = flagged(scene, made)
        if not pictures or pictures[-1] != made:
            return ""
        if len(pictures) >= SECOND_FLAG:
            if restoring_archived_plan() or key_moment.replaying_archived_clip():
                return ""
            return f"\n\n{SECOND_FLAG_FACT.format(count=len(pictures))}"
        next_step = (
            "told to change the shot after the part repair."
            if after_part_repair
            else "told to try a more exact way next."
        )
        notices.post_once(
            job,
            notices.FIRST_PRODUCT_FLAG,
            f"Starting picture {made.pk} is its shot's first product flag "
            f"under its current plan; {next_step}",
        )
        if after_part_repair:
            return ""

        listing = real_pictures.list_for(job, saved_only=True)
    return f"\n\n{FIRST_FLAG_FACT}" + (f"\n{listing}" if listing else "")
