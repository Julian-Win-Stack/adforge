"""What lies on the pasted product stays as drawn, and a hand that holds it (spec #1688 parts 8
and 17).

The paste lays the shop photo's pixels over the picture model's copy of the product, so whatever
the model drew in front of the product (fingers that grip it, wool on a carder's pins, food on
a board) was pasted over. Three steps plug into the core paste flow (`new_place.make`):

- before the paste, `named_on_product` has a vision model name what lies on the product in the
  drawing and `things_mask` has SAM 3 trace only those things; in a scene with people
  `hand_at_product` finds a drawn hand that comes to the product;
- after the paste and the relight, `fix_hand` has the picture model redraw only that hand so it
  grips the real product; code lines the photo up on the answer and lays the pasted pixels back
  everywhere the hand and what is named on the product are not. Kept only when the answer lines
  up within the paste's own bar;
- last, when the hand fix was not kept or did not run, `put_back` lays the drawing's own pixels
  back where something lies on the product's final place.

The product is never searched by name: SAM 3 matches words only and marked other things with the
product's name (a wooden gift box among wrapped presents: 0% of the box), so the old search
backwards ("every part of the product SAM 3 does not mark is covered") kept whole redrawn
products.
"""

import io
import time
from collections.abc import Sequence
from dataclasses import dataclass

import cv2
import numpy as np
import PIL.Image
from django.db import connection
from pydantic import BaseModel, ConfigDict

from adforge import file_store
from gateway import gateway
from gateway.types import Handoff, Image
from jobs import threads
from jobs.models import Job

from .real_paste import Floats, Pixels, as_picture

SEE_PURPOSE = "see_in_picture"
FIX_PURPOSE = "fix_hand_on_product"
NAME_PURPOSE = "name_things_on_product"
# The words SAM 3 is given for the drawn hands.
HAND = "hand"
# Names the vision model gives that mean a hand, lower-cased.
HAND_WORDS = frozenset({"hand", "hands", "a hand", "finger", "fingers"})
# A name is cut to this many characters.
NAME_LONGEST = 60
# Sent to SAM 3 at this JPEG quality.
JPEG_QUALITY = 95
# The naming call's pictures: the shop photo no longer than this on its longest side, the
# picture looked at brought to this size, both JPEG at this quality.
NAME_PHOTO_LONGEST = 1024
NAME_PICTURE_SIZE = (540, 960)
NAME_JPEG_QUALITY = 90
# The named things are traced this many at a time (a board with food listed 5 things and took
# about 20 s one after another).
TRACED_AT_ONCE = 6
# What lies on the product is grown by this square before it is kept.
GROW = 7

# Spec #1688 part 17.1, word for word: the measures were made with exactly this text.
NAME_INSTRUCTIONS = (
    "Image 1 is the shop's own photo of our product. Everything that is part of the product in "
    "that photo is the product: every piece, part, tool, lid, box and bag of the set, all of "
    "it. Image 2 is a picture 540 pixels wide and 960 tall that shows our product in a scene. "
    "Find our product in image 2. Then list only OTHER things, not part of the product, that "
    "lie on our product or are held in front of it and hide part of it: hands and fingers "
    "included, and things like wool, food, a cup or a cloth. Never list the product or any "
    'piece of it, and never its print. Answer only JSON: {"product_box": [x0, y0, x1, y1], '
    '"on_product": [{"name": "a short plain noun a segmentation model understands, like '
    'hand or green wool", "box": [x0, y0, x1, y1]}]} with boxes in image-2 pixels. Use an '
    "empty list when nothing lies on or in front of the product."
)
# A drawn hand comes to the product when it reaches within this share of the product's longest
# side of its laid place; under LEAST_HAND_PX kept in all is no hand.
NEAR_SHARE = 0.25
LEAST_HAND_PX = 50

# Design thread, Dec 14 2026, word for word (spec #1688 part 8.4.2).
FIX_PROMPT = (
    "Edit image 1. Change only the hand or hands that hold the product, or are about to move "
    "it or take a piece of it, and the arm of each such hand. Each such hand is between the "
    "camera and the product, already clearly touching it. A hand that reaches for a product "
    "lying on a surface (to lift it, slide it or take a piece of it) comes in with its forearm "
    "from the bottom edge of the frame, the camera's side, not from behind the product and not "
    "from above it; its thumb and fingertips are already closed on the edge nearest the camera "
    "of the product, or of the piece it takes. A person who faces the camera and holds the "
    "product up keeps their arms where they are and holds it naturally and firmly, fingers and "
    "thumbs resting on the product's front near its edges rather than cut off by it. It is the "
    "same person as in image 1: the same skin, sleeve and cuff. The product's printed words, "
    "logo and pictures stay fully visible. Keep the product exactly as it is in image 1: same "
    "place, size and angle, same colours, same print and words in the same places. Keep "
    "everything else exactly as in image 1. Image 2 is the shop's own photo of the product: the "
    "product must stay exactly like it. Do not alter the product design.\n"
    "Scene, for the place and who the person is; where it says how a hand comes in or where it "
    "is, the lines above win: {scene}"
)


def seen_mask(job: Job | None, scene: Pixels, name: str) -> Pixels:
    """0/255: where SAM 3 sees what `name` names in `scene` (BGR), the union of its masks;
    all 0 when it sees nothing."""
    out = io.BytesIO()
    PIL.Image.fromarray(np.ascontiguousarray(scene[:, :, ::-1])).save(
        out, format="JPEG", quality=JPEG_QUALITY
    )
    keys = gateway.see_in_picture(
        job=job,
        purpose=SEE_PURPOSE,
        picture=file_store.save("see-sent.jpg", out.getvalue()),
        prompt=name,
    )
    total = np.zeros(scene.shape[:2], bool)
    for key in keys:
        with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
            mask = opened.convert("L").resize((scene.shape[1], scene.shape[0]))
        total |= np.asarray(mask) > 127
    return np.asarray(total, np.uint8) * 255


class _NoHandoff(Handoff):
    """The naming call is handed nothing but its two pictures."""


class _Thing(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    box: list[int]


class _Named(BaseModel):
    """The naming call's answer. Code reads only the names: the boxes stay in the wording
    because the model was measured finding the product first, but they were up to 52 px off."""

    model_config = ConfigDict(extra="forbid")

    product_box: list[int]
    on_product: list[_Thing]


def named_on_product(job: Job | None, photo_key: str, picture: Pixels) -> list[str]:
    """What the vision model names lying on the product, or held in front of it, in `picture`
    (BGR), from the shop photo at `photo_key` the product is pasted from: cleaned names, none
    when nothing lies on it. Raises when the call fails: the caller says why."""
    with PIL.Image.open(io.BytesIO(file_store.read(photo_key))) as opened:
        photo = opened.convert("RGB")
    photo.thumbnail((NAME_PHOTO_LONGEST, NAME_PHOTO_LONGEST), PIL.Image.Resampling.LANCZOS)
    shown = PIL.Image.fromarray(np.ascontiguousarray(picture[:, :, ::-1])).resize(
        NAME_PICTURE_SIZE, PIL.Image.Resampling.LANCZOS
    )
    answer = gateway.call_model(
        job=job,
        purpose=NAME_PURPOSE,
        instructions=NAME_INSTRUCTIONS,
        handoff=_NoHandoff(),
        output=_Named,
        images=[
            Image("Image 1", _jpeg(photo, "name-photo.jpg")),
            Image("Image 2", _jpeg(shown, "name-picture.jpg")),
        ],
    )
    return clean_names([thing.name for thing in answer.on_product])


def clean_names(names: Sequence[str]) -> list[str]:
    """Whitespace squeezed, cut to NAME_LONGEST characters, blanks and exact repeats dropped,
    in order; every word for a hand becomes the one name HAND."""
    kept: list[str] = []
    for name in names:
        name = " ".join(name.split())[:NAME_LONGEST].strip()
        if name.lower() in HAND_WORDS:
            name = HAND
        if name and name not in kept:
            kept.append(name)
    return kept


def things_mask(
    job: Job | None, picture: Pixels, names: Sequence[str], seen: dict[str, Pixels] | None = None
) -> Pixels:
    """0/255: where SAM 3 traces the things `names` names in `picture` (BGR), joined and grown;
    all 0 for no names. `seen` holds what this picture was already asked for, by words, and
    gains every answer, so the same picture is never asked for the same words twice."""
    seen = {} if seen is None else seen
    asked = [name for name in names if name not in seen]
    traced = _traced(job, picture, asked)
    # What was traced is kept before a failure is raised: it is never asked again.
    for name, mask in zip(asked, traced, strict=True):
        if not isinstance(mask, Exception):
            seen[name] = mask
    for mask in traced:
        if isinstance(mask, Exception):
            raise mask
    total = np.zeros(picture.shape[:2], np.uint8)
    for name in names:
        total = np.maximum(total, seen[name])
    return grown(total) if total.any() else total


def hand_seen(job: Job | None, picture: Pixels, seen: dict[str, Pixels]) -> Pixels:
    """0/255: the drawn hands SAM 3 sees in `picture`, asked once per picture (`seen`)."""
    if HAND not in seen:
        seen[HAND] = seen_mask(job, picture, HAND)
    return seen[HAND]


def _traced(job: Job | None, picture: Pixels, names: Sequence[str]) -> list[Pixels | Exception]:
    """`seen_mask` for each name, up to TRACED_AT_ONCE at a time, in order; a failed trace
    gives its error. A pause stops the step."""
    from agents.pause import StoppedByPause

    def trace(name: str) -> Pixels | Exception:
        try:
            return seen_mask(job, picture, name)
        except StoppedByPause:
            raise
        except Exception as error:  # Raised by the caller, after the others are kept.
            return error

    if len(names) < 2 or connection.in_atomic_block:
        # A caller holding an open transaction needs its own connection to see its writes.
        return [trace(name) for name in names]
    return threads.each_in_its_thread(min(TRACED_AT_ONCE, len(names)), trace, names)


def grown(mask: Pixels) -> Pixels:
    """`mask` (0/255) grown by a GROW x GROW square."""
    return np.asarray(cv2.dilate(mask, _square(GROW)), np.uint8)


def _jpeg(picture: PIL.Image.Image, name: str) -> str:
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=NAME_JPEG_QUALITY)
    return file_store.save(name, out.getvalue())


def hand_at_product(
    job: Job | None, scene: Pixels, near: Pixels, seen: dict[str, Pixels] | None = None
) -> Pixels | None:
    """0/255: the drawn hands in `scene` that come within NEAR_SHARE of the product's size of
    its laid place `near` (0/255); None when none does. `seen` as for `things_mask`."""
    place = np.asarray(near > 127, np.uint8)
    if not place.any():
        return None
    hands = hand_seen(job, scene, {} if seen is None else seen)
    if not hands.any():
        return None
    reach = max(3, int(NEAR_SHARE * _longest_side(place)))
    grown = cv2.dilate(place * 255, _square(2 * reach + 1)) > 0
    count, labels = cv2.connectedComponents(np.asarray(hands > 127, np.uint8))
    kept = np.zeros(hands.shape, bool)
    for label in range(1, count):
        part = labels == label
        if (part & grown).any():
            kept |= part
    if kept.sum() < LEAST_HAND_PX:
        return None
    return np.asarray(kept, np.uint8) * 255


def put_back(pixels: Pixels, drawing: Pixels, mask: Pixels) -> Pixels:
    """The drawing's own pixels where `mask` is, mixed in with a soft edge."""
    alpha = (cv2.GaussianBlur(mask, (0, 0), 1.5).astype(np.float32) / 255.0)[..., None]
    mixed = drawing.astype(np.float32) * alpha + pixels.astype(np.float32) * (1 - alpha)
    return np.asarray(np.clip(mixed, 0, 255), np.uint8)


@dataclass(frozen=True)
class HandFix:
    """The hand fix's picture, how far off its product lined up again, and how long it took."""

    pixels: Pixels
    error: float
    seconds: float


def fix_hand(
    job: Job | None,
    picture: Pixels,
    own: Pixels,
    body: Pixels,
    matrix: Floats,
    photo_key: str,
    scene_words: str,
    told: list[str] | None = None,
) -> HandFix | str:
    """The pasted (and relit) `picture` with the hand that holds the product laid at `matrix`
    redrawn once by the picture model, the photo `own`'s product (`body`) laid back everywhere
    the hand and what is named on the product are not; or why the pasted picture is kept as it
    is. What is named on the answer is added to `told`, for the log."""
    from agents.pause import StoppedByPause

    from .new_place import find_copy, most_error
    from .real_photo import save_picture

    started = time.monotonic()
    size = (picture.shape[1], picture.shape[0])
    answer = gateway.edit_picture(
        job=job,
        purpose=FIX_PURPOSE,
        prompt=FIX_PROMPT.format(scene=" ".join(scene_words.split())),
        pictures=[save_picture(as_picture(picture), "hand-fix-sent.png"), photo_key],
        keep_shape=True,
    )
    with PIL.Image.open(io.BytesIO(file_store.read(answer))) as opened:
        answered = opened.convert("RGB").resize(size, PIL.Image.Resampling.LANCZOS)
    edited = np.ascontiguousarray(np.asarray(answered)[:, :, ::-1])
    found, _ = find_copy(own, body, edited, np.asarray(matrix, np.float32))
    if isinstance(found, str):
        return f"the hand fix's picture didn't line up: {found}"
    if found.error > most_error(body, found.matrix):
        return f"the hand fix's picture lined up {found.error:.1f} px off"
    # Picture pixels to answer pixels: the paste's (relit) product moves with the line-up.
    to_edited = _three(found.matrix) @ np.linalg.inv(_three(matrix))
    moved = np.asarray(cv2.warpAffine(picture, to_edited[:2], size, flags=cv2.INTER_LINEAR))
    laid = np.asarray(cv2.warpAffine(body, np.asarray(found.matrix, np.float32), size), np.uint8)
    product = np.asarray(cv2.erode(laid, _square(3)), np.uint8)
    try:
        names = named_on_product(job, photo_key, edited)
        if told is not None:
            told.append(said_named(names))
        seen: dict[str, Pixels] = {}
        on_it = things_mask(job, edited, names, seen)
        # The redrawn hand (its arm may move) stays wherever it is, also at the product's
        # edge: always asked, also when the vision model names no hand.
        hand = hand_seen(job, edited, seen)
    except StoppedByPause:
        raise
    except Exception as error:  # The pasted picture stands.
        return f"code couldn't look for what lies on the product ({type(error).__name__}: {error})"
    if hand.any():
        on_it = np.maximum(on_it, grown(hand))
    keep = product.copy()
    keep[on_it > 0] = 0
    alpha = (cv2.GaussianBlur(keep, (0, 0), 1.0).astype(np.float32) / 255.0)[..., None]
    mixed = moved.astype(np.float32) * alpha + edited.astype(np.float32) * (1 - alpha)
    return HandFix(
        pixels=np.asarray(np.clip(mixed, 0, 255), np.uint8),
        error=float(found.error),
        seconds=round(time.monotonic() - started, 1),
    )


def said_named(names: Sequence[str]) -> str:
    """The log's words for what was named on the product in one picture."""
    return f"named on the product: {', '.join(names) or 'nothing'}"


def _three(matrix: Floats) -> np.ndarray:
    return np.vstack([np.asarray(matrix, np.float64), [0.0, 0.0, 1.0]])


def _square(side: int) -> np.ndarray:
    return np.ones((side, side), np.uint8)


def _longest_side(mask: np.ndarray) -> int:
    ys, xs = np.nonzero(mask)
    return int(max(xs.max() - xs.min(), ys.max() - ys.min()))
