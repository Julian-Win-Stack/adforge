"""Fit, edit and preview a starting picture or make the scene's end frame."""

import math
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from pydantic import Field

from chat.models import Message
from gateway.gateway import charged_to
from gateway.models import ModelCall
from jobs import (
    as_the_product,
    customer_face,
    draw_around,
    frame_words,
    library,
    library_items,
    notices,
    on_screen_check,
    photo_polish,
    photo_quality,
    pose_fit,
    product_edges,
    real_photo,
    real_pictures,
    scene_references,
    step_lines,
    tiny_product,
)
from jobs.models import ProducedItem, Scene, SceneStep
from jobs.picture_rules import PACKAGING_FACT

from . import (
    one_agent_changes,
    one_agent_scenes,
    product_shots,
    reusable_media,
    shop_photo_detail,
    show_pictures,
    step_signals,
)
from .loop import Refused, ToolResult
from .models import ToolCall
from .on_screen_gate import note_failed_start, screened
from .producer_common import AdTool
from .scene_agent import lifecycle, make_end_picture, new_place_photo, product_flags
from .scene_agent.close_frame import (
    NO_CLOSE_FRAME_PREFIX,
    WHOLE_STARTING_PICTURE,
    ShowCloseFrame,
    close_frame_images,
)
from .scene_agent.draw_starting_picture import draw_starting_picture, result
from .scene_agent.paid_picture import recover_picture
from .scene_agent.photos import one_photo
from .scene_agent.silent import PhotoFit, PhotoFitRefused
from .scene_prompts import PictureEdit

CUT_OFF_PAINT = (
    "Nothing was drawn or charged. Library item {number} {why}, so it can't be {way}: "
    "beside an edge where the product leaves the picture the picture model would have to "
    "make the product up.{whole} Picture {number} can start the shot as it is: use_shop_photo "
    "with method crop."
)

AROUND_BLANK = (
    "Write in around what the picture becomes when widened: the rest of the person or thing "
    "it cuts off and the place around it. Nothing was charged."
)
CUSTOMER_FACE = (
    "Library picture {number} is a customer's and shows their face, so it can't be kept as it "
    "is. draw_around with person redraws the face as a cast member."
)
CUSTOMER_FACE_PERSON = (
    "Library picture {number} is a customer's and shows their face, which the ad can't use. "
    "Name in person the cast member whose face it gets: draw_around redraws it as them."
)
CUSTOMER_PHOTO_KEEP_REFUSAL = (
    "Library photo {photo} is a customer's photo: it can start a drawing, it can't be the shot "
    "and it can't be pasted. Nothing was charged. To show the product this way, draw the shot "
    "from it: draw_product_shots with photo_this_way {photo}."
)
AROUND_IGNORED = (
    "Code ignored {boxes} for scene {scene}: drawing around a real picture does not use them."
)
AROUND_BOXES = (
    "focus_x",
    "focus_y",
    "continues_above",
    "continues_below",
    "sharpen",
    "place_and_light",
    "real_product_in_scene",
    "match_scenes",
    "frame_shows_cm",
)

POSE_DOES_NOT_FIT = (
    "Not pasted, nothing was charged: library photo {number} shows the product posed in a way "
    "that can't sit in this scene without being turned or reshaped ({why}). Draw the shot from "
    "that same photo instead (draw_product_shots with photo_this_way {number}), or paste from "
    "a photo that shows the product posed as this scene needs it."
)

DRAW = SceneStep.Kind.DRAW_SCENE_PICTURE
END = SceneStep.Kind.END_SCENE_PICTURE
type _PasteEntries = dict[tuple[int, str], tuple[library.LibraryEntry, real_photo.Box | None]]


class _MeasureKeptPhoto(Exception):
    def __init__(self, scene: Scene, item: library.LibraryEntry) -> None:
        self.scene = scene
        self.item = item


@dataclass(frozen=True)
class _CheckOnScreen:
    scene: Scene
    item: library.LibraryEntry


@dataclass(frozen=True)
class _CheckPastePose:
    scene: Scene
    photo: str
    shot: str

    @property
    def key(self) -> tuple[int, str, str]:
        return self.scene.pk, self.photo, self.shot


class UseShopPhoto(AdTool, PhotoFit):
    __doc__ = (
        "Start the scene from a real picture. "
        f"{new_place_photo.FACT} {new_place_photo.IN_SCENE_FACT} A plain photo whose product "
        "reaches its top or bottom edge is cut to the tall frame instead. Any other photo is "
        "cropped around a focus, extended to the tall frame, or widened by drawing around the "
        "whole photo. Choose in method. A photo needs 400 real pixels across the frame, "
        "counted before any sharpening. A photo below that line can still be a reference "
        "for a drawn picture."
    )

    name = "use_shop_photo"
    scene: int
    library_item: int = Field(description="The number of a real picture in this ad.")
    owner_photo_quote: str | None = Field(
        default=None,
        description=(
            "For a photo under the detail line, quote the owner's full message asking to use "
            "this library photo as the shot. An earlier message still counts. The request names "
            "the photo number and, when there are several, the scene or ad number."
        ),
    )

    def photo(self, scene: Scene) -> library.LibraryEntry:
        original = next(
            (
                item
                for item in library_items.originals(scene.job)
                if item.number == self.library_item
            ),
            None,
        )
        if original is None:
            raise Refused(
                library_items.outside_ad_library(
                    scene.job, [self.library_item], shop_photos_only=True
                )
            )
        if reason := frame_words.rejected_reason(original):
            raise Refused(
                f"Library item {original.number} can't start the scene because {reason}. "
                "It can start a drawing instead."
            )
        if not library_items.is_original_shop_photo(original):
            raise Refused(
                f"Library item {self.library_item} is not an original shop photo for this ad. "
                "Choose a page photo, a page-video frame, or a photo supplied by the owner. "
                "Or draw a picture."
            )
        if scene_references.excluded_among(scene, [self.library_item]):
            raise Refused("Choose another shop photo because the owner excluded this one.")
        return original

    def run(self, call: ToolCall) -> str | ToolResult:
        measured = None
        poses: dict[tuple[int, str, str], str | None] = {}
        paste_entries: _PasteEntries = {}
        while True:
            try:
                with transaction.atomic():
                    answer = self._run(call, measured, poses, paste_entries)
            except _MeasureKeptPhoto as pending:
                # Give the shared finder a committed receipt before locking the fit again.
                checked = screened(pending.scene, pending.item)
                photo_polish.product_pixels(pending.scene.job, checked)
                measured = (pending.scene.pk, checked.file, checked.on_screen)
                continue
            if isinstance(answer, _CheckOnScreen):
                # Returned, not raised, to keep any receipts for preparing the crop. The verdict
                # is the library's, so the ad pays for it, not this call.
                with charged_to(None):
                    checked = screened(answer.scene, answer.item)
                if not checked.on_screen:
                    measured = (answer.scene.pk, checked.file, checked.on_screen)
                continue
            if isinstance(answer, _CheckPastePose):
                # Keep any receipts for preparing the crop, then ask with the ad unlocked.
                poses[answer.key] = pose_fit.ask(
                    answer.scene.job, answer.photo, answer.shot, scene=answer.scene.number
                )
                continue
            break
        if isinstance(answer, Refused):
            raise answer
        return answer

    def _run(
        self,
        call: ToolCall,
        measured: tuple[int, str, str] | None,
        poses: dict[tuple[int, str, str], str | None],
        paste_entries: _PasteEntries,
    ) -> str | ToolResult | Refused | _CheckOnScreen | _CheckPastePose:
        existing = call.scene_steps.filter(kind=DRAW).first()
        if existing is not None:
            if existing.status == SceneStep.Status.FINISHED and not existing.result:
                picture = result(existing.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE))
                return ToolResult(call.result or picture.text, picture.pictures)
            return (
                f"Started fitting scene {self.scene}'s shop photo. You'll see the fitted picture."
            )

        scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
        if scene.job.product.library.filter(
            number=self.library_item, source__came_from=library.CUSTOMER_PHOTO_SOURCE
        ).exists():
            line = CUSTOMER_PHOTO_KEEP_REFUSAL.format(photo=self.library_item)
            notices.post_notice(
                scene.job,
                notices.CUSTOMER_PHOTO_KEEP_REFUSED,
                line,
                Message.Level.INFO,
                scene=scene.number,
            )
            return Refused(line)
        original = library_photo = self.photo(scene)
        as_it_is = self.as_it_is(original)
        if as_it_is is not self:
            return as_it_is._run(call, measured, poses, paste_entries)
        customer = customer_face.must_replace(scene.job, original)
        if customer:
            reason = ""
            if self.method in ("crop", "extend"):
                reason = CUSTOMER_FACE.format(number=original.number)
            elif self.method == "draw_around":
                portrait = self.around_portrait(scene.job)
                if portrait is None or not customer_face.has_portrait_or_swap(
                    scene.job, original, portrait.file
                ):
                    reason = CUSTOMER_FACE_PERSON.format(number=original.number)
                    if (self.person or "").strip():
                        reason += " Choose a cast member with a saved portrait."
            if reason:
                refusal = PhotoFitRefused(scene, f"{reason} Nothing was charged.")
                refusal.record()
                return refusal
        laid = None
        source_crop: dict[str, str | real_photo.Box] | None = None
        painted: tuple[product_edges.Edge, ...] = ()
        if self.method == "draw_around":
            if not (self.around or "").strip():
                refusal = PhotoFitRefused(scene, AROUND_BLANK)
                refusal.record()
                return refusal
            painted = product_edges.EDGES
            changes = self._around_changes(scene, original, customer=customer)
        else:
            asked = self.real_product_in_scene
            if asked:
                # A worn or held photo is used as a cut around the product.
                entry_key = (scene.pk, original.file)
                if entry_key not in paste_entries:
                    paste_entries[entry_key] = new_place_photo.in_scene_entry(scene.job, original)
                original, crop = paste_entries[entry_key]
                if crop is not None and (
                    isinstance(library_photo.source, library.LookFrame)
                    or frame_words.is_photo(library_photo)
                ):
                    source_crop = {"file": library_photo.file, "box": crop}
                if not new_place_photo.is_new_place(original, scene, asked):
                    return Refused(new_place_photo.NOT_IN_SCENE.format(number=self.library_item))
            elif self.match_scenes:
                return Refused(new_place_photo.MATCH_WITHOUT_BOX)
            if asked and (
                why := new_place_photo.matched_refusal(scene.job, self.scene, self.match_scenes)
            ):
                return Refused(why)
            if new_place_photo.is_new_place(original, scene, asked):
                if not self.place(scene.product_setting):
                    return Refused(new_place_photo.NO_PLACE.format(number=self.library_item))
                mm = self.true_size(scene.job)
                if mm is not None and self.frame_shows_cm is None:
                    guidance = new_place_photo.FRAME_CM_BLANK.format(mm=mm)
                    if note := tiny_product.rough_note(scene.job):
                        guidance += f" {note}"
                    return Refused(guidance)
                laid = self.laid(original, scene.job)
                changes = [self.ignored_note(original), *(laid.changed if laid else ())]
            elif self.fit_used(original) is None:
                plain = new_place_photo.is_plain(original)
                why = (
                    "starts a shot with a person or a hand"
                    if plain
                    else "is not a plain photo (the product alone on a plain background)"
                )
                return Refused(
                    f"Library photo {self.library_item} {why}, so it needs crop or extend "
                    "in method."
                )
            else:
                if customer:
                    refusal = PhotoFitRefused(
                        scene,
                        CUSTOMER_FACE.format(number=original.number) + " Nothing was charged.",
                    )
                    refusal.record()
                    return refusal
                changes = [
                    self.as_it_is_note(original),
                    self.focus_note(),
                    self.fit_note(original),
                ]
                if self.fit_used(original) == "extend":
                    painted = real_photo.extension_edges(original.file)
        one_agent_scenes.require_idle_scene(scene)
        override = self._check_detail(call, scene, original, laid)
        if isinstance(override, Refused):
            return override
        if painted and (edge_refusal := self._cut_edge_refusal(scene, original, painted)):
            return edge_refusal
        kept = self.method == "draw_around" or not new_place_photo.is_new_place(
            original, scene, self.real_product_in_scene
        )
        polish_required = False
        # A picture shown as it is never goes in a new place, so its verdict comes first.
        if (
            not kept
            and not library_photo.on_screen
            and measured != (scene.pk, library_photo.file, library_photo.on_screen)
        ):
            return _CheckOnScreen(scene, library_photo)
        if kept:
            if library_photo.on_screen != on_screen_check.PASSES and measured != (
                scene.pk,
                library_photo.file,
                library_photo.on_screen,
            ):
                raise _MeasureKeptPhoto(scene, library_photo)
            pixels = photo_polish.too_few(scene.job, original)
            if pixels is not None and not shop_photo_detail.owner_asked_for_shot(
                call, scene, self.library_item, self.owner_photo_quote
            ):
                return self._polish_refusal(scene, original, pixels)
            polish_required = photo_polish.failed(original) and pixels is None
        elif self.real_product_in_scene and settings.POSE_FIT_BEFORE_PASTE:
            shot = f"{scene.shows.strip()} {self.place(scene.product_setting)}".strip()
            pending_pose = _CheckPastePose(scene, library_photo.file, shot)
            if pending_pose.key not in poses:
                return pending_pose
            if pose_reason := poses[pending_pose.key]:
                notices.post_notice(
                    scene.job,
                    notices.PASTE_POSE_DOES_NOT_FIT,
                    f"Scene {scene.number}, library photo {library_photo.number}: {pose_reason}",
                    Message.Level.INFO,
                    scene=scene.number,
                )
                return Refused(
                    POSE_DOES_NOT_FIT.format(
                        number=library_photo.number, why=pose_reason.rstrip(".")
                    )
                )
        try:
            # Roll back a failed fit without losing the notices from the measurement.
            with transaction.atomic():
                answer = self._start_fit(
                    call,
                    scene,
                    original,
                    override,
                    " ".join(filter(None, changes)),
                    laid,
                    source_crop=source_crop,
                    polish_required=polish_required,
                )
                note_failed_start(scene, library_photo, check_missing=not kept and measured is None)
                return answer
        except PhotoFitRefused as refusal:
            refusal.record()
            return refusal

    def _polish_refusal(self, scene: Scene, item: library.LibraryEntry, pixels: float) -> Refused:
        other = ""
        if measurement := photo_quality.measure_file(scene.job, item.file):
            x, y = self.focus()
            other = shop_photo_detail.alternative(scene, item, measurement, None, x, y)
        text = photo_polish.refusal(item, pixels, other)
        notices.post_notice(
            scene.job,
            notices.POLISH_TOO_FEW_PIXELS_REFUSED,
            f"Scene {scene.number}: {text}",
            Message.Level.INFO,
            scene=scene.number,
        )
        return Refused(text)

    def _cut_edge_refusal(
        self, scene: Scene, item: library.LibraryEntry, painted: tuple[product_edges.Edge, ...]
    ) -> Refused | None:
        mark = product_edges.mark(scene.job, item)
        if not mark.paints_cut_edge(painted):
            return None
        excluded = scene_references.excluded(scene) | {item.number}
        whole = [
            candidate.number
            for candidate in real_pictures.real_pictures(scene.job)
            if candidate.number not in excluded and product_edges.mark(scene.job, candidate).whole
        ]
        if whole:
            shows = "shows" if len(whole) == 1 else "show"
            alternatives = f" Library {'picture' if len(whole) == 1 else 'pictures'} "
            alternatives += f"{', '.join(map(str, whole))} {shows} the whole product."
        else:
            alternatives = " No other real picture shows the whole product."
        refusal = CUT_OFF_PAINT.format(
            number=item.number,
            why=mark.why().removeprefix("it "),
            way="drawn around" if self.method == "draw_around" else "extended",
            whole=alternatives,
        )
        notices.post_notice(
            scene.job,
            notices.CUT_OFF_PAINT_REFUSED,
            f"Scene {scene.number}: {refusal}",
            Message.Level.INFO,
            scene=scene.number,
        )
        return Refused(refusal)

    def _around_changes(
        self, scene: Scene, original: library.LibraryEntry, *, customer: bool
    ) -> list[str]:
        changes = []
        ignored = [
            name
            for name in AROUND_BOXES
            if name in self.model_fields_set and getattr(self, name) is not None
        ]
        if ignored:
            changes.append(AROUND_IGNORED.format(boxes=", ".join(ignored), scene=self.scene))
        person = (self.person or "").strip()
        if person and not customer:
            job = scene.job
            if as_the_product.has_face(job, original):
                changes.append(
                    f"Code ignored person: library photo {original.number} already shows "
                    "the shop's person, who stays as photographed."
                )
            elif self.around_portrait(job) is None:
                reason = (
                    f"Code ignored person: {person} needs a cast portrait before the picture "
                    "model can draw their face around the photo."
                )
                changes.append(reason)
                notices.post_notice(
                    job,
                    notices.DRAW_AROUND_PORTRAIT_UNAVAILABLE,
                    reason,
                    Message.Level.INFO,
                    scene=scene.number,
                )
        width = draw_around.width_share(self.photo_width)
        if self.photo_width is not None and width != self.photo_width:
            changes.append(f"Code clamped photo_width from {self.photo_width} to {width} percent.")
        return changes

    def _start_fit(
        self,
        call: ToolCall,
        scene: Scene,
        original: library.LibraryEntry,
        override: float | None,
        changes: str,
        laid: new_place_photo.Laying | None,
        *,
        source_crop: dict[str, str | real_photo.Box] | None = None,
        polish_required: bool = False,
    ) -> str | ToolResult:
        run, filing = one_agent_scenes.run_for_making(call, scene)
        if run is not None and run.starting_pictures >= run.starting_picture_limit:
            raise Refused(lifecycle.picture_tries_used_up(run, "starting"))
        method = self.fit_used(original)
        # Sharpening can take a minute, so a fit that sharpens runs in the background, as does
        # a new place, which is a paid picture.
        free = (
            self.method != "draw_around"
            and not polish_required
            and not settings.QUALITY_CHECKS
            and not new_place_photo.is_new_place(original, scene, self.real_product_in_scene)
            and not (method is not None and real_photo.needs_extension(original.file, method))
            and not frame_words.needs_erase(original, self.used_part(original))
            and not self.sharpens(scene.job, original)
        )
        step = one_agent_scenes.start_making_step(
            call,
            scene,
            DRAW,
            run=run,
            note=f"Fit library photo {self.library_item}.",
            enqueue=not free,
            filing=filing,
            picture_tool=self.name,
        )
        if override is not None:
            notices.post_notice(
                scene.job,
                notices.SHOP_PHOTO_DETAIL_OWNER_OVERRIDE,
                f"Scene {scene.number} used library photo {self.library_item} with "
                f"{int(override)} real pixels across at the owner's request.",
                Message.Level.INFO,
                scene=scene.number,
            )
        step.pictures_sent = [original.model_dump(mode="json")]
        if source_crop is not None:
            step.pictures_sent.append(source_crop)
        if polish_required:
            step.pictures_sent.append({photo_polish.ENABLED: True})
        step.save(update_fields=["pictures_sent"])
        suffix = f" {changes}" if changes else ""
        if free:
            made = fit_photo(step)
            step.status = SceneStep.Status.FINISHED
            step.finished_at = timezone.now()
            step.save(update_fields=["status", "finished_at"])
            # Posted only when filmed (#1970); the scene's card is told it is made.
            step_signals.say_made(step)
            picture = result(made)
            unseen = " " + show_pictures.unposted(made)
            answer = ToolResult(
                one_agent_scenes.with_before_film_fact(scene, picture.text + suffix + unseen),
                picture.pictures,
            )
            call.result, call.answer = answer.text, "made"
            call.pictures = [{"label": p.label, "key": p.key} for p in answer.pictures]
            call.save(update_fields=["result", "answer", "pictures"])
            return answer
        call.result = (
            f"Started fitting scene {self.scene}'s shop photo. You'll see the fitted picture."
            + suffix
        )
        call.answer = "made"
        call.save(update_fields=["result", "answer"])
        return call.result

    def _check_detail(
        self,
        call: ToolCall,
        scene: Scene,
        original: library.LibraryEntry,
        laid: new_place_photo.Laying | None,
    ) -> float | Refused | None:
        """Give an override's measured detail, a refusal, or None for an ordinary fit. A new
        place counts the photo's own pixels across the frame at the width it is laid at."""
        measurement = photo_quality.measure_file(scene.job, original.file)
        if measurement is None:
            return None
        floor = shop_photo_detail.MIN_REAL_PIXELS
        x, y = self.focus()
        method = self.fit_used(original)
        if self.method == "draw_around":
            detail = new_place_photo.own_detail(measurement)
        elif laid is not None:
            detail = laid.own_pixels(measurement)
        elif new_place_photo.is_new_place(original, scene, self.real_product_in_scene):
            # A photo that can't be opened: making it gives the reason.
            return None
        else:
            assert method is not None, "a photo that is not plain names its fit"
            detail = shop_photo_detail.real_pixels(measurement, method, x, y)
        if detail >= floor:
            return None
        if shop_photo_detail.owner_asked_for_shot(
            call, scene, self.library_item, self.owner_photo_quote
        ):
            return detail
        if self.method == "draw_around":
            reason = (
                f"Library photo {self.library_item} has {int(detail)} real pixels across. "
                f"Drawing around it needs {floor}. Nothing was charged. Choose another photo "
                "or use this one as a reference for a drawn picture."
            )
        elif laid is not None:
            asked = self.real_product_in_scene
            least = new_place_photo.LEAST_WIDTH_IN_SCENE if asked else new_place_photo.LEAST_WIDTH
            widest = new_place_photo.widest_keeping(measurement, floor, least)
            narrower = ""
            if widest is not None and not new_place_photo.reaches_sides(original, asked):
                narrower = (
                    f" Laid at {widest} percent of the frame's width or less in photo_width, it "
                    f"keeps {floor}."
                )
            share = round(laid.share * 100)
            tall = new_place_photo.cut_product_height(original, laid.share)
            if laid.frame_cm is not None:
                # Laid at its true size: frame_shows_cm sets the width, not photo_width.
                narrower = ""
                # From the share the size wants before it is capped at the full width, so the
                # framing named keeps the line; none past the widest framing there is.
                wider = (
                    math.ceil(laid.frame_cm * laid.wanted_share * 100 / widest)
                    if widest is not None
                    else None
                )
                if wider is not None and wider <= new_place_photo.MOST_FRAME_CM:
                    narrower = (
                        f" Code laid it at its true size for frame_shows_cm {laid.frame_cm:g}; "
                        f"with frame_shows_cm {wider} or more it keeps {floor}."
                    )
            elif tall is not None:
                kept = (
                    new_place_photo.cut_product_height(original, widest / 100)
                    if widest is not None
                    else None
                )
                narrower += (
                    " This worn or held photo is laid as a cut around the product: at "
                    f"{share} percent its main part is about {tall} px tall"
                    + (f"; at {widest} percent about {kept} px." if kept is not None else ".")
                )
            reason = (
                f"Library photo {self.library_item} would give {int(detail)} real pixels across "
                f"the frame at {round(laid.share * 100)} percent of its width. A starting "
                f"picture needs {floor}.{narrower} Or use this photo as a reference for a drawn "
                "picture." + shop_photo_detail.alternative(scene, original, measurement, None, x, y)
            )
        else:
            assert method is not None
            alternative = shop_photo_detail.alternative(scene, original, measurement, method, x, y)
            reason = (
                f"Library photo {self.library_item} would give {int(detail)} real pixels "
                f"across the frame with the {method} fit. A starting picture needs {floor}. "
                "This photo can still be a reference for a drawn picture." + alternative
            )
        notices.post_notice(
            scene.job,
            notices.SHOP_PHOTO_TOO_LITTLE_DETAIL,
            f"Scene {scene.number}, library photo {self.library_item}. {reason}",
            Message.Level.PROBLEM,
            scene=scene.number,
        )
        return Refused(reason)


def fit_photo(step: SceneStep) -> ProducedItem:
    call = step.tool_call
    run = call.scene_run
    assert run is not None
    old = step.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).first()
    if old is not None:
        return old
    tool = UseShopPhoto.model_validate(call.arguments)
    source = step.pictures_sent[0]
    original = library.LibraryEntry.model_validate(source)
    tool = tool.as_it_is(original)
    scene = step.scene
    if (
        tool.method != "draw_around"
        and customer_face.must_replace(scene.job, original)
        and (
            tool.method in ("crop", "extend")
            or not new_place_photo.is_new_place(original, scene, tool.real_product_in_scene)
        )
    ):
        refusal = PhotoFitRefused(
            scene, CUSTOMER_FACE.format(number=original.number) + " Nothing was charged."
        )
        refusal.record()
        raise refusal
    return tool.fit_photo(call, run, original, step=step)


class ChangeScenePicture(AdTool):
    scene: int
    picture: int | None = Field(
        default=None, description="Starting picture number. Null uses the latest."
    )
    change: str = Field(description=f"The one visible change to make. {PACKAGING_FACT}")
    keep: list[str] = Field(description="What stays as it is in the original picture.")

    def edit(self) -> PictureEdit:
        if not self.change.strip():
            raise Refused("Say what one thing to change in the picture.")
        return PictureEdit(change=self.change, keep=self.keep)

    def source(self, scene: Scene) -> ProducedItem:
        picture = one_agent_scenes.starting_picture(scene, self.picture)
        reusable_media.check_ancestry(scene, [picture.file])
        return picture


class EditScenePicture(ChangeScenePicture):
    """Edit a scene's starting picture in the background. Name one change and what stays."""

    name = "edit_scene_picture"

    def run(self, call: ToolCall) -> str:
        with transaction.atomic():
            if not call.scene_steps.filter(kind=DRAW).exists():
                self.edit()
                scene = one_agent_scenes.locked_scene(
                    call, self.scene, ad=self.ad, needs_clip=False
                )
                one_agent_changes.refuse_until_look_checked(scene)
                product_flags.refuse_another_drawing(
                    call, scene, product_flags.drawing_limit(scene)
                )
                picture = self.source(scene)
                one_agent_scenes.require_idle_scene(scene)
                run, filing = one_agent_scenes.run_for_making(call, scene)
                if run is not None and run.starting_pictures >= run.starting_picture_limit:
                    raise Refused(lifecycle.picture_tries_used_up(run, "starting"))
                one_agent_scenes.start_making_step(
                    call,
                    scene,
                    DRAW,
                    run=run,
                    note=self.change,
                    picture=picture,
                    filing=filing,
                    picture_tool=self.name,
                )
        return f"Started editing scene {self.scene}'s starting picture. You'll see the edit."


def edit_picture(step: SceneStep) -> ProducedItem:
    assert step.picture is not None
    old = step.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).first()
    if old is not None:
        return old
    reusable_media.check_ancestry(step.scene, [step.picture.file])
    recover_picture(step, "draw_scene_picture")
    tool = EditScenePicture.model_validate(step.tool_call.arguments)
    picks, _, changes = one_agent_scenes.DrawScenePicture(
        scene=tool.scene,
        real_size="",
        product_words=one_agent_scenes.NONE_IN_VIEW,
        description=tool.change,
    ).references(step.scene, include_product=one_photo(step.picture) is None)
    return draw_starting_picture(
        step.tool_call,
        tool.edit(),
        picks,
        editing=step.picture,
        step=step,
        # Of the drawing's changes only those about the product photos concern an edit.
        code_changes=tuple(
            change for change in changes if change.startswith(as_the_product.CHANGES)
        ),
    )


def starting_picture_work(step: SceneStep) -> ProducedItem:
    if step.tool_call.tool == UseShopPhoto.name:
        try:
            return fit_photo(step)
        except PhotoFitRefused as refusal:
            refusal.record()
            raise
    if step.tool_call.tool == EditScenePicture.name:
        return edit_picture(step)
    if step.tool_call.tool == one_agent_scenes.PRODUCT_SHOT_TOOL:
        return product_shots.draw_shot(step)
    return one_agent_scenes.draw(step)


class MakeSceneEndPicture(ChangeScenePicture):
    """Make the exact last frame of a scene in the background, using its starting picture."""

    name = "make_end_picture"

    def run(self, call: ToolCall) -> str:
        with transaction.atomic():
            if not call.scene_steps.filter(kind=END).exists():
                self.edit()
                scene = one_agent_scenes.locked_scene(
                    call, self.scene, ad=self.ad, needs_clip=False
                )
                one_agent_changes.refuse_until_look_checked(scene)
                picture = self.source(scene)
                one_agent_scenes.require_idle_scene(scene)
                run, filing = one_agent_scenes.run_for_making(call, scene)
                if run is not None and run.end_pictures >= run.end_picture_limit:
                    raise Refused(lifecycle.picture_tries_used_up(run, "end"))
                one_agent_scenes.start_making_step(
                    call, scene, END, run=run, note=self.change, picture=picture, filing=filing
                )
        return f"Started scene {self.scene}'s end picture. You'll see it beside the start."


def make_end(step: SceneStep) -> ProducedItem:
    call = step.tool_call
    assert call.scene_run is not None and step.picture is not None
    reusable_media.check_ancestry(step.scene, [step.picture.file])
    tool = MakeSceneEndPicture.model_validate(call.arguments)
    with step_lines.showing(step.scene.job, "making the end picture", scene_step=step):
        return make_end_picture.make_end_picture(
            call, tool.edit(), step.picture, call.scene_run, step=step
        )


def end_finished(step: SceneStep, made: ProducedItem | None) -> ToolResult:
    assert made is not None
    step_signals.say_made(step)
    answer = make_end_picture.result(made)
    return ToolResult(f"Scene {step.scene.number}. {answer.text}", answer.pictures)


class ShowSceneCloseFrame(ShowCloseFrame, AdTool):
    """Preview a crop of a scene's starting picture. Give film its number for a push in or
    pull back."""

    scene: int

    def run(self, call: ToolCall) -> ToolResult:
        x, y, closeness, changed = self.clamped()
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
            picture = one_agent_scenes.starting_picture(scene, self.picture)
            call.job = scene.job
            call.save(update_fields=["job"])
        # Out of the ad's lock: sharpening a small shop photo can take a minute.
        frame = close_frame_images(scene, picture, x, y, closeness, sharpen=self.sharpen)
        changed = f" {changed}" if changed else ""
        if not frame.has_close_frame:
            return ToolResult(f"{frame.advice}{changed}", frame.images)
        return ToolResult(
            f"Close frame {call.pk} previews the crop of picture {picture.pk}. "
            f"{frame.advice}{changed}",
            frame.images,
        )


def answered_no_close_frame(call: ToolCall, picture: ProducedItem) -> bool:
    """Whether the preview already answered that it cannot crop this starting picture."""
    label = WHOLE_STARTING_PICTURE.format(number=picture.pk)
    return call.session.tool_calls.filter(
        Q(pictures__0__label=label) | Q(pictures__0__label__startswith=f"{label} (chat picture "),
        job=picture.job,
        agent=call.agent,
        tool=ShowSceneCloseFrame.name,
        answer="made",
        finished_at__lte=call.created_at,
        result__startswith=NO_CLOSE_FRAME_PREFIX,
        pictures__0__key=picture.file,
    ).exists()


def previewed_frame(call: ToolCall, picture: ProducedItem, number: int) -> str:
    """Retrieve the exact crop the Producer saw, from this starting picture."""
    preview = call.session.tool_calls.filter(
        pk=number,
        job=picture.job,
        agent=call.agent,
        tool=ShowSceneCloseFrame.name,
        answer="made",
        finished_at__lte=call.created_at,
    ).first()
    if preview is not None and len(preview.pictures) == 2:
        whole, close = preview.pictures
        # By its key: its label may say its chat picture number after it (#1424).
        if whole["key"] == picture.file and (
            ModelCall.objects.filter(
                session=call.session,
                purpose="produce",
                outcome=ModelCall.Outcome.SUCCEEDED,
                created_at__lte=call.created_at,
                images__contains=[close],
            ).exists()
        ):
            return str(close["key"])
    raise Refused("Preview the close frame for this starting picture with show_close_frame first.")
