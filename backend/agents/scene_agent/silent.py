"""Make a product shot from a shop photo fitted to the tall frame or a drawn picture.

Film from one picture by default. Pinned zooms use a previewed crop as their other frame.
The usual scene try (film.py) makes, judges and settles the clip.
"""

from dataclasses import dataclass
from functools import partial

import PIL.Image
from pydantic import BaseModel, Field

from agents.loop import Refused
from agents.models import ToolCall
from chat import picture_progress
from chat.models import Message
from gateway.creatify_adapter import PORTRAIT_CLIP_WIDTH
from gateway.types import BlockedBySafetyFilter
from jobs import (
    cut_and_send,
    library,
    new_place,
    notices,
    real_photo,
    sharpen,
    step_lines,
)
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import ProducedItem, Scene, SceneAgentRun, SceneStep

from .draw_starting_picture import current_picture, keep_picture
from .paid_picture import mark_picture_request, recover_picture
from .photos import SelectedPhoto
from .picture_check import check

SHARPENED = (
    "Code sharpened this shop photo. Sharpening can make the product lose some of its details."
)
SHARPEN_CHOICE = (
    f"On (the default): when the photo holds fewer than {PORTRAIT_CLIP_WIDTH} of its own "
    "pixels across the frame, code sharpens it first. Sharpening can make the product lose "
    "some of its details. "
    "When the owner says the product lost detail, pick one way out and tell the owner which: "
    "use the photo unsharpened for that shot (this choice off: softer, every detail the real "
    "one); stay wider, so the photo's own pixels are enough; draw a new picture with "
    "draw_scene_picture, the shop photo as its reference; or ask the owner for a bigger photo "
    "of that view."
)


NEW_PLACE_FACT = (
    "A plain shop photo (the product alone on a plain background) shown as it is looks like a "
    "catalogue page. So for such a photo code keeps the real product exactly where the photo "
    "has it and the picture model draws the place and light you write around it; code then "
    "pastes the photo's own product pixels back. The product can only appear in the view the "
    "photo has."
)


@dataclass(frozen=True)
class FitPlan:
    """How code will fit the photo: the fit, the photo's own pixels across the frame, whether
    it sharpens first, and what code changed from the call. `new_place` with the share of the
    frame's width the photo takes and where its middle sits (percent of the frame's height)."""

    method: real_photo.FitChoice | None
    own_pixels: int
    sharpen: bool
    changed: str = ""
    new_place: bool = False
    share: float = 1.0
    centre_y: int = 50


class PhotoFitRefused(Refused):
    def __init__(self, scene: Scene, reason: str) -> None:
        super().__init__(reason)
        self.scene = scene

    def record(self) -> None:
        notices.post_notice(
            self.scene.job,
            notices.REAL_PHOTO_NOT_FITTED,
            f"Scene {self.scene.number}. {self}",
            Message.Level.PROBLEM,
            scene=self.scene.number,
        )


class PhotoFit(BaseModel):
    """How a shop photo is fitted and checked for a scene."""

    method: real_photo.FitChoice | None = Field(
        default=None,
        description="Choose crop if it preserves the product and everything the shot needs. "
        "Choose extend if they would be cut off and the background can continue cleanly. "
        "Extending draws more picture above and below the photo, so it suits a photo with "
        "background there; a photo the product fills, or whose product reaches its top or "
        "bottom edge, is cut, because extending it would draw more product.",
    )
    sharpen: bool = Field(default=True, description=SHARPEN_CHOICE)
    focus_x: int = Field(
        default=50, description="Crop centre as a percent (0-100) of the width from the left."
    )
    focus_y: int = Field(
        default=50, description="Crop centre as a percent (0-100) of the height from the top."
    )
    continues_above: str | None = Field(
        default=None, description="For extend, one short line on what continues above the photo."
    )
    continues_below: str | None = Field(
        default=None, description="For extend, one short line on what continues below the photo."
    )
    place_and_light: str | None = Field(
        default=None,
        description="For a plain shop photo: the place and light drawn around the real product, "
        "in your own words: the surface it sits on, what is around it, where the light comes "
        "from. Blank uses the plan's product_setting. " + NEW_PLACE_FACT,
    )
    photo_width: int | None = Field(
        default=None,
        description="For a plain shop photo: how much of the frame's width the photo takes, in "
        "percent (30-100, default 100). A photo whose product reaches its left or right edge "
        "always takes the full width.",
    )
    photo_middle: int | None = Field(
        default=None,
        description="For a plain shop photo: where the photo's middle sits, in percent of the "
        "frame's height from the top (default 50).",
    )

    def focus(self) -> tuple[int, int]:
        """The crop centre, moved inside 0-100."""
        return min(max(self.focus_x, 0), 100), min(max(self.focus_y, 0), 100)

    def focus_note(self) -> str:
        """What code changed in the crop centre (empty when nothing)."""
        x, y = self.focus()
        if (x, y) == (self.focus_x, self.focus_y):
            return ""
        return f"Code moved the crop centre to {x}%, {y}%."

    def fit_plan(self, original: library.LibraryEntry) -> FitPlan:
        """How code fits `original`. A plain photo whose product is clear of its top and
        bottom edges is always put in a new place. A product-alone photo whose product reaches
        the top or bottom edge is cut instead of extended, so no product is drawn."""
        if original.alone == "yes" and not real_photo.touches_top_or_bottom(original.file):
            return self._new_place_plan(original)
        method = self.method
        changed = ""
        if (
            method == "extend"
            and original.alone == "yes"
            and real_photo.touches_top_or_bottom(original.file)
        ):
            method = "crop"
            changed = (
                f"Code cut library photo {original.number} instead of extending it, because the "
                "product reaches its top or bottom edge and extending would draw more product."
            )
        x, y = self.focus()
        try:
            size = real_photo.opened(original.file).size
        except OSError, PIL.Image.DecompressionBombError:
            return FitPlan(method, 0, False, changed)
        own = real_photo.source_width(size, method, x, y)
        return FitPlan(method, own, self.sharpen and own < PORTRAIT_CLIP_WIDTH, changed)

    def _new_place_plan(self, original: library.LibraryEntry) -> FitPlan:
        notes = []
        ignored = [
            name
            for name, value in (
                ("method", self.method),
                ("focus_x", self.focus_x if self.focus_x != 50 else None),
                ("focus_y", self.focus_y if self.focus_y != 50 else None),
                ("continues_above", self.continues_above),
                ("continues_below", self.continues_below),
            )
            if value
        ]
        if ignored:
            notes.append(
                f"Code ignored {', '.join(ignored)}: library photo {original.number} is a plain "
                "photo, so code keeps the product where the photo has it and draws the place "
                "and light around it."
            )
        share = min(max(self.photo_width or 100, 30), 100) / 100
        try:
            if share < 1 and new_place.touches_sides(original.file):
                share = 1.0
                notes.append(
                    f"Code laid library photo {original.number} across the full width, because "
                    "the product reaches its left or right edge."
                )
            size = real_photo.opened(original.file).size
        except OSError, PIL.Image.DecompressionBombError:
            return FitPlan(None, 0, False, " ".join(notes), True, share)
        centre_y = min(max(self.photo_middle if self.photo_middle is not None else 50, 0), 100)
        placed = new_place.placement(size, share, centre_y)
        own = round(size[0] * FRAME_WIDTH / placed.width)
        sharpen_it = self.sharpen and size[0] < placed.width
        return FitPlan(None, own, sharpen_it, " ".join(notes), True, share, centre_y)

    def fit_photo(
        self,
        call: ToolCall,
        window: SceneAgentRun,
        original: library.LibraryEntry,
        *,
        step: SceneStep,
    ) -> ProducedItem:
        """Fit and check the selected photo, preserving its inputs and crop metadata."""
        scene = step.scene
        number = original.number
        above = " ".join((self.continues_above or "").split())
        below = " ".join((self.continues_below or "").split())
        x, y = self.focus()
        plan = self.fit_plan(original)
        code_changes: tuple[str, ...] = (plan.changed,) if plan.changed else ()
        photo_key = original.file
        if plan.sharpen:
            try:
                photo_key = sharpen.doubled(original.file)
            except sharpen.SharpeningFailed as error:
                notices.post_notice(
                    scene.job,
                    notices.CLOSE_FRAME_NOT_SHARPENED,
                    f"Scene {scene.number}: fitted library item {number} from its own pixels "
                    f"because the photo couldn't be sharpened ({error}).",
                    Message.Level.PROBLEM,
                    scene=scene.number,
                )
            else:
                code_changes += (SHARPENED,)
        if plan.new_place:
            return self._fit_new_place(call, window, original, step, plan, photo_key, code_changes)
        with step_lines.showing(
            scene.job,
            step_lines.MAKING_STARTING_PICTURE,
            scene_step=step,
            detail=call.why,
        ):
            drawn = recover_picture(step, "extend_real_photo")
            try:
                visible = not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
                fitted = real_photo.fit(
                    scene.job,
                    photo_key,
                    x,
                    y,
                    extended=str(drawn.output["file"]) if drawn and drawn.output else None,
                    method=plan.method,
                    continues_above=above,
                    continues_below=below,
                    before_extension=partial(mark_picture_request, step),
                    checkpoint_key=f"real-photo-step-{step.pk}.png",
                    on_drawing=(
                        lambda: picture_progress.start(
                            call, f"{FRAME_WIDTH}x{FRAME_HEIGHT}", step=step
                        )
                    )
                    if visible
                    else None,
                )
            except real_photo.PhotoNotFitted as error:
                reason = f"Library item {number} can't start the scene because {error}."
                raise PhotoFitRefused(scene, reason) from error
            except BlockedBySafetyFilter as error:
                notices.post_refused_by_the_filter(
                    scene.job, f"library item {number}", "its background wasn't extended"
                )
                raise Refused(
                    f"Library item {number}'s background couldn't be extended because the "
                    "picture service's safety filter refused it."
                ) from error
            except real_photo.PixelsNotPasted as error:
                notices.post_notice(
                    scene.job,
                    notices.PIXELS_NOT_PASTED_BACK,
                    f"Scene {scene.number}: library item {number}'s pixels couldn't be pasted back "
                    f"over its extended background ({error}).",
                    Message.Level.PROBLEM,
                    scene=scene.number,
                )
                raise Refused(
                    f"Library item {number}'s original pixels couldn't be pasted back "
                    f"because {error}."
                ) from error
        if fitted.unaligned:
            notices.post_notice(
                scene.job,
                notices.REAL_PHOTO_NOT_LINED_UP,
                f"Scene {scene.number}: library item {number}'s drawn background couldn't be "
                f"lined up under the photo along its {' and '.join(fitted.unaligned)} "
                f"{'edges' if len(fitted.unaligned) > 1 else 'edge'}, so a seam may show there.",
                Message.Level.PROBLEM,
                scene=scene.number,
            )
        photos = [
            SelectedPhoto(
                file=original.file,
                line="Image 1: the shop's own product photo",
                library_number=original.number,
                original_file=original.file,
            )
        ]
        colour = cut_and_send.planned_colour(scene)
        ruling = check(
            scene.job,
            fitted.file,
            photos,
            scene_step=step,
            colour=colour,
            starting=scene,
            making="starting picture",
        )
        return keep_picture(
            call,
            fitted.file,
            prompt=fitted.prompt,
            ruling=ruling,
            photos=photos,
            colour=colour,
            form={
                "real_photo": number,
                "how": fitted.how,
                "focus_x": x,
                "focus_y": y,
                "sharpened": SHARPENED in code_changes,
                **({"feather_rows": fitted.feather} if fitted.feather is not None else {}),
            },
            previous_picture=current_picture(call),
            window=window,
            step=step,
            code_changes=code_changes,
        )

    def _fit_new_place(
        self,
        call: ToolCall,
        window: SceneAgentRun,
        original: library.LibraryEntry,
        step: SceneStep,
        plan: FitPlan,
        photo_key: str,
        code_changes: tuple[str, ...],
    ) -> ProducedItem:
        """The real product in a drawn place and light (prototype #1500)."""
        scene = step.scene
        number = original.number
        place = " ".join((self.place_and_light or "").split()) or scene.product_setting
        with step_lines.showing(
            scene.job,
            step_lines.MAKING_STARTING_PICTURE,
            scene_step=step,
            detail=call.why,
        ):
            drawn = recover_picture(step, new_place.PURPOSE)
            visible = not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
            try:
                made = new_place.make(
                    scene.job,
                    photo_key,
                    place,
                    plan.share,
                    plan.centre_y,
                    drawn_before=str(drawn.output["file"]) if drawn and drawn.output else None,
                    before_drawing=partial(mark_picture_request, step),
                    on_drawing=(
                        lambda: picture_progress.start(
                            call, f"{FRAME_WIDTH}x{FRAME_HEIGHT}", step=step
                        )
                    )
                    if visible
                    else None,
                    checkpoint_key=f"real-photo-step-{step.pk}.png",
                )
            except BlockedBySafetyFilter as error:
                notices.post_refused_by_the_filter(
                    scene.job, f"library item {number}", "its new place wasn't drawn"
                )
                raise Refused(
                    f"Library item {number}'s new place couldn't be drawn because the picture "
                    "service's safety filter refused it."
                ) from error
            except (OSError, PIL.Image.DecompressionBombError, real_photo.PixelsNotPasted) as error:
                raise PhotoFitRefused(
                    scene, f"Library item {number} can't start the scene because {error}."
                ) from error
        if not made.lined_up:
            notices.post_notice(
                scene.job,
                notices.NEW_PLACE_NOT_LINED_UP,
                f"Scene {scene.number}: the picture model's copy of library item {number} "
                f"couldn't be lined up ({made.note}), so its drawing was kept as it is.",
                Message.Level.PROBLEM,
                scene=scene.number,
            )
            code_changes += (
                f"The product in this picture is the picture model's copy of library photo "
                f"{number}, not the photo's own pixels: code couldn't line the two up.",
            )
        photos = [
            SelectedPhoto(
                file=original.file,
                line="Image 1: the shop's own product photo",
                library_number=original.number,
                original_file=original.file,
            )
        ]
        colour = cut_and_send.planned_colour(scene)
        ruling = check(
            scene.job,
            made.file,
            photos,
            scene_step=step,
            colour=colour,
            starting=scene,
            making="starting picture",
        )
        placed = made.placed
        return keep_picture(
            call,
            made.file,
            prompt=made.prompt,
            ruling=ruling,
            photos=photos,
            colour=colour,
            form={
                "real_photo": number,
                "how": "new_place",
                "place_and_light": place,
                "placed": [placed.left, placed.top, placed.width, placed.height],
                "photo_own_width": plan.own_pixels * placed.width // FRAME_WIDTH,
                "own_pixels": plan.own_pixels,
                "lined_up": made.lined_up,
                "shift": [round(made.shift_x, 1), round(made.shift_y, 1)],
                "scale": round(made.scale, 3),
                "line_up_error": None if made.error is None else round(made.error, 2),
                "line_up_points": made.points,
                "sharpened": SHARPENED in code_changes,
            },
            previous_picture=current_picture(call),
            window=window,
            step=step,
            code_changes=code_changes,
        )
