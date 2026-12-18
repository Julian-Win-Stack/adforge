"""Draw the scene around a whole real picture (spec #1806, Piece 6; prototype).

Code lays the real picture inside the tall frame on plain mid grey and the picture model draws
the scene in the grey. No pixels are pasted back. Code then finds the laid picture in the result
and records whether it stayed in place or was redrawn as a wider shot."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import cv2
import numpy as np
import PIL.Image

from gateway.gateway import edit_picture
from jobs.models import Job

from .assembly import FRAME_HEIGHT, FRAME_WIDTH
from .real_photo import PixelsNotPasted, opened_or_raise, save_picture

PURPOSE = "draw_around_real_photo"
HOW = "drawn_around"
GREY = (128, 128, 128)
LEAST_WIDTH = 40
MOST_WIDTH = 80
DEFAULT_WIDTH = 55
# Stayed in place: the found copy's size within this share of the laid size, and its middle
# moved less than this share of the frame's width.
SAME_SIZE = 0.02
SAME_PLACE = 0.01
# Sizes the laid picture is looked for at in the result.
LEAST_SCALE, MOST_SCALE = 0.5, 1.05

METHOD_FACT = (
    "draw_around: code lays the whole real picture inside the tall frame and the picture model "
    "draws the scene you write in around, so the product, the hand or body it sits on and its "
    "size stay as photographed. It suits a shot that is a wider view of the picture's own "
    "moment. Laid at about 55 percent of the frame's width the picture stayed in place in 9 of "
    "9 test pictures; laid at 80 percent, 3 close-ups of 3 came back as a new wider shot with "
    "the product redrawn. The answer says which happened."
)
AROUND_FACT = (
    "Required for draw_around: what the picture becomes when widened, in your own words, such "
    "as the rest of the person or thing the picture cuts off and the place around it."
)
PERSON_FACT = (
    "For draw_around: the cast member whose face the drawn area gets; their portrait is sent "
    "to the picture model. Required when the picture is a customer's and shows a face: code "
    "changes only that face to this person's, then draws this person's portrait again from "
    "that picture, so every shot after it shows the same face and hair. In the shop's own "
    "picture the person stays as photographed."
)

REQUEST = (
    "This picture has a real photo in the middle and empty grey around it. The photo shows: "
    "{label} Draw the rest of the scene in the grey area so the photo becomes {around} Match "
    "the photo's light, colour, sharpness and grain so no edge shows where the photo ends. "
    "{inside} Keep every mark, logo and letter on the product exactly as in the photo. Add no "
    "new text, no new logos and no other people in the drawn area."
)
KEEP_INSIDE = "Change nothing inside the photo: not the people, not the product, not the colours."
COLOUR_INSIDE = (
    "One change inside the photo, and only this one: the {product} is {new} instead of {old}. "
    "Change only that colour. Its shape, size, seams, buttons and every mark, logo and letter on "
    "it stay exactly as in the photo, and nothing else in the photo changes: {unchanged}."
)
COLOUR_UNCHANGED = "not the people, not the other colours"
COLOUR_UNCHANGED_FACE = "not the body, the pose, the clothes, the other colours"
COLOUR_REFERENCE = (
    "The {nth} picture shows the same product in that colour: take only the colour from it."
)
# The customer-face words of the design thread's by-hand test (Dec 17 2026, 6 of 6).
FACE_SWAP = (
    "The {nth} picture is a portrait of another person. The face in the photo is redrawn as "
    "the person in the portrait: the same face, hair and skin. Nothing else in the photo "
    "changes: not the body, the pose, the clothes, the product or the colours."
)
FACE_SWAP_WITH_COLOUR = (
    "The {nth} picture is a portrait of another person. The face in the photo is redrawn as "
    "the person in the portrait: the same face, hair and skin."
)
FACE_SWAP_END = (
    "The portrait only says who the person is: do not copy its pose, clothes or background."
)
# The ad's person drawn again from a face-swapped customer picture (spec #1806 Piece 11), so
# every shot shows the swapped picture's face and hair. The by-hand words (Dec 17 2026), said
# of any person.
PORTRAIT_FROM_SWAP = (
    "A head-and-shoulders portrait photo of the person in this picture: the same face, the "
    "same hair and the same skin. They face the camera on a plain light grey background in soft "
    "daylight, wearing a plain grey t-shirt. Nothing in their hands. No text."
)
PORTRAIT_FROM_SWAP_SIZE = "1024x1536"
PORTRAIT_NO_FACE = (
    "The {nth} picture is a portrait of this same person. Wherever the drawn area shows their "
    "face or head, make it this person: the same face, hair and skin. The portrait only says "
    "who they are: do not copy its pose, clothes or background."
)
NTH = {2: "second", 3: "third"}


@dataclass(frozen=True)
class ColourChange:
    product: str
    new: str
    old: str
    reference: str | None  # a real picture's key in the new colour


@dataclass(frozen=True)
class Drawn:
    file: str
    prompt: str
    box: tuple[int, int, int, int]  # where the picture was laid in the frame
    found: bool
    scale: float | None
    shift: tuple[float, float] | None
    # Mean difference inside the laid picture, 0-255, when it stayed in place (recorded only:
    # a face change redraws more, 15-26 in the by-hand test, against 5-15 without).
    inside_difference: float | None = None

    @property
    def stayed_in_place(self) -> bool:
        if not self.found or self.scale is None or self.shift is None:
            return False
        return abs(self.scale - 1) <= SAME_SIZE and max(map(abs, self.shift)) < (
            SAME_PLACE * FRAME_WIDTH
        )


def width_share(asked: int | None) -> int:
    """The picture's share of the frame's width, in percent, inside the allowed range."""
    if asked is None:
        return DEFAULT_WIDTH
    return min(max(asked, LEAST_WIDTH), MOST_WIDTH)


def laid_box(size: tuple[int, int], width: int, middle: int | None) -> tuple[int, int, int, int]:
    """Where a picture of `size` is laid: `width` percent of the frame's width, its middle at
    `middle` percent of the frame's height (default 50), made smaller to fit a tall picture."""
    w, h = size
    laid_w = round(FRAME_WIDTH * width / 100)
    laid_h = round(h * laid_w / w)
    most_h = round(FRAME_HEIGHT * 0.9)
    if laid_h > most_h:
        laid_w, laid_h = round(laid_w * most_h / laid_h), most_h
    left = (FRAME_WIDTH - laid_w) // 2
    centre = round(FRAME_HEIGHT * (50 if middle is None else min(max(middle, 0), 100)) / 100)
    top = min(max(centre - laid_h // 2, 0), FRAME_HEIGHT - laid_h)
    return left, top, left + laid_w, top + laid_h


def request(
    label: str,
    around: str,
    *,
    colour: ColourChange | None = None,
    face_swap: bool = False,
    portrait: bool = False,
) -> tuple[str, int | None, int | None]:
    """The words for the picture model, with the picture numbers of the colour reference and
    the portrait (None when not sent). The canvas is picture 1."""
    sentence = " ".join(label.split())
    if not sentence.endswith((".", "!", "?")):
        sentence += "."
    widened = " ".join(around.split()).rstrip(".") + "."
    next_number = 2
    colour_number = portrait_number = None
    if colour is not None and colour.reference is not None:
        colour_number, next_number = next_number, next_number + 1
    if face_swap or portrait:
        portrait_number = next_number
    if colour is not None:
        inside = COLOUR_INSIDE.format(
            product=colour.product,
            new=colour.new,
            old=colour.old,
            unchanged=COLOUR_UNCHANGED_FACE if face_swap else COLOUR_UNCHANGED,
        )
        if face_swap:
            inside += " " + FACE_SWAP_WITH_COLOUR.format(nth=NTH[portrait_number or 2])
    elif face_swap:
        inside = FACE_SWAP.format(nth=NTH[portrait_number or 2])
    else:
        inside = KEEP_INSIDE
    words = REQUEST.format(label=sentence, around=widened, inside=inside)
    extra = []
    if colour_number is not None:
        extra.append(COLOUR_REFERENCE.format(nth=NTH[colour_number]))
    if portrait_number is not None:
        extra.append(
            FACE_SWAP_END if face_swap else PORTRAIT_NO_FACE.format(nth=NTH[portrait_number])
        )
    return " ".join([words, *extra]), colour_number, portrait_number


def make(
    job: Job,
    photo: str,
    prompt: str,
    box: tuple[int, int, int, int],
    *,
    further: Sequence[str] = (),
    drawn_before: str | None = None,
    before_drawing: Callable[[str], None] | None = None,
    on_drawing: Callable[[], None] | None = None,
    checkpoint_key: str | None = None,
) -> Drawn:
    """The real picture at `photo` laid in `box` on grey, the scene drawn around it by the
    picture model (or `drawn_before`, a drawing made for this step before a restart), and where
    the laid picture is in the result."""
    picture = opened_or_raise(photo, PixelsNotPasted, "the photo file").convert("RGB")
    left, top, right, bottom = box
    laid = picture.resize((right - left, bottom - top), PIL.Image.Resampling.LANCZOS)
    canvas = PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), GREY)
    canvas.paste(laid, (left, top))
    key = drawn_before
    if key is None:
        canvas_file = save_picture(canvas, "draw-around-canvas.png")
        if before_drawing is not None:
            before_drawing(prompt)
        if on_drawing is not None:
            on_drawing()
        key = edit_picture(
            job=job,
            purpose=PURPOSE,
            prompt=prompt,
            pictures=[canvas_file, *further],
            keep_shape=True,
        )
    drawn = opened_or_raise(key, PixelsNotPasted, "the drawn picture").convert("RGB")
    if drawn.size != (FRAME_WIDTH, FRAME_HEIGHT):
        drawn = drawn.resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS)
    file = save_picture(drawn, "drawn-around.png", checkpoint_key=checkpoint_key)
    found = where(canvas, box, drawn)
    if found is None:
        return Drawn(file, prompt, box, False, None, None)
    scale, shift = found
    inset = 16
    inner = (left + inset, top + inset, right - inset, bottom - inset)
    difference = float(
        np.abs(
            np.asarray(canvas.crop(inner), np.float32) - np.asarray(drawn.crop(inner), np.float32)
        ).mean()
    )
    return Drawn(file, prompt, box, True, scale, shift, round(difference, 1))


def where(
    canvas: PIL.Image.Image, box: tuple[int, int, int, int], drawn: PIL.Image.Image
) -> tuple[float, tuple[float, float]] | None:
    """The size and the move of the laid picture's copy in `drawn`, against where it was laid
    in `canvas` (both frame-sized): its scale and the shift of its middle in pixels. None when
    no copy is found at a size between LEAST_SCALE and MOST_SCALE."""
    grey_canvas = cv2.cvtColor(np.asarray(canvas), cv2.COLOR_RGB2GRAY)
    grey_drawn = cv2.cvtColor(np.asarray(drawn), cv2.COLOR_RGB2GRAY)
    mask = np.zeros_like(grey_canvas)
    left, top, right, bottom = box
    mask[top:bottom, left:right] = 255
    sift = cv2.SIFT.create(nfeatures=4000)
    points_a, found_a = sift.detectAndCompute(grey_canvas, mask)
    points_b, found_b = sift.detectAndCompute(grey_drawn, None)
    if found_a is None or found_b is None or len(points_a) < 8 or len(points_b) < 8:
        return None
    pairs = cv2.BFMatcher().knnMatch(found_a, found_b, k=2)
    good = [p for p, *rest in pairs if rest and p.distance < 0.75 * rest[0].distance]
    if len(good) < 8:
        return None
    a = np.array([points_a[g.queryIdx].pt for g in good], dtype=np.float32)
    b = np.array([points_b[g.trainIdx].pt for g in good], dtype=np.float32)
    matrix, inliers = cv2.estimateAffinePartial2D(a, b, method=cv2.RANSAC, ransacReprojThreshold=6)
    if matrix is None or inliers is None or int(inliers.sum()) < 8:
        return None
    scale = float(np.hypot(matrix[0, 0], matrix[1, 0]))
    if not LEAST_SCALE <= scale <= MOST_SCALE:
        return None
    middle = np.array([(left + right) / 2, (top + bottom) / 2], dtype=np.float32)
    moved = matrix[:, :2] @ middle + matrix[:, 2] - middle
    return round(scale, 3), (round(float(moved[0]), 1), round(float(moved[1]), 1))


def place_fact(drawn: Drawn, number: int) -> str:
    """What the answer tells about where the picture ended up."""
    if drawn.stayed_in_place:
        return "The picture stayed in place."
    if drawn.found and drawn.scale is not None:
        return (
            f"The picture model redrew the picture as a wider shot (at x{drawn.scale:.2f} of "
            f"the size it was laid): the product is now a copy. Compare it with library "
            f"picture {number}."
        )
    return (
        "Code could not find the laid picture in the result, so the picture model redrew it: "
        f"the product is now a copy. Compare it with library picture {number}."
    )
