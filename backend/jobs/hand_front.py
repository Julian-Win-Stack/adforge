"""What lies on the pasted product stays as drawn, and a hand that holds it (spec #1688 part 8).

The paste lays the shop photo's pixels over the picture model's copy of the product, so whatever
the model drew in front of the product (fingers that grip it, wool on a carder's pins, food on
a board) was pasted over. Three steps plug into the core paste flow (`new_place.make`):

- before the paste, `covered_mask` finds what lies on the product in the drawing (where SAM 3
  no longer sees the product inside its laid place), and in a scene with people
  `hand_at_product` finds a drawn hand that comes to the product;
- after the paste and the relight, `fix_hand` has the picture model redraw only that hand so it
  grips the real product; code lines the photo up on the answer and lays the pasted pixels back
  everywhere the hand is not. Kept only when the answer lines up within the paste's own bar;
- last, when the hand fix was not kept or did not run, `put_back` lays the drawing's own pixels
  back where something lies well inside the product (`inside_product`).

`covered_mask` is the one answer to "what lies on the product in this picture", asked before the
paste and inside the hand fix, so it can be swapped without touching the rest of the flow.
"""

import io
import time
from dataclasses import dataclass

import cv2
import numpy as np
import PIL.Image

from adforge import file_store
from gateway import gateway
from jobs.models import Job

from .real_paste import Floats, Pixels, as_picture

SEE_PURPOSE = "see_in_picture"
FIX_PURPOSE = "fix_hand_on_product"
# The words SAM 3 is given for the drawn hands.
HAND = "hand"
# Sent to SAM 3 at this JPEG quality.
JPEG_QUALITY = 95

# What lies on the product counts when it is at least this share of the product's place.
COVERED_SHARE = 0.005
# A drawn hand comes to the product when it reaches within this share of the product's longest
# side of its laid place; under LEAST_HAND_PX kept in all is no hand.
NEAR_SHARE = 0.25
LEAST_HAND_PX = 50
# Only what lies this share of the product's longest side inside its final place is put back:
# its own outline, base and shadow read as "not seen" (Dec 14: on a pouch standing alone, 35,000
# px of drawing were put back with nothing lying on it).
INSIDE_SHARE = 0.03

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


def plain_name(name: str) -> str:
    """The product's name without its long tail, for SAM 3: cut at the first dash, bar,
    bracket or comma, then its first five words; "product" when nothing is left."""
    for cut in (" — ", " – ", " - ", " | ", "(", ","):
        name = name.split(cut)[0]
    return " ".join(name.split()[:5]) or "product"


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


def covered_mask(job: Job | None, scene: Pixels, near: Pixels, name: str) -> Pixels | None:
    """0/255: inside the product's place `near` (0/255), where the product isn't seen in
    `scene` any more (something lies on it or is held in front of it), grown a little; None
    when that is too little to count, or SAM 3 sees no product at all."""
    place = near > 127
    if not place.any():
        return None
    seen = seen_mask(job, scene, name)
    if not seen.any():
        return None
    seen = np.asarray(cv2.morphologyEx(seen, cv2.MORPH_CLOSE, _square(9)), np.uint8)
    covered = np.asarray(place & (seen < 128), np.uint8) * 255
    covered = np.asarray(cv2.morphologyEx(covered, cv2.MORPH_OPEN, _square(5)), np.uint8)
    if (covered > 127).sum() < COVERED_SHARE * place.sum():
        return None
    return np.asarray(cv2.dilate(covered, _square(7)), np.uint8)


def hand_at_product(job: Job | None, scene: Pixels, near: Pixels) -> Pixels | None:
    """0/255: the drawn hands in `scene` that come within NEAR_SHARE of the product's size of
    its laid place `near` (0/255); None when none does."""
    place = np.asarray(near > 127, np.uint8)
    if not place.any():
        return None
    hands = seen_mask(job, scene, HAND)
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


def inside_product(covered: Pixels, place: Pixels) -> Pixels | None:
    """`covered` (0/255) kept only well inside the product's final `place` (0/255), and only
    parts big enough to be a thing lying on it, grown a little; None when nothing is left."""
    inside = np.asarray(place > 127, np.uint8)
    if not inside.any():
        return None
    cut = max(4, int(INSIDE_SHARE * _longest_side(inside)))
    inside = np.asarray(cv2.erode(inside, _square(2 * cut + 1)), np.uint8)
    kept = np.asarray((covered > 0) & (inside > 0), np.uint8)
    kept = np.asarray(cv2.morphologyEx(kept, cv2.MORPH_OPEN, _square(7)), np.uint8)
    if kept.sum() < COVERED_SHARE * max(1, int(inside.sum())):
        return None
    return np.asarray(cv2.dilate(kept * 255, _square(5)), np.uint8)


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
    name: str,
) -> HandFix | str:
    """The pasted (and relit) `picture` with the hand that holds the product laid at `matrix`
    redrawn once by the picture model, the photo `own`'s product (`body`) laid back everywhere
    the hand is not; or why the pasted picture is kept as it is."""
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
    on_it = covered_mask(job, edited, product, name)
    # The redrawn hand (its arm may move) stays wherever it is, also at the product's edge.
    hand = seen_mask(job, edited, HAND)
    if hand.any():
        hand = np.asarray(cv2.dilate(hand, _square(7)), np.uint8)
        on_it = hand if on_it is None else np.maximum(on_it, hand)
    keep = product.copy()
    if on_it is not None:
        keep[on_it > 0] = 0
    alpha = (cv2.GaussianBlur(keep, (0, 0), 1.0).astype(np.float32) / 255.0)[..., None]
    mixed = moved.astype(np.float32) * alpha + edited.astype(np.float32) * (1 - alpha)
    return HandFix(
        pixels=np.asarray(np.clip(mixed, 0, 255), np.uint8),
        error=float(found.error),
        seconds=round(time.monotonic() - started, 1),
    )


def _three(matrix: Floats) -> np.ndarray:
    return np.vstack([np.asarray(matrix, np.float64), [0.0, 0.0, 1.0]])


def _square(side: int) -> np.ndarray:
    return np.ones((side, side), np.uint8)


def _longest_side(mask: np.ndarray) -> int:
    ys, xs = np.nonzero(mask)
    return int(max(xs.max() - xs.min(), ys.max() - ys.min()))
