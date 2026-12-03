"""Draw from explicit picks, then check against the picture's inherited evidence."""

import json
from typing import Any, ClassVar

from django.db import transaction
from django.db.models import F, Max
from pydantic import BaseModel, Field

from agents import hard_list
from agents.loop import Refused, Tool, ToolResult
from agents.models import ToolCall
from agents.scene_forms import (
    PRODUCT_DESIGN_LINE,
    EditForm,
    PictureForm,
    SilentPictureForm,
    edit_prompt,
    picture_prompt,
    silent_picture_prompt,
)
from chat import messages, picture_progress
from chat.models import Attachment, Message
from gateway.catalog import DRAW_SIZE
from gateway.gateway import EDIT_SIZE, draw_picture, edit_picture
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, Image
from jobs import (
    cut_and_send,
    face_swap,
    library_items,
    notices,
    scene_references,
    side_photos,
    step_lines,
    work,
)
from jobs.library import LibraryEntry, OwnerPhoto, PagePhoto
from jobs.models import ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.presenter_words import presenter_words
from jobs.recolour import recolour
from jobs.scene_details import BOX_STATES
from jobs.scene_look import with_ad_look
from jobs.scene_paths import can_redraw_shop_model, is_silent

from . import lifecycle, page_views, product_logo
from .photos import MOST_EDIT_PHOTOS, SelectedPhoto, edit_photos, evidence_photos
from .picture_check import check

SHOP_MODEL_FALLBACK = "shop_model_fallback"
SHOP_MODEL_REDRAW = "shop_model_redraw"
DRAW_PURPOSE = "draw_scene_picture"
_SHOP_MODEL_REFUSAL = "Draw the same shot with a hand or a faceless person"


class Pick(BaseModel):
    item: int = Field(description="A library photo number you have looked at.")
    take: str = Field(description="One line on what to take from this photo.")
    whole_shop_model: bool = Field(
        default=False,
        description="True only when redrawing the shop model from the original shop photo "
        "named in this drawn using shot, to keep the person, clothes, setting and product.",
    )


class DrawStartingPicture(PictureForm, Tool):
    """Draw a starting picture from selected photos and the shared room/person picture.
    Each box is a checklist; write not needed here for a box that does not apply.
    The picture and the separate check's answers come back for your next turn."""

    name: ClassVar[str] = "draw_starting_picture"
    picks: list[Pick]

    def run(self, call: ToolCall) -> ToolResult:
        return make_picture(call, self, self.picks)


class ProsePicture(BaseModel):
    description: str


class DrawRequestInterrupted(Refused):
    """The worker stopped with no receipt for a picture request it might have paid for."""

    def __init__(self) -> None:
        super().__init__(
            "The picture request was interrupted before its result was saved. "
            "Its receipt is missing, and it may have been billed. Try again only if the "
            "owner asks for a new picture or clip."
        )


def refused_shop_models(window: SceneAgentRun, *, except_call: ToolCall | None = None) -> set[int]:
    """The whole references the filter refused earlier in this run, including after a restart."""
    calls = lifecycle._calls(window.agent_fix).filter(
        tool__in=(DrawStartingPicture.name, "edit_starting_picture"),
        created_at__gte=window.created_at,
        answer="cant",
        result__contains=_SHOP_MODEL_REFUSAL,
    )
    legacy = {
        pick["item"]
        for arguments in calls.values_list("arguments", flat=True)
        for pick in arguments.get("picks", [])
        if pick.get("whole_shop_model")
    }
    if window.agent_fix.step.kind == SceneStep.Kind.SCENE_AGENT:
        return legacy
    direct = lifecycle._calls(window.agent_fix).filter(
        scene_run=window,
        tool=DRAW_PURPOSE,
        model_calls__purpose=DRAW_PURPOSE,
        model_calls__error__startswith=f"{BlockedBySafetyFilter.__name__}:",
    )
    if except_call is not None:
        direct = direct.exclude(pk=except_call.pk)
    return legacy | {
        pick["library_item"]
        for arguments in direct.values_list("arguments", flat=True)
        for pick in arguments.get("picks", [])
        if pick.get("whole_shop_model")
    }


def make_picture(
    call: ToolCall,
    form: PictureForm | EditForm | SilentPictureForm,
    picks: list[Pick],
    editing: ProducedItem | None = None,
) -> ToolResult:
    return result(draw_starting_picture(call, form, picks, editing=editing))


def draw_starting_picture(
    call: ToolCall,
    form: PictureForm | EditForm | SilentPictureForm | ProsePicture,
    picks: list[Pick],
    *,
    editing: ProducedItem | None = None,
    step: SceneStep | None = None,
    earlier: tuple[tuple[ProducedItem, str], ...] = (),
) -> ProducedItem:
    """Run the shared drawing and check, using the producer's own step when it has one."""
    from . import current_run

    assert call.agent_fix is not None
    direct = step is not None
    step = step or call.agent_fix.step
    window = (
        call.scene_run if direct or isinstance(form, SilentPictureForm) else None
    ) or current_run(call.agent_fix)
    old = ProducedItem.objects.filter(
        step=step,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        sent__call=str(call.pk),
    ).first()
    if old is not None:
        return old
    scene = step.scene
    if window.starting_pictures >= window.starting_picture_limit:
        raise Refused(lifecycle.picture_tries_used_up(window, "starting"))
    previous_picture = editing or current_picture(call)
    originals = {item.number: item for item in library_items.originals(scene.job)}
    photos: list[SelectedPhoto] = []
    pick_limit = page_views.MOST_PICTURES if direct else MOST_EDIT_PHOTOS
    used = len(picks) + len(earlier)
    if used > pick_limit:
        raise Refused(f"{pick_limit} at most, {used - pick_limit} left to remove from your picks.")
    if scene_references.excluded_among(scene, (pick.item for pick in picks)):
        raise Refused("An owner-excluded photo cannot be picked; choose another photo.")
    if any(pick.item not in originals or not pick.take.strip() for pick in picks):
        raise Refused("Pick a library photo and say what to take from it.")
    hard_list.refuse_part_picture_elsewhere(scene, [pick.item for pick in picks])
    redraw_allowed = can_redraw_shop_model(scene)
    inherited_refusals = (editing.sent or {}).get(SHOP_MODEL_FALLBACK, []) if editing else []
    refused_models = refused_shop_models(window, except_call=call) if redraw_allowed else set()
    refused_models.update(inherited_refusals)
    if any(pick.item in refused_models for pick in picks):
        raise Refused("Leave out the refused shop model photo and use other product references.")
    shop_models = [originals[pick.item] for pick in picks if pick.whole_shop_model]
    if shop_models and (
        not redraw_allowed
        or any(
            not (
                isinstance(photo.source, PagePhoto)
                or (isinstance(photo.source, OwnerPhoto) and photo.file == photo.source.original)
            )
            for photo in shop_models
        )
    ):
        raise Refused(
            "Use a whole shop model reference only from an original shop photo for a "
            "drawn scene of someone using the product without the ad's saved person."
        )
    if editing is None:
        _note_missing_product_photos(scene, originals)
    packaging = _packaging_photo(scene, originals, picks)
    if packaging is not None and used >= pick_limit:
        raise Refused(
            f"{pick_limit} at most, counting the packaging photo code adds; "
            "remove one of your picks."
        )
    # Her talking adds two pictures, her portrait and the room alone.
    talking = work.talking_portrait_and_room(scene) if editing is None and not direct else None
    if talking is not None and len(picks) + (packaging is not None) > MOST_EDIT_PHOTOS - 1:
        raise Refused(
            presenter_words(scene.job.person_gender).render(
                f"{MOST_EDIT_PHOTOS - 1} at most for her talking, counting the packaging photo and "
                "her portrait and the room code adds; remove one of your picks."
            )
        )
    for number, pick in enumerate(picks, 2 if editing else 1):
        original = originals[pick.item]
        item = (
            original
            if pick.whole_shop_model
            else swapped(scene, list(originals.values()), original)
        )
        photos.append(
            SelectedPhoto(
                file=item.file,
                line=f"Image {number}: {pick.take.strip()}",
                library_number=original.number,
                original_file=original.file,
            )
        )
    if packaging is not None:
        photos.append(
            SelectedPhoto(
                file=swapped(scene, list(originals.values()), packaging).file,
                line=f"Image {len(photos) + (2 if editing else 1)}: the product's packaging; "
                "draw its box as this photo shows it.",
                library_number=packaging.number,
                original_file=packaging.file,
            )
        )
    # The shared place's pictures go last, after the product photos and page views.
    place: list[tuple[str, str]] = []
    fallback = (
        sorted(refused_models)
        if not shop_models and (editing is None or inherited_refusals)
        else []
    )
    # Silent scenes, shop model redraws and their substitutes set the location in the draw.
    if editing is None and not direct and not is_silent(scene) and not shop_models and not fallback:
        drawn, shared = work.scene_place(scene, scene.person_shown)
        if shared is None:
            raise Refused("The shared picture must be drawn first.")
        place = _place_photos(drawn, shared, talking)
    evidence = photos
    if editing is not None:
        evidence = evidence_photos(editing, adding=photos)
        if any(photo.library_number in refused_models for photo in evidence):
            raise Refused("Draw a fresh starting picture without the refused shop model photo.")
        # An edit sends its chain's earlier product photos again (image 1 has the room).
        photos = edit_photos(editing, evidence, adding=photos, making="edited picture")
    # Code adds every page view the picks leave out, to the image model and the check alike.
    first = len(photos) + (2 if editing else 1)
    views = page_views.added(
        scene,
        (photo.library_number for photo in evidence),
        room=page_views.MOST_PICTURES - (first - 1) - len(place) - len(earlier),
        first=first,
        making="edited picture" if editing else "starting picture",
        refused_models=refused_models,
    )
    product_photos = [*photos, *views]
    photos = product_photos.copy()
    for file, job in place:
        photos.append(SelectedPhoto(file=file, line=f"Image {len(photos) + 1}{job}"))
    evidence = photos.copy() if editing is None else [*evidence, *views]
    for picture, take in earlier:
        photos.append(
            SelectedPhoto(
                file=picture.file,
                line=f"Image {len(photos) + 1}: {take}",
                scene_picture=picture.pk,
            )
        )
    colour = cut_and_send.planned_colour(scene)
    jobs = [photo.line for photo in photos]
    if scene.piece is not None:
        jobs.append(f"Draw the product in the page video's colour: {colour}.")
    drawing_calls = call.model_calls.filter(purpose=DRAW_PURPOSE)
    previous = (
        drawing_calls.filter(outcome=ModelCall.Outcome.SUCCEEDED)
        .order_by("created_at", "pk")
        .first()
    )
    try:
        if previous and previous.output:
            key = str(previous.output["file"])
            prompt = str(previous.handoff["prompt"])
            logo_record = previous.handoff.get("details", {}).get("logo")
        else:
            if (shop_models or direct) and drawing_calls.filter(
                error__startswith=f"{BlockedBySafetyFilter.__name__}:"
            ).exists():
                # The worker stopped after the provider recorded its refusal. Settle
                # this tool so the agent gets the alternate-shot instruction on resume.
                raise BlockedBySafetyFilter("the earlier draw was refused")
            if isinstance(form, EditForm):
                prompt = edit_prompt(form, jobs)
            elif isinstance(form, SilentPictureForm):
                prompt = silent_picture_prompt(form, jobs)
            elif isinstance(form, ProsePicture):
                setting = (
                    "Draw the same action with a hand or a faceless person, without the shop model."
                    if fallback
                    else "Keep the shop model's clothes, setting and product, with the face out "
                    "of frame where possible."
                    if shop_models
                    else ""
                )
                prompt = "\n".join(
                    part for part in [*jobs, form.description, setting, PRODUCT_DESIGN_LINE] if part
                )
            else:
                prompt = picture_prompt(form, jobs)
            keys = ([editing.file] if editing else []) + [p.file for p in photos]
            with step_lines.showing(
                scene.job,
                step_lines.MAKING_STARTING_PICTURE,
                scene_step=step,
                detail="" if direct else call.why,
            ):
                logo = product_logo.describe(
                    call,
                    scene,
                    prompt,
                    product_photos,
                    first=2 if editing else 1,
                    picture_count=len(keys),
                )
                prompt = with_ad_look(scene.job, logo.add_to(prompt, keys))
                logo_record = logo.model_dump(exclude_none=True, exclude_defaults=True)
                if direct and not SceneStep.objects.filter(
                    pk=step.pk, status=SceneStep.Status.RUNNING, taken_at=step.taken_at, prompt=""
                ).update(prompt=prompt):
                    # The provider returns the picture synchronously. With no saved receipt,
                    # submitting the same request after a crash could bill it twice.
                    raise DrawRequestInterrupted
                if not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists():
                    if not direct:
                        picture_progress.start(call, EDIT_SIZE, step=step)
                    elif not keys:
                        picture_progress.start(call, DRAW_SIZE, step=step)
                if direct and not keys:
                    key = draw_picture(job=scene.job, purpose=DRAW_PURPOSE, prompt=prompt)
                else:
                    key = edit_picture(
                        job=scene.job,
                        purpose=DRAW_PURPOSE,
                        prompt=prompt,
                        pictures=keys,
                        details={"logo": logo_record},
                    )
        if isinstance(key, BlockedBySafetyFilter):
            raise key
    except BlockedBySafetyFilter:
        notices.post_refused_by_the_filter(
            scene.job, "the scene's selected photos", "no starting picture was drawn"
        )
        refusal = "The picture model's safety filter refused these photos or this picture."
        if shop_models:
            refusal += (
                f" {_SHOP_MODEL_REFUSAL} using other product references. "
                "Leave out the shop model photo."
            )
        raise Refused(refusal) from None
    ruling = check(
        scene.job,
        key,
        evidence,
        scene_step=step,
        colour=colour,
        starting=scene,
        making="edited picture" if editing else "starting picture",
    )
    return keep_picture(
        call,
        key,
        prompt=prompt,
        window=window,
        ruling=ruling,
        photos=photos,
        colour=colour,
        form=form.model_dump(),
        step=step if direct else None,
        previous_picture=previous_picture,
        editing=editing,
        logo_record=logo_record,
        shop_model_fallback=fallback,
        shop_model_redraw=bool(
            shop_models or (editing and (editing.sent or {}).get(SHOP_MODEL_REDRAW))
        ),
    )


def keep_picture(
    call: ToolCall,
    key: str,
    *,
    prompt: str,
    ruling: dict[str, object],
    photos: list[SelectedPhoto],
    colour: str | None,
    form: dict[str, Any],
    previous_picture: ProducedItem | None,
    window: SceneAgentRun | None = None,
    step: SceneStep | None = None,
    editing: ProducedItem | None = None,
    logo_record: dict[str, Any] | None = None,
    shop_model_fallback: list[int] | None = None,
    shop_model_redraw: bool = False,
) -> ProducedItem:
    """Keep the picture at `key` as the scene's next starting picture of the agent's run,
    with what it was made from, and show it in the chat while the scene has no clip."""
    from . import current_run

    assert call.agent_fix is not None
    window = window or current_run(call.agent_fix)
    producer_step = step is not None
    step = step or call.agent_fix.step
    scene = step.scene
    description = step.note if producer_step else window.instruction
    with transaction.atomic():
        if (
            producer_step
            and not SceneStep.objects.select_for_update()
            .filter(pk=step.pk, status=SceneStep.Status.RUNNING, taken_at=step.taken_at)
            .exists()
        ):
            raise Refused("This draw no longer holds the scene's work.")
        version = (
            scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).aggregate(
                last=Max("version")
            )["last"]
            or 0
        ) + 1
        made = ProducedItem.objects.create(
            job=scene.job,
            scene=scene,
            step=step,
            kind=ProducedItem.Kind.STARTING_PICTURE,
            file=key,
            version=version,
            text=prompt,
            change=description if version > 1 else "",
            ruling=ruling,
            sent={
                "run": window.pk,
                "planned_colour": colour,
                "edited_from": editing.pk if editing else None,
                "compared_with": previous_picture.pk if previous_picture else None,
                "call": str(call.pk),
                "end_picture_dropped": bool(
                    previous_picture
                    and ProducedItem.objects.filter(
                        kind=ProducedItem.Kind.END_PICTURE, made_from=previous_picture
                    ).exists()
                ),
                "photos": [photo.model_dump(exclude_none=True) for photo in photos],
                **({"logo": logo_record} if logo_record is not None else {}),
                **({SHOP_MODEL_FALLBACK: shop_model_fallback} if shop_model_fallback else {}),
                **({SHOP_MODEL_REDRAW: True} if shop_model_redraw else {}),
                "form": form,
                "scene": {
                    field: getattr(scene, field)
                    for field in (
                        "line",
                        "shows",
                        "person_shown",
                        "place_id",
                        "saved_person_in_shot",
                    )
                },
            },
        )
        SceneAgentRun.objects.filter(pk=window.pk).update(
            starting_pictures=F("starting_pictures") + 1
        )
        if not producer_step and not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists():
            posted = messages.add(
                call.session,
                role=Message.Role.AGENT,
                ad=scene.job.number,
                carrying=[
                    messages.AttachedFile(
                        Attachment.Kind.PICTURE,
                        made.file,
                        scene.number,
                        work.version_label(made),
                    )
                ],
            )
            picture_progress.land(call, posted)
    return made


PORTRAIT_JOB = "the scene's saved person; keep their face and hair."
ROOM_JOB = "the scene's room, empty."


def _place_photos(
    drawn: str, shared: ProducedItem, talking: tuple[ProducedItem, ProducedItem] | None
) -> list[tuple[str, str]]:
    """Label the scene's place and identity references."""
    if talking is not None:
        portrait, room = talking
        return [(portrait.file, f": {PORTRAIT_JOB}"), (room.file, f": {ROOM_JOB}")]
    label = "saved person and room" if drawn == "person_in_room" else "room alone"
    return [(shared.file, f" shows the {label}.")]


def _note_missing_product_photos(scene: Scene, originals: dict[int, LibraryEntry]) -> None:
    """Record when all the product photos from the plan are unavailable."""
    planned = scene.job.product_photos
    if not planned:
        return
    excluded = set(scene_references.excluded_among(scene, planned))
    if any(number in originals and number not in excluded for number in planned):
        return
    notices.post_notice(
        scene.job,
        notices.NO_PRODUCT_PHOTO_TO_PICK,
        f"Scene {scene.number}'s starting picture was drawn without the plan's product "
        f"photos ({', '.join(str(number) for number in planned)}): the owner excluded "
        "them for this scene or the library no longer holds them.",
        Message.Level.PROBLEM,
    )


def _packaging_photo(
    scene: Scene, originals: dict[int, LibraryEntry], picks: list[Pick]
) -> LibraryEntry | None:
    """The talking scene's packaging photo, for a box state, when it isn't picked already. One
    the owner excluded or the library doesn't hold is left out, and a box state naming none
    draws an unseen box, each with a developer notice."""
    number = scene.packaging_photo
    if scene.kind != Scene.Kind.TALKING or scene.product_state not in BOX_STATES:
        return None
    if number is None:
        # The box rule is only told since Nov 9 2026, so a plan may name a box state with no
        # packaging photo: the box is drawn unseen.
        notices.post_notice(
            scene.job,
            notices.PACKAGING_PHOTO_NOT_SENT,
            f'Scene {scene.number} is "{scene.product_state}" but names no packaging photo, '
            "so its starting picture draws a box no photo shows.",
            Message.Level.PROBLEM,
        )
        return None
    if any(pick.item == number for pick in picks):
        return None
    why = (
        "the owner excluded it"
        if scene_references.excluded_among(scene, [number])
        else None
        if number in originals
        else "the library has no such picture"
    )
    if why is not None:
        notices.post_notice(
            scene.job,
            notices.PACKAGING_PHOTO_NOT_SENT,
            f"Scene {scene.number}'s packaging photo, picture {number}, was left out of its "
            f'starting picture ("{scene.product_state}"): {why}.',
            Message.Level.PROBLEM,
        )
        return None
    return originals[number]


def current_picture(call: ToolCall) -> ProducedItem | None:
    """The working picture: a draw, or a picture selected for filming after that draw."""
    assert call.agent_fix is not None
    picture = (
        call.agent_fix.step.scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
        .order_by("-created_at", "-pk")
        .first()
    )
    filmed = (
        call.agent_fix.tries.filter(picture__isnull=False)
        .select_related("picture")
        .order_by("-created_at", "-pk")
        .first()
    )
    if filmed is not None and (picture is None or filmed.created_at > picture.created_at):
        return filmed.picture
    return picture


def result(made: ProducedItem) -> ToolResult:
    assert made.scene_id is not None
    previous_id = (made.sent or {}).get("compared_with")
    previous = (
        ProducedItem.objects.filter(pk=previous_id, scene_id=made.scene_id).first()
        if previous_id
        else None
    )
    pictures = [Image(label=f"Starting picture {made.pk}", key=made.file)]
    comparison = ""
    dropped = (
        " The old end picture was dropped because the starting picture changed."
        if (made.sent or {}).get("end_picture_dropped")
        else ""
    )
    if previous is not None:
        pictures.insert(
            0, Image(label=f"Previous starting picture {previous.pk}", key=previous.file)
        )
        comparison = (
            f" Compared with starting picture {previous.pk}: {json.dumps(previous.ruling)}."
            " Say whether the change you wanted actually shows before choosing a picture"
            " to film, or draw again without filming."
        )
    return ToolResult(
        text=(
            f"Starting picture {made.pk}: {json.dumps(made.ruling)}{comparison}{dropped}"
            + lifecycle.picture_words(made)
        ),
        pictures=pictures,
    )


def swapped(scene: Scene, originals: list[LibraryEntry], original: LibraryEntry) -> LibraryEntry:
    """Crop to the product first (its true crop, else the redrawn cut-out when the side
    picker failed), swap any remaining stranger, then match the planned colour."""
    item = side_photos.for_a_pick(scene.job, original, scene=scene.number)
    item = face_swap.for_scene(scene, item)
    colour = cut_and_send.planned_colour(scene)
    ad = cut_and_send.ad_colour(scene.job)
    own = cut_and_send.in_their_own_colour(scene.job, originals)
    if not colour or item.colour in (colour, "none") or original.number in own:
        return item
    video = scene.piece.get("video") if scene.piece else None
    reference = cut_and_send.colour_reference(
        scene.job, originals, video, in_ad_colour=colour == ad
    )
    if reference is None:
        notices.post_notice(
            scene.job,
            notices.NO_COLOUR_REFERENCE,
            f"Scene {scene.number}: library item {original.number} could not be recoloured "
            "because no colour reference was available; its original colour was kept.",
            Message.Level.PROBLEM,
        )
        return item
    if reference in (original.number, item.number):
        return item
    return recolour(scene.job, item.number, colour, reference=reference, scene=scene.number).picture
