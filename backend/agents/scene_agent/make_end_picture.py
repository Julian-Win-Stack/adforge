"""Keep an action's result linked to the starting picture it was edited from."""

import json
from typing import ClassVar

from django.db import transaction
from django.db.models import F, Max
from pydantic import Field

from agents.loop import Refused, Tool, ToolResult
from agents.models import ToolCall
from agents.scene_forms import EditForm, edit_prompt
from gateway.gateway import edit_picture
from gateway.models import ModelCall
from gateway.types import Image
from jobs import cut_and_send
from jobs.models import ProducedItem, SceneAgentRun, SceneStep
from jobs.scene_look import with_ad_look
from jobs.scene_paths import is_silent

from . import lifecycle, page_views
from .draw_starting_picture import SHOP_MODEL_FALLBACK, current_picture
from .paid_picture import mark_picture_request, recover_picture
from .photos import edit_photos, evidence_photos
from .picture_check import check


class MakeEndPicture(EditForm, Tool):
    """Edit the starting picture into an end picture: the clip's last frame, sent to H3 with
    the starting picture. Start from one picture by default. Make an end picture when the
    last frame needs to be exact or a prior clip changed shape or drifted near the end. For a
    zoom on the product alone that must land on a real detail, crop the real photo instead.
    Each run has six end-picture tries, separate from its six starting-picture tries."""

    name: ClassVar[str] = "make_end_picture"
    keep: list[str] = Field(
        description="Everything else stays exactly as in the starting picture; name what stays. "
        "For a result, the product or hand stays on the spot that changes."
    )
    change: str = Field(
        description="Change only what the clip's last frame must show: the result at the spot "
        "the product touched, the exact ending, or the product shape that drifted. Say what "
        "it becomes. Use a real photo crop for a zoom that needs a real detail."
    )

    def run(self, call: ToolCall) -> ToolResult:
        from . import current_run

        assert call.agent_fix is not None
        scene = call.agent_fix.step.scene
        old = scene.produced.filter(
            kind=ProducedItem.Kind.END_PICTURE, sent__call=str(call.pk)
        ).first()
        if old is not None:
            return result(old)
        previous = ModelCall.objects.filter(
            tool_call=call, purpose=self.name, outcome=ModelCall.Outcome.SUCCEEDED
        ).first()
        original_id = (
            previous.handoff.get("details", {}).get("silent_starting_picture") if previous else None
        )
        silent = is_silent(scene) or original_id is not None
        if silent:
            if previous is not None and previous.output:
                starts = scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
                picture = (
                    starts.filter(pk=original_id).first()
                    if original_id is not None
                    else starts.filter(
                        file=previous.handoff["pictures"][0], created_at__lte=previous.created_at
                    ).last()
                )
            else:
                # Film and end edits use the same definition of a current starting picture.
                from .film import starting_picture

                picture = starting_picture(call, None)
        else:
            picture = current_picture(call)
        if picture is None:
            raise Refused("There is no starting picture yet; draw one first.")
        if not self.change.strip() or self.change.strip().lower() == "not needed here":
            raise Refused("Write the action's result to change in the end picture.")
        window = (call.scene_run if silent else None) or current_run(call.agent_fix)
        recovering = silent and previous is not None and bool(previous.output)
        if not recovering and window.end_pictures >= window.end_picture_limit:
            raise Refused(lifecycle.picture_tries_used_up(window, "end"))
        return result(
            make_end_picture(call, self, picture, window, previous=previous, silent=silent)
        )


def make_end_picture(
    call: ToolCall,
    form: EditForm,
    picture: ProducedItem,
    window: SceneAgentRun,
    *,
    previous: ModelCall | None = None,
    silent: bool = False,
    step: SceneStep | None = None,
) -> ProducedItem:
    """Make and check the last frame from the exact first frame and its product references."""
    assert call.agent_fix is not None
    active_step = step or call.agent_fix.step
    scene = active_step.scene
    purpose = MakeEndPicture.name
    if step is not None:
        old = step.produced.filter(kind=ProducedItem.Kind.END_PICTURE).first()
        if old is not None:
            return old
        previous = recover_picture(step, purpose)
    photos = evidence_photos(picture)
    sent = edit_photos(picture, photos, making="end picture")
    # Code adds every page view the picks leave out, to the image model and the check.
    views = page_views.added(
        scene,
        (photo.library_number for photo in photos),
        room=page_views.MOST_PICTURES - 1 - len(sent),
        first=len(sent) + 2,
        making="end picture",
        refused_models=frozenset((picture.sent or {}).get(SHOP_MODEL_FALLBACK, [])),
    )
    sent = [*sent, *views]
    photos = [*photos, *views]
    if previous is not None and previous.output:
        key = str(previous.output["file"])
        prompt = str(previous.handoff["prompt"])
    else:
        prompt = with_ad_look(scene.job, edit_prompt(form, [photo.line for photo in sent]))
        if step is not None:
            mark_picture_request(step, prompt)
        key = edit_picture(
            job=scene.job,
            purpose=purpose,
            prompt=prompt,
            pictures=[picture.file, *(photo.file for photo in sent)],
            details={"silent_starting_picture": picture.pk} if silent else None,
        )
    ruling = check(
        scene.job,
        key,
        photos,
        scene_step=active_step,
        colour=cut_and_send.planned_colour(scene),
        for_owner=False,
        passed_start=picture.file if (picture.ruling or {}).get("status") == "passed" else None,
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
            step=active_step,
            kind=ProducedItem.Kind.END_PICTURE,
            made_from=picture,
            file=key,
            version=version,
            text=prompt,
            ruling=ruling,
            sent={
                "call": str(call.pk),
                "run": window.pk,
                "form": form.model_dump(),
                "photos": [photo.model_dump(exclude_none=True) for photo in sent],
            },
        )
        SceneAgentRun.objects.filter(pk=window.pk).update(end_pictures=F("end_pictures") + 1)
    return made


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
            f"End picture {made.pk}: {json.dumps(made.ruling)}. "
            "Say whether the end picture shows the ending you wanted, and whether only that "
            "changed; for a result, whether the product or hand sits on the spot that changed. "
            "You can make another end picture from the starting picture; each redo uses one "
            f"of the run's {end} end-picture tries, separate from its {starting} starting-picture "
            "tries." + lifecycle.picture_words(made)
        ),
        pictures=[
            Image(label=f"Starting picture {picture.pk}", key=picture.file),
            Image(label=f"End picture {made.pk}", key=made.file),
        ],
    )
