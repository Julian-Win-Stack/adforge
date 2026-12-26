"""Make a product shot from a shop photo fitted to the tall frame or a drawn picture.

Film from one picture by default. Pinned zooms use a previewed crop as their other frame.
The usual scene try (film.py) makes, judges and settles the clip.
"""

from functools import partial
from typing import Literal, Self

import PIL.Image
from pydantic import BaseModel, Field

from adforge import file_store
from agents.loop import Refused
from agents.models import ToolCall
from chat.models import Message
from gateway.creatify_adapter import PORTRAIT_CLIP_WIDTH
from gateway.types import BlockedBySafetyFilter, FaceSwapFailed
from jobs import (
    as_the_product,
    cast,
    colour_look,
    customer_face,
    cut_and_send,
    draw_around,
    frame_words,
    library,
    new_place,
    notices,
    photo_polish,
    photo_quality,
    product_edges,
    real_photo,
    real_pictures,
    sharpen,
    step_lines,
    tiny_product,
)
from jobs.drawn_size import product_mm
from jobs.models import Job, ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.tiny_product import VIDEO_FACT

from . import new_place_photo, pieces, small_in_frame
from .draw_starting_picture import current_picture, keep_picture
from .paid_picture import mark_picture_request, recover_picture
from .photos import SelectedPhoto
from .picture_check import check

ERASED_FOR_SHOT = "Code erased the burned-in words from library item {number} before the fit."
ERASED_OFF_PRODUCT = (
    "Code erased the burned-in words off the product from library item {number} before the fit."
)
SHOWN_AS_IT_IS = (
    "Library picture {number} is shown as it is: code {fit} the tall frame with the picture's own "
    "pixels, not redrawn or sharpened{bands}. A part the frame cuts off can still be seen "
    "when the picture is laid over the footage on the words page."
)
LOSES_DETAIL = sharpen.LOSES_DETAIL
SHARPENED = sharpen.SHARPENED
SHARPEN_CHOICE = (
    f"On (the default): a shop photo that holds fewer than {PORTRAIT_CLIP_WIDTH} of its own "
    f"pixels across the frame is sharpened first, and the answer says so. {LOSES_DETAIL} "
    "For a video frame, a resize and unsharp mask preserve the frame's own detail. "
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
        default=None,
        description="For extend, one short line on what continues above the photo. "
        f"{draw_around.NECK_FACT} For such a photo use draw_around with photo_against 'top'.",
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
        f"{new_place_photo.CUT_WIDTH_FACT} {VIDEO_FACT} For draw_around, the real picture's "
        "share of the frame's width (40 to 80 percent, default 55).",
    )
    photo_middle: int | None = Field(
        default=None,
        description="For a plain photo or real_product_in_scene: where the photo's middle "
        "sits, in percent of the frame's height from the top (default 50). For draw_around, "
        "this box places the middle of the whole photo the same way.",
    )
    photo_against: draw_around.FrameEdge | None = Field(
        default=None, description=draw_around.AGAINST_FACT
    )

    def as_it_is(self, original: library.LibraryEntry) -> Self:
        """This call as code makes it for a picture shown as it is: its own pixels, cropped or
        extended, never drawn from, pasted in a scene or sharpened. Extending sends the picture
        to the picture model, so a how-to is always cropped."""
        if not library.shown_as_it_is(original):
            return self
        fit: real_photo.FitChoice = (
            "crop" if self.method == "crop" or original.kind == "how-to" else "extend"
        )
        kept: dict[str, object] = {
            "method": fit,
            "sharpen": False,
            "real_product_in_scene": False,
            "match_scenes": [],
        }
        if all(getattr(self, box) == value for box, value in kept.items()):
            return self
        return self.model_copy(update=kept)

    def as_it_is_note(self, original: library.LibraryEntry) -> str:
        """What code did with a picture shown as it is (empty for any other)."""
        if not library.shown_as_it_is(original):
            return ""
        cut = self.fit_used(original) == "crop"
        return SHOWN_AS_IT_IS.format(
            number=original.number,
            fit="cut it to" if cut else "extended it to",
            bands="" if cut else "; only the bands beyond its edges are drawn",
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
                original,
                mm,
                self.frame_shows_cm,
                self.photo_width,
                self.photo_middle,
                size_note=tiny_product.rough_note(job),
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

    def used_part(self, original: library.LibraryEntry) -> frame_words.Box | None:
        """The part of a frame the planned crop or extension will keep."""
        if self.method == "draw_around" or original.words is None or not original.words.blocks:
            return None
        return real_photo.used_share(original.file, self.fit_used(original), *self.focus())

    def _words_ready(
        self,
        scene: Scene,
        original: library.LibraryEntry,
        used_part: frame_words.Box | None,
        *,
        source_note: bool = False,
    ) -> tuple[str, str]:
        try:
            return frame_words.ready(scene.job, original, used_part, source_note=source_note)
        except frame_words.WordsRemain as error:
            raise PhotoFitRefused(
                scene,
                f"Library item {original.number} can't start the scene because {error}. "
                "It can start a drawing instead.",
            ) from error

    def _shop_person_kept(
        self, call: ToolCall, scene: Scene, original: library.LibraryEntry
    ) -> str:
        if (
            call.tool == "use_shop_photo"
            and not self.real_product_in_scene
            and self.method in ("crop", "extend", "draw_around")
            and real_pictures.shop_person_why(scene.job, original)
        ):
            return real_pictures.SHOP_PERSON_KEPT.format(number=original.number)
        return ""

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
            return self._drawn_around(call, window, original, step=step)
        if new_place_photo.is_new_place(original, scene, self.real_product_in_scene):
            return self._in_new_place(call, window, original, step=step)
        above = " ".join((self.continues_above or "").split())
        below = " ".join((self.continues_below or "").split())
        x, y = self.focus()
        method = self.fit_used(original)
        cleaned, words_note = self._words_ready(scene, original, self.used_part(original))
        photo = cleaned
        sharpened = False
        plain = isinstance(original.source, library.LookFrame)
        with step_lines.showing(
            scene.job,
            step_lines.MAKING_STARTING_PICTURE,
            scene_step=step,
            detail=call.why,
        ):
            if self.sharpens(scene.job, original):
                try:
                    photo, sharpened = sharpen.doubled(cleaned, plain=plain), True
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
                file=cleaned,
                line="Image 1: the shop's own product photo",
                library_number=original.number,
                original_file=original.file,
            )
        ]
        colour = cut_and_send.planned_colour(scene)
        shot = photo_polish.for_step(step, fitted.file, original)
        ruling = check(
            scene.job,
            shot.file,
            photos,
            scene_step=step,
            colour=colour,
            starting=scene,
            making="starting picture",
        )
        cut = small_in_frame.cut_edges(product_edges.mark(scene.job, original))
        # An unpolished fit still holds the shop's own product for the film rule (#1646).
        if shot.file == fitted.file:
            ruling.update(
                small_in_frame.measured_real_product(scene.job, shot.file, cleaned, scene.number)
            )
        ruling.update(cut)
        changes = []
        if cleaned != original.file:
            changes.append(
                (ERASED_OFF_PRODUCT if words_note else ERASED_FOR_SHOT).format(number=number)
            )
        if words_note:
            changes.append(words_note)
        if sharpened:
            changes.append(sharpen.PLAIN_SHARPENED if plain else SHARPENED)
        if shot.note:
            changes.append(shot.note)
        return keep_picture(
            call,
            shot.file,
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
                **({product_edges.CUT_EDGES: cut[product_edges.CUT_EDGES]} if cut else {}),
                **({"feather_rows": fitted.feather} if fitted.feather is not None else {}),
                **(shot.form or {}),
            },
            previous_picture=current_picture(call),
            window=window,
            step=step,
            code_changes=tuple(changes),
            shop_person_kept=self._shop_person_kept(call, scene, original),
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
        try:
            source, words_note = self._new_place_source(step, original)
            laid = self.laid(source, scene.job)
            if laid is None:
                raise real_photo.PixelsNotPasted("the photo file could not be opened")
            return new_place_photo.make(
                call,
                window,
                source,
                self.place(scene.product_setting),
                laid,
                asked_sharpen=self.sharpen,
                step=step,
                in_scene=self.real_product_in_scene,
                match_scenes=self.match_scenes if self.real_product_in_scene else [],
                source_changes=(
                    (ERASED_OFF_PRODUCT if words_note else ERASED_FOR_SHOT).format(number=number),
                )
                if source.file != original.file
                else (),
                source_words_note=words_note,
            )
        except real_photo.PixelsNotPasted as error:
            raise PhotoFitRefused(
                scene, f"Library item {number} can't start the scene because {error}."
            ) from error

    def around_portrait(self, job: Job) -> ProducedItem | None:
        person = (self.person or "").strip()
        if person and any(member.name == person for member in cast.members(job)):
            return cast.portrait(job, person)
        return None

    def _new_place_source(
        self, step: SceneStep, original: library.LibraryEntry
    ) -> tuple[library.LibraryEntry, str]:
        if original.words is None or not isinstance(
            original.source, library.LookFrame | library.PagePhoto | library.OwnerPhoto
        ):
            return original, ""
        earlier = recover_picture(step, new_place.PURPOSE)
        if earlier is not None and earlier.output:
            details = earlier.handoff.get("details", {})
            source = details.get("source_photo") or original.file
            return (
                original.model_copy(update={"file": source}),
                str(details.get("source_words_note") or ""),
            )

        scene = step.scene
        crop: real_photo.Box | None = None
        if len(step.pictures_sent) > 1:
            saved = step.pictures_sent[1]
            source = str(saved["file"])
            left, top, right, bottom = saved["box"]
            crop = (left, top, right, bottom)
        else:
            source = new_place_photo.library_file(scene.job, original.number, original.file)
        native = original.model_copy(update={"file": source})
        if source != original.file and crop is None:
            # A call saved before the crop coordinates were recorded can recover the
            # same crop using the existing, cached product finder result.
            _, crop = new_place_photo.in_scene_entry(scene.job, native)
        used = None
        if crop is not None:
            width, height = real_photo.opened_or_raise(
                native.file, real_photo.PixelsNotPasted, "the original frame"
            ).size
            left, top, right, bottom = crop
            used = (
                100 * left / width,
                100 * top / height,
                100 * right / width,
                100 * bottom / height,
            )
        cleaned, words_note = self._words_ready(scene, native, used, source_note=True)
        if cleaned == native.file:
            return original, words_note
        if crop is not None:
            return new_place_photo.reapply_crop(original, cleaned, crop), words_note
        return original.model_copy(update={"file": cleaned}), words_note

    def _drawn_around(
        self,
        call: ToolCall,
        window: SceneAgentRun,
        original: library.LibraryEntry,
        *,
        step: SceneStep,
        default_changes: tuple[str, ...] = (),
    ) -> ProducedItem:
        scene = step.scene
        job = scene.job
        number = original.number
        width = draw_around.width_share(self.photo_width)
        earlier = recover_picture(step, draw_around.PURPOSE)
        colour = cut_and_send.planned_colour(scene)
        if earlier is not None and earlier.output:
            drawn_before = str(earlier.output["file"])
            prompt = str(earlier.handoff["prompt"])
            details = earlier.handoff.get("details", {})
            laid_photo = details.get("laid_photo") or original.file
            caption_photo = details.get("caption_photo") or (
                original.file if details.get("customer_face_note") else laid_photo
            )
            words_note = details.get("words_note") or ""
            references: list[str] = []
        else:
            drawn_before = None
            face_note = None
            fallback = False
            hidden_photo = False
            customer = customer_face.must_replace(job, original)
            person = (self.person or "").strip()
            portrait = (
                self.around_portrait(job)
                if customer or not as_the_product.has_face(job, original)
                else None
            )
            if customer and portrait is None:
                raise PhotoFitRefused(
                    scene,
                    "This customer picture needs a cast member's saved portrait in person "
                    "before draw_around can replace their face. Nothing was charged.",
                )
            caption_photo, words_note = self._words_ready(scene, original, None)
            laid_photo = caption_photo
            if customer and portrait is not None:
                editable = original.model_copy(update={"file": caption_photo})
                try:
                    version = customer_face.swapped(job, editable, portrait.file)
                except FaceSwapFailed as error:
                    if not file_store.used(portrait.file):
                        raise PhotoFitRefused(
                            scene,
                            "The cast member's saved portrait is missing. Save a portrait for "
                            "this person before trying draw_around again.",
                        ) from error
                    try:
                        source_size = real_photo.opened_or_raise(
                            caption_photo, draw_around.PictureUnavailable, "the photo file"
                        ).size
                    except draw_around.PictureUnavailable as open_error:
                        raise PhotoFitRefused(
                            scene, f"Library item {number}: {open_error}."
                        ) from open_error
                    safe = customer_face.safe_fallback(editable, source_size, error)
                    laid_photo = safe.file
                    hidden_photo = not safe.has_scene_pixels
                    fallback = True
                    face_note = customer_face.FALLBACK.format(number=number, person=person)
                    notices.post_notice(
                        job,
                        notices.CUSTOMER_FACE_NOT_SWAPPED,
                        f"Scene {scene.number}: {face_note} ({error})",
                        Message.Level.PROBLEM,
                        scene=scene.number,
                    )
                else:
                    laid_photo = version.file
                    face_note = customer_face.REPLACED.format(
                        number=number, person=person, version=version.number
                    )
            change = None if hidden_photo else colour_look.change_for(scene, original, colour)
            prompt, references = draw_around.request(
                original.label,
                self.around or "",
                colour=change,
                portrait=portrait.file if portrait and (not customer or fallback) else None,
                replace_customer=fallback,
                hidden_photo=hidden_photo,
                product_reference=customer_face.faceless_reference(job, original, colour)
                if hidden_photo
                else None,
                against=self.photo_against,
            )
            details = {
                "colour_changed_to": change.new if change else None,
                "person": person if portrait else None,
                "laid_photo": laid_photo,
                "caption_photo": caption_photo,
                "customer_face_note": face_note,
                **({"words_note": words_note} if words_note else {}),
            }
        try:
            size = real_photo.opened_or_raise(
                laid_photo, draw_around.PictureUnavailable, "the photo file"
            ).size
        except draw_around.PictureUnavailable as error:
            raise PhotoFitRefused(scene, f"Library item {number}: {error}.") from error
        box = draw_around.laid_box(size, width, self.photo_middle, self.photo_against)
        with step_lines.showing(
            job, step_lines.MAKING_STARTING_PICTURE, scene_step=step, detail=call.why
        ):
            try:
                picture, placement = draw_around.make(
                    job,
                    laid_photo,
                    prompt,
                    box,
                    references,
                    checkpoint_key=f"draw-around-step-{step.pk}.png",
                    details=details,
                    drawn_before=drawn_before,
                    before_drawing=partial(mark_picture_request, step),
                )
            except BlockedBySafetyFilter as error:
                notices.post_refused_by_the_filter(
                    job, f"library item {number}", "the scene around it wasn't drawn"
                )
                raise Refused(
                    f"The picture service's safety filter refused to draw around library item "
                    f"{number}. Try a different picture or revise around."
                ) from error
            except draw_around.PictureUnavailable as error:
                raise PhotoFitRefused(scene, f"Library item {number}: {error}.") from error
        fact = draw_around.place_fact(placement, number)
        changes = [fact, draw_around.new_picture_fact(box)]
        if face_note := details.get("customer_face_note"):
            changes.insert(0, face_note)
        if caption_photo != original.file:
            changes.append(
                (ERASED_OFF_PRODUCT if words_note else ERASED_FOR_SHOT).format(number=number)
            )
        if words_note:
            changes.append(words_note)
        stayed_in_place = placement is not None and placement.stayed_in_place
        if not stayed_in_place:
            notices.post_notice(
                job,
                notices.DRAW_AROUND_NOT_IN_PLACE,
                f"Scene {scene.number}: {fact}",
                Message.Level.INFO,
                scene=scene.number,
            )
        photos = [
            SelectedPhoto(
                file=caption_photo,
                line="Image 1: the shop's own product photo",
                library_number=number,
                original_file=original.file,
            )
        ]
        shot = photo_polish.for_step(step, picture, original)
        if shot.note:
            changes.append(shot.note)
        key = shot.file
        zoom_record = {}
        if not stayed_in_place:
            zoomed = pieces.redraw_small(scene, key, photos, source=photos[0])
            if zoomed is not None:
                key = zoomed.file
                zoom_record = {"small_zoom": zoomed.record}
        ruling = check(
            job,
            key,
            photos,
            scene_step=step,
            colour=colour,
            starting=scene,
            making="starting picture",
        )
        return keep_picture(
            call,
            key,
            prompt=prompt,
            ruling=ruling,
            photos=photos,
            colour=colour,
            form={
                "real_photo": number,
                "how": draw_around.HOW,
                "photo_width": width,
                "placed": list(box),
                "stayed_in_place": stayed_in_place,
                "found_scale": placement.scale if placement else None,
                "found_shift": list(placement.shift) if placement else None,
                **({"by_default": True} if default_changes else {}),
                **details,
                **(shot.form or {}),
                **zoom_record,
            },
            previous_picture=current_picture(call),
            window=window,
            step=step,
            code_changes=(*default_changes, *changes),
            shop_person_kept=(
                self._shop_person_kept(call, scene, original) if stayed_in_place else ""
            ),
        )
