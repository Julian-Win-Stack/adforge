"""Keep an action's result linked to the starting picture it was edited from."""

from dataclasses import asdict
from typing import Any

from django.db import transaction
from django.db.models import F, Max

from agents.loop import ToolResult
from agents.models import ToolCall
from agents.scene_prompts import PictureEdit, edit_prompt
from gateway.gateway import edit_picture
from gateway.types import Image
from jobs import cut_and_send, product_look
from jobs.models import ProducedItem, SceneAgentRun, SceneStep
from jobs.scene_look import with_ad_look

from . import lifecycle, page_views, pieces, product_redraw, real_product_again
from .draw_starting_picture import SHOP_MODEL_FALLBACK
from .paid_picture import mark_picture_request, recover_picture
from .photos import edit_photos, evidence_photos, one_photo
from .picture_check import check, told

# The end picture's record of the real product pasted again: its keys, or why it failed.
PASTED = "real_product_pasted"


def make_end_picture(
    call: ToolCall,
    form: PictureEdit,
    picture: ProducedItem,
    window: SceneAgentRun,
    *,
    step: SceneStep,
) -> ProducedItem:
    """Make and check the last frame from the exact first frame and its product references."""
    scene = step.scene
    purpose = "make_end_picture"
    old = step.produced.filter(kind=ProducedItem.Kind.END_PICTURE).first()
    if old is not None:
        return old
    previous = recover_picture(step, purpose)
    shot = one_photo(picture)
    photos = evidence_photos(picture)
    sent = edit_photos(picture, photos, making="end picture", shot=shot)
    if shot is None:
        views = page_views.added(
            scene,
            (photo.library_number for photo in photos),
            room=page_views.MOST_PICTURES - 1 - len(sent),
            first=len(sent) + 2,
            making="end picture",
            refused_models=frozenset((picture.sent or {}).get(SHOP_MODEL_FALLBACK, [])),
        )
        sent.extend(views)
        photos.extend(views)
    else:
        photos = shot.checked_with
    if previous is not None and previous.output:
        key = str(previous.output["file"])
        prompt = str(previous.handoff["prompt"])
    else:
        # An end picture of a product shot carries the product's look line, as its start did.
        look = product_look.line_for_drawing(
            scene.job, ((photo.library_number, photo.page_view) for photo in photos)
        )
        prompt = with_ad_look(scene.job, edit_prompt(form, [photo.line for photo in sent], look))
        mark_picture_request(step, prompt)
        key = edit_picture(
            job=scene.job,
            purpose=purpose,
            prompt=prompt,
            pictures=[picture.file, *(photo.file for photo in sent)],
        )
    colour = cut_and_send.planned_colour(scene)

    drawing = key

    def checked(made: str) -> dict[str, Any]:
        return check(
            scene.job,
            made,
            photos,
            scene_step=step,
            colour=colour,
            for_owner=False,
            passed_start=(
                picture.file
                if shot is None and (picture.ruling or {}).get("status") == "passed"
                else None
            ),
            drawn=True,
            redrawn_from=drawing,
        )

    # An end picture of a picture holding the shop's real product gets it pasted again, so a
    # clip pinned between the two holds it; the model's product redraw never runs on real
    # pixels (spec #1640 part 8.4). The record keeps the paste's keys, or why it failed.
    pasted = (
        real_product_again.paste_into(picture, key, "end-picture-real.png")
        if real_product_again.holds_real(picture)
        else None
    )
    if isinstance(pasted, real_product_again.Pasted):
        redrawn = product_redraw.Redrawn(pasted.file, checked(pasted.file))
    else:
        redrawn = pieces.redraw_flagged(
            scene,
            key,
            checked(key),
            photos,
            recheck=checked,
            colour=colour or "",
            source=shot.source if shot else None,
        )
    with transaction.atomic():
        version = (
            scene.produced.filter(kind=ProducedItem.Kind.END_PICTURE).aggregate(
                last=Max("version")
            )["last"]
            or 0
        ) + 1
        made = ProducedItem.objects.create(
            job=scene.job,
            scene=scene,
            step=step,
            kind=ProducedItem.Kind.END_PICTURE,
            made_from=picture,
            file=redrawn.file,
            version=version,
            text=prompt,
            ruling=redrawn.ruling,
            sent={
                "call": str(call.pk),
                "run": window.pk,
                "form": asdict(form),
                "photos": [photo.model_dump(exclude_none=True) for photo in sent],
                **({"product_redraw": redrawn.record} if redrawn.record else {}),
                **(
                    {
                        PASTED: pasted.record
                        if isinstance(pasted, real_product_again.Pasted)
                        else pasted
                    }
                    if pasted
                    else {}
                ),
            },
        )
        SceneAgentRun.objects.filter(pk=window.pk).update(end_pictures=F("end_pictures") + 1)
    return made


def _pasted_words(made: ProducedItem) -> str:
    """What code did to an end picture's product, told as for a starting picture: the real
    product pasted again, its size and light; or that it is the picture model's copy, and why.
    Empty when its starting picture holds no real product."""
    pasted = (made.sent or {}).get(PASTED)
    if isinstance(pasted, str):
        return " " + real_product_again.END_COPY.format(why=pasted)
    if not isinstance(pasted, dict) or made.made_from is None:
        return ""
    return "".join(f" {line}" for line in real_product_again.told(made.made_from, pasted))


def newest_for(picture: ProducedItem) -> ProducedItem | None:
    """A starting picture's newest end picture; other starting pictures never match."""
    return (
        ProducedItem.objects.filter(kind=ProducedItem.Kind.END_PICTURE, made_from=picture)
        .order_by("-created_at", "-pk")
        .first()
    )


def result(made: ProducedItem) -> ToolResult:
    picture = made.made_from
    assert picture is not None
    run_pk = (made.sent or {}).get("run")
    run = SceneAgentRun.objects.filter(pk=run_pk).first() if run_pk is not None else None
    starting, end = (run.starting_picture_limit, run.end_picture_limit) if run else (6, 6)
    return ToolResult(
        text=(
            f"End picture {made.pk}: {told(made.ruling)}. "
            "Say whether the end picture shows the ending you wanted, and whether only that "
            "changed; for a result, whether the product or hand sits on the spot that changed. "
            "You can make another end picture from the starting picture; each redo uses one "
            f"of the run's {end} end-picture tries, separate from its {starting} starting-picture "
            "tries."
            + (f" {line}" if (line := product_redraw.line_of(made)) else "")
            + _pasted_words(made)
            + lifecycle.picture_words(made)
        ),
        pictures=[
            Image(label=f"Starting picture {picture.pk}", key=picture.file),
            Image(label=f"End picture {made.pk}", key=made.file),
        ],
    )
