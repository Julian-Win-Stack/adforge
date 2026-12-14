"""Prototype paste-by-default, one cut-out per thing (design thread, Dec 14): a shop photo's
separate things, each its own whole cut-out.

The vision model lists every separate thing in the photo that someone could pick up on its own
(each item of the product, each prop) with a box and whether it is the product; SAM 3, prompted
with each box, gives that thing's whole mask. By-hand test on 5 photos (two jars with garlic and
chili, a resin-and-wood board, two carders, two stacked rings, a gift box with its lid and
sticks): every thing came out whole and apart, where the cut-out model took a lump or half a
board. Text-only SAM prompts did not (a board's wood alone, one jar of two).

A shot pastes the pieces it names (use_shop_photo's `piece`), by default every piece that is the
product: the photo is cut around them and that cut's cut-out is their masks, so props and other
things never come along. Kept per photo content, so a photo is split once.

Throwaway code: never merged as it is.
"""

import base64
import hashlib
import io
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass

import numpy as np
import PIL.Image
import PIL.ImageOps
import requests
from django.conf import settings
from pydantic import BaseModel, ConfigDict

from adforge import file_store
from gateway.gateway import call_model, charged_to
from gateway.types import Handoff, Image

from .models import Job

logger = logging.getLogger(__name__)

PURPOSE = "split_photo_into_things"
SAM_MODEL = "fal-ai/sam-3/image"
# A cut around the named pieces is this many times their box's longer side (as in_scene_entry).
CROP_AROUND = 1.6
# A thing whose mask is under this share of the photo is noise.
SAM_AT_ONCE = 6
SMALLEST_SHARE = 0.0005
INSTRUCTIONS = (
    "The picture is a shop's photo of its product. List every separate physical thing in it "
    "that someone could pick up on its own: each item of the product (two jars are two things; "
    "a box and its lid are two things; two rings worn together are two things; each stick or "
    "bar in a pack is its own thing; what sits inside a closed package and is seen through "
    "it, a window or clear wrap, is part of the package, not its own thing), each prop (food, "
    "plants, dishes, other items), and each hand or arm seen. Not the background, the "
    "surface, or the rest of a person's body. For each: a short plain name; its box as shares "
    "of the photo's width and height (0 to 1, tight around the whole thing with every part of "
    "it, such as a board's wood and its resin, a jar's lid, a ring's whole band); and whether "
    "it is the product the shop sells, named in product_name, or part of it. For each thing "
    "also covered_by: what covers part of this thing in the photo and where on it, in a few "
    "words, such as 'a hand over its top right corner'. Only something that is not the product "
    "does (a hand, fingers, a prop, food lying on it), hiding a part of this thing's outside "
    "that a shot would show. Empty when all of it is seen, when only another item of the "
    "product or the product's own part (a cord, a tag, a lid) is in front of it, and for what "
    "sits inside a package and is seen through it."
)


class _Box(BaseModel):
    model_config = ConfigDict(extra="forbid")
    left: float
    top: float
    right: float
    bottom: float


class _Thing(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    is_the_product: bool
    box: _Box
    covered_by: str


class _Things(BaseModel):
    model_config = ConfigDict(extra="forbid")
    things: list[_Thing]


class _SplitHandoff(Handoff):
    product_name: str
    photo: int


@dataclass(frozen=True)
class Piece:
    """One separate thing in a photo: its number (from 1), name, whether it is the product,
    its mask's key (0/255, the photo's size, upright), box (shares) and what covers part of it
    in the photo (empty when all of it is seen; a photo split before this was asked reads
    empty)."""

    number: int
    name: str
    product: bool
    mask: str
    box: tuple[float, float, float, float]
    covered_by: str = ""


def _sha24(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:24]


def _kept_key(photo: str) -> str:
    return f"photo-pieces/{_sha24(file_store.read(photo))}.json"


def kept(photo: str) -> list[Piece] | None:
    """The photo's pieces when it was split already; None when not yet."""
    key = _kept_key(photo)
    if not file_store.exists(key):
        return None
    try:
        rows = json.loads(file_store.read(key))
        return [Piece(**{**row, "box": tuple(row["box"])}) for row in rows]
    except OSError, ValueError, TypeError:
        return None


def _upright(key: str) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        return PIL.ImageOps.exif_transpose(opened).convert("RGB")


def _sam_box(picture: PIL.Image.Image, box: tuple[int, int, int, int]) -> np.ndarray:
    """0/255: SAM 3's mask of the thing in pixel box `box` of `picture`."""
    buffer = io.BytesIO()
    picture.save(buffer, "JPEG", quality=95)
    x0, y0, x1, y1 = box
    answer = requests.post(
        f"{settings.FAL_BASE_URL}/{SAM_MODEL}",
        headers={"Authorization": f"Key {settings.FAL_KEY}", "Content-Type": "application/json"},
        json={
            "image_url": "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode(),
            "box_prompts": [{"x_min": x0, "y_min": y0, "x_max": x1, "y_max": y1}],
            "return_multiple_masks": False,
            "apply_mask": False,
        },
        timeout=300,
    )
    answer.raise_for_status()
    total = np.zeros((picture.size[1], picture.size[0]), bool)
    for mask in answer.json().get("masks") or []:
        got = requests.get(mask["url"], timeout=120)
        got.raise_for_status()
        with PIL.Image.open(io.BytesIO(got.content)) as opened:
            total |= np.asarray(opened.convert("L").resize(picture.size)) > 127
    return np.asarray(total, np.uint8) * 255


def split(job: Job, photo: str, number: int) -> list[Piece]:
    """The photo's separate things, each its own whole mask: kept once per photo content. A
    vision call (paid once per photo) and one SAM 3 call per thing. Raises when a call fails."""
    found = kept(photo)
    if found is not None:
        return found
    with charged_to(None):
        things = call_model(
            job=job,
            purpose=PURPOSE,
            instructions=INSTRUCTIONS,
            handoff=_SplitHandoff(product_name=job.product.product_name, photo=number),
            output=_Things,
            images=[Image(f"Shop photo {number}", photo)],
            pay_once=True,
        ).things
    picture = _upright(photo)
    width, height = picture.size
    sha = _sha24(file_store.read(photo))
    pieces: list[Piece] = []
    boxed = []
    for thing in things:
        left, right = sorted((min(max(thing.box.left, 0), 1), min(max(thing.box.right, 0), 1)))
        top, bottom = sorted((min(max(thing.box.top, 0), 1), min(max(thing.box.bottom, 0), 1)))
        if right - left < 0.003 or bottom - top < 0.003:
            continue
        boxed.append(
            (
                thing,
                (
                    round(left * width),
                    round(top * height),
                    round(right * width),
                    round(bottom * height),
                ),
            )
        )
    # One SAM call per thing, a few at once (a plate of food lists 30 things).
    with ThreadPoolExecutor(SAM_AT_ONCE) as pool:
        masks = list(pool.map(lambda one: _sam_box(picture, one[1]), boxed))
    for (thing, _), mask in zip(boxed, masks, strict=True):
        if (mask > 127).mean() < SMALLEST_SHARE:
            continue
        rows = np.flatnonzero((mask > 127).any(axis=1))
        columns = np.flatnonzero((mask > 127).any(axis=0))
        buffer = io.BytesIO()
        PIL.Image.fromarray(mask).save(buffer, "PNG")
        key = file_store.save(f"photo-pieces/{sha}-{len(pieces) + 1}.png", buffer.getvalue())
        pieces.append(
            Piece(
                number=len(pieces) + 1,
                name=" ".join(thing.name.split())[:60],
                product=thing.is_the_product,
                mask=key,
                box=(
                    columns[0] / width,
                    rows[0] / height,
                    (columns[-1] + 1) / width,
                    (rows[-1] + 1) / height,
                ),
                covered_by=" ".join(thing.covered_by.split())[:120],
            )
        )
    kept_key = _kept_key(photo)
    if not file_store.exists(kept_key):
        file_store.save(kept_key, json.dumps([asdict(piece) for piece in pieces]).encode())
    return kept(photo) or pieces


LETTERS = "abcdefghijklmnopqrstuvwxyz"


def product_pieces(pieces: list[Piece]) -> list[tuple[str, Piece]]:
    """The pieces that are the product, lettered a, b, c in the photo's order."""
    return list(zip(LETTERS, [p for p in pieces if p.product], strict=False))


def words(pieces: list[Piece]) -> str:
    """The product's pieces as the photo list says them, when there are several:
    'Pieces: a) carder pins up, b) carder back.' Props are not listed."""
    lettered = product_pieces(pieces)
    if len(lettered) < 2:
        return ""
    return "Pieces: " + ", ".join(f"{letter}) {p.name}" for letter, p in lettered) + "."


def covered(pieces: list[Piece]) -> str:
    """For every product piece something covers in the photo, what that means for a shot, built
    by code: the covered part is not in the photo, so the paste leaves it missing."""
    return " ".join(
        f"Part of {p.name} is hidden in the photo ({p.covered_by.rstrip('.')}), so that part "
        "is missing from the paste: it looks whole only in a shot that covers the same spot "
        "again; elsewhere that part shows as missing."
        for p in pieces
        if p.product and p.covered_by.strip()
    )


def chosen(pieces: list[Piece], named: list[str]) -> tuple[list[tuple[str, Piece]], list[str]]:
    """The lettered product pieces a shot pastes, and the letters named that the photo doesn't
    have: those named, else (or when none named is known) every product piece."""
    lettered = product_pieces(pieces)
    known = {letter for letter, _ in lettered}
    wanted = [n.strip().lower().rstrip(")") for n in named if n.strip()]
    unknown = [n for n in wanted if n not in known]
    picked = [(letter, p) for letter, p in lettered if letter in wanted]
    return (picked or lettered), unknown


# --- A cut of the photo around chosen pieces, whose cut-out is their masks -------------------


def _mask_of_key(key: str) -> str:
    return f"photo-pieces/mask-of/{_sha24(key.encode())}.png"


def mask_for(key: str) -> np.ndarray | None:
    """0/255: the pieces' mask of the cut at `key` (made by `cut_around`), else None."""
    name = _mask_of_key(key)
    if not file_store.exists(name):
        return None
    with PIL.Image.open(io.BytesIO(file_store.read(name))) as opened:
        return np.asarray(opened.convert("L"), np.uint8)


def joint_mask(photo: str, pieces: list[Piece]) -> np.ndarray:
    """True where any of `pieces` is, at the photo's upright size."""
    width, height = _upright(photo).size
    joint = np.zeros((height, width), bool)
    for piece in pieces:
        with PIL.Image.open(io.BytesIO(file_store.read(piece.mask))) as opened:
            joint |= np.asarray(opened.convert("L").resize((width, height))) > 127
    return joint


def cut_around(photo: str, number: int, pieces: list[Piece], mask: np.ndarray | None = None) -> str:
    """A cut of the photo around `pieces` (a square CROP_AROUND their box's longer side, kept
    inside the photo, never narrower than them), saved with their cut-out: `mask` (0-255, the
    photo's size) when given, else their joint mask. The cut's key."""
    picture = _upright(photo)
    width, height = picture.size
    joint = joint_mask(photo, pieces)
    alpha = np.asarray(joint, np.uint8) * 255 if mask is None else mask
    rows = np.flatnonzero(joint.any(axis=1))
    columns = np.flatnonzero(joint.any(axis=0))
    x0, x1, y0, y1 = columns[0], columns[-1] + 1, rows[0], rows[-1] + 1
    side = max(16, round(CROP_AROUND * max(x1 - x0, y1 - y0)))
    side_x, side_y = min(side, width), min(side, height)
    middle_x, middle_y = (x0 + x1) / 2, (y0 + y1) / 2
    left = min(max(round(middle_x - side_x / 2), 0), width - side_x)
    top = min(max(round(middle_y - side_y / 2), 0), height - side_y)
    buffer = io.BytesIO()
    picture.crop((left, top, left + side_x, top + side_y)).save(buffer, format="PNG")
    names = "-".join(str(p.number) for p in pieces)
    key = file_store.save(f"in-scene/photo-{number}-pieces-{names}.png", buffer.getvalue())
    remember_origin(key, left, top)
    cut = alpha[top : top + side_y, left : left + side_x]
    buffer = io.BytesIO()
    PIL.Image.fromarray(np.asarray(cut, np.uint8)).save(buffer, "PNG")
    name = _mask_of_key(key)
    if not file_store.exists(name):
        file_store.save(name, buffer.getvalue())
    return key


def remember_origin(cut: str, x0: int, y0: int) -> None:
    """Where a cut of a photo (a worn or held photo's finder cut, or a cut around pieces) sits
    in its photo."""
    name = f"photo-pieces/origin-of/{_sha24(cut.encode())}.json"
    if not file_store.exists(name):
        file_store.save(name, json.dumps([x0, y0]).encode())


def origin(cut: str) -> tuple[int, int] | None:
    """The finder cut's place in its photo, when `cut` is one."""
    name = f"photo-pieces/origin-of/{_sha24(cut.encode())}.json"
    if not file_store.exists(name):
        return None
    try:
        x0, y0 = json.loads(file_store.read(name))
        return int(x0), int(y0)
    except OSError, ValueError, TypeError:
        return None
