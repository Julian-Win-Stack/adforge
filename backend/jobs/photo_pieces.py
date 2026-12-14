"""A shop photo's separate things, each its own whole cut-out (spec #1688 part 3).

One cut-out model gives one mask per photo, and on real shop photos that took props with the
product (a clove and a chili with two jars), half a product (the resin half of a board), one
of two (one carder) or the photo's own hand. So a photo is split once into its separate
things: a vision model lists every thing someone could pick up on its own, with its box and
whether it is the product (`split_photo_into_things`), and a segmenting model cuts each box
into one whole mask (`cut_thing_from_photo`). The split is kept per photo content, so a photo
is split once however many ads use it.

The things that are the product are its **pieces**, lettered a, b, c in the order kept. A shot
pastes the pieces it names (use_shop_photo's `photo_pieces`), by default all of them: the photo
is cut around them (`cut_around`) and that cut's cut-out is their mask, so props and hands
never come along (agents/scene_agent/new_place_photo.py: `with_pieces`).

Photos are split in the background after the page is read (`split_soon`), at first use, and
when the Ideas-card answer needs its photo list. With no fal key no new split is made.
"""

import hashlib
import io
import json
import logging
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass
from functools import partial
from typing import Any

import numpy as np
import PIL.Image
from django.conf import settings
from django.db import OperationalError, connection, transaction
from pydantic import BaseModel, ConfigDict

from adforge import file_store
from chat.models import Message
from gateway.gateway import call_model, charged_to, segment_by_box
from gateway.types import Handoff, Image

from . import job_locks, notices, product_cut_out, real_photo, threads
from .models import Job

logger = logging.getLogger(__name__)

LIST_PURPOSE = "split_photo_into_things"
CUT_PURPOSE = "cut_thing_from_photo"
# Things cut at once per photo (a plate of food listed 31 things and took over 90 s one by
# one; 15 s this way).
SAM_AT_ONCE = 6
# Photos split at once (outside calls only, so they do not load the machine).
SPLIT_AT_ONCE = 4
# A box narrower or shorter than this share of the photo is skipped.
SMALLEST_BOX = 0.003
# A mask covering less than this share of the photo is noise.
SMALLEST_SHARE = 0.0005
# A cut around chosen pieces is a square this many times their joint box's longer side.
CROP_AROUND = 1.6
LETTERS = "abcdefghijklmnopqrstuvwxyz"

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

COVERED = (
    "Part of {name} is hidden in the photo ({covered_by}), so that part is missing from the "
    "paste: it looks whole only in a shot that covers the same spot again; elsewhere that part "
    "shows as missing."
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
    covered_by: str
    box: _Box


class Things(BaseModel):
    """The vision model's answer: every separate thing in the photo."""

    model_config = ConfigDict(extra="forbid")
    things: list[_Thing]


class _SplitHandoff(Handoff):
    product_name: str
    photo: int


@dataclass(frozen=True)
class Piece:
    """One separate thing in a photo: its number (from 1, in the order kept), its name, whether
    it is the product, its mask's key (0/255, the upright photo's size), its box (the mask's
    own bounding box, as shares of the photo) and what covers part of it in the photo (empty
    when all of it is seen)."""

    number: int
    name: str
    product: bool
    mask: str
    box: tuple[float, float, float, float]
    covered_by: str = ""


class NoKey(Exception):
    """No fal key is set, so no photo is split: a setup, not a failure."""


def can_split() -> bool:
    return bool(settings.FAL_KEY)


def kept(photo: str) -> list[Piece] | None:
    """The pieces of the photo at `photo` when it was split already (by its content); None when
    not yet."""
    name = _kept_name(photo)
    if not file_store.exists(name):
        return None
    try:
        rows = json.loads(file_store.read(name))
        return [Piece(**{**row, "box": tuple(row["box"])}) for row in rows]
    except (OSError, ValueError, TypeError) as error:
        logger.warning("The kept split %s can't be read (%r)", name, error)
        return None


def split(job: Job, photo: str, number: int) -> list[Piece]:
    """Library photo `number`'s separate things, each its own whole mask: kept once per photo
    content. One vision call (paid once per photo) and one segmenting call per thing, under no
    tool call: the split belongs to the shared Product. Raises when any call fails (nothing
    partial is kept), or NoKey with no fal key."""
    found = kept(photo)
    if found is not None:
        return found
    if not can_split():
        raise NoKey("no fal key is set")
    with charged_to(None):
        things = call_model(
            job=job,
            purpose=LIST_PURPOSE,
            instructions=INSTRUCTIONS,
            handoff=_SplitHandoff(product_name=job.product.product_name, photo=number),
            output=Things,
            images=[Image(f"Shop photo {number}", photo)],
            pay_once=True,
        ).things
        picture = real_photo.opened(photo).convert("RGB")
        width, height = picture.size
        boxed = [(thing, box) for thing in things if (box := _pixels(thing.box, width, height))]
        sent = _jpeg(picture)
        cut = partial(_mask, job, sent, picture.size)
        if connection.in_atomic_block:
            # Inside a transaction (a tool's, which holds its ad's lock) another thread's
            # record of its call would wait on that lock: cut one at a time here.
            masks = [cut(box) for _, box in boxed]
        else:
            masks = threads.each_in_its_thread(SAM_AT_ONCE, cut, [box for _, box in boxed])
    sha = _sha24(file_store.read(photo))
    pieces: list[Piece] = []
    for (thing, _), mask in zip(boxed, masks, strict=True):
        if (mask > 0).mean() < SMALLEST_SHARE:
            continue
        rows = np.flatnonzero(mask.any(axis=1))
        columns = np.flatnonzero(mask.any(axis=0))
        key = product_cut_out.save_mask(
            np.asarray(mask, np.uint8) * 255, f"photo-pieces/{sha}-{len(pieces) + 1}.png"
        )
        pieces.append(
            Piece(
                number=len(pieces) + 1,
                name=" ".join(thing.name.split())[:60],
                product=thing.is_the_product,
                mask=key,
                box=(
                    float(columns[0] / width),
                    float(rows[0] / height),
                    float((columns[-1] + 1) / width),
                    float((rows[-1] + 1) / height),
                ),
                covered_by=" ".join(thing.covered_by.split())[:120],
            )
        )
    # A split another worker kept meanwhile stands; this one's is dropped.
    _keep(_kept_name(photo), json.dumps([asdict(piece) for piece in pieces]).encode())
    return kept(photo) or pieces


def _pixels(box: _Box, width: int, height: int) -> tuple[int, int, int, int] | None:
    """The box's shares clamped to 0..1 and sorted, in pixels; None when it is too thin."""
    left, right = sorted(min(max(share, 0.0), 1.0) for share in (box.left, box.right))
    top, bottom = sorted(min(max(share, 0.0), 1.0) for share in (box.top, box.bottom))
    if right - left < SMALLEST_BOX or bottom - top < SMALLEST_BOX:
        return None
    return round(left * width), round(top * height), round(right * width), round(bottom * height)


def _jpeg(picture: PIL.Image.Image) -> str:
    buffer = io.BytesIO()
    picture.save(buffer, "JPEG", quality=95)
    return file_store.save("photo-pieces/sent.jpg", buffer.getvalue())


def _mask(job: Job, sent: str, size: tuple[int, int], box: tuple[int, int, int, int]) -> np.ndarray:
    """True where the thing in pixel `box` is: the union of the masks the segmenting model
    gives, each brought to the photo's size and cut at 127."""
    total = np.zeros((size[1], size[0]), bool)
    for answer in segment_by_box(job=job, purpose=CUT_PURPOSE, picture=sent, box=box):
        with PIL.Image.open(io.BytesIO(answer)) as opened:
            total |= np.asarray(opened.convert("L").resize(size)) > product_cut_out.SOLID
    return total


# --- Which pieces a shot pastes, and what the Producer reads ------------------------------


def product_pieces(pieces: Sequence[Piece]) -> list[tuple[str, Piece]]:
    """The pieces that are the product, lettered a, b, c in the photo's order."""
    return list(zip(LETTERS, [piece for piece in pieces if piece.product], strict=False))


def words(pieces: Sequence[Piece]) -> str:
    """Name the lettered product pieces in the photo list when there are several."""
    lettered = product_pieces(pieces)
    if len(lettered) < 2:
        return ""
    named = ", ".join(f"{letter}) {' '.join(piece.name.split())}" for letter, piece in lettered)
    return f"Pieces: {named}."


def chosen(
    pieces: Sequence[Piece], named: Sequence[str]
) -> tuple[list[tuple[str, Piece]], list[str]]:
    """The lettered product pieces a shot pastes, and the letters named that the photo doesn't
    have. Each name is trimmed, lower-cased and a trailing ")" dropped; when none named is
    known, or none was named, every product piece."""
    lettered = product_pieces(pieces)
    known = {letter for letter, _ in lettered}
    wanted = [name.strip().lower().removesuffix(")") for name in named if name.strip()]
    unknown = [name for name in wanted if name not in known]
    picked = [(letter, piece) for letter, piece in lettered if letter in wanted]
    return picked or lettered, unknown


def covered(pieces: Sequence[Piece]) -> str:
    """For every product piece something covers in the photo, what that means for a shot: the
    covered part is not in the photo, so the paste leaves it missing (part 4.3)."""
    return " ".join(
        COVERED.format(name=piece.name, covered_by=_first_lower(piece.covered_by.rstrip(".")))
        for piece in pieces
        if piece.product and piece.covered_by.strip()
    )


def _first_lower(words: str) -> str:
    return words[:1].lower() + words[1:]


# --- A cut of the photo around chosen pieces, whose cut-out is their mask -----------------


def joint_mask(photo: str, pieces: Sequence[Piece]) -> np.ndarray:
    """True where any of `pieces` is, at the upright photo's size."""
    width, height = real_photo.opened(photo).size
    joint = np.zeros((height, width), bool)
    for piece in pieces:
        mask = product_cut_out.open_mask(piece.mask)
        if mask.shape != (height, width):
            mask = np.asarray(PIL.Image.fromarray(mask).resize((width, height)), np.uint8)
        joint |= mask > product_cut_out.SOLID
    return joint


def cut_around(
    photo: str, number: int, pieces: Sequence[Piece], mask: np.ndarray | None = None
) -> str:
    """A cut of the upright photo around `pieces`: a square CROP_AROUND times the longer side of
    their joint box (at least 16 px, never larger than the photo on either side, centred on
    the box and pushed inside the photo). Its top-left corner in the photo is remembered
    (`origin`), and `mask` (0-255, the photo's size; their joint mask when None), cropped the
    same way, is kept as the cut's cut-out. The cut's key."""
    picture = real_photo.opened(photo).convert("RGB")
    width, height = picture.size
    joint = joint_mask(photo, pieces)
    alpha = np.asarray(joint, np.uint8) * 255 if mask is None else np.asarray(mask, np.uint8)
    rows = np.flatnonzero(joint.any(axis=1))
    columns = np.flatnonzero(joint.any(axis=0))
    x0, x1, y0, y1 = int(columns[0]), int(columns[-1]) + 1, int(rows[0]), int(rows[-1]) + 1
    side = max(16, round(CROP_AROUND * max(x1 - x0, y1 - y0)))
    side_x, side_y = min(side, width), min(side, height)
    left = min(max(round((x0 + x1) / 2 - side_x / 2), 0), width - side_x)
    top = min(max(round((y0 + y1) / 2 - side_y / 2), 0), height - side_y)
    buffer = io.BytesIO()
    picture.crop((left, top, left + side_x, top + side_y)).save(buffer, format="PNG")
    names = "-".join(str(piece.number) for piece in pieces)
    key = file_store.save(f"in-scene/photo-{number}-pieces-{names}.png", buffer.getvalue())
    remember_origin(key, left, top)
    product_cut_out.remember_pieces_mask(key, alpha[top : top + side_y, left : left + side_x])
    return key


def remember_origin(cut: str, x0: int, y0: int) -> None:
    """Where a cut of a photo (a worn or held photo's finder cut, or a cut around pieces) has
    its top-left corner in the photo."""
    _keep(_origin_name(cut), json.dumps([x0, y0]).encode())


def origin(cut: str) -> tuple[int, int] | None:
    """The cut's top-left corner in its photo, when `cut` is one."""
    name = _origin_name(cut)
    if not file_store.exists(name):
        return None
    try:
        x0, y0 = json.loads(file_store.read(name))
        return int(x0), int(y0)
    except OSError, ValueError, TypeError:
        return None


# --- The background split after the page is read -------------------------------------------


def split_soon(job: Job) -> None:
    """Split the product's original shop photos in the background once this commits (part
    3.3). Nothing waits for it. With no fal key nothing is queued."""
    if not can_split():
        return
    transaction.on_commit(partial(_queue, str(job.pk)), robust=True)


def _queue(job_id: str) -> None:
    from . import tasks

    try:
        tasks.split_shop_photos.apply_async(args=(job_id,), retry=False)
    except (OperationalError, OSError) as error:
        # Each photo is split at first use instead, so nothing is lost but time.
        logger.warning("Job %s: the shop photos' split was not queued (%s)", job_id, error)


def split_all(job_id: str) -> None:
    """Split every original shop photo of the job's product (all options) that has no kept
    split, SPLIT_AT_ONCE at a time, under a per-product lock taken without waiting: a run
    already going covers the new photos, so it lists them again until none is left, and once
    more after letting go of the lock for any added as it did. A failed photo is only noticed,
    and tried once per run."""
    job = Job.objects.select_related("product").filter(pk=job_id).first()
    if job is None or not can_split():
        return
    tried: set[str] = set()

    def left() -> list[Any]:
        return [i for i in shop_photos(job) if i.file not in tried and kept(i.file) is None]

    while left():
        with job_locks.try_one_at_a_time(job_locks.PHOTO_SPLIT_LOCK, str(job.product_id)) as mine:
            if not mine:
                return
            while photos := left():
                tried.update(item.file for item in photos)
                split_each(job, photos, "at page read")


def shop_photos(job: Job) -> list[Any]:
    """Every original shop photo of the job's product, all options, by number."""
    from . import library, library_items

    return [
        item
        for item in library.library_of(job)
        if not isinstance(item.source, library.Version)
        and library_items.is_original_shop_photo(item)
    ]


def split_each(job: Job, items: Sequence[Any], when: str = "") -> None:
    """Split each library photo in `items` that has no kept split, SPLIT_AT_ONCE at a time. A
    photo whose split fails gets PHOTO_SPLIT_FAILED (`when` names the moment in its words); the
    others go on."""
    left = [item for item in items if kept(item.file) is None]
    if not left:
        return
    threads.each_in_its_thread(SPLIT_AT_ONCE, partial(_split_one, job, when), left)


def pieces_for_planning(
    job: Job, photos: Sequence[Any], *, wait_seconds: float
) -> list[list[Piece] | None]:
    """Read or split each photo under one time limit, with unfinished splits left to finish."""
    deadline = time.monotonic() + wait_seconds
    pool = ThreadPoolExecutor(SPLIT_AT_ONCE)
    try:
        asked = threads.submit_in_threads(pool, partial(_split_one, job, ""), photos)
        done, _ = wait(asked, timeout=max(0, deadline - time.monotonic()))
        results = []
        for item, future in zip(photos, asked, strict=True):
            try:
                results.append(future.result() if future in done else None)
            except Exception:
                logger.warning(
                    "Library photo %s: could not collect its split", item.number, exc_info=True
                )
                results.append(None)
        return results
    finally:
        pool.shutdown(wait=False)


def _split_one(job: Job, when: str, item: Any) -> list[Piece] | None:
    try:
        return split(job, item.file, item.number)
    except NoKey:
        return None
    except Exception as error:
        logger.warning("Library photo %s not split: %s", item.number, error)
        at = f" {when}" if when else ""
        notices.post_notice(
            job,
            notices.PHOTO_SPLIT_FAILED,
            f"Library photo {item.number} wasn't split into its separate things{at}: {error}",
            Message.Level.PROBLEM,
        )
        return None


def _keep(name: str, data: bytes) -> None:
    """Store `data` as `name` unless something is kept there already, which then stands."""
    if file_store.exists(name):
        return
    stored = file_store.save(name, data)
    if stored != name:
        # Another save took the name first (the store never overwrites): that one stands.
        file_store.delete(stored)


def _kept_name(photo: str) -> str:
    return f"photo-pieces/{_sha24(file_store.read(photo))}.json"


def _origin_name(cut: str) -> str:
    return f"photo-pieces/origin-of-{_sha24(cut.encode())}.json"


def _sha24(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:24]
