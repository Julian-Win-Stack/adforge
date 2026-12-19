"""Count a shot's product flags against its current plan."""

from datetime import datetime

from django.db import transaction
from django.utils.dateparse import parse_datetime

from jobs import draw_around, notices
from jobs.models import Job, ProducedItem, Scene
from jobs.picture_rules import FIRST_FLAG_FACT as FIRST_FLAG_FACT

from .product_redraw import is_product_flag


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
