# ruff: noqa: E501  (the picture words are sent exactly as tested, one sentence a line)
"""The part fix (prototype fix 8, Julian Dec 18 2026): only the named wrong part of a product the
picture model drew is redrawn, from ONE real photo. The owner's photo when they sent one, else
the one a vision call picks among all the ad's real photos of its option. A product under
ZOOM_LINE pixels across is cut out, enlarged and redrawn, then the picture model puts the piece
back into a red box (no put-back by code); a bigger one is redrawn in the whole picture. A size
net redraws once more when the product came back more than SIZE_SLACK off. Every picture call
asks OpenAI's less strict safety filter. It runs no picture check: the caller does, as after
any new picture. Never raises: `PartFix.reason` says why nothing was made."""

import io
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import PIL.Image
import PIL.ImageDraw
from django.conf import settings
from pydantic import BaseModel

from adforge import file_store
from chat.models import Message
from gateway.gateway import call_model, edit_picture
from gateway.types import BlockedBySafetyFilter, Handoff, Image
from jobs import as_the_product, notices, product_look
from jobs.models import Job

from . import product_redraw

logger = logging.getLogger(__name__)

PICK_PURPOSE = "pick_part_photo"
WHOLE_PURPOSE = "fix_part_whole"
ZOOM_PURPOSE = "fix_part_zoom"
PUT_BACK_PURPOSE = "fix_part_put_back"
SMALL_PURPOSE = "zoom_small_product"
SMALL_PUT_BACK_PURPOSE = "zoom_small_put_back"
MODERATION = "low"

# A product under this many pixels across (its whole box's longer side, on a 1152-wide
# picture) is zoomed in first. From the whole-product boxes of 12 test pictures (Dec 18): the
# ones that needed zoom were 192 to 366 across, the rest 767 and up.
ZOOM_LINE = 500
LINE_WIDTH = 1152
PATCH_SIDE = 1024
# The zoom cut: a square this many times the product's longer side, at least SMALLEST_CUT,
# kept inside the picture. The hand-made cuts that worked were 1.3 to 2.3 times.
ZOOM_ROOM = 1.6
SMALLEST_CUT = 320
RED = (255, 0, 0)
RED_LINE = 6
# Sends of one zoom call the safety filter may refuse before the whole-picture way is used
# (Dec 18 test: a tight necklace cut was refused 3 times in 2 of 10 tries).
MOST_SENDS = 3
SIZE_SLACK = product_redraw.SIZE_SLACK

OPENAI = "openai"
AZURE = "azure"
WHOLE = "whole"
ZOOM = "zoom"
NO_PHOTO = "no_photo"
NOT_FOUND = "not_found"
REFUSED = "refused"
FAILED = "failed"

FIND_WHOLE = """Find the product shown in the reference photo inside the picture.
Give a tight box around the WHOLE product: every part of it that shows, including any chain,
cord, strap or arm. Give it in the picture (left, top, right, bottom as shares of the picture's
width and height, 0 to 1). If it is not there, give a box of zero size."""

PICK_INSTRUCTIONS = """The first picture is a shot of a video ad. The product in it was drawn,
and one part of it is wrong: {part}. The other pictures are the shop's real photos of the same
product, each named by its number.
Which ONE photo shows that part most clearly, from the same side as the shot shows it? Answer
its number. Answer 0 when no photo shows that part."""

# Fix 9 (Dec 19 2026): the words tested by hand as WAY S (fix-9 test T3): a short name of the
# part, the shot's own same-side photo, no library numbers the model cannot see.
WHOLE_WORDS = """Picture 1 is a finished photo. Picture 2 is a real photo of the product, seen from the same side.
Change only this part of the product in picture 1: {part}. Make it match picture 2.
Keep every other part of the product exactly as it is in picture 1. Keep the product at the same place, the same size and the same angle.
Copy only the product from picture 2, not the people, loose items or room around it. Write no word or mark that picture 2 does not show.
Everything else in picture 1 stays exactly as it is: the people and their faces, the room, the light, the framing."""

ZOOM_WORDS = """Picture 1 is a close-up cut from a larger photo. Picture 2 is a real photo of the product, seen from the same side.
Change only this part of the product in picture 1: {part}. Make it match picture 2.
Keep every other part of the product exactly as it is in picture 1. Keep the product at the same place, the same size and the same angle.
Copy only the product from picture 2, not the people, loose items or room around it. Write no word or mark that picture 2 does not show.
Everything else in picture 1 stays exactly as it is."""

# The part named to the picture model: at most this many words, photo numbers left out.
PART_WORDS = 8
_PHOTO_NUMBER = re.compile(
    r"\s*\(?\b(?:(?:as in|in|from|as|like|see)\s+)?(?:the\s+)?(?:owner\s+|library\s+|shop\s+)?"
    r"(?:photo|picture|image|library|item|frame)s?\s*#?\d+(?:\s*(?:,|and|or)\s*\d+)*\)?",
    re.IGNORECASE,
)


def short_part(part: str) -> str:
    """The part as the picture model reads it: photo or library numbers it cannot see left
    out, the first clause only, at most PART_WORDS words."""
    text = _PHOTO_NUMBER.sub("", part)
    text = re.split(r"[.;:\n]", text, maxsplit=1)[0].replace("()", "")
    if len(text.split()) > PART_WORDS:
        text = text.split(",", 1)[0]
    words = text.split()
    return " ".join(words[:PART_WORDS]).strip(" ,") or part.strip()


PUT_BACK_WORDS = """Picture 1 is a finished photo with a red box drawn on it. Picture 2 is a corrected close-up of the area inside the red box.
Put picture 2 into the red box of picture 1, at the box's size, so everything inside the box looks exactly as in picture 2.
Keep the product exactly the size it has in picture 2 at the box's size: no bigger and no smaller than it was in picture 1.
Remove the red box line. Blend the border so no edge shows.
Everything outside the box stays exactly as it is: the people and their faces, the room, the light, the framing."""

# Put first on the size net's one more redraw.
SIZE_FIRST = (
    "The product must stay exactly its size in picture 1: {height:.0%} of the picture's height "
    "and {width:.0%} of its width."
)


@dataclass(frozen=True)
class PartFix:
    """What the part fix made: `key` = the new picture's file key, "" when nothing was redrawn;
    `way` = "zoom" | "whole" | ""; `photo` = the file key of the ONE photo used; `reason` = ""
    when a picture was made, else "no_photo" | "not_found" | "refused" | "failed"; `record` =
    the developer record."""

    key: str
    way: str
    photo: str
    reason: str
    record: dict[str, Any] = field(default_factory=dict)


class _PickHandoff(Handoff):
    picture: str
    part: str
    numbers: list[int]


class _Pick(BaseModel):
    number: int


class _FindHandoff(Handoff):
    picture: str
    searching: str


class _Refused(Exception):
    pass


def fix_part(
    job: Job,
    key: str,
    *,
    part: str,
    what: str,
    colour: str = "",
    owner_photo: str = "",
    photo_from: str = "owner",
    scene: int | None = None,
) -> PartFix:
    """Redraw only `part` of the drawn product in the picture `key` so it matches ONE real
    photo. `owner_photo` is that photo when the caller gives it (`photo_from` says whose: the
    owner's, the shot's own or the agent's), else a vision call picks one. `what` is kept for
    the record; the picture model reads only a short name of the part (fix 9). Never raises."""
    from agents.pause import StoppedByPause

    started = time.monotonic()
    record: dict[str, Any] = {"first_file": key, "part": part, "what": what, "colour": colour}
    photo, way = "", ""
    try:
        if owner_photo:
            photo = owner_photo
            record["photo"] = {"from": photo_from, "file": photo}
        else:
            number, photo, numbers = _pick(job, key, part, colour)
            record["photo"] = {"from": "picked", "number": number, "among": numbers}
            if not photo:
                # The caller posts PART_FIX_NO_PHOTO with what it does next.
                record["seconds"] = round(time.monotonic() - started, 1)
                return PartFix("", "", "", NO_PHOTO, record)
        picture = product_redraw._open(key)
        box = _find_whole(job, key, photo)
        if box is None:
            record["seconds"] = round(time.monotonic() - started, 1)
            notices.post_notice(
                job,
                notices.PART_FIX_NOT_FOUND,
                f"Part fix: the product was not found in the picture; {part} was not redrawn.",
                Message.Level.PROBLEM,
                scene=scene,
            )
            return PartFix("", "", photo, NOT_FOUND, record)
        across = _across(box, picture.size)
        record.update(box=box.model_dump(), across=round(across))
        way = ZOOM if across < ZOOM_LINE else WHOLE
        name = f"part-fix/{job.pk}/{uuid.uuid4().hex[:12]}"
        made, refusals, fell_back, drawn_on = _made(
            job, key, picture, box, photo, part, what, way, name, size_first=None
        )
        record.update(refused=refusals, drawn_on=drawn_on)
        if AZURE in drawn_on.values():
            notices.post_notice(
                job,
                notices.PART_FIX_DRAWN_ON_AZURE,
                f"Part fix: OpenAI's safety filter refused the zoom; Azure drew "
                f"{', '.join(step for step, on in drawn_on.items() if on == AZURE)}.",
                Message.Level.INFO,
                scene=scene,
            )
        if fell_back:
            notices.post_notice(
                job,
                notices.PART_FIX_ZOOM_REFUSED,
                f"Part fix: the safety filter refused the zoom {refusals} times"
                + (" (OpenAI, then Azure)" if settings.AZURE_PICTURES_KEY else "")
                + f"; {part} was redrawn in the whole picture.",
                Message.Level.PROBLEM,
                scene=scene,
            )
            way = WHOLE
        record["way"] = way
        tries = [made]
        offs = [_off(job, made, photo, box)]
        if offs[0] is None or offs[0] > SIZE_SLACK:
            notices.post_notice(
                job,
                notices.PART_FIX_SIZE_REDRAWN,
                f"Part fix: the product came back {_shown(offs[0])} off in size; redrawn once "
                "more with the size first.",
                Message.Level.INFO,
                scene=scene,
            )
            try:
                again, more, _, again_on = _made(
                    job, key, picture, box, photo, part, what, way, name, size_first=box
                )
                refusals += more
                record["size_net_drawn_on"] = again_on
                tries.append(again)
                offs.append(_off(job, again, photo, box))
            except _Refused:
                record["size_net_refused"] = True
            ranks = [float("inf") if off is None else off for off in offs]
            if min(ranks) > SIZE_SLACK:
                notices.post_notice(
                    job,
                    notices.PART_FIX_SIZE_STILL_OFF,
                    f"Part fix: the product is still {_shown(min(ranks))} off in size after "
                    "the size net; the closer picture was kept.",
                    Message.Level.PROBLEM,
                    scene=scene,
                )
        ranks = [float("inf") if off is None else off for off in offs]
        kept = ranks.index(min(ranks))
        record.update(
            tries=tries,
            size_off=[None if off is None else round(off, 4) for off in offs],
            kept_try=kept,
            refused=refusals,
            file=tries[kept],
            seconds=round(time.monotonic() - started, 1),
        )
        # The caller posts PART_FIX_RAN with the moment (check or owner).
        return PartFix(tries[kept], way, photo, "", record)
    except StoppedByPause:
        raise
    except _Refused as refused:
        record.update(refused=refused.args[0], seconds=round(time.monotonic() - started, 1))
        notices.post_notice(
            job,
            notices.PART_FIX_FAILED,
            f"Part fix: the safety filter refused every send; {part} was not redrawn.",
            Message.Level.PROBLEM,
            scene=scene,
        )
        return PartFix("", "", photo, REFUSED, record)
    except Exception as error:
        logger.exception("Job %s: part fix failed", job.pk)
        record.update(
            failed=f"{type(error).__name__}: {error}",
            seconds=round(time.monotonic() - started, 1),
        )
        notices.post_notice(
            job,
            notices.PART_FIX_FAILED,
            f"Part fix failed ({type(error).__name__}: {error}); {part} was not redrawn.",
            Message.Level.PROBLEM,
            scene=scene,
        )
        return PartFix("", "", photo, FAILED, record)


def candidates(job: Job, colour: str) -> dict[int, str]:
    """Every real photo of the ad's product option (video look frames included), in `colour`
    or in no one colour when any is, by library number, each as it goes as the product."""
    real = as_the_product.real_photos(job)
    if colour:
        matching = [item for item in real if item.colour in (colour, "none")]
        real = matching or real
    chosen: dict[int, str] = {}
    for item in real:
        file = as_the_product.sent_as(job, item).file
        if file not in chosen.values():
            chosen[item.number] = file
    return chosen


def _pick(job: Job, key: str, part: str, colour: str) -> tuple[int, str, list[int]]:
    """The number and file of the ONE photo that shows `part` best; (0, "", ...) for none."""
    photos = candidates(job, colour)
    if not photos:
        return 0, "", []
    picked = call_model(
        job=job,
        purpose=PICK_PURPOSE,
        instructions=PICK_INSTRUCTIONS.format(part=part),
        handoff=_PickHandoff(picture=key, part=part, numbers=list(photos)),
        output=_Pick,
        pay_once=True,
        images=[
            Image("The shot", key),
            *(Image(f"Photo {number}", file) for number, file in photos.items()),
        ],
    ).number
    return (picked, photos[picked], list(photos)) if picked in photos else (0, "", list(photos))


def _find_whole(job: Job, key: str, photo: str) -> product_look.Box | None:
    box = call_model(
        job=job,
        purpose=product_look.BOX_PURPOSE,
        instructions=FIND_WHOLE,
        handoff=_FindHandoff(picture=key, searching="whole product"),
        output=product_look.Found,
        pay_once=True,
        images=[Image("Reference photo 1", photo), Image("The picture", key)],
    ).box
    return product_redraw.found_box(box)


def _across(box: product_look.Box, size: tuple[int, int]) -> float:
    """The box's longer side in pixels, on a LINE_WIDTH-wide picture."""
    width, height = size
    longer = max((box.right - box.left) * width, (box.bottom - box.top) * height)
    return longer * LINE_WIDTH / width


def cut(size: tuple[int, int], box: product_look.Box) -> tuple[int, int, int]:
    """(left, top, side) of the square zoom cut: the whole product with room around it,
    inside the picture."""
    width, height = size
    longer = max((box.right - box.left) * width, (box.bottom - box.top) * height)
    side = min(round(max(ZOOM_ROOM * longer, SMALLEST_CUT)), width, height)
    centre_x = (box.left + box.right) / 2 * width
    centre_y = (box.top + box.bottom) / 2 * height
    left = min(max(round(centre_x - side / 2), 0), width - side)
    top = min(max(round(centre_y - side / 2), 0), height - side)
    return left, top, side


def _made(
    job: Job,
    key: str,
    picture: PIL.Image.Image,
    box: product_look.Box,
    photo: str,
    part: str,
    what: str,
    way: str,
    name: str,
    *,
    size_first: product_look.Box | None,
    zoom_words: str = "",
    purposes: tuple[str, str] = (ZOOM_PURPOSE, PUT_BACK_PURPOSE),
    whole_fallback: bool = True,
) -> tuple[str, int, bool, dict[str, str]]:
    """(the new picture's key, refusals, fell back to the whole way, which service drew each
    step). Raises _Refused when every send was refused. `zoom_words`, `purposes` and
    `whole_fallback` let the small-product zoom (fix 9 item 5) reuse the zoom way."""
    refusals = 0
    drawn_on: dict[str, str] = {}
    if way == ZOOM:
        left, top, side = cut(picture.size, box)
        patch = picture.crop((left, top, left + side, top + side)).resize(
            (PATCH_SIDE, PATCH_SIDE), PIL.Image.Resampling.LANCZOS
        )
        patch_key = _save(patch, f"{name}-cut.png")
        boxed = picture.copy()
        PIL.ImageDraw.Draw(boxed).rectangle(
            (left, top, left + side - 1, top + side - 1), outline=RED, width=RED_LINE
        )
        boxed_key = _save(boxed, f"{name}-redbox.png")
        size_line = ""
        if size_first is not None:
            size_line = SIZE_FIRST.format(
                height=(box.bottom - box.top) * picture.size[1] / side,
                width=(box.right - box.left) * picture.size[0] / side,
            )
        try:
            piece, refused = _sent(
                job,
                purposes[0],
                _words(zoom_words or ZOOM_WORDS.format(part=short_part(part)), size_line),
                [patch_key, photo],
                f"{PATCH_SIDE}x{PATCH_SIDE}",
                keep_shape=False,
                drawn_on=drawn_on,
            )
            refusals += refused
            put_back, refused = _sent(
                job,
                purposes[1],
                _words(PUT_BACK_WORDS, _size_line(size_first, picture)),
                [boxed_key, piece],
                None,
                keep_shape=True,
                drawn_on=drawn_on,
            )
            refusals += refused
            return _own_size(put_back, picture.size, name), refusals, False, drawn_on
        except _Refused as refused_all:
            refusals += refused_all.args[0]
            if not whole_fallback:
                raise _Refused(refusals) from None
    made, refused = _sent(
        job,
        WHOLE_PURPOSE,
        _words(WHOLE_WORDS.format(part=short_part(part)), _size_line(size_first, picture)),
        [key, photo],
        None,
        keep_shape=True,
        drawn_on=drawn_on,
    )
    return _own_size(made, picture.size, name), refusals + refused, way == ZOOM, drawn_on


def _size_line(box: product_look.Box | None, picture: PIL.Image.Image) -> str:
    if box is None:
        return ""
    return SIZE_FIRST.format(height=box.bottom - box.top, width=box.right - box.left)


def _words(words: str, size_line: str) -> str:
    return f"{size_line}\n{words}" if size_line else words


def _sent(
    job: Job,
    purpose: str,
    prompt: str,
    pictures: list[str],
    size: str | None,
    *,
    keep_shape: bool,
    drawn_on: dict[str, str],
) -> tuple[str, int]:
    """The picture made, and how many sends the safety filter refused first; _Refused(count)
    after every send was refused. A zoom step refused MOST_SENDS times on OpenAI goes to the
    Azure picture deployment, up to MOST_SENDS more sends, when one is set (Julian, Dec 18
    9:00 PM PT: a necklace cut OpenAI refused 3 of 3 passed 3 of 3 on Azure). `drawn_on`
    gets which service drew it."""
    services = [OPENAI]
    if (
        purpose in (ZOOM_PURPOSE, PUT_BACK_PURPOSE, SMALL_PURPOSE, SMALL_PUT_BACK_PURPOSE)
        and settings.AZURE_PICTURES_KEY
    ):
        services.append(AZURE)
    refused = 0
    for service in services:
        for _ in range(MOST_SENDS):
            try:
                made = edit_picture(
                    job=job,
                    purpose=purpose,
                    prompt=prompt,
                    pictures=pictures,
                    size=size,
                    keep_shape=keep_shape,
                    retry_on_safety_filter=False,
                    moderation=MODERATION,
                    on_azure_only=service == AZURE,
                )
                drawn_on[purpose] = service
                return made, refused
            except BlockedBySafetyFilter:
                refused += 1
    raise _Refused(refused)


def _own_size(key: str, size: tuple[int, int], name: str) -> str:
    made = product_redraw._open(key)
    if made.size == size:
        return key
    return _save(made.resize(size, PIL.Image.Resampling.LANCZOS), f"{name}-fixed.png")


def _off(job: Job, key: str, photo: str, before: product_look.Box) -> float | None:
    """How far the product's height or width in `key` is from `before`, as a share; None
    when it isn't found."""
    found = _find_whole(job, key, photo)
    if found is None:
        return None
    return max(
        abs((found.bottom - found.top) / (before.bottom - before.top) - 1),
        abs((found.right - found.left) / (before.right - before.left) - 1),
    )


def _shown(off: float | None) -> str:
    return "not found" if off is None or off == float("inf") else f"{off:.0%}"


def _save(picture: PIL.Image.Image, name: str) -> str:
    data = io.BytesIO()
    picture.save(data, format="PNG")
    return file_store.save(name, data.getvalue())


# Fix 9 item 5: the zoom way on the whole product, tested by hand on the far surf shot (fix-9
# test T4, C2: the pad the right shape 5 of 5).
SMALL_WORDS = """Picture 1 is a close-up cut from a larger photo. Picture 2 is a real photo of the product, seen from the same side.
Redraw the product in picture 1 so it is exactly the product of picture 2: every part, mark, zip, strip and piece of lettering, each at its own place on the product, with the same shape and proportions. Draw no part, mark or word that picture 2 does not show.
Keep the product where it is in picture 1, at the same size, worn or held or standing the same way, in the same pose. Copy only the product from picture 2, not the people, loose items or room around it.
Everything else in picture 1 stays exactly as it is."""


def zoom_small(job: Job, key: str, photo: str, *, scene: int | None = None) -> PartFix | None:
    """Fix 9 item 5: when the product in the freshly drawn picture `key` is under ZOOM_LINE px
    across, the zoom way redraws the whole product once from `photo`, the shot's one photo.
    A result whose product size moved more than SIZE_SLACK is dropped. None when the product
    is not small (or not found); a PartFix with an empty key when nothing was kept. Never
    raises but on a pause."""
    from agents.pause import StoppedByPause

    record: dict[str, Any] = {"first_file": key, "photo": photo}
    try:
        box = _find_whole(job, key, photo)
        if box is None:
            return None
        picture = product_redraw._open(key)
        across = _across(box, picture.size)
        record.update(box=box.model_dump(), across=round(across))
        if across >= ZOOM_LINE:
            return None
        name = f"zoom-small/{job.pk}/{uuid.uuid4().hex[:12]}"
        made, refusals, _, drawn_on = _made(
            job,
            key,
            picture,
            box,
            photo,
            "the whole product",
            "",
            ZOOM,
            name,
            size_first=None,
            zoom_words=SMALL_WORDS,
            purposes=(SMALL_PURPOSE, SMALL_PUT_BACK_PURPOSE),
            whole_fallback=False,
        )
        off = _off(job, made, photo, box)
        record.update(
            made=made,
            refused=refusals,
            drawn_on=drawn_on,
            size_off=None if off is None else round(off, 4),
        )
        if off is None or off > SIZE_SLACK:
            record["dropped"] = "size"
            notices.post_notice(
                job,
                notices.SMALL_PRODUCT_ZOOM_DROPPED,
                f"Small-product zoom: the product came back {_shown(off)} off in size; the "
                "drawn picture was kept.",
                Message.Level.INFO,
                scene=scene,
            )
            return PartFix("", ZOOM, photo, "size", record)
        notices.post_notice(
            job,
            notices.SMALL_PRODUCT_ZOOMED,
            f"Small-product zoom: the product ({round(across)} px across) was redrawn from the "
            "shot's photo before the check.",
            Message.Level.INFO,
            scene=scene,
        )
        return PartFix(made, ZOOM, photo, "", record)
    except StoppedByPause:
        raise
    except _Refused as refused:
        record["refused"] = refused.args[0]
        return PartFix("", ZOOM, photo, REFUSED, record)
    except Exception as error:
        logger.exception("Job %s: small-product zoom failed", job.pk)
        record["failed"] = f"{type(error).__name__}: {error}"
        return PartFix("", ZOOM, photo, FAILED, record)
