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
from jobs.drawn_size import product_mm
from jobs.models import Job, ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.tiny_product import VIDEO_FACT

from . import new_place_photo, small_in_frame
from .draw_starting_picture import current_picture, keep_picture
from .paid_picture import mark_picture_request, recover_picture
from .photos import SelectedPhoto
from .picture_check import check

LOSES_DETAIL = sharpen.LOSES_DETAIL
SHARPENED = sharpen.SHARPENED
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
        description="For a photo that is not plain: choose crop if it preserves the product and "
        "everything the shot needs, extend if they would be cut off and the background can "
        "continue cleanly. Does not apply to a plain photo.",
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
    place_and_light: str | None = Field(
        default=None,
        description="For a plain photo or real_product_in_scene: the scene drawn around the "
        "real product, in your own words: the surface it sits on or the person wearing it, what "
        "is around it, where the light comes from. Blank uses the scene's product_setting. "
        f"{new_place_photo.FACT} {new_place_photo.HAND_CONTACT_FACT}",
    )
    real_product_in_scene: bool = Field(
        default=False,
        description=f"{new_place_photo.IN_SCENE_FACT} Write the whole scene, people included, "
        f"in place_and_light. A picture holding the real product small in the frame (under "
        f"{small_in_frame.SMALL_IN_FRAME:.1%} of its height) is filmed only pinned: "
        f"{small_in_frame.REAL_PRODUCT_FILM_FACT} Big in the frame it films either way.",
    )
    match_scenes: list[int] = Field(
        default_factory=list,
        description="Only with real_product_in_scene: one or two other scenes of this ad whose "
        "current starting pictures the picture model gets after the cast portraits, so this "
        "shot keeps their people, clothes, hair, room and light (not their framing, pose or "
        "product). Without it the picture model sees only the cast portraits and your words, "
        "so clothes, room and light can differ from the other shots.",
    )
    frame_shows_cm: float | None = Field(default=None, description=new_place_photo.FRAME_CM_FACT)
    photo_width: int | None = Field(
        default=None,
        description="For a plain photo or real_product_in_scene: how much of the frame's width "
        f"the photo takes, in percent ({new_place_photo.LEAST_WIDTH}-{new_place_photo.MOST_WIDTH}"
        f", from {new_place_photo.LEAST_WIDTH_IN_SCENE} to {new_place_photo.MOST_WIDTH_IN_SCENE} "
        "with real_product_in_scene, where over 100 lays a big product bigger than the frame so "
        f"only a part of it shows; default {new_place_photo.MOST_WIDTH}). With "
        "real_product_in_scene and a product whose real size is known, frame_shows_cm sets "
        "the size and this box is not used. Otherwise it "
        "sets how big the product is in the picture: the product takes the share of the "
        "photo's width it takes in the photo. Narrower leaves more room for the place around "
        "the product and holds more of the photo's own pixels across the frame. A photo whose "
        "product reaches its left or right edge takes the full width. "
        f"{new_place_photo.CUT_WIDTH_FACT} {VIDEO_FACT}",
    )
    photo_middle: int | None = Field(
        default=None,
        description="For a plain photo or real_product_in_scene: where the photo's middle "
        "sits, in percent of the frame's height from the top (default 50). With "
        f"real_product_in_scene from -{new_place_photo.MOST_OFF} to "
        f"{100 + new_place_photo.MOST_OFF}: a middle outside 0-100 puts part of the product "
        "outside the frame.",
    )
    photo_across: int | None = Field(
        default=None,
        description="Only with real_product_in_scene: where the photo's middle sits, in percent "
        "of the frame's width from the left (default 50, from "
        f"-{new_place_photo.MOST_OFF} to {100 + new_place_photo.MOST_OFF}). Up to "
        "photo_width 100 the photo stays inside the frame; wider, the frame shows only the part "
        "of the product photo_across and photo_middle put in it (a part view of a big product: "
        "code cuts the rest).",
    )
    photo_pieces: list[str] = Field(
        default_factory=list,
        description="Only with real_product_in_scene: the letters of the photo's pieces this "
        "shot pastes, from the photo list's 'Pieces:' (a photo of several separate things of "
        "the product: two jars, a box and its lid). The pieces named are pasted together as "
        "one cut-out, each where the photo has it. Empty: every piece of the product together, "
        "as photographed. Props in the photo are never pasted.",
    )
    photo_turn: float | None = Field(
        default=None,
        description="Only with real_product_in_scene: degrees the real product is turned in the "
        "picture's plane, counter-clockwise (default 0, -180 to 180): a box tilted in a hand, a "
        "board leaning. It turns only in the picture's plane: the product keeps the side the "
        "photo shows.",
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

    def fit_used(self, original: library.LibraryEntry) -> real_photo.FitChoice | None:
        """The fit code really makes: a plain photo whose product reaches its top or bottom
        edge is cut, because extending would draw more product (and it can't take a new
        place). None for a photo that needs the call's crop or extend and has none."""
        if self.method == "crop":
            return "crop"
        if original.alone == "yes" and real_photo.touches_top_or_bottom(original.file):
            return "crop"
        return self.method

    def fit_note(self, original: library.LibraryEntry) -> str:
        """What code changed in the fit (empty when nothing)."""
        if self.fit_used(original) == self.method:
            return ""
        instead = " instead of extending it" if self.method == "extend" else ""
        return (
            f"Code cut library photo {original.number}{instead}, because the product reaches "
            "its top or bottom edge and extending would draw more product."
        )

    def ignored_note(self, original: library.LibraryEntry) -> str:
        """The boxes a plain photo's new place leaves aside, when the call filled them."""
        filled = [
            name
            for name in ("method", "focus_x", "focus_y", "continues_above", "continues_below")
            if name in self.model_fields_set and getattr(self, name) is not None
        ]
        if not filled:
            return ""
        return (
            f"Code ignored {', '.join(filled)}: library photo {original.number} is a plain "
            "photo, so code keeps the product where the photo has it and draws the place and "
            "light around it."
        )

    def true_size(self, job: Job) -> float | None:
        """The product's real millimetres when code sets its size in the scene: the real
        product is asked in the scene and its size is known."""
        return product_mm(job) if self.real_product_in_scene else None

    def laid(self, original: library.LibraryEntry, job: Job) -> new_place_photo.Laying | None:
        """How the photo is laid in a new place as the call asks: with real_product_in_scene and
        the product's real size known, at its true size for frame_shows_cm."""
        mm = self.true_size(job)
        if mm is not None and self.frame_shows_cm is not None:
            return self._edge_on_frame(
                original,
                new_place_photo.true_size_laying(
                    original,
                    mm,
                    self.frame_shows_cm,
                    self.photo_width,
                    self.photo_middle,
                    self.photo_across,
                    self.photo_turn,
                ),
            )
        least = (
            new_place_photo.LEAST_WIDTH_IN_SCENE
            if self.real_product_in_scene
            else new_place_photo.LEAST_WIDTH
        )
        if not self.real_product_in_scene:
            return new_place_photo.laying(original, self.photo_width, self.photo_middle, least)
        laid = new_place_photo.laying(
            original,
            self.photo_width,
            self.photo_middle,
            least,
            self.photo_across,
            self.photo_turn,
        )
        return self._edge_on_frame(original, laid)

    def _edge_on_frame(
        self, original: library.LibraryEntry, laid: new_place_photo.Laying | None
    ) -> new_place_photo.Laying | None:
        """Prototype paste-by-default: a photo cutting its product off at its top or bottom is
        laid with that edge on the frame's edge."""
        if laid is None:
            return None
        verdict = new_place_photo.in_scene_verdict(original)
        return new_place_photo.edge_on_frame(verdict, laid, original.number)

    def place(self, fallback: str) -> str:
        """The place and light to draw: the call's, else the scene's product setting."""
        return " ".join((self.place_and_light or "").split()) or " ".join(fallback.split())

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
        """Fit and check the selected photo, preserving its inputs and crop metadata. A plain
        photo is put in a new place instead (new_place_photo)."""
        scene = step.scene
        number = original.number
        if new_place_photo.is_new_place(original, scene, self.real_product_in_scene):
            return self._in_new_place(call, window, original, step=step)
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
        # The fitted picture holds the shop's own product: marked and measured for the film
        # rule (#1646), when the finder finds it.
        ruling = {
            **ruling,
            **small_in_frame.measured_real_product(
                scene.job, fitted.file, original.file, scene.number
            ),
        }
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

    def _in_new_place(
        self,
        call: ToolCall,
        window: SceneAgentRun,
        original: library.LibraryEntry,
        *,
        step: SceneStep,
    ) -> ProducedItem:
        """The plain photo's real product in the place and light the call writes."""
        scene = step.scene
        number = original.number
        laid = self.laid(original, scene.job)
        try:
            if laid is None:
                raise real_photo.PixelsNotPasted("the photo file could not be opened")
            return new_place_photo.make(
                call,
                window,
                original,
                self.place(scene.product_setting),
                laid,
                asked_sharpen=self.sharpen,
                step=step,
                in_scene=self.real_product_in_scene,
                match_scenes=self.match_scenes if self.real_product_in_scene else [],
            )
        except real_photo.PixelsNotPasted as error:
            raise PhotoFitRefused(
                scene, f"Library item {number} can't start the scene because {error}."
            ) from error
