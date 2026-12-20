"""Draw from explicit picks, then check against the picture's inherited evidence."""

from dataclasses import asdict
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import F, Max
from pydantic import BaseModel, Field

from agents import hard_list
from agents.loop import Refused, ToolResult
from agents.models import ToolCall
from agents.scene_prompts import PRODUCT_DESIGN_LINE, PictureEdit, edit_prompt
from chat import picture_progress
from chat.models import Message
from gateway.catalog import DRAW_SIZE
from gateway.gateway import EDIT_SIZE, draw_picture, edit_picture
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, Image
from jobs import (
    as_the_product,
    cut_and_send,
    drawn_size,
    face_swap,
    library_items,
    notices,
    on_screen_check,
    product_guides,
    product_look,
    scene_references,
    side_photos,
    step_lines,
)
from jobs.library import LibraryEntry
from jobs.models import ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.plan_form import CLOSE_VIEW_FACT
from jobs.recolour import recolour
from jobs.scene_details import BOX_STATES
from jobs.scene_look import with_ad_look
from jobs.scene_paths import can_redraw_shop_model

from . import (
    lifecycle,
    page_views,
    product_logo,
    product_redraw,
    small_in_frame,
    zoom_after_draw,
)
from .photos import REPLACEMENT_PHOTO, SelectedPhoto, edit_photos, evidence_photos, one_photo
from .picture_check import check, told

SHOP_MODEL_FALLBACK = "shop_model_fallback"
SHOP_MODEL_REDRAW = "shop_model_redraw"
DRAW_PURPOSE = "draw_scene_picture"
# A model fact (spec #1688 part 18), told wherever the Producer is about to draw the product:
# draw_scene_picture's description, a starting picture failed on the product, and the owner's
# product fix (agents.look_check). Told, never forced (Julian, Dec 14 2026).
BARE_FIRST_FACT = (
    "The picture model copies the product from the photo it is given and mixes photos when "
    "given several. draw_product_shots draws each product shot from ONE real shop photo that "
    "shows the side the shot sees, so the product keeps that photo's look. draw_scene_picture "
    "draws the whole picture in one step from several photos and words."
)
DRAW_NEXT_FACT = f"If you draw this scene's product next: {BARE_FIRST_FACT}"
# The calls a starting picture can come from (agents.one_agent_scenes, agents.one_agent_pictures).
_SHOT_TOOL = "draw_product_shot"
_EDIT_TOOL = "edit_scene_picture"
_SHOP_PHOTO_TOOL = "use_shop_photo"
SHOP_MODEL_PROMPT = (
    "Keep the shop model's clothes, setting and product, with the face out of frame where possible."
)
KEY_MOMENT_FACE_LINE = (
    "Keep {person}'s face in frame, in focus and easy to read, with the product in the same frame."
)
_SHOP_MODEL_REFUSAL = "Draw the same shot with a hand or a faceless person"


class Pick(BaseModel):
    item: int = Field(description="A library photo number you have looked at.")
    take: str = Field(description="One line on what to take from this photo.")
    whole_shop_model: bool = Field(
        default=False,
        description="True only when redrawing the shop model from the original shop photo "
        "named in this drawn using shot, to keep the person, clothes, setting and product.",
    )
    # Set by code, never by the Producer: a real photo sent as the product, in the form
    # jobs.as_the_product gives (#1556).
    as_product: bool = False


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
        tool__in=(
            "draw_scene_picture",
            "edit_scene_picture",
            "draw_starting_picture",
            "edit_starting_picture",
        ),
        created_at__gte=window.created_at,
        answer="cant",
        result__contains=_SHOP_MODEL_REFUSAL,
    )
    direct = lifecycle._calls(window.agent_fix).filter(
        scene_run=window,
        tool=DRAW_PURPOSE,
        model_calls__purpose=DRAW_PURPOSE,
        model_calls__error__startswith=f"{BlockedBySafetyFilter.__name__}:",
    )
    if except_call is not None:
        direct = direct.exclude(pk=except_call.pk)
    legacy = calls.exclude(pk__in=direct.values("pk"))
    prior_refusals = {
        number
        for arguments in legacy.values_list("arguments", flat=True)
        for pick in arguments.get("picks", [])
        if pick.get("whole_shop_model")
        and isinstance(number := pick.get("library_item", pick.get("item")), int)
    }
    for arguments, handoff in direct.values_list("arguments", "model_calls__handoff"):
        # Older receipts lacked the IDs of the references actually sent.
        sent = handoff.get("details", {}).get("whole_shop_model_numbers")
        if sent is None:
            sent = [
                pick["library_item"]
                for pick in arguments.get("picks", [])
                if pick.get("whole_shop_model")
            ]
        prior_refusals.update(sent)
    return prior_refusals


def draw_starting_picture(
    call: ToolCall,
    form: PictureEdit | ProsePicture,
    picks: list[Pick],
    *,
    editing: ProducedItem | None = None,
    step: SceneStep,
    earlier: tuple[tuple[ProducedItem, str], ...] = (),
    code_changes: tuple[str, ...] = (),
    replacement: SelectedPhoto | None = None,
) -> ProducedItem:
    """Draw or edit a starting picture using this Producer step's saved inputs."""
    window = call.scene_run
    assert window is not None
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
    shot = one_photo(editing) if editing is not None else None
    originals = {item.number: item for item in library_items.originals(scene.job)}
    photos = [replacement] if replacement is not None else []
    pick_limit = page_views.MOST_PICTURES
    used = int(editing is not None) + len(photos) + len(picks) + len(earlier)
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
    cleared = sorted(
        {
            pick.item
            for pick in picks
            if pick.whole_shop_model
            and (
                not redraw_allowed
                or not library_items.is_original_shop_photo(originals[pick.item])
                or originals[pick.item].alone == "yes"
            )
        }
    )
    if cleared:
        picks = [
            pick.model_copy(update={"whole_shop_model": False}) if pick.item in cleared else pick
            for pick in picks
        ]
        code_changes += (
            f"Code cleared whole_shop_model for library photo {', '.join(map(str, cleared))}: "
            "only an original shop photo of a person, in a scene without the ad's saved "
            "person, can carry it.",
        )
    shop_models = [originals[pick.item] for pick in picks if pick.whole_shop_model]
    if editing is None and replacement is None:
        _note_missing_product_photos(scene, originals)
    packaging = _packaging_photo(scene, originals, picks) if replacement is None else None
    packaging_left_out = ""
    if packaging is not None and used >= pick_limit:
        packaging_left_out = (
            f"Code left out packaging photo {packaging.number}: the picture model's "
            f"{pick_limit} references were full. Drop one pick and draw again to send it."
        )
        packaging = None
    for number, pick in enumerate(picks, 1 + int(editing is not None) + len(photos)):
        original = originals[pick.item]
        item = (
            original
            if pick.whole_shop_model
            else as_the_product.sent_as(scene.job, original)
            if pick.as_product
            else swapped(scene, list(originals.values()), original)
        )
        photos.append(
            SelectedPhoto(
                file=item.file,
                line=f"Image {number}: {pick.take.strip()}",
                library_number=original.number,
                original_file=original.file,
                whole_shop_model=pick.whole_shop_model,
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
    fallback = (
        sorted(refused_models)
        if not shop_models and (editing is None or inherited_refusals)
        else []
    )
    evidence = photos
    if editing is not None:
        evidence = evidence_photos(editing, adding=photos)
        if any(photo.library_number in refused_models for photo in evidence):
            raise Refused("Draw a fresh starting picture without the refused shop model photo.")
        photos = edit_photos(
            editing,
            evidence,
            adding=photos,
            making="edited picture",
            shot=shot,
            carried=frozenset(picture.pk for picture, _ in earlier) if shot else frozenset(),
        )
    # Code adds every page view the picks leave out, to the image model and the check alike.
    first = len(photos) + (2 if editing else 1)
    views = (
        page_views.added(
            scene,
            (photo.library_number for photo in evidence),
            room=page_views.MOST_PICTURES - (first - 1) - len(earlier),
            first=first,
            making="edited picture" if editing else "starting picture",
            refused_models=refused_models,
        )
        if shot is None and replacement is None
        else []
    )
    product_photos = [*photos, *views]
    photos = product_photos.copy()
    if replacement is not None:
        evidence = [replacement]
    elif shot is not None:
        evidence = [shot.source]
    else:
        evidence = photos.copy() if editing is None else [*evidence, *views]
    for picture, take in earlier:
        photos.append(
            SelectedPhoto(
                file=picture.file,
                line=f"Image {len(photos) + (2 if shot else 1)}: {take}",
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
        if drawing_calls.filter(error__startswith=f"{BlockedBySafetyFilter.__name__}:").exists():
            raise BlockedBySafetyFilter("the earlier draw was refused")
        if previous and previous.output:
            key = str(previous.output["file"])
            prompt = str(previous.handoff["prompt"])
            logo_record = previous.handoff.get("details", {}).get("logo")
        else:
            setting = (
                "Draw the same action with a hand or a faceless person, without the shop model."
                if fallback
                else SHOP_MODEL_PROMPT
                if shop_models
                else ""
            )
            is_key_moment = scene.pk == scene.job.key_moment_id
            action = (
                f"This scene holds the moment the feeling lands: {scene.job.key_moment_action}"
                if is_key_moment and scene.job.key_moment_action
                else ""
            )
            face = (
                KEY_MOMENT_FACE_LINE.format(person=scene.job.key_moment_face)
                if is_key_moment and scene.job.key_moment_face
                else ""
            )
            # Code adds the product's look line, written once from its real photos, to a
            # picture that draws the product (ADR 0030); a drawing waits for it.
            look = product_look.line_for_drawing(
                scene.job, ((photo.library_number, photo.page_view) for photo in evidence)
            )
            prompt = (
                edit_prompt(form, jobs, look)
                if isinstance(form, PictureEdit)
                else "\n".join(
                    part
                    for part in [
                        *jobs,
                        form.description,
                        look,
                        action,
                        face,
                        setting,
                        PRODUCT_DESIGN_LINE,
                    ]
                    if part
                )
            )
            keys = ([editing.file] if editing else []) + [p.file for p in photos]
            with step_lines.showing(
                scene.job,
                step_lines.MAKING_STARTING_PICTURE,
                scene_step=step,
            ):
                if shot is None:
                    logo = product_logo.describe(
                        call,
                        scene,
                        prompt,
                        product_photos,
                        first=2 if editing else 1,
                        picture_count=len(keys),
                    )
                    prompt = logo.add_to(prompt, keys)
                    # A tiny product's enlarged real main part goes last, for its shape (#1625).
                    guides = product_guides.for_drawing(
                        scene.job, (photo.library_number for photo in product_photos), len(keys)
                    )
                    prompt = "\n".join([prompt, *product_guides.lines(guides, len(keys) + 1)])
                    keys.extend(guide.file for guide in guides)
                    logo_record = logo.model_dump(exclude_none=True, exclude_defaults=True)
                else:
                    logo_record = None
                prompt = with_ad_look(scene.job, prompt)
                if not SceneStep.objects.filter(
                    pk=step.pk, status=SceneStep.Status.RUNNING, taken_at=step.taken_at, prompt=""
                ).update(prompt=prompt):
                    # The provider returns the picture synchronously. With no saved receipt,
                    # submitting the same request after a crash could bill it twice.
                    raise DrawRequestInterrupted
                if not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists():
                    size = EDIT_SIZE if keys else DRAW_SIZE
                    picture_progress.start(call, size, step=step)
                if not keys:
                    key = draw_picture(job=scene.job, purpose=DRAW_PURPOSE, prompt=prompt)
                else:
                    key = edit_picture(
                        job=scene.job,
                        purpose=DRAW_PURPOSE,
                        prompt=prompt,
                        pictures=keys,
                        details={
                            "logo": logo_record,
                            "whole_shop_model_numbers": [photo.number for photo in shop_models],
                        },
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
                "Leave out the shop model photo. Pictures made from that photo can't be "
                "edited either; draw a fresh one."
            )
        raise Refused(refusal) from None

    # PROTOTYPE #1938: an edit redraws the whole picture, the product too; a small product of a
    # one-photo shot is redrawn from that photo again, as right after the draw.
    zoom_record = None
    if (
        settings.ZOOM_SMALL_AFTER_EDIT
        and editing is not None
        and shot is not None
        and replacement is None
        and editing.kind == ProducedItem.Kind.STARTING_PICTURE
    ):
        from . import real_product_again as _real

        if not _real.holds_real(editing):
            zoomed = zoom_after_draw.redraw(scene.job, key, shot.source.file, scene=scene.number)
            key = zoomed.file
            zoom_record = zoomed.record

    def checked(picture: str) -> dict[str, Any]:
        return check(
            scene.job,
            picture,
            evidence,
            scene_step=step,
            colour=colour,
            starting=scene,
            making="edited picture" if editing else "starting picture",
            drawn=True,
        )

    kept_form = asdict(form) if isinstance(form, PictureEdit) else form.model_dump()
    if replacement is not None:
        kept_form = {**kept_form, "start_from": replacement.library_number, REPLACEMENT_PHOTO: True}
    if zoom_record is not None:
        kept_form = {**kept_form, "small_zoom": zoom_record}
    # Imported here: real_product_again imports new_place_photo, which imports this module.
    from . import real_product_again

    # An edit of a picture holding the shop's real product gets it pasted again; the model's
    # product redraw never runs on real pixels (spec #1640 part 8.3).
    pasted = (
        real_product_again.paste_into(editing, key, "edited-real.png")
        if editing is not None and real_product_again.holds_real(editing)
        else None
    )
    if isinstance(pasted, real_product_again.Pasted):
        assert editing is not None
        redrawn = product_redraw.Redrawn(
            pasted.file,
            {
                **checked(pasted.file),
                **real_product_again.measured(pasted.record),
            },
        )
        kept_form = {**kept_form, **real_product_again.carried(editing, pasted.record)}
        told = real_product_again.told(editing, pasted.record)
    else:
        redrawn = product_redraw.on_product_flag(
            scene.job,
            key,
            checked(key),
            recheck=checked,
            colour=colour or "",
            scene=scene.number,
            source=shot.source if shot else None,
        )
        told = (real_product_again.EDIT_COPY.format(why=pasted),) if pasted else ()
        told += (redrawn.line,) if redrawn.line else ()
    # A fresh drawing next to a person is brought to the product's true size (spec #1640
    # part 5.8); an edit keeps the size of the picture it edits.
    sized = drawn_size.size_drawn(scene.job, redrawn.file) if editing is None else None
    if sized is not None:
        kept_form = {**kept_form, "body_size": sized.record}
        told += (sized.line,) if sized.line else ()
    return keep_picture(
        call,
        sized.file if sized is not None else redrawn.file,
        prompt=prompt,
        window=window,
        ruling=redrawn.ruling,
        photos=photos,
        colour=colour,
        form=kept_form,
        step=step,
        previous_picture=previous_picture,
        editing=editing,
        logo_record=logo_record,
        shop_model_fallback=fallback,
        shop_model_redraw=bool(
            shop_models or (editing and (editing.sent or {}).get(SHOP_MODEL_REDRAW))
        ),
        code_changes=code_changes + told,
        packaging_left_out=packaging_left_out,
        product_redraw=redrawn.record,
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
    window: SceneAgentRun,
    step: SceneStep,
    editing: ProducedItem | None = None,
    logo_record: dict[str, Any] | None = None,
    shop_model_fallback: list[int] | None = None,
    shop_model_redraw: bool = False,
    code_changes: tuple[str, ...] = (),
    packaging_left_out: str = "",
    shop_person_kept: str = "",
    product_redraw: dict[str, Any] | None = None,
) -> ProducedItem:
    """Keep this run's next starting picture and the evidence it was made from, and the
    record of its product redraw (agents/scene_agent/product_redraw.py) when one was tried."""
    scene = step.scene
    description = step.note
    with transaction.atomic():
        if (
            not SceneStep.objects.select_for_update()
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
        if packaging_left_out:
            notices.post_notice(
                scene.job,
                notices.PACKAGING_PHOTO_NOT_SENT,
                packaging_left_out,
                Message.Level.PROBLEM,
                scene=scene.number,
            )
            code_changes += (packaging_left_out,)
        if shop_person_kept:
            notices.post_notice(
                scene.job,
                notices.SHOP_PERSON_KEPT,
                shop_person_kept,
                Message.Level.INFO,
                scene=scene.number,
            )
            code_changes += (shop_person_kept,)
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
                **({"code_changes": list(code_changes)} if code_changes else {}),
                **({"product_redraw": product_redraw} if product_redraw else {}),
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
    return made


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


def unused_starts(made: ProducedItem) -> str:
    scene = made.scene
    assert scene is not None
    kind = ProducedItem.Kind.STARTING_PICTURE
    failures = scene.produced.filter(kind=kind, version__lt=made.version).count()
    if (made.ruling or {}).get("status") == "failed":
        failures += 1
    if failures < 2:
        return ""

    others = scene.job.scenes.exclude(pk=scene.pk)
    claimed = set(others.values_list("start_photo", flat=True))
    latest_starts = list(
        scene.job.produced.filter(kind=kind, scene__in=others)
        .order_by("scene_id", "-version")
        .distinct("scene_id")
        .values_list("scene__number", "sent__form__real_photo")
    )
    claimed.update(photo for _, photo in latest_starts if isinstance(photo, int))
    lines = [
        f"- {library_items.library_line(item)}"
        for item in library_items.originals(scene.job)
        if library_items.is_original_shop_photo(item)
        and item.on_screen != on_screen_check.FAILS
        and item.number not in claimed
    ]

    answer = f"\nThis scene's starting picture has now failed {failures} times."
    if latest_starts:
        numbers = ", ".join(str(number) for number in sorted(n for n, _ in latest_starts))
        answer += (
            f" Starting pictures of scenes {numbers} are already those scenes' own; "
            "filmed again here, two scenes would look the same."
        )
    answer += f" {CLOSE_VIEW_FACT}"
    if not lines:
        return answer + " Every shop photo is already some scene's start."
    return (
        answer + " Shop photos no scene of this ad starts from yet "
        "(use_shop_photo, or the end of a pinned push-in with show_close_frame):\n"
        + "\n".join(lines)
    )


# How the facts on which product a picture holds begin (new_place_photo): such a fact leads the
# picture's answer.
WHICH_PRODUCT = "The product in this picture is "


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
            f" Compared with starting picture {previous.pk}: {told(previous.ruling)}."
            " Say whether the change you wanted actually shows before choosing a picture"
            " to film, or draw again without filming."
        )
    code_changes = list((made.sent or {}).get("code_changes", ()))
    # Which product the picture holds (the shop photo's own pixels or the picture model's copy,
    # new_place_photo) is the first thing the Producer reads.
    first = " ".join(each for each in code_changes if each.startswith(WHICH_PRODUCT))
    changes = " ".join(each for each in code_changes if not each.startswith(WHICH_PRODUCT))
    return ToolResult(
        text=(
            (f"{first} " if first else "")
            + f"Starting picture {made.pk}: {told(made.ruling)}{comparison}{dropped}"
            + small_in_frame.line(made.job, made.ruling)
            + lifecycle.picture_words(made)
            + (f" {changes}" if changes else "")
            + unused_starts(made)
            + (f" {DRAW_NEXT_FACT}" if failed_on_the_product(made) else "")
        ),
        pictures=pictures,
    )


def failed_on_the_product(made: ProducedItem) -> bool:
    """Whether a starting picture's check failed it on the product in a way a drawing bare
    first helps (spec #1688 part 18.3): a real product laid in a scene that failed question 1
    or 2, or an ordinary paste or one-step drawing or edit that failed question 1. Never for
    a product shot or an edit of one, which was drawn bare first already."""
    # Imported here: new_place_photo imports this module.
    from . import new_place_photo

    answers = (made.ruling or {}).get("answers")
    if not isinstance(answers, dict):
        return False

    def failed(question: str) -> bool:
        answer = answers.get(question)
        return isinstance(answer, dict) and answer.get("passes") is False

    picture, edited = made, False
    while picture.step is not None:
        call = picture.step.tool_call
        if call.tool == _EDIT_TOOL and picture.step.picture is not None:
            picture, edited = picture.step.picture, True
            continue
        if call.tool == _SHOT_TOOL:
            return False
        if edited or call.tool == DRAW_PURPOSE:
            return failed("product_same")
        if call.tool == _SHOP_PHOTO_TOOL:
            if call.arguments.get("real_product_in_scene"):
                return failed("product_same") or failed("physics")
            return failed("product_same") and new_place_photo.holds_paste(picture)
        return False
    return edited and failed("product_same")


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
