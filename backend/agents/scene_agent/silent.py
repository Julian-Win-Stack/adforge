"""Make a product shot from a shop photo fitted to the tall frame or a drawn picture.

Film from one picture by default. Pinned zooms use a previewed crop as their other frame.
The usual scene try (film.py) makes, judges and settles the clip.
"""

from functools import partial
from typing import Literal

import PIL.Image
from pydantic import BaseModel, Field

from agents.loop import Refused
from agents.models import ToolCall
from chat import picture_progress
from chat.models import Message
from gateway.creatify_adapter import PORTRAIT_CLIP_WIDTH
from gateway.types import BlockedBySafetyFilter, FaceSwapFailed
from jobs import (
    as_the_product,
    colour_look,
    customer_face,
    cut_and_send,
    draw_around,
    frame_words,
    library,
    library_items,
    notices,
    photo_polish,
    photo_quality,
    real_photo,
    sharpen,
    step_lines,
)
from jobs import cast as ad_cast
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
    "pixels are enough; draw a new picture, the shop photo as its "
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


WHOLE_PRODUCT_FACT = (
    "The video model makes up any part of the product that lies outside the starting picture, "
    "so a crop that cuts the product leaves that part to be made up in the clip."
)


class PhotoFit(BaseModel):
    """How a shop photo is fitted and checked for a scene."""

    method: real_photo.FitChoice | Literal["draw_around"] | None = Field(
        default=None,
        description=f"For a photo that is not plain: {WHOLE_PRODUCT_FACT} Choose crop if the "
        "tall frame still holds the whole product and everything the shot needs, extend if any "
        "of it would be cut off and the background can continue cleanly. Does not apply to a "
        f"plain photo, except draw_around. {draw_around.METHOD_FACT}",
    )
    around: str | None = Field(default=None, description=draw_around.AROUND_FACT)
    person: str | None = Field(default=None, description=draw_around.PERSON_FACT)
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
        f"{new_place_photo.FACT}",
    )
    real_product_in_scene: bool = Field(
        default=False,
        description=f"{new_place_photo.IN_SCENE_FACT} Write the whole scene, people included, "
        f"in place_and_light. {small_in_frame.REAL_PRODUCT_FILM_FACT}",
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
        f", down to {new_place_photo.LEAST_WIDTH_IN_SCENE} with real_product_in_scene; default "
        f"{new_place_photo.MOST_WIDTH}). With real_product_in_scene and a product whose real "
        "size is known, frame_shows_cm sets the size and this box is not used. Otherwise it "
        "sets how big the product is in the picture: the product takes the share of the "
        "photo's width it takes in the photo. Narrower leaves more room for the place around "
        "the product and holds more of the photo's own pixels across the frame. A photo whose "
        "product reaches its left or right edge takes the full width. "
        f"{new_place_photo.CUT_WIDTH_FACT} {VIDEO_FACT} For draw_around: the real picture's "
        f"share of the frame's width, {draw_around.LEAST_WIDTH}-{draw_around.MOST_WIDTH}, "
        f"default {draw_around.DEFAULT_WIDTH}.",
    )
    photo_middle: int | None = Field(
        default=None,
        description="For a plain photo, real_product_in_scene or draw_around: where the "
        "photo's middle sits, in percent of the frame's height from the top (default 50).",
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
        place). None for a photo that needs the call's crop or extend and has none, and for
        draw_around, which is no fit."""
        if self.method == "draw_around":
            return None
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
            return new_place_photo.true_size_laying(
                original, mm, self.frame_shows_cm, self.photo_width, self.photo_middle
            )
        least = (
            new_place_photo.LEAST_WIDTH_IN_SCENE
            if self.real_product_in_scene
            else new_place_photo.LEAST_WIDTH
        )
        return new_place_photo.laying(original, self.photo_width, self.photo_middle, least)

    def place(self, fallback: str) -> str:
        """The place and light to draw: the call's, else the scene's product setting."""
        return " ".join((self.place_and_light or "").split()) or " ".join(fallback.split())

    def sharpens(self, job: Job, original: library.LibraryEntry) -> bool:
        """Whether the fit is made from the photo's sharpened copy: the box is on and the
        fitted frame holds fewer of the photo's own pixels across than the clip is wide,
        counted as the detail check counts them (an enlarged photo holds fewer than its size).
        A photo too big for the sharpening model to take quickly is fitted as it is."""
        if not self.sharpen or self.method == "draw_around":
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
        if self.method == "draw_around":
            # Words on the picture are erased where they can be (spec #1806 Pieces 4, 18).
            try:
                file, words_line = frame_words.ready(scene.job, original, None)
            except frame_words.WordsRemain as error:
                raise PhotoFitRefused(
                    scene, f"Library item {number} can't start the scene because {error}."
                ) from error
            if file != original.file:
                original = original.model_copy(update={"file": file})
            return self._drawn_around(
                call, window, original, step=step, lead=(words_line,) if words_line else ()
            )
        if new_place_photo.is_new_place(original, scene, self.real_product_in_scene):
            return self._in_new_place(call, window, original, step=step)
        above = " ".join((self.continues_above or "").split())
        below = " ".join((self.continues_below or "").split())
        x, y = self.focus()
        method = self.fit_used(original)
        photo, sharpened = original.file, False
        # A video frame gets a plain sharpen, never the model's (spec #1806).
        plain = isinstance(original.source, library.LookFrame)
        with step_lines.showing(
            scene.job,
            step_lines.MAKING_STARTING_PICTURE,
            scene_step=step,
            detail=call.why,
        ):
            # A video frame's burned-in words are erased from the part the fit keeps
            # (spec #1806 Piece 4); a frame whose words can't be taken off isn't fitted.
            try:
                photo, words_line = frame_words.ready(
                    scene.job, original, real_photo.used_share(original.file, method, x, y)
                )
            except frame_words.WordsRemain as error:
                raise PhotoFitRefused(
                    scene, f"Library item {number} can't start the scene because {error}."
                ) from error
            if self.sharpens(scene.job, original):
                try:
                    photo = sharpen.doubled(photo, plain=plain)
                    sharpened = True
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
        # Spec #1806 Piece 20: a kept photo that failed the on-screen check is polished
        # before its check; the unpolished fitted picture stays on the record.
        picture, polished_line = self._polished(step, original, fitted.file)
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
            picture,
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
            **small_in_frame.measured_real_product(scene.job, picture, original.file, scene.number),
            # Spec #1806 Piece 13: a crop of a picture that cuts the product off holds the
            # shop's real product whether or not the finder finds it, and only a push in may
            # film it.
            **small_in_frame.cut_off_real_product(scene.job, original, fitted.how),
        }
        return keep_picture(
            call,
            picture,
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
                **({"plain_sharpen": True} if plain else {}),
                **({"feather_rows": fitted.feather} if fitted.feather is not None else {}),
                **self._polish_form(original, fitted.file, picture, polished_line),
            },
            previous_picture=current_picture(call),
            window=window,
            step=step,
            code_changes=(
                (((sharpen.PLAIN_SHARPENED if plain else SHARPENED),) if sharpened else ())
                + ((words_line,) if words_line else ())
                + ((polished_line,) if polished_line else ())
            ),
        )

    def _polished(
        self, step: SceneStep, original: library.LibraryEntry, fitted: str
    ) -> tuple[str, str]:
        """The picture to keep and the line the Producer reads (spec #1806 Piece 20): one
        polish edit of `fitted` when `original` failed the on-screen check and its product
        is not under the polish line; `fitted` and "" otherwise."""
        job = step.scene.job
        if not photo_polish.failed(original) or photo_polish.too_few(job, original) is not None:
            return fitted, ""
        with step_lines.showing(job, step_lines.MAKING_STARTING_PICTURE, scene_step=step):
            return photo_polish.polish(job, fitted, original, step.scene.number)

    @staticmethod
    def _polish_form(
        original: library.LibraryEntry, fitted: str, picture: str, line: str
    ) -> dict[str, object]:
        if not line:
            return {}
        if picture == fitted:
            return {"polish_failed": True}
        return {
            "polished_from": original.number,
            "unpolished_file": fitted,
            "polish_reason": photo_polish.reason(original),
        }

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

    def draw_around_ignored(self) -> str:
        """The boxes draw_around leaves aside, when the call filled them."""
        filled = [
            name
            for name in (
                "focus_x",
                "focus_y",
                "continues_above",
                "continues_below",
                "place_and_light",
                "real_product_in_scene",
                "match_scenes",
                "frame_shows_cm",
            )
            if name in self.model_fields_set and getattr(self, name) not in (None, False, [])
        ]
        if not filled:
            return ""
        return f"Code ignored {', '.join(filled)}: draw_around does not use them."

    def faces(self, job: Job, original: library.LibraryEntry) -> str:
        """How the drawing treats faces, decided by code from the picture: "swap" (a customer's
        picture with a face: redrawn as the cast member), "keep" (the shop's own picture with
        a face: as photographed) or "portrait" (no face in the picture)."""
        has_face = as_the_product.has_face(job, original)
        if has_face and library_items.from_customer(original):
            return "swap"
        return "keep" if has_face else "portrait"

    def _drawn_around(
        self,
        call: ToolCall,
        window: SceneAgentRun,
        original: library.LibraryEntry,
        *,
        step: SceneStep,
        lead: tuple[str, ...] = (),
        tail: tuple[str, ...] = (),
        by_default: bool = False,
    ) -> ProducedItem:
        """The scene drawn around the whole real picture, nothing pasted back. `lead` and
        `tail` go before and after its lines in the answer; `by_default` marks a picture code
        made this way for a drawing tool (spec #1806 Piece 9)."""
        scene = step.scene
        job = scene.job
        number = original.number
        faces = self.faces(job, original)
        further: list[str] = []
        colour = cut_and_send.planned_colour(scene)
        change = None
        if colour and original.colour not in ("", "none") and colour != original.colour:
            reference = cut_and_send.colour_reference(
                job, library_items.originals(job), None, in_ad_colour=True
            )
            reference_file = None
            if reference is not None:
                reference_file = next(
                    (
                        item.file
                        for item in library_items.originals(job)
                        if item.number == reference and item.colour == colour
                    ),
                    None,
                )
            # Spec #1806 Piece 14: repaint only when a vision model sees another colour.
            if colour_look.repaints(job, original, colour, reference_file, scene.number):
                change = draw_around.ColourChange(
                    job.product.product_name or "product", colour, original.colour, reference_file
                )
        portrait = None
        if self.person and faces != "keep":
            found = ad_cast.portrait(job, self.person)
            portrait = found.file if found is not None else None
        # A customer's face: the head, face and hair, becomes the cast member's by an
        # inpainting tool before anything is laid (spec #1806 Piece 15).
        faced = None
        swap_note = ""
        if faces == "swap" and self.person and portrait is not None:
            try:
                faced = customer_face.for_draw_around(job, original, self.person)
            except (FaceSwapFailed, BlockedBySafetyFilter) as error:
                swap_note = (
                    f"Code could not replace the customer's head in library item {number} "
                    f"({error}), so the picture model was asked to redraw the face as "
                    f"{self.person}."
                )
                notices.post_notice(
                    job,
                    notices.CUSTOMER_FACE_NOT_SWAPPED,
                    f"Scene {scene.number}: {swap_note}",
                    Message.Level.PROBLEM,
                    scene=scene.number,
                )
        laid_file = faced.file if faced is not None else original.file
        redraw_head = faces == "swap" and portrait is not None
        if faced is not None:
            redraw_head = False
            portrait = None
        prompt, colour_number, portrait_number = draw_around.request(
            original.label,
            self.around or "",
            colour=change,
            face_swap=redraw_head,
            portrait=faces == "portrait" and portrait is not None,
        )
        if colour_number is not None and change is not None and change.reference:
            further.append(change.reference)
        if portrait_number is not None and portrait is not None:
            further.append(portrait)
        try:
            size = real_photo.opened(laid_file).size
        except (OSError, PIL.Image.DecompressionBombError) as error:
            raise PhotoFitRefused(
                scene, f"Library item {number} can't start the scene because {error}."
            ) from error
        width = draw_around.width_share(self.photo_width)
        box = draw_around.laid_box(size, width, self.photo_middle)
        drawn_before = recover_picture(step, draw_around.PURPOSE)
        visible = not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
        with step_lines.showing(
            job, step_lines.MAKING_STARTING_PICTURE, scene_step=step, detail=call.why
        ):
            try:
                made = draw_around.make(
                    job,
                    laid_file,
                    prompt,
                    box,
                    further=further,
                    drawn_before=(
                        str(drawn_before.output["file"])
                        if drawn_before and drawn_before.output
                        else None
                    ),
                    before_drawing=partial(mark_picture_request, step),
                    on_drawing=(
                        partial(
                            picture_progress.start,
                            call,
                            f"{FRAME_WIDTH}x{FRAME_HEIGHT}",
                            step=step,
                        )
                        if visible
                        else None
                    ),
                    checkpoint_key=f"draw-around-step-{step.pk}.png",
                )
            except BlockedBySafetyFilter as error:
                notices.post_refused_by_the_filter(
                    job, f"library item {number}", "the scene around it wasn't drawn"
                )
                raise Refused(
                    f"The scene around library item {number} couldn't be drawn because the "
                    "picture service's safety filter refused it."
                ) from error
            except real_photo.PixelsNotPasted as error:
                raise PhotoFitRefused(
                    scene, f"Library item {number} can't start the scene because {error}."
                ) from error
        picture, polished_line = self._polished(step, original, made.file)
        told = [*lead, draw_around.place_fact(made, number)]
        if change is not None:
            told.append(
                f"Code asked the picture model to change the product's colour from "
                f"{change.old} to {change.new} inside the picture."
            )
        if swap_note:
            told.append(swap_note)
        if faced is not None:
            told.append(customer_face.told(self.person or "", number, faced.library_number))
        elif faces == "swap" and portrait is not None and not swap_note:
            told.append(f"The customer's face in the picture was redrawn as {self.person}.")
        photos = [
            SelectedPhoto(
                file=original.file,
                line="Image 1: the shop's own product photo",
                library_number=number,
                original_file=original.file,
            )
        ]
        ruling = check(
            job,
            picture,
            photos,
            scene_step=step,
            colour=colour,
            starting=scene,
            making="starting picture",
        )
        kept = keep_picture(
            call,
            picture,
            prompt=made.prompt,
            ruling=ruling,
            photos=photos,
            colour=colour,
            form={
                "real_photo": number,
                "how": draw_around.HOW,
                "photo_width": width,
                "photo_middle": self.photo_middle if self.photo_middle is not None else 50,
                "stayed_in_place": made.stayed_in_place,
                "found_scale": made.scale,
                "found_shift": list(made.shift) if made.shift is not None else None,
                "inside_difference": made.inside_difference if made.stayed_in_place else None,
                "colour_changed_to": change.new if change is not None else None,
                "person": self.person if portrait is not None or faced is not None else None,
                "faces": faces,
                "face_swap": "head" if faced is not None else None,
                "laid_file": laid_file if faced is not None else None,
                "by_default": by_default,
                **self._polish_form(original, made.file, picture, polished_line),
            },
            previous_picture=current_picture(call),
            window=window,
            step=step,
            code_changes=(*told, *tail, *((polished_line,) if polished_line else ())),
        )
        return kept
