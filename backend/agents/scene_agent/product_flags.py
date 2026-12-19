"""Count a shot's product flags against its current plan."""

from datetime import datetime

from django.db import transaction

from agents.models import ToolCall
from jobs import draw_around, notices
from jobs.models import Job, ProducedItem, Scene
from jobs.picture_rules import MORE_EXACT_WAYS

from .product_redraw import is_product_flag

FIRST_FLAG_FACT = (
    "The check failed this picture on the product. Drawing or editing the same way again "
    "mostly gives the same fault, so the next try for this shot goes by a more exact way when "
    f"the shot has one, not another edit of this drawing. {MORE_EXACT_WAYS}"
)


def _last_shot_edit(scene: Scene) -> datetime | None:
    if scene.last_shot_edit_at is not None:
        return scene.last_shot_edit_at
    # Older edits saved the change in the tool answer and only knew the scene by number.
    return (
        ToolCall.objects.filter(
            job_id=scene.job_id,
            tool="edit_scene",
            answer="made",
            result__startswith="Changed the plan: ",
            arguments__scene=scene.number,
            finished_at__isnull=False,
        )
        .exclude(arguments__scene_plan=None)
        .order_by("-finished_at")
        .values_list("finished_at", flat=True)
        .first()
    )


def _counted(picture: ProducedItem) -> bool:
    if not is_product_flag(picture.ruling):
        return False
    from .new_place_photo import HOW as PASTED

    sent = picture.sent or {}
    if sent.get("redrawn_from"):
        return True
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
    if changed := _last_shot_edit(scene):
        pictures = pictures.filter(created_at__gt=changed)
    if up_to is not None:
        pictures = pictures.filter(version__lte=up_to.version)
    return [picture for picture in pictures.order_by("version", "pk") if _counted(picture)]


def told(made: ProducedItem) -> str:
    """The words appended to the answer for a shot's first counted flag."""
    if made.scene_id is None or not _counted(made):
        return ""

    from jobs import real_pictures

    with transaction.atomic():
        job = Job.with_dropped.select_for_update().get(pk=made.job_id)
        scene = Scene.objects.get(pk=made.scene_id)
        if flagged(scene, made) != [made]:
            return ""
        notices.post_once(
            job,
            notices.FIRST_PRODUCT_FLAG,
            f"Starting picture {made.pk} is its shot's first product flag "
            "under its current plan; told to try a more exact way next.",
        )

        listing = real_pictures.list_for(job, saved_only=True)
    return f"\n\n{FIRST_FLAG_FACT}" + (f"\n{listing}" if listing else "")
