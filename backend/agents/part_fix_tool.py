"""Prototype fix 8, the wiring (design thread "Get drawn products right in custom ads"): redraw
only the wrong part of a product the picture model drew, from ONE real photo of that part.

Two moments reach it. (a) Our picture check fails a drawn starting picture on the product: the
Producer calls fix_product_part. (b) The owner says the product looks wrong: check_product_look
with fix "redraw the wrong part" (agents/look_check.py). Either way the Producer names the part
and what must be true of it; code picks the photo (the owner's photo on the filing, else one
vision call over the real photos) and the way (agents/scene_agent/part_fix.py:fix_part), then
checks the new picture as after any new picture and keeps it as the scene's newest starting
picture. It runs only on a picture whose product the picture model drew, never on a tiny
product (the live tiny fix stays), and not again on a shot whose part-fixed picture was failed
on the product as its plan stands."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.db.models import Max
from pydantic import Field

from chat.models import Attachment, Message
from gateway.types import Image
from jobs import cut_and_send, library_items, notices, product_look, tiny_product
from jobs.models import ProducedItem, Scene

from . import one_agent_changes, one_agent_scenes, show_pictures
from .loop import Refused, ToolResult
from .models import AskedChangeFiling, ToolCall
from .producer_common import AdTool
from .scene_agent import part_fix, product_flags, product_redraw
from .scene_agent.make_end_picture import newest_for
from .scene_agent.photos import SelectedPhoto, check_photos, evidence_photos, one_photo
from .scene_agent.picture_check import check

logger = logging.getLogger(__name__)

TOOL = "fix_product_part"
CHECK = "check"
OWNER = "owner"

PART_BOX = (
    "The one wrong part of the product, in a few words, as the picture shows it (for example "
    '"the strap behind the ear"). When the whole product is another product, the whole product. '
    "The picture model reads only this short name beside the cut and the one photo: it cannot "
    "see library numbers."
)
PHOTO_BOX = (
    "Leave null to redraw the part from the shop photo the shot was drawn from. A library "
    "number here redraws it from that photo instead, and the shot is checked against that "
    "photo from then on. The photo shows the product from the same side as the picture; a "
    "graphic with printed words gets its words copied."
)
WHAT_BOX = (
    "What must be true of that part, as the real product has it (for example "
    '"two blue button marks and no logo").'
)
PART_BLANK = "part is empty. Name the one wrong part of the product, in a few words."
WHAT_BLANK = "what is empty. Say what must be true of that part, as the real product has it."

# Told where the Producer picks a fix (check_product_look's fix box, and the first product flag).
PLACE_FIRST_FACT = (
    "The part fix keeps the product where it is and how it is used, so it cannot fix a product "
    "in the wrong place or used the wrong way. Fix that first: draw the picture again, starting "
    "from the shop's photo of that use when one shows it. If the new picture is right, use it; "
    "if only the product's look is still wrong, then fix the part."
)
PART_FIX_FACT = (
    f"{TOOL} redraws only the part of the product you name, from the shot's own shop photo (or "
    "the owner's photo, or the library photo you name in photo), and keeps everything "
    "else in the picture: the people, the place, the light and the product's place, size and "
    "angle. It works on a picture whose product the picture model drew; a kept shop photo or a "
    "pasted real product already holds the real pixels."
)
FIRST_FLAG_PART_LINE = (
    f"This picture's product was drawn by the picture model, so the next try may also be "
    f"{TOOL}: {PART_FIX_FACT} {PLACE_FIRST_FACT}"
)
AFTER_PART_FIX_FLAG = (
    "The check still fails the product after the part fix. Redrawing the same shot again mostly "
    "gives the same fault, so the shot changes now. "
)
NO_PHOTO = (
    "Nothing was drawn for scene {scene}: no real photo shows {part}, so the picture model "
    "would make that part up and draw it wrong again. Change the shot so that part is out of "
    "view, with edit_scene: turn the product so that side faces away, frame closer on another "
    "part, or put something in front of it. Then draw the changed shot."
)
NO_PHOTO_OWNER = (
    " In your reply to the owner, say why the shot changed. If the owner then sends a photo of "
    "that part, file it, and the part fix runs from that photo."
)
NOT_MADE = "Nothing was drawn for scene {scene}: {why}."
NOT_MADE_WHY = {
    "not_found": "the product was not found in the starting picture",
    "refused": "the picture model refused every send",
    "failed": "the redraw could not be made",
}
KEPT = (
    "Code redrew only {part} of the product in scene {scene}'s starting picture, from {photo}; "
    "everything else in it stayed. New starting picture {picture}. The check on it: {ruling}."
)
END_AGAIN = (
    "Its end picture shows the old product: make it again with make_end_picture from the new "
    "starting picture."
)
OUT_OF_DATE = (
    "A clip filmed from the old starting picture is out of date: film the scene again once "
    "the new pictures are there."
)
NEWER = "scene {scene} got a newer starting picture or work in progress meanwhile"

# Refusals of a call to this paid step that contradicts the scene (nothing is charged).
NO_START = "Scene {scene} has no starting picture yet. Draw it first."
NOT_FLAGGED = (
    "Starting picture {picture} passed the check on the product, so there is no failed part to "
    "redraw. When the owner says the product looks wrong, file it with file_scene_change, "
    "product_looks_wrong true."
)
NOT_DRAWN = (
    "Starting picture {picture} holds the shop's real product (a kept shop photo or a pasted "
    f"real product), so it has no drawn part to redraw. {TOOL} works on a picture the picture "
    "model drew."
)
TINY = (
    "This product is tiny: code already redraws its square on its own when the check fails it, "
    f"and {TOOL} does not run on it. Choose another way."
)
AGAIN = (
    "Not drawn, nothing was charged. The part fix already ran on this shot as its plan stands "
    "and the check still failed the product; another redraw mostly repeats the fault. "
    f"{product_flags.TWO_WAYS}"
)


def require_words(part: str, what: str) -> None:
    """A blank part or what is refused; what is written is never judged."""
    if not part.strip():
        raise Refused(PART_BLANK)
    if not what.strip():
        raise Refused(WHAT_BLANK)


def is_part_fixed(picture: ProducedItem) -> bool:
    return bool((picture.sent or {}).get("part_fix"))


def is_drawn(picture: ProducedItem) -> bool:
    """Whether the picture model drew the picture's product: a drawing, a drawing started from
    a photo, an edit, or a part fix of one. Not a kept shop photo or a pasted real product."""
    from .look_check import drawn_from

    return drawn_from(picture) is not None


def offered(picture: ProducedItem) -> bool:
    """Whether the part fix can run on this flagged starting picture."""
    return (
        is_drawn(picture)
        and not is_part_fixed(picture)
        and not tiny_product.job_is_tiny(picture.job)
    )


def refuse_more(call: ToolCall, scene: Scene, tool: str) -> None:
    """Refuse the part fix on a tiny product, on a shot with two counted product flags (as any
    other drawing), or after a part-fixed picture of the shot was failed on the product."""
    if tiny_product.job_is_tiny(scene.job):
        raise Refused(TINY)
    product_flags.refuse_another_drawing(call, scene, tool)
    if any(is_part_fixed(each) for each in product_flags.flagged(scene)):
        raise Refused(AGAIN)


def require_drawn(scene: Scene) -> ProducedItem:
    """The scene's current starting picture, when the picture model drew its product."""
    picture = product_look.current_starting_picture(scene.pk)
    if picture is None or picture.step is None:
        raise Refused(NO_START.format(scene=scene.number))
    if not is_drawn(picture):
        raise Refused(NOT_DRAWN.format(picture=picture.pk))
    return picture


def owner_photo(filing: AskedChangeFiling | None) -> str:
    """The photo the owner attached to the message the filing filed, as a file key; blank for
    none. With several, the first."""
    if filing is None:
        return ""
    attached = (
        Attachment.objects.filter(message_id=filing.owner_message_id, kind=Attachment.Kind.PICTURE)
        .order_by("position")
        .first()
    )
    return attached.file if attached is not None else ""


@dataclass(frozen=True)
class Made:
    """The part fix's result on `old`, before it is kept: `ruling` is the check on the new
    picture (None when nothing was drawn)."""

    old: ProducedItem
    fix: part_fix.PartFix
    ruling: dict[str, Any] | None
    part: str
    moment: str

    @property
    def shown(self) -> list[Image]:
        label = f"Scene {self.old.scene.number if self.old.scene else ''} starting picture"
        return [
            Image(label=f"{label}, before the part fix", key=self.old.file),
            Image(label=f"{label}, after the part fix", key=self.fix.key),
        ]


def shot_photo(scene: Scene, old: ProducedItem, named: int | None) -> SelectedPhoto | None:
    """Fix 9: the ONE photo the part fix redraws from: the library photo the Producer named,
    else the photo the shot was drawn from; None when neither (code then picks one)."""
    if named is not None:
        item = next(
            (each for each in library_items.originals(scene.job) if each.number == named), None
        )
        if item is None:
            raise Refused(library_items.outside_ad_library(scene.job, [named]))
        return SelectedPhoto(
            file=item.file,
            line="Image 1: the shop's real photo of the product.",
            library_number=item.number,
            original_file=item.file,
        )
    return one_photo(old)


def make(
    scene: Scene,
    old: ProducedItem,
    *,
    part: str,
    what: str,
    photo: str,
    moment: str,
    named: int | None = None,
) -> Made:
    """Run the engine on `old` and check its new picture. Makes model calls: run it out of the
    ad's lock. Nothing is kept yet. The owner's photo `photo` comes first; else the shot's own
    photo or the one the Producer `named` (fix 9), which the new picture is then checked
    against too."""
    job = scene.job
    colour = cut_and_send.planned_colour(scene) or ""
    own = None if photo else shot_photo(scene, old, named)
    fix = part_fix.fix_part(
        job,
        old.file,
        part=part.strip(),
        what=what.strip(),
        colour=colour,
        owner_photo=photo or (own.file if own is not None else ""),
        photo_from="owner" if photo else ("named" if named is not None else "shot"),
        scene=scene.number,
    )
    if own is not None and fix.record is not None:
        fix.record["photo"] = {**fix.record.get("photo", {}), "number": own.library_number}
        if named is not None:
            # The named photo becomes the shot's photo for every later check.
            fix.record["check_photo"] = own.model_dump(exclude_none=True)
    if not fix.key:
        if fix.reason == "no_photo":
            notices.post_notice(
                job,
                notices.PART_FIX_NO_PHOTO,
                f"Scene {scene.number}: no real photo shows {part!r} (moment {moment}); nothing "
                "redrawn, the Producer is told to change the shot.",
                Message.Level.INFO,
                scene=scene.number,
            )
        return Made(old, fix, None, part, moment)
    assert old.step is not None
    ruling = check(
        job,
        fix.key,
        [own] if own is not None else check_photos(old, evidence_photos(old)),
        scene_step=old.step,
        colour=colour,
        starting=scene,
        making="starting picture",
    )
    record = fix.record or {}
    notices.post_notice(
        job,
        notices.PART_FIX_RAN,
        f"Scene {scene.number}: part fix ran, way {fix.way}, moment {moment}, photo "
        f"{json.dumps(record.get('photo') or fix.photo)}, part {part!r}, check "
        f"{ruling.get('status')}.",
        Message.Level.INFO,
        scene=scene.number,
    )
    return Made(old, fix, dict(ruling), part, moment)


def not_made(scene: Scene, made: Made) -> str:
    """What the Producer is told when nothing was drawn."""
    if made.fix.reason == "no_photo":
        told = NO_PHOTO.format(scene=scene.number, part=made.part.strip())
        return told + (NO_PHOTO_OWNER if made.moment == OWNER else "")
    return NOT_MADE.format(scene=scene.number, why=why_not(made))


def why_not(made: Made) -> str:
    """Why the engine drew nothing, in words."""
    return NOT_MADE_WHY.get(made.fix.reason, made.fix.reason or "nothing was redrawn")


def changed_meanwhile(scene: Scene, made: Made) -> str:
    """Why the new picture can't be kept; blank when it can."""
    try:
        one_agent_scenes.require_idle_scene(scene)
    except Refused:
        return NEWER.format(scene=scene.number)
    current = product_look.current_starting_picture(scene.pk)
    if current is None or current.pk != made.old.pk:
        return NEWER.format(scene=scene.number)
    return ""


def _photo_named(made: Made) -> str:
    photo = (made.fix.record or {}).get("photo") or {}
    if isinstance(photo, dict) and photo.get("from") == "owner":
        return "the owner's photo"
    if isinstance(photo, dict) and photo.get("number"):
        return f"library photo {photo['number']}"
    return "one real photo"


def keep(scene: Scene, made: Made) -> tuple[str, ProducedItem]:
    """Keep the new picture as the scene's newest starting picture (in the ad's lock); what the
    Producer is told and the kept picture. It keeps the step that drew `old`, so a later redo
    finds its drawing and a product flag on it counts toward the shot's flags."""
    old = made.old
    version = (
        ProducedItem.objects.filter(scene=old.scene, kind=old.kind).aggregate(last=Max("version"))[
            "last"
        ]
        or 0
    ) + 1
    sent = {k: v for k, v in (old.sent or {}).items() if k != "product_redraw"}
    new = ProducedItem.objects.create(
        job=old.job,
        scene=old.scene,
        step=old.step,
        kind=old.kind,
        made_from=old.made_from,
        person=old.person,
        cast_name=old.cast_name,
        file=made.fix.key,
        version=version,
        text=old.text,
        change=old.change,
        ruling=made.ruling,
        sent={
            **sent,
            "part_fix": {
                **(made.fix.record or {}),
                "way": made.fix.way,
                "photo_key": made.fix.photo,
                "part": made.part,
                "moment": made.moment,
            },
            "redrawn_from": old.pk,
        },
    )
    told = KEPT.format(
        part=made.part.strip(),
        scene=scene.number,
        photo=_photo_named(made),
        picture=new.pk,
        ruling=json.dumps(made.ruling),
    )
    if product_redraw.is_product_flag(new.ruling):
        notices.post_notice(
            scene.job,
            notices.PART_FIX_STILL_FLAGGED,
            f"Scene {scene.number}: starting picture {new.pk} from the part fix (way "
            f"{made.fix.way}) is still failed on the product.",
            Message.Level.INFO,
            scene=scene.number,
        )
    told += product_flags.told(new)
    if newest_for(old) is not None:
        told += f" {END_AGAIN}"
    told += f" {OUT_OF_DATE} {show_pictures.not_in_chat(show_pictures.name_of(new))}"
    return told, new


class FixProductPart(AdTool):
    """Redraw only the wrong part of the product in a scene's starting picture that the check
    failed on the product, when the picture model drew that product. Name the part and what
    must be true of it; code picks the one real photo that shows that part and how to redraw,
    keeps everything else in the picture, and checks the new picture."""

    name = TOOL
    scene: int
    part: str = Field(description=PART_BOX)
    what: str = Field(description=WHAT_BOX)
    photo: int | None = Field(default=None, description=PHOTO_BOX)

    def run(self, call: ToolCall) -> str | ToolResult:
        if call.answer == "made" and call.result:
            return ToolResult(call.result, [Image(**each) for each in call.pictures])
        require_words(self.part, self.what)
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
            one_agent_scenes.require_idle_scene(scene)
            one_agent_changes.refuse_until_look_checked(scene)
            old = require_drawn(scene)
            if not product_redraw.is_product_flag(old.ruling):
                raise Refused(NOT_FLAGGED.format(picture=old.pk))
            refuse_more(call, scene, self.name)
        # Out of the ad's lock: the engine and the check make model calls.
        made = make(
            scene, old, part=self.part, what=self.what, photo="", moment=CHECK, named=self.photo
        )
        shown: list[Image] = []
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
            if not made.fix.key:
                told = not_made(scene, made)
            elif why := changed_meanwhile(scene, made):
                told = NOT_MADE.format(scene=scene.number, why=why)
            else:
                told, _ = keep(scene, made)
                told = one_agent_scenes.with_before_film_fact(scene, told)
                shown = made.shown
            call.result = told
            call.answer = "made"
            call.pictures = [{"label": each.label, "key": each.key} for each in shown]
            call.save(update_fields=["result", "answer", "pictures"])
        return ToolResult(told, shown)


def first_flag_line(made: ProducedItem) -> str:
    """The part fix named after a first product flag, when it can run on `made`."""
    try:
        return f" {FIRST_FLAG_PART_LINE}" if offered(made) else ""
    except Exception:
        logger.exception("Job %s: part fix offer not read", made.job_id)
        return ""
