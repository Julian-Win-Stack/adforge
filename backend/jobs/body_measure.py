"""Prototype (real product in scene, true size by the body): how many picture pixels make a
centimetre where a product sits on a person, measured from that person as drawn.

The picture model draws people at the framing it likes, not at the frame width the agent
asked for, so a product's true size measured against the stated frame comes out wrong both
ways (a 9 mm cross 1.5-1.8x too big on the neck, a 64 mm pendant called 0.72 when it was
right). People are a ruler the model draws with care: one vision call gives points on the
parts of the wearer that show, and code turns each into pixels per centimetre with ordinary
body sizes."""

import logging
from dataclasses import dataclass
from statistics import median
from typing import Literal

from pydantic import BaseModel

from gateway.gateway import call_model
from gateway.types import Handoff, Image
from jobs.models import Job

logger = logging.getLogger(__name__)

PURPOSE = "measure_person_in_picture"

INSTRUCTIONS = """The picture shows the product named in the handoff, maybe on or with a person.
Measure the one person who wears or holds the product, as drawn, so the product's size can be
compared with theirs. Every point is on that person only, never on anyone else in the picture.
Give points as whole numbers from 0 to 1000: x across the picture's width (0 left edge, 1000
right edge), y down its height (0 top, 1000 bottom). Be as exact as you can: each point on the
exact pixel edge or centre named.

For each part below, give its two points whenever that part of that person shows in the picture,
even when other parts (such as the face) are out of the picture. Leave a part out only when it is
hidden, turned well away from the camera, or cut off by the picture's edge.
- pupils: the centre of the left pupil and the centre of the right pupil. Only when the face
  looks roughly toward the camera: a head turned aside or tilted down brings the eyes closer
  together in the picture than they are, so leave it out then.
- neck: the neck's left and right skin outline at its narrowest, between the jaw and the
  collarbones, straight across the neck (not the shoulders, hair or collar).
- knuckles: across the back of one hand, the outer edge at the index finger's knuckle and the
  outer edge at the little finger's knuckle.
- fingertip: the width of one finger just below its nail, skin edge to skin edge, straight
  across the finger at right angles to its length (the finger nearest the product).
- face: the face's outline at the cheekbones, left and right side (not hair or ears). Only
  when the face looks roughly toward the camera, as for the pupils.
- thumbnail: across one thumbnail at its widest, the nail's own left and right edge (not the
  skin around it), straight across the thumb. Only when the nail faces the camera, not seen
  from its side.

Also say whether that person is an adult or a child, where the product is on them, and give a
tight box around the product's main part (leaving out a chain, cord or strap), in the same
0-1000 numbers.

Then say whether the product's real longest side can be read off this picture: yes only when
its whole main part is inside the picture with nothing hiding the ends of its longest side
(a finger resting on it elsewhere is fine), its longest side lies
roughly flat to the camera (not pointing toward or away from it), and it keeps its own shape
(not a soft thing whose shape comes from the body or hands wearing or holding it). Give a short
reason either way. If no person wears or holds the product, say person "none"."""


class Point(BaseModel):
    x: int
    y: int


class Pair(BaseModel):
    first: Point
    second: Point


class Box(BaseModel):
    left: int
    top: int
    right: int
    bottom: int


class Measured(BaseModel):
    person: Literal["adult", "child", "none"]
    product_on: Literal["neck", "hand", "wrist", "finger", "ear", "face", "body", "none"]
    product_box: Box | None
    longest_side_readable: bool
    readable_why: str
    pupils: Pair | None
    neck: Pair | None
    knuckles: Pair | None
    fingertip: Pair | None
    face: Pair | None
    thumbnail: Pair | None = None


class _Handoff(Handoff):
    product_name: str


# Ordinary sizes in centimetres, as the vision model marks them. Pupils 6.3 apart (the adult
# mean, and the steadiest body size) set the others: on 7 drawn adults the narrowest neck the
# model marks came to 8.6-9.1 cm against the pupils, the face at the cheekbones about 13, the
# hand across the four knuckles about 8. Children (about 6-10 years old): about four fifths.
# A thumbnail is about 1.4 cm across (adult thumbnails run 1.2-1.6).
SIZES_CM: dict[str, dict[str, float]] = {
    "adult": {
        "pupils": 6.3,
        "neck": 10.0,
        "knuckles": 8.0,
        "fingertip": 1.6,
        "face": 13.0,
        "thumbnail": 1.4,
    },
    "child": {
        "pupils": 5.4,
        "neck": 8.0,
        "knuckles": 6.2,
        "fingertip": 1.2,
        "face": 10.5,
        "thumbnail": 1.1,
    },
}
PARTS = ("pupils", "neck", "knuckles", "fingertip", "face", "thumbnail")
# Prototype (size in hand-only shots): with only hands in view and no knuckle row, the
# thumbnail is the one part that reads steadily (3-5% apart over 3 runs on 3 pictures). Its
# true size varies about 12% between people, so it is used only when no other part measures,
# and a product measured by it is resized only when it is more than this many times off.
THUMBNAIL = "thumbnail"
THUMBNAIL_LEAST_OFF = 1.3
# Parts that disagree by more than this (largest over smallest) give no measure.
MOST_DISAGREE = 1.35
# A part shorter than this many pixels is too short to measure (one pixel off is 10%).
LEAST_PART_PX = 10.0


@dataclass(frozen=True)
class BodyScale:
    """Pixels per centimetre near the product, from the person as drawn: each part's own
    figure, the one picked and why."""

    per_cm: float
    parts: dict[str, float]
    picked: str
    person: str

    @property
    def rough(self) -> bool:
        """Measured by the thumbnail alone: resized only when far off."""
        return self.picked == THUMBNAIL

    def form(self) -> dict[str, object]:
        return {
            "person": self.person,
            "parts_px_per_cm": {k: round(v, 2) for k, v in self.parts.items()},
            "picked": self.picked,
            "px_per_cm": round(self.per_cm, 2),
        }


def part_lengths(measured: Measured, width: int, height: int) -> dict[str, float]:
    """Each measured part's length in picture pixels."""
    lengths = {}
    for part in PARTS:
        pair = getattr(measured, part)
        if pair is None:
            continue
        dx = (pair.first.x - pair.second.x) / 1000 * width
        dy = (pair.first.y - pair.second.y) / 1000 * height
        length = float((dx * dx + dy * dy) ** 0.5)
        if length >= LEAST_PART_PX:
            lengths[part] = length
    return lengths


def scale_of(measured: Measured, width: int, height: int) -> BodyScale | str:
    """Pixels per centimetre at the product, or why there is none."""
    if measured.person == "none":
        return "no person wears or holds the product"
    sizes = SIZES_CM[measured.person]
    parts = {p: px / sizes[p] for p, px in part_lengths(measured, width, height).items()}
    # A fingertip is the least sure part (a few pixels across; a thumb or a little finger
    # differs by half), so it is never used.
    parts.pop("fingertip", None)
    thumbnail = parts.pop(THUMBNAIL, None)
    if not parts:
        if thumbnail is not None:
            return BodyScale(thumbnail, {THUMBNAIL: thumbnail}, THUMBNAIL, measured.person)
        return "no part of the person could be measured"
    # A part off the others (a hand turned side-on, a neck half hidden) is dropped, farthest
    # from the median first, while the rest disagree and at least two would remain.
    while len(parts) >= 3 and max(parts.values()) / min(parts.values()) > MOST_DISAGREE:
        middle = float(median(parts.values()))
        farthest = max(parts, key=lambda p: max(parts[p] / middle, middle / parts[p]))
        parts = {p: v for p, v in parts.items() if p != farthest}
    if max(parts.values()) / min(parts.values()) > MOST_DISAGREE:
        return "the person's parts disagree on the scale"
    return BodyScale(float(median(parts.values())), parts, "median", measured.person)


def measure(job: Job, picture_key: str, product_name: str) -> Measured:
    """One vision call (paid once) on the picture at `picture_key`."""
    return call_model(
        job=job,
        purpose=PURPOSE,
        instructions=INSTRUCTIONS,
        handoff=_Handoff(product_name=product_name),
        output=Measured,
        images=[Image("The picture", picture_key)],
        pay_once=True,
    )


def unreadable(measured: Measured) -> str:
    """Why the product's real longest side can't be read off the picture; "" when it can."""
    if measured.longest_side_readable:
        return ""
    return f"the product's longest side can't be read off this picture ({measured.readable_why})"


def person_scale(job: Job, picture_key: str) -> BodyScale | str | None:
    """The scale of the person who wears or holds the product in the picture; why it can't
    be measured; or None when no person does. Never raises: a failed call is a reason."""
    from jobs import product_card
    from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH

    try:
        measured = measure(job, picture_key, product_card.card_of(job).name)
    except Exception as error:  # A measurement never fails a picture.
        logger.warning("Job %s: person measure failed: %s", job.pk, error)
        return f"the measure failed ({type(error).__name__})"
    if measured.person == "none":
        return None
    return unreadable(measured) or scale_of(measured, FRAME_WIDTH, FRAME_HEIGHT)


@dataclass(frozen=True)
class DrawnSizing:
    """What code did about a drawn product's size next to the person: the picture's key (a
    new one when resized), the line for the agent ("" when nothing is said) and the record."""

    key: str
    line: str
    record: dict[str, object]


def size_drawn(job: Job, key: str, mm: float) -> DrawnSizing | None:
    """Prototype (true size by the body): a drawn picture showing the product on or with a
    person, the picture warped so the product is its true size (`mm` long) next to that
    person as drawn. None when no person wears or holds it or the product isn't found."""
    import io

    import numpy as np
    import PIL.Image

    from adforge import file_store
    from jobs import new_place, product_card
    from jobs.real_photo import save_picture

    try:
        with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
            picture = opened.convert("RGB")
        measured = measure(job, key, product_card.card_of(job).name)
    except Exception as error:  # A measurement never fails a picture.
        logger.warning("Job %s: drawn size measure failed: %s", job.pk, error)
        return None
    if measured.person == "none" or measured.product_box is None:
        return None
    width, height = picture.size
    box = measured.product_box
    left, right = sorted((box.left / 1000 * width, box.right / 1000 * width))
    top, bottom = sorted((box.top / 1000 * height, box.bottom / 1000 * height))
    now = max(right - left, bottom - top)
    if now < 2:
        return None
    scale = unreadable(measured) or scale_of(measured, width, height)
    record: dict[str, object] = {"measure": scale if isinstance(scale, str) else scale.form()}
    record["product_px"] = round(now, 1)
    if isinstance(scale, str):
        return DrawnSizing(key, "", record)
    true = mm / 10 * scale.per_cm
    goal = new_place.floored(now, true) / now
    record.update(true_px=round(true, 1), s_asked=round(true / now, 3), s_done=1.0)
    if new_place.near_enough(goal, by_person=True, rough=scale.rough):
        return DrawnSizing(key, f"In this picture {new_place.ABOUT_RIGHT}.", record)
    if goal > 1:
        # Prototype (X): a drawn product is only shrunk; one drawn too small stays as drawn
        # and nothing is said, as before the body measure.
        record["why_not"] = "drawn pictures are only shrunk"
        return DrawnSizing(key, "", record)
    beside = new_place.beside_person(rough=scale.rough)
    rgb = np.asarray(picture, np.uint8)
    warped = new_place.warp_box(rgb, (left, top, right, bottom), goal)
    if isinstance(warped, str):
        record["why_not"] = warped
        return DrawnSizing(
            key, f"In this picture {new_place.cannot_line(now / true, warped, beside)}.", record
        )
    out, warp = warped
    record.update(s_done=warp[2], warp=warp)
    new_key = save_picture(PIL.Image.fromarray(out), "body-sized.png")
    line = new_place.resized_line(now / true, (true / now) / warp[2], beside)
    return DrawnSizing(new_key, f"In this picture {line}.", record)


# Prototype (size from the shop's photos): at most this many of the shop's photos of the
# product on or with a person are measured when the page gives no size.
MOST_SIZE_PHOTOS = 4
# Where a size read from the shop's photos is kept beside `longest_side_mm`.
SIZE_FROM = "longest_side_from"
FROM_PHOTOS = "photos"


def size_from_photos(job: Job) -> tuple[float, list[dict[str, object]]] | None:
    """Prototype (size from the shop's photos): the product's main part's longest side in
    millimetres, read from the shop's own photos that show it worn or held by a person (each
    photo's product box over that person's pixels per centimetre; the median over the photos
    that give one), and a record of each photo; None when none gives a measure."""
    import io

    import PIL.Image

    from adforge import file_store
    from jobs import product_card, product_look

    name = product_card.card_of(job).name
    photos = [
        item
        for item in product_look.real_photos(job)
        if item.alone != "yes" and item.kind != "chart"
    ][:MOST_SIZE_PHOTOS]
    found: list[float] = []
    record: list[dict[str, object]] = []
    for item in photos:
        try:
            with PIL.Image.open(io.BytesIO(file_store.read(item.file))) as opened:
                width, height = opened.size
            measured = measure(job, item.file, name)
        except Exception as error:  # A measurement never stops the look line.
            logger.warning("Job %s: photo %s size measure failed: %s", job.pk, item.number, error)
            continue
        box = measured.product_box
        scale = (
            (unreadable(measured) or scale_of(measured, width, height))
            if box is not None
            else "no product found"
        )
        if isinstance(scale, str) or box is None:
            record.append({"photo": item.number, "measure": scale})
            continue
        length = max(
            abs(box.right - box.left) / 1000 * width, abs(box.bottom - box.top) / 1000 * height
        )
        mm = length / scale.per_cm * 10
        found.append(mm)
        record.append(
            {
                "photo": item.number,
                **scale.form(),
                "product_px": round(length, 1),
                "mm": round(mm, 1),
            }
        )
    if not found:
        return None
    return round(float(median(found)), 1), record
