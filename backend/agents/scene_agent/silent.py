"""Make a product shot from a shop photo fitted to the tall frame or a drawn picture.

Film from one picture by default. Pinned zooms use a previewed crop as their other frame.
The usual scene try (film.py) makes, judges and settles the clip.
"""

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
    notices,
    photo_quality,
    real_photo,
    sharpen,
    step_lines,
)
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import Job, ProducedItem, Scene, SceneAgentRun, SceneStep

from .draw_starting_picture import current_picture, keep_picture
from .paid_picture import mark_picture_request, recover_picture
from .photos import SelectedPhoto
from .picture_check import check

LOSES_DETAIL = "Sharpening can make the product lose some of its details."
SHARPENED = f"Code sharpened this shop photo. {LOSES_DETAIL}"
SHARPEN_CHOICE = (
    f"On (the default): a shop photo that holds fewer than {PORTRAIT_CLIP_WIDTH} of its own "
    f"pixels across the frame is sharpened first, and the answer says so. {LOSES_DETAIL} "
    "When the owner says the product lost detail, pick "
    "one way out and tell the owner which: use the photo unsharpened for that shot (this "
    "choice off: softer, but every detail is the real one); stay wider, so the photo's own "
    "pixels are enough; draw a new picture with draw_scene_picture, the shop photo as its "
    "reference; or ask the owner for a bigger photo of that view."
)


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
        "Choose extend if they would be cut off and the background can continue cleanly.",
    )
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
    sharpen: bool = Field(default=True, description=SHARPEN_CHOICE)

    def focus(self) -> tuple[int, int]:
        """The crop centre, moved inside 0-100."""
        return min(max(self.focus_x, 0), 100), min(max(self.focus_y, 0), 100)

    def focus_note(self) -> str:
        """What code changed in the crop centre (empty when nothing)."""
        x, y = self.focus()
        if (x, y) == (self.focus_x, self.focus_y):
            return ""
        return f"Code moved the crop centre to {x}%, {y}%."

    def fit_used(self, original: library.LibraryEntry) -> real_photo.FitChoice | None:
        """The fit code really makes: a plain photo whose product reaches its top or bottom
        edge is cut instead of extended, because extending would draw more product."""
        if real_photo.cut_instead_of_extended(original.file, original.alone, self.method):
            return "crop"
        return self.method

    def fit_note(self, original: library.LibraryEntry) -> str:
        """What code changed in the fit (empty when nothing)."""
        if self.fit_used(original) == self.method:
            return ""
        return (
            f"Code cut library photo {original.number} instead of extending it, because the "
            "product reaches its top or bottom edge and extending would draw more product."
        )

    def sharpens(self, job: Job, original: library.LibraryEntry) -> bool:
        """Whether the fit is made from the photo's sharpened copy: the box is on and the
        fitted frame holds fewer of the photo's own pixels across than the clip is wide,
        counted as the detail check counts them (an enlarged photo holds fewer than its size).
        A photo too big for the sharpening model to take quickly is fitted as it is."""
        if not self.sharpen:
            return False
        try:
            width, height = real_photo.opened(original.file).size
        except OSError, PIL.Image.DecompressionBombError:
            # Let fit give the reason for a photo it cannot open.
            return False
        if width * height > sharpen.MOST_PIXELS:
            return False
        measurement = photo_quality.measure_file(job, original.file)
        if measurement is None:
            return False
        x, y = self.focus()
        own = real_photo.source_width(
            (measurement.measured_width, measurement.measured_height), self.fit_used(original), x, y
        )
        return own / measurement.enlargement < PORTRAIT_CLIP_WIDTH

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
        method = self.fit_used(original)
        photo, sharpened = original.file, False
        with step_lines.showing(
            scene.job,
            step_lines.MAKING_STARTING_PICTURE,
            scene_step=step,
            detail=call.why,
        ):
            if self.sharpens(scene.job, original):
                try:
                    photo, sharpened = sharpen.doubled(original.file), True
                except sharpen.SharpeningFailed as error:
                    notices.post_notice(
                        scene.job,
                        notices.CLOSE_FRAME_NOT_SHARPENED,
                        f"Scene {scene.number}: fitted library item {number} from its own "
                        f"pixels because the photo couldn't be sharpened ({error}).",
                        Message.Level.PROBLEM,
                        scene=scene.number,
                    )
            drawn = recover_picture(step, "extend_real_photo")
            try:
                visible = not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
                fitted = real_photo.fit(
                    scene.job,
                    photo,
                    x,
                    y,
                    extended=str(drawn.output["file"]) if drawn and drawn.output else None,
                    method=method,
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
                "sharpen": self.sharpen,
                "sharpened": sharpened,
                **({"feather_rows": fitted.feather} if fitted.feather is not None else {}),
            },
            previous_picture=current_picture(call),
            window=window,
            step=step,
            code_changes=(SHARPENED,) if sharpened else (),
        )
