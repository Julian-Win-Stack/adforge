"""Prototype paste-by-default: keep the drawn fingers in front of a pasted product.

The paste lays the shop photo's product pixels over the picture model's copy; where the model
drew a hand gripping the product, fingers that cross it were pasted over (film test, Dec 13:
the brush handle, 0 of 3 kept). The picture model is asked once to paint every hand in a crop
of the drawing one flat colour; those pixels are the hand, and the drawing is put back there
after the paste. Throwaway code.
"""

import io
import logging
import time
from dataclasses import dataclass

import cv2
import numpy as np
import PIL.Image

from adforge import file_store
from gateway import gateway
from jobs.models import Job

from . import paste_relight
from .real_paste import Pixels

logger = logging.getLogger(__name__)

PURPOSE = "mark_hands_in_picture"
PROMPT = (
    "Paint every human hand, finger, thumb and wrist in this picture solid flat {name} "
    "({hex}), exactly over its own outline, including fingers in front of any object. Change "
    "nothing else: every other pixel, every object and the background stay exactly as they are. "
    "If there is no hand, return the picture unchanged."
)
# The marking colour is the one of these the picture holds least, so a product of that colour
# (a magenta pouch) is never read as a hand. (name, hex, RGB)
COLOURS = (
    ("magenta", "#FF00FF", (255, 0, 255)),
    ("cyan", "#00FFFF", (0, 255, 255)),
    ("pure green", "#00FF00", (0, 255, 0)),
    ("pure blue", "#0000FF", (0, 0, 255)),
)
# How near (RGB distance) a pixel is to the marking colour to count as marked.
NEAR_COLOUR = 110.0
# Grown this many frame pixels so the hand's soft edge comes back with it.
GROW = 3


def hand_mask(job: Job | None, scene: Pixels, near: Pixels) -> Pixels | None:
    """0/255: the hands the picture model finds in the crop of `scene` round `near` (the
    product's laid place, 0/255), in frame pixels; None when there is none."""
    if not (near > 127).any():
        return None
    x0, y0, x1, y1 = paste_relight.crop_for(near, None)
    crop = scene[y0:y1, x0:x1]
    sent = cv2.resize(crop, paste_relight.SENT_SIZE, interpolation=cv2.INTER_LANCZOS4)
    rgb = np.asarray(sent[:, :, ::-1], np.float32)

    def close_to(pixels: np.ndarray, colour: tuple[int, int, int]) -> np.ndarray:
        return np.asarray(
            np.linalg.norm(pixels - np.asarray(colour, np.float32), axis=2) < NEAR_COLOUR
        )

    name, hex_code, colour = min(COLOURS, key=lambda c: float(close_to(rgb, c[2]).mean()))
    out = io.BytesIO()
    PIL.Image.fromarray(np.ascontiguousarray(sent[:, :, ::-1])).save(out, format="PNG")
    sent_key = file_store.save("hands-sent.png", out.getvalue())
    answer_key = gateway.relight_picture(
        job=job, purpose=PURPOSE, prompt=PROMPT.format(name=name, hex=hex_code), picture=sent_key
    )
    with PIL.Image.open(io.BytesIO(file_store.read(answer_key))) as opened:
        answer = opened.convert("RGB")
        if answer.size != (rgb.shape[1], rgb.shape[0]):
            answer = answer.resize((rgb.shape[1], rgb.shape[0]), PIL.Image.Resampling.NEAREST)
        painted = np.asarray(answer, np.float32)
    # Marked where the answer is the colour and the picture sent was not.
    marked = close_to(painted, colour) & ~close_to(rgb, colour)
    magenta = np.asarray(marked, np.uint8) * 255
    magenta = np.asarray(
        cv2.morphologyEx(magenta, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8)), np.uint8
    )
    if not magenta.any():
        return None
    back = cv2.resize(magenta, (x1 - x0, y1 - y0), interpolation=cv2.INTER_NEAREST)
    mask = np.zeros(scene.shape[:2], np.uint8)
    mask[y0:y1, x0:x1] = back
    return np.asarray(cv2.dilate(mask, np.ones((2 * GROW + 1,) * 2, np.uint8)), np.uint8)


def put_back(pixels: Pixels, drawing: Pixels, hands: Pixels) -> Pixels:
    """The drawing's own pixels where the hands are, with a soft edge."""
    alpha = (cv2.GaussianBlur(hands, (0, 0), 1.5).astype(np.float32) / 255.0)[..., None]
    mixed = drawing.astype(np.float32) * alpha + pixels.astype(np.float32) * (1 - alpha)
    return np.asarray(np.clip(mixed, 0, 255), np.uint8)


# --- The AI hand fix (Julian, Dec 13 8:44 PM PT): the picture model redraws only the hand on the
# pasted picture so it grips the real product; code lines the shop photo up on its answer and
# lays the pasted (relit) product back everywhere the hand is not. By-hand test: 18 of 18 hands
# fixed, 15 of 15 lined up again at 0.6 to 1.3 px.
FIX_PURPOSE = "fix_hand_on_product"
# Design thread (4), Dec 14 11:15 PM PT, word for word (takeover4/hand-behind/G-words.txt).
FIX_PROMPT = "Edit image 1. Change only the hand or hands that hold the product, or are about to move it or take a piece of it, and the arm of each such hand. Each such hand is between the camera and the product, already clearly touching it. A hand that reaches for a product lying on a surface (to lift it, slide it or take a piece of it) comes in with its forearm from the bottom edge of the frame, the camera's side, not from behind the product and not from above it; its thumb and fingertips are already closed on the edge nearest the camera of the product, or of the piece it takes. A person who faces the camera and holds the product up keeps their arms where they are and holds it naturally and firmly, fingers and thumbs resting on the product's front near its edges rather than cut off by it. It is the same person as in image 1: the same skin, sleeve and cuff. The product's printed words, logo and pictures stay fully visible. Keep the product exactly as it is in image 1: same place, size and angle, same colours, same print and words in the same places. Keep everything else exactly as in image 1. Image 2 is the shop's own photo of the product: the product must stay exactly like it. Do not alter the product design.\nScene, for the place and who the person is; where it says how a hand comes in or where it is, the lines above win: {scene}"  # noqa: E501
# The drawn hands cross the laid product on at least this share of its area.
CROSSING_SHARE = 0.005


@dataclass(frozen=True)
class HandFix:
    pixels: Pixels
    error: float
    seconds: float


def fix_hand(
    job: Job | None,
    picture: Pixels,
    hands: Pixels,
    own: Pixels,
    body: Pixels,
    matrix: np.ndarray,
    photo_key: str,
    scene_words: str,
    name: str = "product",
    near_hand: bool = False,
) -> HandFix | str | None:
    """None when the drawn `hands` don't cross the product laid at `matrix` on `picture` and no
    drawn hand is `near_hand` (Julian Dec 13 10:38 PM PT: a hand that holds or moves the
    product is redrawn already touching it); else the fixed picture, or why the pasted
    picture is kept as it is."""
    from .new_place import find_copy, most_error
    from .real_paste import as_picture
    from .real_photo import save_picture

    size = (picture.shape[1], picture.shape[0])
    laid = np.asarray(cv2.warpAffine(body, matrix, size), np.uint8) > 127
    crossing = (laid & (hands > 0)).sum() >= CROSSING_SHARE * max(1, int(laid.sum()))
    if not crossing and not near_hand:
        return None
    started = time.monotonic()
    sent = save_picture(as_picture(picture), "hand-fix-sent.png")
    answer = gateway.edit_picture(
        job=job,
        purpose=FIX_PURPOSE,
        prompt=FIX_PROMPT.format(scene=" ".join(scene_words.split())),
        pictures=[sent, photo_key],
        keep_shape=True,
    )
    with PIL.Image.open(io.BytesIO(file_store.read(answer))) as opened:
        edited_picture = opened.convert("RGB").resize(size, PIL.Image.Resampling.LANCZOS)
    edited = np.ascontiguousarray(np.asarray(edited_picture)[:, :, ::-1])
    found, _ = find_copy(own, body, edited, np.asarray(matrix, np.float32))
    if isinstance(found, str):
        return f"the hand fix's picture didn't line up: {found}"
    if found.error > most_error(body, found.matrix):
        return f"the hand fix's picture lined up {found.error:.1f} px off"
    # Picture pixels to edited pixels: the paste's (relit) product moves with the line-up.
    to_edited = _three(found.matrix) @ np.linalg.inv(_three(matrix))
    moved = np.asarray(cv2.warpAffine(picture, to_edited[:2], size, flags=cv2.INTER_LINEAR))
    product = np.asarray(cv2.warpAffine(body, found.matrix, size), np.uint8)
    product = np.asarray(cv2.erode(product, np.ones((3, 3), np.uint8)), np.uint8)
    on_it = covered_mask(job, edited, product, name)
    # The redrawn hand (its arm may move) stays wherever it is, even at the product's edge.
    hand = seen_mask(edited, "hand")
    if hand.any():
        hand = np.asarray(cv2.dilate(hand, np.ones((7, 7), np.uint8)), np.uint8)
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


def _three(matrix: np.ndarray) -> np.ndarray:
    return np.vstack([np.asarray(matrix, np.float64), [0.0, 0.0, 1.0]])


# --- Whatever lies on the product (Julian, Dec 13 9:19 PM PT, "Yes, anything that lies on it"):
# SAM 3 marks the product still seen in the picture; inside the product's laid place, the
# drawing is kept wherever the product is no longer seen (a hand, wool on the pins, food on a
# board). By-hand test: 3 of 3 wool pictures kept the wool and hand, line-up 1.07 to 1.09 px.
SAM_MODEL = "fal-ai/sam-3/image"
# The covered part counts when it is at least this share of the product's laid place.
COVERED_SHARE = 0.005


def plain_name(name: str) -> str:
    """The product's name without its long tail, for SAM 3."""
    for cut in (" — ", " – ", " - ", " | ", "(", ","):
        name = name.split(cut)[0]
    return " ".join(name.split()[:5]) or "product"


def seen_mask(scene: Pixels, name: str) -> Pixels:
    """0/255: where SAM 3 sees the product `name` in `scene` (BGR)."""
    import base64

    import requests
    from django.conf import settings

    picture = PIL.Image.fromarray(np.ascontiguousarray(scene[:, :, ::-1]))
    buffer = io.BytesIO()
    picture.save(buffer, "JPEG", quality=95)
    answer = requests.post(
        f"{settings.FAL_BASE_URL}/{SAM_MODEL}",
        headers={"Authorization": f"Key {settings.FAL_KEY}", "Content-Type": "application/json"},
        json={
            "image_url": "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode(),
            "prompt": name,
            "return_multiple_masks": True,
            "max_masks": 8,
            "apply_mask": False,
        },
        timeout=300,
    )
    answer.raise_for_status()
    total = np.zeros(scene.shape[:2], bool)
    for mask in answer.json().get("masks") or []:
        got = requests.get(mask["url"], timeout=120)
        got.raise_for_status()
        with PIL.Image.open(io.BytesIO(got.content)) as opened:
            marked = opened.convert("L").resize((scene.shape[1], scene.shape[0]))
        total |= np.asarray(marked) > 127
    return np.asarray(total, np.uint8) * 255


def covered_mask(job: Job | None, scene: Pixels, near: Pixels, name: str) -> Pixels | None:
    """0/255: inside the product's laid place `near` (0/255), where the product isn't seen in
    `scene` any more (something lies on it or is held in front of it); None when that is too
    little to count, or SAM 3 sees no product at all."""
    del job
    place = near > 127
    if not place.any():
        return None
    seen = seen_mask(scene, name)
    if not seen.any():
        return None
    seen = np.asarray(cv2.morphologyEx(seen, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)), np.uint8)
    covered = place & (seen < 128)
    covered = (
        np.asarray(
            cv2.morphologyEx(
                covered.astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8)
            ),
            np.uint8,
        )
        > 127
    )
    if covered.sum() < COVERED_SHARE * place.sum():
        return None
    return np.asarray(
        cv2.dilate(covered.astype(np.uint8) * 255, np.ones((7, 7), np.uint8)), np.uint8
    )


# --- A hand at the product (Julian Dec 13 10:38 PM PT, "Yes, both parts"): the drawn hand
# beside or behind the product is redrawn too, since the video model makes up any contact the
# starting picture doesn't show. SAM 3 marks the hands; one within NEAR_SHARE of the product's
# size from its laid place counts.
NEAR_SHARE = 0.25


def hand_at_product(scene: Pixels, near: Pixels) -> Pixels | None:
    """0/255: the drawn hands in `scene` that come within NEAR_SHARE of the product's size of
    its laid place `near` (0/255); None when none does."""
    place = np.asarray(near > 127, np.uint8)
    if not place.any():
        return None
    hands = seen_mask(scene, "hand")
    if not hands.any():
        return None
    ys, xs = np.nonzero(place)
    reach = max(3, int(NEAR_SHARE * max(xs.max() - xs.min(), ys.max() - ys.min())))
    grown = cv2.dilate(place * 255, np.ones((2 * reach + 1, 2 * reach + 1), np.uint8))
    count, labels = cv2.connectedComponents(np.asarray(hands > 127, np.uint8))
    kept = np.zeros(hands.shape, bool)
    for label in range(1, count):
        part = labels == label
        if (part & (grown > 0)).any():
            kept |= part
    if kept.sum() < 50:
        return None
    return np.asarray(kept, np.uint8) * 255


# The mark of what lies on the product keeps off its own outline, base, shadow and reflection:
# only what is this far inside the product's final place counts (Dec 14: on a pouch alone, the
# outline and the base's shadow were put back to the drawing, 35,000 px, nothing lay on it).
INSIDE_SHARE = 0.03


def inside_product(covered: Pixels, place: Pixels) -> Pixels | None:
    """`covered` (0/255) kept only well inside the product's final `place` (0/255), and only
    parts big enough to be a thing lying on it; None when nothing is left."""
    inside = np.asarray(place > 127, np.uint8)
    if not inside.any():
        return None
    ys, xs = np.nonzero(inside)
    cut = max(4, int(INSIDE_SHARE * max(xs.max() - xs.min(), ys.max() - ys.min())))
    inside = np.asarray(cv2.erode(inside, np.ones((2 * cut + 1, 2 * cut + 1), np.uint8)), np.uint8)
    kept = np.asarray((covered > 0) & (inside > 0), np.uint8)
    kept = np.asarray(cv2.morphologyEx(kept, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8)), np.uint8)
    if kept.sum() < COVERED_SHARE * max(1, int(inside.sum())):
        return None
    return np.asarray(cv2.dilate(kept * 255, np.ones((5, 5), np.uint8)), np.uint8)
