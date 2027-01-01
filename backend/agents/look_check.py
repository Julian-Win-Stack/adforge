"""When the shop owner says the product looks wrong in a scene (#1560): the look line is
checked before the scene's pictures are redone.

The filing's yes/no box (agents.one_agent_changes.FileSceneChange) hands the Producer the look
line's saved parts, the real photos that go as the product and the scene's starting picture.
The tools that redo the scene's pictures are refused until check_product_look answers (Julian,
Dec 10 2026: boxes and code carry this, not a tip, as a wrong look line makes the product wrong
in every picture). Its answer saves the changed parts and says how the picture is fixed (#1629):
"fix only the product" redraws just the square around the product in the scene's starting
picture and its newest end picture (agents/scene_agent/product_redraw.py) and keeps everything
else; "draw the picture again" redoes the scene's starting picture the way it was drawn, and its
end picture once the new start is in."""

import json
import logging
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, Literal

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from pydantic import Field, StrictInt

from adforge import file_store
from chat.models import Attachment, Message
from gateway.gateway import charged_to, checked_before_paid_work
from gateway.types import Image
from jobs import (
    as_the_product,
    cut_and_send,
    draw_around,
    joined_pages,
    library_items,
    notices,
    part_photos,
    product_guides,
    product_look,
    tiny_product,
)
from jobs.job_locks import OWNER_PART_REPAIR_LOCK, one_at_a_time
from jobs.library import CustomerPhoto, entry
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.picture_rules import PART_STILL_FLAGGED as PART_STILL_FLAGGED
from jobs.picture_rules import with_picture_answer_detail

from . import fix_steps, one_agent_changes, one_agent_scenes, product_shots, show_pictures
from .loop import Refused, ToolResult, on_hold
from .models import PRODUCT_SHOT_AGENT, AskedChangeFiling, ToolCall
from .producer_common import AdTool
from .producer_page import LookPartChange, look_changes, save_look_changes
from .scene_agent import (
    lifecycle,
    new_place_photo,
    part_fix,
    pieces,
    product_flags,
    product_redraw,
    small_in_frame,
)
from .scene_agent.draw_starting_picture import BARE_FIRST_FACT, DRAW_PURPOSE
from .scene_agent.make_end_picture import newest_for
from .scene_agent.part_repair_receipts import RepairEdits
from .scene_agent.photos import (
    REPLACEMENT_PHOTO,
    SelectedPhoto,
    evidence_photos,
    one_photo,
)
from .scene_agent.picture_check import check

logger = logging.getLogger(__name__)

RIGHT = "right"
PRODUCT_ONLY = "fix only the product"
PART_ONLY = "fix the named part"
PART_FIX_TOOL = "fix_product_part"
WHOLE = "draw the picture again"
SELF = "I draw it myself"
REDRAW_SOURCE_FACT = (
    "A picture from draw_scene_picture is drawn new in one step; a picture from "
    "draw_product_shots is drawn new from its one photo."
)
REDRAW_FROM_CUSTOMER = "from its saved shot and its customer's photo"
PART_FIX_CHOICE = (
    f"{PART_FIX_TOOL} redraws only the part of the product you name, from the shot's own "
    "photo (or the owner's photo, or the library photo you name in photo), and keeps everything "
    "else in the picture: the people, the place, the light and the product's place, size and angle."
)
PART_FIX_FACT = (
    f"{PART_FIX_CHOICE} It works on a picture whose product the picture model drew; a kept shop "
    "photo or a pasted real product already holds the real pixels."
)
FIX_FACTS = (
    f'"{PRODUCT_ONLY}": for a tiny product, code redraws just the small square around the '
    "product. It can change the product's shape, parts and colour. It cannot change its size "
    "or where it sits. "
    f'Everything else in the picture stays. "{PART_ONLY}" (with part and what): '
    f'{PART_FIX_CHOICE} "{WHOLE}": the whole picture is drawn new. Use it '
    "first when the product is in the wrong place or used the wrong way, and when the size is "
    "wrong or something else in the picture must change. "
    f"{REDRAW_SOURCE_FACT} "
    f'"{SELF}": code draws nothing and you draw the scene\'s starting picture with the tool you '
    f"choose. {BARE_FIRST_FACT}"
)
FIX_BLANK = f"fix is blank. Choose one: {FIX_FACTS}"
PART_BOX = (
    "The one wrong part of the product, in a few words, as the picture shows it (for example "
    '"the strap behind the ear"). When the whole product is another product, the whole product. '
    "The picture model reads only this short name beside the cut and the one photo: it cannot "
    "see library numbers."
)
WHAT_BOX = (
    'What must be true of that part, as the real product has it (for example "two blue button '
    'marks and no logo").'
)
PHOTO_BOX = (
    "Leave null to redraw the part from the shot's own photo. A library number here redraws "
    "it from that shop or customer photo, and the shot is checked against that "
    "photo from then on. The photo shows the product from the same side as the picture; "
    "a graphic with printed words gets its words copied."
)
PART_BLANK = "Give part: the name of the product part that looks wrong."
WHAT_BLANK = "Give what: what must be true of that part."
# Of a joined product (jobs.joined_pages), whose picture's check failed no item.
WHICH_PIECE = "This product is {pieces}. Give the full name of the one that looks wrong in {box}."
PART_TINY = f'This product is tiny. Choose "{PRODUCT_ONLY}" to fix its look.'
PART_REAL = (
    "This starting picture does not show a drawn product. Choose a real picture that shows "
    f'the product as it should appear, or choose "{WHOLE}" when the scene needs a new picture.'
)
PART_WAIT = (
    "The starting picture for scene {scene} stays as it is. {why} The scene still waits: answer "
    "check_product_look again with the fix that fits."
)
CHECK_PART_NO_PHOTO = (
    "No real photo was found showing that part from this side, so the picture model would "
    "make it up. Nothing was drawn or charged for a drawing. Change the shot with edit_scene "
    "to keep that part out of view: turn the product, frame closer on another part, or put "
    "something in front of it."
)
PART_NO_PHOTO = f"{CHECK_PART_NO_PHOTO} In your reply, tell the owner why the shot changed."
CHECK_PART_REAL = (
    "This starting picture does not show a drawn product. Keep a real picture that shows "
    "the product as it should appear, or draw the shot again when it needs a new picture."
)
CHECK_PART_TINY = (
    "This product is tiny. Its own product redraw already runs when a new drawing fails the "
    "product check. Change the shot or draw it again by a more exact way when needed."
)
CHECK_PART_HELP = (
    "Fix a named part of the product in a scene's current drawn starting picture. Use it "
    f"when the product is in the right place and use, but a part looks wrong. {PART_FIX_FACT}"
)
PART_PICK_UNAVAILABLE = "The photo check could not answer which real photo shows the part."
PART_INCOMPLETE = "The part fix could not finish. The scene's starting picture stays as it is."
PART_STALE = "The shot, its starting picture or the owner's request changed during the part fix."
PART_PHOTO_CHANGED = "Library photo {number} changed before the part fix. Pick the photo again."
PART_KEPT = (
    "Fixed the named part in scene {scene}: starting picture {picture}. The {way} fix copied "
    "library photo {photo} ({source}). The check on the new picture: {ruling}."
)
PART_PHOTO_OWNER = "attached by the owner"
PART_PHOTO_PICKED = "picked from the shop's photos"
PART_PHOTO_CUSTOMER = "a customer's photo picked for the fix"
PART_PHOTO_NAMED = "named by the Producer"
PART_PHOTO_SHOT = "saved as the shot's photo"
OWNER_SOURCE = "owner"
NAMED_SOURCE = "named"
SHOT_SOURCE = "shot"
PICKED_SOURCE = "picked"
CUSTOMER_SOURCE = "customer"
PART_PHOTO_SOURCE = {
    OWNER_SOURCE: PART_PHOTO_OWNER,
    NAMED_SOURCE: PART_PHOTO_NAMED,
    SHOT_SOURCE: PART_PHOTO_SHOT,
    PICKED_SOURCE: PART_PHOTO_PICKED,
    CUSTOMER_SOURCE: PART_PHOTO_CUSTOMER,
}
PART_WHOLE = "whole-picture"
PART_ZOOM = "zoomed-crop"
PART_CHECK_PHOTO = "The real photo used to fix the named part."
PART_SHOWN = "Starting picture {picture}, after fixing the named part"
# The redraw's words when the Producer gave none.
EXACT = "Make the product match the real product exactly."
NOT_FIXED = (
    "Nothing was drawn for scene {scene}: {why}.{saved} The scene still waits: answer "
    f'check_product_look again for scene {{scene}} with fix "{WHOLE}".'
)
NOT_FOUND = "the product was not found in scene {scene}'s starting picture"
NO_START = "scene {scene} has no starting picture yet"
NOT_DRAWN = (
    "scene {scene}'s starting picture wasn't drawn by draw_scene_picture or draw_product_shots "
    "(such as a fitted shop photo), so its product isn't redrawn"
)
BUSY = "scene {scene} has work in progress"
NEWER = "scene {scene} has a newer starting picture than the one redrawn"
NEWER_END = "scene {scene} has a newer end picture than the one redrawn"
KEPT = (
    "Code redrew only the product in scene {scene}'s starting picture: new starting picture "
    "{picture}; everything else in it stayed. The check on it: {ruling}."
)
END_KEPT = (
    "Its end picture was fixed the same way: end picture {picture}, made from the new "
    "starting picture. The check on it: {ruling}."
)
END_AGAIN = (
    "Its end picture could not be fixed this way: make it again with make_end_picture from "
    "the new starting picture."
)
ENLARGED = (
    "The product is tiny, so after the starting picture come the real photos enlarged on the "
    "product's main part, and the starting picture enlarged on the product the same way."
)
EDIT_TOOL = "edit_scene_picture"
END_TOOL = "make_end_picture"
CHANGE_LINE = "Change from the earlier picture: {change}"
NO_LOOK_LINE = (
    "This product has no look line: it couldn't be written from the photos, so code draws "
    "the product from the real photos alone. Answer check_product_look with look_line "
    '"right" and say what must change in the picture, or give the parts to write.'
)
NEXT_STEP = (
    "Next step: answer check_product_look for scene {scene} before redoing this scene's "
    "pictures. Compare the look line with the real photos: give each part that is wrong with "
    'its new words, or "right" when the look line is right and only this picture is wrong, '
    "with what must change in it, and how code fixes the picture (fix). Until then "
    "draw_scene_picture, edit_scene_picture, draw_product_shots and make_end_picture are "
    "refused for this scene."
)
NO_FILING = (
    "Scene {scene} has no filed change that says the product looks wrong and waits for this "
    "answer. File the owner's change with file_scene_change, product_looks_wrong true, first."
)
OUT_OF_DATE = (
    "A clip filmed from the old starting picture is out of date: film the scene again once "
    "the new pictures are there."
)
SELF_TOLD = (
    "Code drew nothing for scene {scene}: you chose to draw it yourself. Draw its starting "
    f"picture now. {OUT_OF_DATE}"
)
# In place of SELF_TOLD and after NEXT_STEP where the fix steps follow the answer: there the
# picture can be right and only the video wrong.
SELF_TOLD_WITH_STEPS = (
    "Code drew nothing for scene {scene}. If its starting picture is wrong, draw it now: a clip "
    "filmed from the old one is then out of date. If it is right, go on with the steps."
)
ONLY_THE_VIDEO = (
    "When the look line and the starting picture are both right and only the video is wrong, "
    f'answer "right" with fix "{SELF}" and say in picture_change what the video got wrong: '
    "nothing is drawn, and the answer gives the steps to fix the video."
)


def hand_over(scene: Scene, shown: Enlarged) -> tuple[str, list[Image]]:
    """What the filing's answer carries when its box says the product looks wrong: the look
    line's saved parts by name, the real photos that go as the product (as a drawing sends
    them), the scene's starting picture `shown` was made for, the enlarged pictures of a tiny
    product, and the next step."""
    job = scene.job
    product = job.product
    product.refresh_from_db()
    parts = product_look.saved_parts(product)
    if parts is None:
        told = NO_LOOK_LINE
    else:
        listed = "\n".join(
            f"- {name} ({label}): {getattr(parts, name).strip() or '(empty)'}"
            for name, label in product_look.PART_NAMES.items()
        )
        told = f"The look line's saved parts, by name:\n{listed}"
    pictures: list[Image] = []
    shot = one_photo(shown.picture) if shown.picture is not None else None
    if shot is not None:
        references = [(photo.library_number, photo.file) for photo in shot.checked_with]
    else:
        chosen = as_the_product.chosen(
            job, job.product_photos, colour=cut_and_send.planned_colour(scene)
        )
        references = [
            (item.number, as_the_product.sent_as(job, item).file) for item in chosen.photos
        ]
    for number, file in references:
        pictures.append(
            Image(label=f"Library photo {number}, a real photo of the product", key=file)
        )
    if pictures:
        told += (
            "\nThe real photos that go as the product: "
            + ", ".join(each.label.split(",")[0] for each in pictures)
            + "."
        )
    if shown.picture is not None:
        pictures.append(
            Image(label=f"Scene {scene.number}, starting picture", key=shown.picture.file)
        )
    if shown.pictures:
        told += f"\n{ENLARGED}"
        pictures.extend(shown.pictures)
    told += f"\n{NEXT_STEP.format(scene=scene.number)}"
    if fix_steps.answers_the_owner(scene):
        told += f" {ONLY_THE_VIDEO}"
    return told, pictures


@dataclass(frozen=True)
class Enlarged:
    """The scene's current starting picture, and the enlarged pictures shown with it."""

    picture: ProducedItem | None
    pictures: list[Image]


def enlarged(scene: Scene) -> Enlarged:
    """For a tiny product with guides (jobs.product_guides): each guide, and the scene's
    starting picture enlarged on the product, the same square as a guide; at a few dozen
    pixels the Producer cannot see which part is wrong. None when the product is not tiny,
    has no guide, or is not found in the picture. Makes model calls: run it out of the ad's
    lock. Never raises."""
    job = scene.job
    guides = product_guides.of_job(job)
    picture = product_look.current_starting_picture(scene.pk)
    if not guides or picture is None:
        return Enlarged(picture, [])
    every = joined_pages.pieces_of(job.product)
    zooms: list[Image] = []
    try:
        for at, piece in enumerate(every or [None]):
            own = [
                guide
                for guide in guides
                if piece is None or joined_pages.piece_with(every, guide.photo) == piece
            ]
            if not own:
                continue
            box = product_redraw.find(
                job,
                picture.file,
                [guide.file for guide in own],
                product_redraw.DRAWN,
                piece=piece.name if piece is not None else "",
            )
            if box is None:
                continue
            zoomed = file_store.save(
                f"look-check/{job.pk}/scene-{scene.number}-{picture.pk}-zoom"
                f"{f'-{at}' if at else ''}.png",
                product_guides.enlarge(product_guides.open_picture(picture.file), box),
            )
            zooms.append(
                Image(
                    label=f"Scene {scene.number}, starting picture, enlarged on the "
                    f"{piece.name if piece is not None else 'product'}",
                    key=zoomed,
                )
            )
    except Exception as error:
        logger.warning("Job %s: the starting picture wasn't enlarged: %s", job.pk, error)
        notices.post_notice(
            job,
            notices.LOOK_CHECK_ZOOM_FAILED,
            f"Scene {scene.number}'s starting picture wasn't enlarged on the product for the "
            f"look check: {error}",
            Message.Level.PROBLEM,
            scene=scene.number,
        )
        return Enlarged(picture, [])
    if not zooms:
        return Enlarged(picture, [])
    return Enlarged(
        picture,
        [
            *(
                Image(
                    label=f"Library photo {guide.photo}, enlarged on the product's main part",
                    key=guide.file,
                )
                for guide in guides
            ),
            *zooms,
        ],
    )


class CheckProductLook(AdTool):
    """Answer about the look line after filing an owner's change that says the product itself
    looks wrong in a scene. Give the look line parts that are wrong, each with its new words
    (every part you don't name stays as it is), or "right" when the look line is right and
    only this picture is wrong, and how the picture is fixed. Code saves the parts, then
    either redraws only the product in the scene's pictures before answering (a product
    redraw and its check), or redoes the scene's starting picture the way it was drawn (a
    drawing), with the real photos, the current look line and your picture change, and its
    end picture once the new start is in, or draws nothing when you draw it yourself."""

    name = one_agent_changes.CHECK_LOOK_TOOL
    scene: int
    look_line: Literal["right"] | list[LookPartChange] = Field(
        description='The look line parts that are wrong, each with its whole new words, or "right"'
        " when the look line is right and only this picture is wrong."
    )
    picture_change: str = Field(
        default="",
        description="What must change in the picture, in your words. Required when look_line "
        "is right.",
    )
    fix: (
        Literal[
            "fix only the product",
            "fix the named part",
            "draw the picture again",
            "I draw it myself",
        ]
        | None
    ) = Field(default=None, description=f"How code fixes the picture. {FIX_FACTS}")
    part: str = Field(default="", description=PART_BOX)
    what: str = Field(default="", description=WHAT_BOX)

    def run(self, call: ToolCall) -> str | ToolResult:
        if call.answer == "made" and call.result:
            return ToolResult(call.result, [Image(**each) for each in call.pictures])
        if self.fix is None:
            raise Refused(FIX_BLANK)
        fixing_part = self.fix == PART_ONLY
        right = self.look_line == RIGHT
        changes: dict[str, str] = {}
        twice: list[str] = []
        if right:
            if not fixing_part and not self.picture_change.strip():
                raise Refused(
                    "picture_change is empty. Say what must change in the picture when the "
                    "look line is right."
                )
        else:
            assert not isinstance(self.look_line, str)
            if not self.look_line:
                raise Refused(
                    'look_line is empty. Give each wrong part with its new words, or "right".'
                )
            changes, twice = look_changes(self.look_line)
        starting_to_fix: ProducedItem | None = None
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
            filing = one_agent_changes.waiting_look_check(scene)
            if filing is None:
                raise Refused(NO_FILING.format(scene=scene.number))
            if self.fix == PRODUCT_ONLY:
                starting_to_fix = product_look.current_starting_picture(scene.pk)
                if starting_to_fix is not None and drawn_from(starting_to_fix) is not None:
                    product_flags.refuse_another_drawing(
                        call, scene, product_flags.drawing_limit(scene)
                    )
                if joined_pages.pieces_of(scene.job.product) and not pieces.meant(
                    scene, self._words(changes), starting_to_fix.ruling if starting_to_fix else None
                ):
                    raise Refused(_which_piece(scene.job, "picture_change"))
            part_target = (
                PartTarget(
                    product_look.current_starting_picture(scene.pk),
                    filing,
                    scene.plan_print(),
                    timezone.now().isoformat(),
                    look_line_right=right,
                )
                if fixing_part
                else None
            )
            if part_target is not None and self.part.strip() and self.what.strip():
                if not _part_is_current(scene, part_target):
                    return _part_wait(
                        call, scene, [], part_target, PART_STALE, notices.PART_FIX_STALE
                    )
                if _part_can_redraw(scene, part_target.old):
                    product_flags.refuse_another_drawing(
                        call, scene, product_flags.drawing_limit(scene)
                    )
            job = scene.job
        if fixing_part:
            _require_part_boxes(call, scene, self.part, self.what)
        lines: list[str] = []
        if changes:
            # Out of the ad's lock: a look line still being written is waited for.
            unwritten = save_look_changes(job, changes)
            lines.append(
                f"Changed the look line's {', '.join(changes)}. The look line had not been "
                "written, so it now holds only these parts."
                if unwritten
                else f"Changed the look line's {', '.join(changes)}; every other part is as it was."
            )
            if twice:
                lines.append(f"{', '.join(twice)} was named twice, so the last words are kept.")
        else:
            lines.append("The look line stays as it is.")
        if part_target is not None:
            return _repair_part(
                call, scene, part_target, lines, part=self.part, what=self.what, ad=self.ad
            )
        fixed: Fixed | None = None
        if self.fix == PRODUCT_ONLY:
            # Out of the ad's lock: the redraw makes model calls.
            made = self._fix_product(scene, starting_to_fix, changes)
            if isinstance(made, str):
                # The look line changes stay saved; the scene still waits for an answer.
                saved = " The look line changes are saved." if changes else ""
                lines.append(NOT_FIXED.format(scene=scene.number, why=made, saved=saved))
                call.result = "\n".join(lines)
                call.answer = "made"
                call.save(update_fields=["result", "answer"])
                return call.result
            fixed = made
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
            filing = one_agent_changes.waiting_look_check(scene)
            if filing is None:
                raise Refused(NO_FILING.format(scene=scene.number))
            if fixed is not None and (why := _changed_meanwhile(scene, fixed)):
                # The redraw ran out of the lock: a picture made meanwhile is never replaced.
                saved = " The look line changes are saved." if changes else ""
                lines.append(NOT_FIXED.format(scene=scene.number, why=why, saved=saved))
                call.result = "\n".join(lines)
                call.answer = "made"
                call.save(update_fields=["result", "answer"])
                return call.result
            # One answer settles every waiting filing of the scene.
            AskedChangeFiling.objects.filter(
                coverage__scene=scene, product_looks_wrong=True, look_checked__isnull=True
            ).update(look_checked=call)
            filing.refresh_from_db()
            steps = _steps(scene, filing, picture_changes=self.fix != SELF) if right else ""
            starting = None
            if fixed is not None:
                kept, starting = _keep(scene, fixed, call)
                lines.append(kept)
            elif self.fix != SELF:
                lines.append(self._redo(call, scene, filing))
            if changes and (
                older := product_look.drawn_with_an_older_look(call.session, leave_out=scene.pk)
            ):
                lines.append(product_look.older_look_line(older))
            if self.fix == SELF:
                # The Producer draws the scene itself, with the tool it chooses: told last.
                self_told = SELF_TOLD_WITH_STEPS if steps else SELF_TOLD
                lines.append(self_told.format(scene=scene.number))
            call.result = "\n".join(lines)
            if starting is not None:
                call.result = one_agent_scenes.with_before_film_fact(scene, call.result)
                call.result += product_flags.told(starting)
            call.result = _with_steps(call.result, steps)
            call.answer = "made"
            shown = fixed.shown if fixed else []
            call.pictures = [{"label": each.label, "key": each.key} for each in shown]
            call.save(update_fields=["result", "answer", "pictures"])
        return ToolResult(call.result, shown)

    def _words(self, changes: dict[str, str]) -> str:
        """What must change in the product, for its redraw; blank when nothing was said."""
        looks = "; ".join(f"{name}: {text}" for name, text in changes.items())
        return " ".join(filter(None, [self.picture_change.strip(), looks]))

    def _fix_product(
        self, scene: Scene, old: ProducedItem | None, changes: dict[str, str]
    ) -> Fixed | str:
        """Redraw only the product's square in the scene's starting picture and in its newest
        end picture; nothing is saved yet. Why nothing was redrawn when the start wasn't."""
        job = scene.job
        if old is None or old.step is None:
            return NO_START.format(scene=scene.number)
        if drawn_from(old) is None:
            return NOT_DRAWN.format(scene=scene.number)
        colour = cut_and_send.planned_colour(scene)
        words = self._words(changes)
        of = pieces.meant(scene, words, old.ruling)
        words = words or EXACT
        start_step = old.step
        shot = one_photo(old)
        photos = shot.checked_with if shot else evidence_photos(old)

        def checked_start(key: str) -> dict[str, Any]:
            return check(
                job,
                key,
                photos,
                scene_step=start_step,
                colour=colour,
                starting=scene,
                making="starting picture",
                drawn=shot is not None,
                redrawn_from=old.file,
            )

        start = pieces.redraw_asked(
            scene,
            old.file,
            dict(old.ruling or {}),
            photos,
            of=of,
            recheck=checked_start,
            colour=colour or "",
            words=words,
            source=shot.source if shot else None,
        )
        if start.record is None or "skipped" in start.record:
            why = str((start.record or {}).get("skipped", "nothing was redrawn"))
            return (
                NOT_FOUND.format(scene=scene.number)
                if why == product_redraw.NOT_FOUND
                else f"the product redraw was skipped ({why})"
            )
        end_fixed: product_redraw.Redrawn | None = None
        end = newest_for(old)
        if end is not None and end.step is not None:
            end_step = end.step
            end_source = end.made_from or old
            end_shot = one_photo(end_source)
            end_photos = end_shot.checked_with if end_shot else evidence_photos(end_source)
            passed = (
                start.file
                if end_shot is None and (start.ruling or {}).get("status") == "passed"
                else None
            )

            def checked_end(key: str) -> dict[str, Any]:
                return check(
                    job,
                    key,
                    end_photos,
                    scene_step=end_step,
                    colour=colour,
                    for_owner=False,
                    passed_start=passed,
                    drawn=end_shot is not None,
                    redrawn_from=end.file,
                )

            end_fixed = pieces.redraw_asked(
                scene,
                end.file,
                dict(end.ruling or {}),
                end_photos,
                of=of,
                recheck=checked_end,
                colour=colour or "",
                words=words,
                source=end_shot.source if end_shot else None,
            )
        return Fixed(old, start, end, end_fixed)

    def _redo(self, call: ToolCall, scene: Scene, filing: AskedChangeFiling) -> str:
        """Start the scene's starting picture again the way it was drawn; what is told."""
        old = product_look.current_starting_picture(scene.pk)
        if old is None:
            return f"Scene {scene.number} has no starting picture yet, so nothing was redrawn."
        found = drawn_from(old)
        if found is None:
            return _not_redone(
                scene,
                f"Scene {scene.number}'s starting picture wasn't drawn by draw_scene_picture or "
                "draw_product_shots, so code redrew nothing. Draw it again yourself. "
                + BARE_FIRST_FACT,
            )
        root, edits = found
        change = " ".join(
            each.strip() for each in [*edits, self.picture_change] if each and each.strip()
        )
        photo = one_photo(old)
        replacement = photo.source if photo is not None and photo.replaced else None
        try:
            with transaction.atomic():
                if root.tool == product_shots.SHOT_TOOL:
                    how = (
                        REDRAW_FROM_CUSTOMER
                        if photo is not None and photo.source.customer_photo
                        else "from its saved shot and its one shop photo"
                    )
                    earlier = str(root.arguments.get("change") or "").strip()
                    _shot(
                        call,
                        self.ad,
                        root,
                        " ".join(filter(None, [earlier, change])),
                        photo_this_way=photo.source.library_number if photo is not None else None,
                        source_file=photo.source.file if photo is not None else "",
                        replacement=replacement,
                    )
                else:
                    how = "from its saved request, with the real photos and the current look line"
                    _draw(call, scene, root, change, replacement=replacement)
        except Refused as refusal:
            refusal.record_after_rollback()
            return _not_redone(scene, f"Nothing was drawn for scene {scene.number}: {refusal}")
        told = (
            f"Started scene {scene.number}'s starting picture again {how}"
            + (" and your picture change" if self.picture_change.strip() else "")
            + ". It arrives, checked, like any redone picture."
        )
        end = newest_for(old)
        if end is not None and (form := (end.sent or {}).get("form")):
            filing.end_change = form
            filing.save(update_fields=["end_change"])
            told += (
                " Its end picture is made again from the new starting picture, with the same "
                "end change, once the new starting picture is in."
            )
        return f"{told} {OUT_OF_DATE}"


class FixProductPart(AdTool):
    __doc__ = CHECK_PART_HELP
    name = PART_FIX_TOOL

    scene: int
    part: str = Field(default="", description=PART_BOX)
    what: str = Field(default="", description=WHAT_BOX)
    photo: StrictInt | None = Field(default=None, description=PHOTO_BOX)

    def run(self, call: ToolCall) -> ToolResult:
        if call.answer == "made" and call.result:
            return ToolResult(call.result, [Image(**each) for each in call.pictures])
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
            try:
                one_agent_changes.refuse_until_look_checked(scene)
                one_agent_scenes.require_idle_scene(scene)
            except Refused as error:
                raise product_flags.ProductFlagRefused(
                    scene,
                    str(error),
                    notices.PART_FIX_INELIGIBLE,
                    f"Part-fix call {call.pk} refused on scene {scene.number}: {error}",
                ) from error
            old = product_look.current_starting_picture(scene.pk)
            target = PartTarget(old, None, scene.plan_print(), timezone.now().isoformat())
            if self.part.strip() and self.what.strip() and _part_can_redraw(scene, old):
                product_flags.refuse_another_drawing(
                    call, scene, product_flags.drawing_limit(scene)
                )
        _require_part_boxes(call, scene, self.part, self.what)
        named = _named_repair_photo(scene, self.photo) if self.photo is not None else None
        return _repair_part(
            call, scene, target, [], part=self.part, what=self.what, ad=self.ad, named=named
        )


@dataclass(frozen=True)
class NamedRepairPhoto:
    row: int
    photo: SelectedPhoto


def _named_repair_photo(
    scene: Scene, number: int, *, expected: NamedRepairPhoto | None = None
) -> NamedRepairPhoto:
    photo, why = product_shots._starting_photo(scene, number, repair_reference=True)
    if photo is not None:
        row = (
            scene.job.product.library.filter(number=number, file=photo.original_file or photo.file)
            .values_list("pk", flat=True)
            .first()
        )
        if row is not None:
            found = NamedRepairPhoto(row, photo)
            if expected is None or found == expected:
                return found
        why = PART_PHOTO_CHANGED.format(number=number)
    if why == product_shots.START_PHOTO_UNAVAILABLE:
        why = library_items.outside_ad_library(scene.job, [number], shop_photos_only=True)
    notices.post_notice(
        scene.job, notices.PART_FIX_PHOTO_UNAVAILABLE, why, Message.Level.INFO, scene=scene.number
    )
    raise Refused(why)


def _require_part_boxes(call: ToolCall, scene: Scene, part: str, what: str) -> None:
    if part.strip() and what.strip():
        return
    missing = PART_BLANK if not part.strip() else WHAT_BLANK
    notices.post_notice(
        scene.job,
        notices.PART_FIX_BLANK,
        f"Part-fix call {call.pk}: {missing}",
        Message.Level.INFO,
        scene=scene.number,
    )
    raise Refused(missing)


def _part_can_redraw(scene: Scene, old: ProducedItem | None) -> bool:
    return old is not None and _drawn_product(old) and not tiny_product.job_is_tiny(scene.job)


@dataclass(frozen=True)
class PartTarget:
    old: ProducedItem | None
    filing: AskedChangeFiling | None
    plan: str
    started_at: str
    look_line_right: bool = False


def _steps(scene: Scene, filing: AskedChangeFiling, *, picture_changes: bool) -> str:
    """The fix steps an answer that found the look line right gives, in a clothes ad."""
    if not fix_steps.answers_the_owner(scene):
        return ""
    return fix_steps.after_the_look_check(scene, filing, picture_changes=picture_changes)


def _with_steps(answer: str, steps: str) -> str:
    """Put the steps before the guidance that closes a new picture's answer, which is known by
    being the last text."""
    return with_picture_answer_detail(answer, steps, separator="\n\n") if steps else answer


def _part_is_current(scene: Scene, target: PartTarget) -> bool:
    current = product_look.current_starting_picture(scene.pk)
    filing = one_agent_changes.waiting_look_check(scene)
    if (
        current != target.old
        or (current is not None and target.old is not None and current.file != target.old.file)
        or filing != target.filing
        or (
            filing is not None
            and target.filing is not None
            and filing.owner_message_id != target.filing.owner_message_id
        )
        or scene.plan_print() != target.plan
    ):
        return False
    try:
        one_agent_scenes.require_idle_scene(scene)
    except Refused:
        return False
    return True


def _repair_part(
    call: ToolCall,
    scene: Scene,
    target: PartTarget,
    lines: list[str],
    *,
    part: str,
    what: str,
    ad: int | None,
    named: NamedRepairPhoto | None = None,
) -> ToolResult:
    with one_at_a_time(OWNER_PART_REPAIR_LOCK, str(scene.pk)):
        call.refresh_from_db(fields=["answer", "result", "pictures"])
        if call.answer == "made" and call.result:
            return ToolResult(call.result, [Image(**each) for each in call.pictures])
        try:
            return _repair_locked(
                call, scene, target, lines, part=part, what=what, ad=ad, named=named
            )
        except PartTargetChanged:
            return _part_wait(call, scene, lines, target, PART_STALE, notices.PART_FIX_STALE)


def _repair_reference(
    job: Job,
    old: ProducedItem,
    part: str,
    owner: Message | None,
    named: NamedRepairPhoto | None,
    *,
    retry_call: int,
    piece: joined_pages.Piece | None = None,
) -> tuple[SelectedPhoto | None, str]:
    """The photo the part is redrawn from, and whose choice it was. Of a joined product the
    part is on `piece`; None there offers the photos of every piece."""
    attached = _attached(job, owner)
    saved_item = None
    saved_source = None
    if not attached:
        if named is not None:
            return named.photo, NAMED_SOURCE
        saved_source = _shot_source(job, old, piece)
        if saved_source is not None:
            number = saved_source.library_number
            if number is None or not part_photos.has_customer_fallback(job, number):
                return saved_source, SHOT_SOURCE
            row = job.product.library.filter(
                number=number, file=saved_source.original_file or saved_source.file
            ).first()
            if row is None:
                return saved_source, SHOT_SOURCE
            saved_item = entry(row).model_copy(update={"file": saved_source.file})

    item = part_photos.pick_or_raise(
        job, old.file, part, owner, retry_call=retry_call, saved=saved_item, piece=piece
    )
    source = OWNER_SOURCE if attached else PICKED_SOURCE
    if item is None:
        return None, source
    if (
        saved_source is not None
        and item.number == saved_source.library_number
        and item.file == saved_source.file
    ):
        return saved_source, SHOT_SOURCE
    customer = isinstance(item.source, CustomerPhoto)
    return (
        SelectedPhoto(
            file=item.file,
            line=PART_CHECK_PHOTO,
            library_number=item.number,
            customer_photo=customer,
        ),
        CUSTOMER_SOURCE if customer else source,
    )


def _attached(job: Job, owner: Message | None) -> bool:
    return (
        owner is not None
        and owner.session_id == job.session_id
        and owner.role == Message.Role.USER
        and owner.attachments.filter(kind=Attachment.Kind.PICTURE).exists()
    )


def _shot_source(
    job: Job, old: ProducedItem, piece: joined_pages.Piece | None
) -> SelectedPhoto | None:
    """The one photo the shot was drawn from; of a joined product, its photo of `piece`."""
    shot = one_photo(old)
    every = joined_pages.pieces_of(job.product)
    if shot is None or not every:
        return shot.source if shot is not None else None
    return next(
        (
            photo
            for photo in shot.checked_with
            if joined_pages.piece_with(every, photo.library_number) == piece
        ),
        None,
    )


def _which_piece(job: Job, box: str) -> str:
    names = joined_pages.names_of(joined_pages.pieces_of(job.product))
    return WHICH_PIECE.format(pieces=names, box=box)


class PartTargetChanged(Refused):
    """A repair should stop before the next paid request because its shot changed."""


def _repair_locked(
    call: ToolCall,
    scene: Scene,
    target: PartTarget,
    lines: list[str],
    *,
    part: str,
    what: str,
    ad: int | None,
    named: NamedRepairPhoto | None,
) -> ToolResult:
    def current_scene() -> Scene:
        try:
            return one_agent_scenes.locked_scene(call, scene.number, ad=ad, needs_clip=False)
        except Refused as error:
            raise PartTargetChanged(PART_STALE) from error

    def preflight(*, require_eligible: bool = False) -> None:
        with transaction.atomic():
            locked = current_scene()
            if not _part_is_current(locked, target):
                raise PartTargetChanged(PART_STALE)
            eligible = _part_can_redraw(locked, target.old)
            if require_eligible and not eligible:
                raise PartTargetChanged(PART_STALE)
            if eligible:
                product_flags.refuse_another_drawing(
                    call, locked, product_flags.drawing_limit(locked)
                )

    preflight()
    old = target.old
    if old is None or old.step is None or not _drawn_product(old):
        return _part_wait(
            call,
            scene,
            lines,
            target,
            PART_REAL if target.filing else CHECK_PART_REAL,
            notices.PART_FIX_INELIGIBLE,
        )
    if tiny_product.job_is_tiny(scene.job):
        return _part_wait(
            call,
            scene,
            lines,
            target,
            PART_TINY if target.filing else CHECK_PART_TINY,
            notices.PART_FIX_INELIGIBLE,
        )

    owner_message = target.filing.owner_message if target.filing else None
    moment = "owner" if owner_message else "check"
    repair_target: dict[str, object] = {
        "picture": old.pk,
        "file": old.file,
        "filing": target.filing.pk if target.filing else None,
        "plan": target.plan,
    }
    edits = call.model_calls.filter(handoff__details__owner_part_repair__isnull=False)
    if edits.exclude(handoff__details__owner_part_repair__target__contains=repair_target).exists():
        raise PartTargetChanged(PART_STALE)
    every = joined_pages.pieces_of(scene.job.product)
    piece: joined_pages.Piece | None = None
    if every and named is None:
        # Named in the words, else the one the check failed; two or none leaves it to the photo.
        meant = pieces.meant(scene, f"{part} {what}", old.ruling)
        piece = meant[0] if len(meant) == 1 else None
        if piece is None and _attached(scene.job, owner_message):
            return _part_wait(call, scene, lines, target, _which_piece(scene.job, "part"))
    try:
        preflight(require_eligible=True)
        with nullcontext() if owner_message is not None else charged_to(None):
            photo, source = _repair_reference(
                scene.job,
                old,
                part.strip(),
                owner_message,
                named,
                retry_call=call.pk,
                piece=piece,
            )
    except part_photos.PickUnavailable:
        return _part_wait(call, scene, lines, target, PART_PICK_UNAVAILABLE)
    if photo is not None:
        preflight(require_eligible=True)
        if source == NAMED_SOURCE:
            assert named is not None and photo.library_number is not None
            _named_repair_photo(scene, photo.library_number, expected=named)
            if photo.customer_photo:
                prepared, why = product_shots._starting_photo(
                    scene, photo.library_number, clean=True, repair_reference=True
                )
                if prepared is None:
                    return _part_wait(
                        call, scene, lines, target, why, notices.PART_FIX_PHOTO_UNAVAILABLE
                    )
                photo = prepared
        if every and piece is None:
            piece = joined_pages.piece_with(every, photo.library_number)
        if piece is not None and source == OWNER_SOURCE:
            # The owner's photo is on no page, so its number names no item.
            photo = photo.model_copy(update={"piece": piece.name})
        repair_target["photo"] = photo.file
        if edits.exclude(handoff__details__owner_part_repair__target=repair_target).exists():
            raise PartTargetChanged(PART_STALE)
        with checked_before_paid_work(lambda _: preflight(require_eligible=True)):
            fixed = part_fix.fix_part(
                scene.job,
                old.file,
                photo=photo.file,
                part=part,
                what=what,
                photo_number=photo.library_number,
                scene=scene.number,
                edit=RepairEdits(call, repair_target),
                alone=joined_pages.alone(every, piece) if piece is not None else None,
            )
        if not fixed.key:
            # The repair engine already recorded why the attempt failed.
            return _part_wait(call, scene, lines, target, PART_INCOMPLETE)
        preflight(require_eligible=True)
        shot = one_photo(old)
        # A joined product's other pieces are still checked, each from its own photo.
        evidence = shot.checked_with if shot is not None else evidence_photos(old)
        beside = [
            other.photos[0].model_copy(update={"piece": other.name})
            for other in pieces.every(scene, evidence if every else [])
            if other.piece != piece
        ]
        ruling = check(
            scene.job,
            fixed.key,
            [photo, *beside],
            scene_step=old.step,
            starting=scene,
            colour=cut_and_send.planned_colour(scene),
            making="starting picture",
            drawn=source == NAMED_SOURCE or shot is not None,
            redrawn_from=old.file,
        )
    with transaction.atomic():
        scene = current_scene()
        if not _part_is_current(scene, target):
            raise PartTargetChanged(PART_STALE)
        if target.filing is not None:
            AskedChangeFiling.objects.filter(
                coverage__scene=scene, product_looks_wrong=True, look_checked__isnull=True
            ).update(look_checked=call)
        steps = (
            _steps(scene, target.filing, picture_changes=True)
            if target.filing is not None and target.look_line_right
            else ""
        )
        if photo is None:
            notices.post_notice(
                scene.job,
                notices.PART_FIX_NO_REFERENCE,
                f"No reference for the part fix at the {moment} step in scene {scene.number}.",
                Message.Level.INFO,
                scene=scene.number,
            )
            return _part_answer(
                call,
                [
                    *lines,
                    _with_steps(PART_NO_PHOTO if owner_message else CHECK_PART_NO_PHOTO, steps),
                ],
            )
        photo_record = photo.model_dump(exclude_none=True)
        repair_record = {
            **fixed.record,
            "photo": {"file": photo.file, "number": photo.library_number, "from": source},
            "owner_photo": source == OWNER_SOURCE,
            "moment": moment,
        }
        if source == NAMED_SOURCE:
            repair_record["check_photo"] = photo_record
        repaired = _new_version(
            old,
            product_redraw.Redrawn(fixed.key, ruling),
            made_from=old.made_from,
            extra_sent={
                "part_fix": repair_record,
                "photos": [photo_record, *(e.model_dump(exclude_none=True) for e in beside)],
                "product_flag_started_at": target.started_at,
            },
        )
        source_words = PART_PHOTO_SOURCE[source]
        notices.post_notice(
            scene.job,
            notices.PART_FIX_RAN,
            f"Part fix at the {moment} step in scene {scene.number}: {fixed.way}, "
            f"photo {photo.library_number} ({source_words}).",
            Message.Level.INFO,
            scene=scene.number,
        )
        lines.append(
            PART_KEPT.format(
                scene=scene.number,
                picture=repaired.pk,
                way=PART_WHOLE if fixed.way == part_fix.WHOLE else PART_ZOOM,
                photo=photo.library_number,
                source=source_words,
                ruling=json.dumps(ruling),
            )
        )
        if newest_for(old) is not None:
            lines.append(END_AGAIN)
        lines.append(OUT_OF_DATE)
        still_flagged = product_redraw.is_product_flag(ruling)
        if still_flagged:
            notices.post_notice(
                scene.job,
                notices.PART_FIX_STILL_FLAGGED,
                f"Picture {repaired.pk} still failed the product check after the {moment} "
                "part fix.",
                Message.Level.INFO,
                scene=scene.number,
            )
        answer = one_agent_scenes.with_before_film_fact(scene, "\n".join(lines))
        answer += product_flags.told(repaired, after_part_repair=True)
        if still_flagged:
            answer += f"\n\n{PART_STILL_FLAGGED}"
        return _part_answer(call, [_with_steps(answer, steps)], repaired)


def _drawn_product(picture: ProducedItem) -> bool:
    if drawn_from(picture) is None:
        return False
    while True:
        how = ((picture.sent or {}).get("form") or {}).get("how")
        if how in ("cropped", "extended", draw_around.HOW, new_place_photo.HOW):
            return False
        if small_in_frame.holds_real_product(picture.ruling):
            return False
        step = picture.step
        if step is None or step.tool_call.tool != EDIT_TOOL or step.picture is None:
            return True
        picture = step.picture


def _part_wait(
    call: ToolCall,
    scene: Scene,
    lines: list[str],
    target: PartTarget,
    why: str,
    kind: notices.Kind | None = None,
) -> ToolResult:
    if kind is not None:
        notices.post_notice(
            scene.job,
            kind,
            f"Part-fix call {call.pk}: {why}",
            Message.Level.INFO,
            scene=scene.number,
        )
    return _part_answer(
        call, [*lines, PART_WAIT.format(scene=scene.number, why=why) if target.filing else why]
    )


def _part_answer(
    call: ToolCall, lines: list[str], picture: ProducedItem | None = None
) -> ToolResult:
    shown = (
        [Image(label=PART_SHOWN.format(picture=picture.pk), key=picture.file)] if picture else []
    )
    call.result = "\n".join(lines)
    call.answer = "made"
    call.pictures = [{"label": each.label, "key": each.key} for each in shown]
    call.save(update_fields=["result", "answer", "pictures"])
    return ToolResult(call.result, shown)


@dataclass(frozen=True)
class Fixed:
    """The product redrawn in a scene's starting picture (`old`) and, when it has one, in its
    newest end picture (`end`), before they are kept."""

    old: ProducedItem
    start: product_redraw.Redrawn
    end: ProducedItem | None
    end_fixed: product_redraw.Redrawn | None

    @property
    def shown(self) -> list[Image]:
        """The patch before (enlarged), the patch after, and the whole picture after."""
        record = self.start.record or {}
        label = f"Scene {self.old.scene.number if self.old.scene else ''} starting picture"
        return [
            Image(label=f"{label}, before: the product enlarged", key=record["patch"]),
            Image(
                label=f"{label}, after: the product redrawn",
                key=record["tries"][record["kept_try"]],
            ),
            Image(label=f"{label}, after, whole", key=self.start.file),
        ]


def _changed_meanwhile(scene: Scene, fixed: Fixed) -> str:
    """Why the redrawn pictures can't be kept: the scene got work in progress or a newer
    starting picture while they were redrawn; blank when they can."""
    try:
        one_agent_scenes.require_idle_scene(scene)
    except Refused:
        return BUSY.format(scene=scene.number)
    current = product_look.current_starting_picture(scene.pk)
    if current is None or current.pk != fixed.old.pk:
        return NEWER.format(scene=scene.number)
    if fixed.end is not None and newest_for(fixed.old) != fixed.end:
        return NEWER_END.format(scene=scene.number)
    return ""


def _keep(scene: Scene, fixed: Fixed, call: ToolCall) -> tuple[str, ProducedItem]:
    """Keep the redrawn pictures as the scene's newest ones; what the Producer is told."""
    start = _new_version(
        fixed.old,
        fixed.start,
        made_from=fixed.old.made_from,
        flag_started_at=(call.started_at or call.created_at).isoformat(),
    )
    end: ProducedItem | None = None
    told = KEPT.format(scene=scene.number, picture=start.pk, ruling=json.dumps(start.ruling))
    if fixed.end is not None:
        if fixed.end_fixed is not None and fixed.end_fixed.file != fixed.end.file:
            end = _new_version(fixed.end, fixed.end_fixed, made_from=start)
            told += " " + END_KEPT.format(picture=end.pk, ruling=json.dumps(end.ruling))
        else:
            told += f" {END_AGAIN}"
    # Kept, never posted: the Producer posts them if it wants the owner to see them (#1761).
    unseen = [show_pictures.unposted(each) for each in (start, end) if each]
    return f"{told} {OUT_OF_DATE} {' '.join(unseen)}", start


def _new_version(
    item: ProducedItem,
    redrawn: product_redraw.Redrawn,
    *,
    made_from: ProducedItem | None,
    flag_started_at: str | None = None,
    extra_sent: dict[str, Any] | None = None,
) -> ProducedItem:
    """A new version of the picture `item` with the redrawn file, the redraw's record and the
    check on it; it keeps the step that drew `item`, so a later redo finds its drawing."""
    version = (
        ProducedItem.objects.filter(scene=item.scene, kind=item.kind).aggregate(
            last=Max("version")
        )["last"]
        or 0
    ) + 1
    return ProducedItem.objects.create(
        job=item.job,
        scene=item.scene,
        step=item.step,
        kind=item.kind,
        made_from=made_from,
        person=item.person,
        cast_name=item.cast_name,
        file=redrawn.file,
        version=version,
        text=item.text,
        change=item.change,
        ruling=redrawn.ruling,
        sent={
            **(item.sent or {}),
            "product_redraw": redrawn.record,
            "redrawn_from": item.pk,
            **({"product_flag_started_at": flag_started_at} if flag_started_at is not None else {}),
            **(extra_sent or {}),
        },
    )


def _not_redone(scene: Scene, told: str) -> str:
    """Record that code redid nothing after a look check, and give what the Producer is told."""
    notices.post_notice(
        scene.job,
        notices.LOOK_CHECK_REDO_NOT_STARTED,
        told,
        Message.Level.PROBLEM,
        scene=scene.number,
    )
    return told


def drawn_from(picture: ProducedItem) -> tuple[ToolCall, list[str]] | None:
    """The draw_scene_picture or product-shot call a starting picture comes from, following
    its edits back, and each edit's change in order; None for a picture not drawn."""
    edits: list[str] = []
    while picture.step is not None:
        made_by = picture.step.tool_call
        if made_by.tool == EDIT_TOOL and picture.step.picture is not None:
            edits.insert(0, str(made_by.arguments.get("change") or ""))
            picture = picture.step.picture
            continue
        if made_by.tool in (DRAW_PURPOSE, product_shots.SHOT_TOOL):
            return made_by, edits
        return None
    return None


def _shot(
    call: ToolCall,
    ad: int | None,
    root: ToolCall,
    change: str,
    *,
    photo_this_way: int | None,
    source_file: str = "",
    replacement: SelectedPhoto | None,
) -> None:
    """Redo a product shot from its saved group and index with the change, as
    draw_product_shots' redo does."""
    shot = product_shots.ShotPicture.model_validate(root.arguments)
    product_shots._start_shot(
        call,
        ad,
        shot.wide,
        shot.index,
        change,
        photo_this_way=photo_this_way if photo_this_way is not None else shot.photo_this_way,
        source_file=source_file,
        replacement=replacement,
    )


def _draw(
    call: ToolCall,
    scene: Scene,
    root: ToolCall,
    change: str,
    *,
    replacement: SelectedPhoto | None,
) -> None:
    """Draw a drawn picture again from its saved request, with the picture change."""
    arguments = dict(root.arguments)
    arguments.pop(REPLACEMENT_PHOTO, None)
    if change:
        arguments["description"] = (
            f"{arguments.get('description', '')}\n{CHANGE_LINE.format(change=change)}"
        )
    tool = one_agent_scenes.DrawScenePicture.model_validate(arguments)
    if replacement is not None:
        arguments[REPLACEMENT_PHOTO] = replacement.model_dump(exclude_none=True)
    child = ToolCall.objects.create(
        session=call.session,
        job=scene.job,
        agent=PRODUCT_SHOT_AGENT,
        tool=DRAW_PURPOSE,
        call_id=f"{call.call_id}~{scene.number}",
        arguments=arguments,
        read_up_to=call.read_up_to,
        started_at=timezone.now(),
        turn_stamp=call.turn_stamp,
    )
    locked = one_agent_scenes.locked_scene(child, scene.number, ad=tool.ad, needs_clip=False)
    product_flags.refuse_another_drawing(call, locked, product_flags.drawing_limit(locked))
    one_agent_scenes.require_idle_scene(locked)
    run, filing = one_agent_scenes.run_for_making(child, locked)
    if run is not None and run.starting_pictures >= run.starting_picture_limit:
        raise Refused(lifecycle.picture_tries_used_up(run, "starting"))
    tool.references(locked, replacement=replacement)
    one_agent_scenes.start_making_step(
        child,
        locked,
        SceneStep.Kind.DRAW_SCENE_PICTURE,
        run=run,
        note=change or tool.description,
        filing=filing,
    )
    child.result = f"Started scene {locked.number}'s starting picture again."
    child.answer = "made"
    child.finished_at = timezone.now()
    child.save(update_fields=["result", "answer", "finished_at"])


def after_redrawn(step: SceneStep, made: ProducedItem | None) -> str:
    """Once a starting picture check_product_look started is in, start its end picture again
    from it with the end change the replaced one was made with; what the Producer is told."""
    call = step.tool_call
    if made is None or call.agent != PRODUCT_SHOT_AGENT or "~" not in call.call_id:
        return ""
    scene = step.scene
    filing = (
        AskedChangeFiling.objects.filter(
            look_checked__session_id=call.session_id,
            look_checked__call_id=call.call_id.split("~")[0],
            coverage__scene=scene,
        )
        .exclude(end_change={})
        .first()
    )
    if filing is None:
        return ""
    form = dict(filing.end_change)
    filing.end_change = {}
    filing.save(update_fields=["end_change"])
    run = call.scene_run
    if run is None or Job.with_dropped.get(pk=scene.job_id).dropped_at is not None:
        return ""
    again = (
        f"make it with make_end_picture from this picture, change {form['change']!r}, if the "
        "scene still needs it."
    )
    if on_hold(call.session):
        # Never start paid work while the owner's pause holds the chat.
        return " " + _not_redone(
            scene, f"Its end picture wasn't made again, as the owner paused the work: {again}"
        )
    if run.end_pictures >= run.end_picture_limit:
        return " " + _not_redone(
            scene,
            f"Its end picture wasn't made again: {lifecycle.picture_tries_used_up(run, 'end')}",
        )
    # This step is done; it is saved as finished right after this answer.
    SceneStep.objects.filter(pk=step.pk).update(status=SceneStep.Status.FINISHED)
    child = ToolCall.objects.create(
        session=call.session,
        job=scene.job,
        agent=PRODUCT_SHOT_AGENT,
        tool=END_TOOL,
        call_id=f"{call.call_id}~end",
        arguments={
            "ad": call.arguments.get("ad"),
            "scene": scene.number,
            "picture": made.pk,
            "change": form["change"],
            "keep": form.get("keep", []),
        },
        read_up_to=call.read_up_to,
        started_at=timezone.now(),
        turn_stamp=call.turn_stamp,
    )
    try:
        with transaction.atomic():
            one_agent_scenes.start_making_step(
                child,
                scene,
                SceneStep.Kind.END_SCENE_PICTURE,
                run=run,
                note=form["change"],
                picture=made,
            )
    except Refused as refusal:
        child.delete()
        return " " + _not_redone(
            scene, f"Its end picture wasn't made again: {refusal} Otherwise {again}"
        )
    child.result = f"Started scene {scene.number}'s end picture again."
    child.answer = "made"
    child.finished_at = timezone.now()
    child.save(update_fields=["result", "answer", "finished_at"])
    return (
        " Code started its end picture again from this picture, with the same end change; "
        "it arrives on its own."
    )
