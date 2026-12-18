"""Fit, edit and preview a starting picture or make the scene's end frame."""

import math

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from pydantic import Field

from chat import messages
from chat.models import Message
from gateway.models import ModelCall
from jobs import (
    as_the_product,
    draw_around,
    frame_words,
    library,
    library_items,
    notices,
    photo_polish,
    photo_quality,
    product_edges,
    real_photo,
    real_pictures,
    scene_references,
    step_lines,
)
from jobs import cast as ad_cast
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
from .on_screen_gate import note_failed_start
from .producer_common import AdTool
from .scene_agent import lifecycle, make_end_picture, new_place_photo
from .scene_agent.close_frame import ShowCloseFrame, close_frame_images
from .scene_agent.draw_starting_picture import draw_starting_picture, result
from .scene_agent.paid_picture import recover_picture
from .scene_agent.silent import PhotoFit, PhotoFitRefused
from .scene_prompts import PictureEdit

DRAW = SceneStep.Kind.DRAW_SCENE_PICTURE
AROUND_BLANK = (
    "Write in around what the picture becomes when widened: the rest of the person or thing "
    "it cuts off and the place around it."
)
CUSTOMER_FACE_PERSON = (
    "Library picture {number} is a customer's and shows their face, which the ad can't use. "
    "Name in person the cast member whose face it gets: draw_around redraws it as them."
)
CUSTOMER_FACE = (
    "Library picture {number} is a customer's and shows their face, so it can't be kept as it "
    "is. draw_around with person redraws the face as a cast member."
)
END = SceneStep.Kind.END_SCENE_PICTURE


# Spec #1806 Piece 13: use_shop_photo asked to paint beside an edge where the product leaves
# the picture.
CUT_OFF_PAINT = (
    "Nothing was drawn or charged. Library item {number} {why}, so it can't be {way}: beside an "
    "edge where the product leaves the picture the picture model would have to make the "
    "product up.{whole} Picture {number} can start the shot as it is: use_shop_photo with "
    "method crop, filmed as a push in."
)


class UseShopPhoto(AdTool, PhotoFit):
    __doc__ = (
        "Start the scene from a real picture: a page photo, a photo the owner sent, a cut out "
        "of a page graphic, or a frame of a video on the shop's page. "
        f"{new_place_photo.FACT} {new_place_photo.IN_SCENE_FACT} A plain photo whose product "
        "reaches its top or bottom edge is cut to the tall frame instead. Any other photo is "
        "cropped around a focus or its background extended to fit the tall frame: choose which "
        "in method. A photo needs 400 real pixels across the frame, counted before any "
        "sharpening. A photo below that line can still be a reference for a drawn picture. "
        "With draw_around in method, the whole picture is laid in the frame and the scene is "
        "drawn around it."
    )

    name = "use_shop_photo"
    scene: int
    library_item: int = Field(description="The number of a real picture in this ad.")
    owner_photo_quote: str | None = Field(
        default=None,
        description=(
            "For a photo under the detail line, quote in full the owner's message in this chat "
            "that asks to use this library photo as the shot. The "
            "request names the photo number and, when there are several, the scene or ad number."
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
        if not library_items.is_original_shop_photo(original):
            raise Refused(
                f"Library item {self.library_item} is not an original shop photo for this ad. "
                "Choose a photo from the shop page or supplied by the owner, a frame of a video on "
                "the shop's page, or draw a picture."
            )
        if scene_references.excluded_among(scene, [self.library_item]):
            raise Refused("Choose another shop photo because the owner excluded this one.")
        return original

    def run(self, call: ToolCall) -> str | ToolResult:
        with transaction.atomic():
            answer = self._run(call)
        if isinstance(answer, Refused):
            raise answer
        return answer

    def _run(self, call: ToolCall) -> str | ToolResult | Refused:
        existing = call.scene_steps.filter(kind=DRAW).first()
        if existing is not None:
            if existing.status == SceneStep.Status.FINISHED and not existing.result:
                picture = result(existing.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE))
                return ToolResult(call.result or picture.text, picture.pictures)
            return (
                f"Started fitting scene {self.scene}'s shop photo. You'll see the fitted picture."
            )

        scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
        original = library_photo = self.photo(scene)
        if refused := self._too_few_to_polish(call, scene, original):
            return refused
        if refused := self._paints_beside_a_cut(scene, original):
            return refused
        if self.method == "draw_around":
            return self._run_draw_around(call, scene, original)
        if self.method in ("crop", "extend") and self.faces(scene.job, original) == "swap":
            return Refused(CUSTOMER_FACE.format(number=self.library_item))
        asked = self.real_product_in_scene
        if asked:
            # A worn or held photo is used as a cut around the product.
            original = new_place_photo.in_scene_entry(scene.job, original)
            if not new_place_photo.is_new_place(original, scene, asked):
                return Refused(new_place_photo.NOT_IN_SCENE.format(number=self.library_item))
        elif self.match_scenes:
            return Refused(new_place_photo.MATCH_WITHOUT_BOX)
        if asked and (
            why := new_place_photo.matched_refusal(scene.job, self.scene, self.match_scenes)
        ):
            return Refused(why)
        laid = None
        if new_place_photo.is_new_place(original, scene, asked):
            if not self.place(scene.product_setting):
                return Refused(new_place_photo.NO_PLACE.format(number=self.library_item))
            mm = self.true_size(scene.job)
            if mm is not None and self.frame_shows_cm is None:
                return Refused(new_place_photo.FRAME_CM_BLANK.format(mm=mm))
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
                f"Library photo {self.library_item} {why}, so it needs crop or extend in method."
            )
        else:
            changes = [self.focus_note(), self.fit_note(original)]
        one_agent_scenes.require_idle_scene(scene)
        override = self._check_detail(call, scene, original, laid)
        if isinstance(override, Refused):
            return override
        # The library's own photo, not a cut of it: the on-screen verdict is kept for that.
        # Never a refusal (spec #1806); only noted for the count.
        note_failed_start(scene.job, library_photo, scene)
        try:
            # Roll back a failed fit without losing the notices from the measurement.
            with transaction.atomic():
                return self._start_fit(
                    call, scene, original, override, " ".join(filter(None, changes)), laid
                )
        except PhotoFitRefused as refusal:
            refusal.record()
            return refusal

    def _too_few_to_polish(
        self, call: ToolCall, scene: Scene, original: library.LibraryEntry
    ) -> Refused | None:
        """Spec #1806 Piece 20, a refusal (truth group: the polish would make the product up):
        a photo that failed the on-screen check and whose product is under the polish line is
        not kept as the shot, unless the owner asked for it in their own words (then it is
        kept unpolished)."""
        if self.real_product_in_scene or self.method not in ("crop", "extend", "draw_around"):
            return None
        if self.method != "draw_around" and new_place_photo.is_new_place(original, scene, False):
            return None
        pixels = photo_polish.too_few(scene.job, original)
        if pixels is None:
            return None
        if shop_photo_detail.owner_asked_for_shot(
            call, scene, self.library_item, self.owner_photo_quote
        ):
            return None
        other = ""
        measurement = photo_quality.measure_file(scene.job, original.file)
        if measurement is not None:
            # Another photo, never this one with another fit: its detail is not the problem.
            x, y = self.focus()
            other = shop_photo_detail.alternative(scene, original, measurement, None, x, y)
        line = photo_polish.REFUSED.format(
            number=original.number,
            reason=photo_polish.reason(original),
            pixels=round(pixels),
            other=other,
        )
        notices.post_notice(
            scene.job,
            notices.POLISH_TOO_FEW_PIXELS_REFUSED,
            f"Scene {scene.number}: {line}",
            Message.Level.INFO,
            scene=scene.number,
        )
        return Refused(line)

    def _paints_beside_a_cut(self, scene: Scene, original: library.LibraryEntry) -> Refused | None:
        """Spec #1806 Piece 13, a refusal (truth group: the ad would show a made-up product as
        the shop's own): never paint beside an edge where the product leaves the picture."""
        if self.method == "draw_around":
            painted: tuple[str, ...] = ("top", "bottom", "left", "right")
        elif self.fit_used(original) == "extend" and not new_place_photo.is_new_place(
            original, scene, self.real_product_in_scene
        ):
            painted = ("top", "bottom")
        else:
            return None
        mark = product_edges.mark(scene.job, original)
        if not mark.cut_off or (
            self.method != "draw_around" and not set(painted) & set(mark.edges_cut)
        ):
            return None
        whole = real_pictures.whole_pictures(scene.job, exclude=original.number)
        named = (
            f" Real {'picture' if len(whole) == 1 else 'pictures'} "
            f"{', '.join(map(str, whole))} {'shows' if len(whole) == 1 else 'show'} the whole "
            "product."
            if whole
            else " No other real picture shows the whole product."
        )
        line = CUT_OFF_PAINT.format(
            number=original.number,
            way="drawn around" if self.method == "draw_around" else "extended",
            why=mark.why().removeprefix("it "),
            whole=named,
        )
        notices.post_notice(
            scene.job,
            notices.CUT_OFF_PAINT_REFUSED,
            f"Scene {scene.number}: {line}",
            Message.Level.INFO,
            scene=scene.number,
        )
        return Refused(line)

    def _run_draw_around(
        self, call: ToolCall, scene: Scene, original: library.LibraryEntry
    ) -> str | ToolResult | Refused:
        """use_shop_photo with draw_around: the boxes it needs, the detail line, then the paid
        drawing in the background."""
        if not (self.around or "").strip():
            return Refused(AROUND_BLANK)
        faces = self.faces(scene.job, original)
        person = (self.person or "").strip()
        if faces == "swap" and not person:
            return Refused(CUSTOMER_FACE_PERSON.format(number=self.library_item))
        changes = [self.draw_around_ignored()]
        if person:
            names = [member.name for member in ad_cast.members(scene.job)]
            if person not in names:
                return Refused(
                    f"{person} is not in this ad's cast. Name one of: "
                    f"{', '.join(names) or 'no cast yet, so leave person blank'}."
                )
            if ad_cast.portrait(scene.job, person) is None:
                return Refused(f"{person} has no portrait yet. Make the cast portrait first.")
            if faces == "keep":
                changes.append(
                    f"Code ignored person: library photo {self.library_item} is the shop's own "
                    "picture, so its person stays as photographed."
                )
        if self.photo_width is not None and (
            draw_around.width_share(self.photo_width) != self.photo_width
        ):
            changes.append(
                f"Code laid the picture at {draw_around.width_share(self.photo_width)} percent "
                f"of the frame's width ({draw_around.LEAST_WIDTH} to {draw_around.MOST_WIDTH})."
            )
        one_agent_scenes.require_idle_scene(scene)
        override = None
        measurement = photo_quality.measure_file(scene.job, original.file)
        floor = shop_photo_detail.MIN_REAL_PIXELS
        if measurement is not None:
            detail = new_place_photo.own_detail(measurement)
            if detail < floor:
                if shop_photo_detail.owner_asked_for_shot(
                    call, scene, self.library_item, self.owner_photo_quote
                ):
                    override = detail
                else:
                    reason = (
                        f"Library photo {self.library_item} has {int(detail)} real pixels "
                        f"across. A picture laid for draw_around needs {floor}. This photo can "
                        "still be a reference for a drawn picture."
                    )
                    notices.post_notice(
                        scene.job,
                        notices.SHOP_PHOTO_TOO_LITTLE_DETAIL,
                        f"Scene {scene.number}, library photo {self.library_item}. {reason}",
                        Message.Level.PROBLEM,
                        scene=scene.number,
                    )
                    return Refused(reason)
        note_failed_start(scene.job, original, scene)
        try:
            with transaction.atomic():
                return self._start_fit(
                    call, scene, original, override, " ".join(filter(None, changes)), None
                )
        except PhotoFitRefused as refusal:
            refusal.record()
            return refusal

    def _start_fit(
        self,
        call: ToolCall,
        scene: Scene,
        original: library.LibraryEntry,
        override: float | None,
        changes: str,
        laid: new_place_photo.Laying | None,
    ) -> str | ToolResult:
        run, filing = one_agent_scenes.run_for_making(call, scene)
        if run is not None and run.starting_pictures >= run.starting_picture_limit:
            raise Refused(lifecycle.picture_tries_used_up(run, "starting"))
        method = self.fit_used(original)
        # Sharpening can take a minute, so a fit that sharpens runs in the background, as does
        # a new place, which is a paid picture.
        free = (
            self.method != "draw_around"
            and not settings.QUALITY_CHECKS
            and not new_place_photo.is_new_place(original, scene, self.real_product_in_scene)
            and not (method is not None and real_photo.needs_extension(original.file, method))
            and not self.sharpens(scene.job, original)
            # Erasing a frame's burned-in words is a paid picture (spec #1806 Piece 4).
            and not (
                original.words is not None
                and frame_words.needs_erase(
                    original, real_photo.used_share(original.file, method, *self.focus())
                )
            )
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
        step.save(update_fields=["pictures_sent"])
        suffix = f" {changes}" if changes else ""
        if free:
            made = fit_photo(step)
            step.status = SceneStep.Status.FINISHED
            step.finished_at = timezone.now()
            step.save(update_fields=["status", "finished_at"])
            shown = one_agent_scenes.shown(step, made)
            messages.add(
                call.session,
                role=Message.Role.AGENT,
                carrying=shown,
                step=step_signals.signal(step, Message.StepState.MADE),
            )
            picture = result(made)
            unseen = "" if shown else " " + show_pictures.not_in_chat(show_pictures.name_of(made))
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
        if laid is not None:
            detail: float = laid.own_pixels(measurement)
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
        if laid is not None:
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
    (source,) = step.pictures_sent
    original = library.LibraryEntry.model_validate(source)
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
    ).references(step.scene)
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
