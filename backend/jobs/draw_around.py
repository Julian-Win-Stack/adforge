"""Widen the scene around a complete real picture on a grey canvas."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np
from PIL import Image

from gateway.gateway import edit_picture

from . import real_photo
from .assembly import FRAME_HEIGHT, FRAME_WIDTH
from .models import Job

PURPOSE = "draw_around_real_photo"
HOW = "drawn_around"
DEFAULT_WIDTH = 55
type FrameEdge = Literal["top", "bottom"]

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
    "replaces that person's head, face and hair, with this person's, and the body, product and "
    "place stay as photographed. In the shop's own picture the person stays as photographed."
)
NECK_FACT = (
    "Above a picture that cuts a person off at the neck there is only their face. When the face "
    "stays out of view, nothing true can be drawn above that edge, and the picture model fills "
    "the space with more neck: a picture laid 151 px below the top of the 1920 px frame came "
    "back with a neck more than twice as long."
)
AGAINST_FACT = (
    "For draw_around: 'top' lays the picture against the top of the frame, so new picture is "
    f"drawn only beside and below it; 'bottom' is the same at the bottom. {NECK_FACT} So lay "
    "such a picture against the top. When set, photo_middle is not used."
)
IN_THE_MIDDLE = "in the middle and empty grey around it"
AGAINST_EDGE: dict[FrameEdge, str] = {
    "top": "against the top edge and empty grey beside and below it",
    "bottom": "against the bottom edge and empty grey beside and above it",
}
REQUEST = (
    "This picture has a real photo {where}. The photo shows: "
    "{label} Draw the rest of the scene in the grey area so the photo becomes {around} Match "
    "the photo's light, colour, sharpness and grain so no edge shows where the photo ends. "
    "{inside} Keep every mark, logo and letter on the product exactly as in the photo. Add no "
    "new text, no new logos and no other people in the drawn area."
)
HIDDEN_REQUEST = (
    "The source photo could not be shown without the customer's face. Draw {around} Use the "
    "description of the product view: {label} Match the product's marks, logo and letters to "
    "any product reference supplied. Add no new text, logos or other people. {inside}"
)
HIDDEN_PRODUCT = "The second picture shows the product. Use it for the product's appearance."
HIDDEN_CAST = (
    "The {nth} picture shows the person for this scene: use that person's face, hair and skin."
)
HEAD_SPACE = "The grey area inside the photo is where the new head goes. Fill that area."
KEEP_INSIDE = "Change nothing inside the photo: not the people, not the product, not the colours."
COLOUR_INSIDE = (
    "One change inside the photo, and only this one: the {product} is {new} instead of {old}. "
    "Change only that colour. Its shape, size, seams, buttons and every mark, logo and letter on "
    "it stay exactly as in the photo, and nothing else in the photo changes: "
    "{unchanged}."
)
COLOUR_REFERENCE = (
    "The second picture shows the same product in that colour: take only the colour from it."
)
COLOUR_UNCHANGED_FACE = "not the body, the pose, the clothes, the other colours"
FACE_SWAP = (
    "The {nth} picture is a portrait of another person. The face in the photo is redrawn as "
    "the person in the portrait: the same face, hair and skin. Nothing else in the photo changes: "
    "not the body, the pose, the clothes, the product or the colours."
)
FACE_SWAP_WITH_COLOUR = (
    "The {nth} picture is a portrait of another person. The face in the photo is redrawn as "
    "the person in the portrait: the same face, hair and skin."
)
FACE_SWAP_END = (
    "The portrait only says who the person is: do not copy its pose, clothes or background."
)
PORTRAIT_NO_FACE = (
    "The {nth} picture is a portrait of this same person. Wherever the drawn area shows their "
    "face or head, make it this person: the same face, hair and skin. The portrait only says "
    "who they are: do not copy its pose, clothes or background."
)


class PictureUnavailable(Exception):
    """The source or generated picture could not be opened."""


@dataclass(frozen=True)
class ColourChange:
    product: str
    new: str
    old: str
    reference: str | None


@dataclass(frozen=True)
class Placement:
    scale: float
    shift: tuple[float, float]

    @property
    def stayed_in_place(self) -> bool:
        return 0.98 <= self.scale <= 1.02 and max(map(abs, self.shift)) < FRAME_WIDTH * 0.01


def width_share(asked: int | None) -> int:
    return DEFAULT_WIDTH if asked is None else min(80, max(40, asked))


def laid_box(
    size: tuple[int, int], width: int, middle: int | None, against: FrameEdge | None = None
) -> tuple[int, int, int, int]:
    """Fit the entire photo within the requested width and the canvas height, with no gap to
    the frame edge it is laid against."""
    source_width, source_height = size
    scale = min(FRAME_WIDTH * width / 100 / source_width, FRAME_HEIGHT * 0.9 / source_height)
    w = max(1, round(source_width * scale))
    h = max(1, round(source_height * scale))
    left = (FRAME_WIDTH - w) // 2
    if against == "top":
        top = 0
    elif against == "bottom":
        top = FRAME_HEIGHT - h
    else:
        centre = FRAME_HEIGHT * (50 if middle is None else middle) / 100
        top = max(0, min(FRAME_HEIGHT - h, round(centre) - h // 2))
    return left, top, left + w, top + h


def request(
    label: str,
    around: str,
    *,
    colour: ColourChange | None = None,
    portrait: str | None = None,
    replace_customer: bool = False,
    hidden_photo: bool = False,
    product_reference: str | None = None,
    against: FrameEdge | None = None,
) -> tuple[str, list[str]]:
    """Build the edit words and ordered images after the canvas."""
    label = " ".join(label.split()) or "the shop's product"
    around = " ".join(around.split())
    if not label.endswith((".", "!", "?")):
        label += "."
    if not around.endswith((".", "!", "?")):
        around += "."
    inside = "" if hidden_photo else KEEP_INSIDE
    lines, references = [], []
    if hidden_photo and product_reference:
        lines.append(HIDDEN_PRODUCT)
        references.append(product_reference)
    if colour is not None and not hidden_photo:
        inside = COLOUR_INSIDE.format(
            product=colour.product,
            new=colour.new,
            old=colour.old,
            unchanged=COLOUR_UNCHANGED_FACE
            if replace_customer
            else "not the people, not the other colours",
        )
        if colour.reference:
            lines.append(COLOUR_REFERENCE)
            references.append(colour.reference)
    if portrait:
        nth = "third" if references else "second"
        if replace_customer:
            if hidden_photo:
                inside = HIDDEN_CAST.format(nth=nth)
            elif colour is None:
                inside = " ".join((HEAD_SPACE, FACE_SWAP.format(nth=nth)))
            else:
                inside = " ".join((inside, HEAD_SPACE, FACE_SWAP_WITH_COLOUR.format(nth=nth)))
            lines.append(FACE_SWAP_END)
        else:
            lines.append(PORTRAIT_NO_FACE.format(nth=nth))
        references.append(portrait)
    template = HIDDEN_REQUEST if hidden_photo else REQUEST
    where = AGAINST_EDGE[against] if against else IN_THE_MIDDLE
    prompt = template.format(label=label, around=around, inside=inside, where=where)
    return " ".join([prompt, *lines]), references


def make(
    job: Job,
    photo: str,
    prompt: str,
    box: tuple[int, int, int, int],
    references: Sequence[str],
    *,
    checkpoint_key: str,
    details: dict[str, str | None],
    drawn_before: str | None,
    before_drawing: Callable[[str], None],
) -> tuple[str, Placement | None]:
    """Send the canvas for editing and save the model's output whole."""
    original = real_photo.opened_or_raise(photo, PictureUnavailable, "the photo file")
    left, top, right, bottom = box
    canvas = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (128, 128, 128))
    canvas.paste(
        original.resize((right - left, bottom - top), Image.Resampling.LANCZOS), (left, top)
    )
    key = drawn_before
    if key is None:
        canvas_file = real_photo.save_picture(canvas, "draw-around-canvas.png")
        before_drawing(prompt)
        key = edit_picture(
            job=job,
            purpose=PURPOSE,
            prompt=prompt,
            pictures=[canvas_file, *references],
            keep_shape=True,
            details=details,
        )
    output = real_photo.opened_or_raise(key, PictureUnavailable, "the drawn picture")
    if output.size != canvas.size:
        output = output.resize(canvas.size, Image.Resampling.LANCZOS)
    file = real_photo.save_picture(output, "drawn-around.png", checkpoint_key=checkpoint_key)
    return file, locate(canvas, box, output)


def locate(
    canvas: Image.Image, box: tuple[int, int, int, int], output: Image.Image
) -> Placement | None:
    """Measure the scale and centre displacement of a feature-matched copy."""
    source = cv2.cvtColor(np.asarray(canvas), cv2.COLOR_RGB2GRAY)
    result = cv2.cvtColor(np.asarray(output), cv2.COLOR_RGB2GRAY)
    left, top, right, bottom = box
    mask = np.zeros_like(source)
    mask[top:bottom, left:right] = 255
    sift = cv2.SIFT.create(nfeatures=4000)
    source_points, source_features = sift.detectAndCompute(source, mask)
    output_points, output_features = sift.detectAndCompute(result, None)
    if source_features is None or output_features is None:
        return None
    pairs = cv2.BFMatcher().knnMatch(source_features, output_features, k=2)
    matches = [
        pair[0] for pair in pairs if len(pair) >= 2 and pair[0].distance < 0.75 * pair[1].distance
    ]
    if len(matches) < 8:
        return None
    source_xy = np.asarray(
        [source_points[match.queryIdx].pt for match in matches], dtype=np.float32
    )
    output_xy = np.asarray(
        [output_points[match.trainIdx].pt for match in matches], dtype=np.float32
    )
    transform, inliers = cv2.estimateAffinePartial2D(
        source_xy,
        output_xy,
        method=cv2.RANSAC,
        ransacReprojThreshold=6,
    )
    if transform is None or inliers is None or int(inliers.sum()) < 8:
        return None
    scale = float(np.hypot(transform[0, 0], transform[1, 0]))
    if not 0.5 <= scale <= 1.05:
        return None
    centre = np.array(((left + right) / 2, (top + bottom) / 2))
    dx, dy = transform[:, :2] @ centre + transform[:, 2] - centre
    return Placement(scale, (float(dx), float(dy)))


def new_picture_fact(box: tuple[int, int, int, int]) -> str:
    """How much of the frame's height is new picture above and below the laid photo."""
    _, top, _, bottom = box
    above, below = (round(100 * gap / FRAME_HEIGHT) for gap in (top, FRAME_HEIGHT - bottom))
    return (
        f"New picture drawn above the laid photo: {above} percent of the frame's height; "
        f"below it: {below} percent."
    )


def place_fact(placement: Placement | None, number: int) -> str:
    if placement is None:
        return (
            "Code could not find the laid picture in the result, so the picture model redrew it: "
            f"the product is now a copy. Compare it with library picture {number}."
        )
    if placement.stayed_in_place:
        return "The picture stayed in place."
    return (
        "The picture model redrew the picture as a wider shot "
        f"(at x{placement.scale:.2f} of the size it was laid): the product is now a copy. "
        f"Compare it with library picture {number}."
    )
