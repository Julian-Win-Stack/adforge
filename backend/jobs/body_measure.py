"""The person measure (spec #1640 part 5.3): how many picture pixels make a centimetre where a
product sits on a person, measured from that person as drawn.

The picture model draws people at the framing it likes, not at the frame width asked for, so a
product's true size measured against the stated frame comes out wrong both ways (a 9 mm cross
1.5 to 1.8 times too big on the neck, a 64 mm pendant called 0.72 when it was right). People are
a ruler the model draws with care: one vision call gives points on the parts of the wearer that
show, and code turns each into pixels per centimetre with ordinary body sizes.

`person_scale` is what the paste steps call: a scale, a sentence saying why a person in the
picture gives none, or None when no person wears or holds the product. It never raises."""

import io
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import median
from typing import Literal

import PIL.Image
from pydantic import BaseModel

from adforge import file_store
from gateway.gateway import call_model
from gateway.models import ModelCall
from gateway.types import Handoff, Image

from . import joined_pages, notices, product_card
from .assembly import FRAME_HEIGHT, FRAME_WIDTH
from .library import CustomerPhoto, LibraryEntry
from .models import Job, Product

logger = logging.getLogger(__name__)

PURPOSE = "measure_person_in_picture"

BOX_PRODUCT_ITSELF = "Box the product itself, never its packaging or a printed picture of it."
WORN_BAND_IS_READABLE = (
    "A ring or bangle worn on a finger or wrist counts as readable when its full width across "
    "that finger or wrist is in view: that width is its longest side, and the part of the band "
    "behind the finger does not matter; box only that visible width."
)

BODY_POINTS = """\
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
  from its side."""

INSTRUCTIONS = f"""The picture shows the product named in the handoff, maybe on or with a person.
Measure the one person who wears or holds the product, as drawn, so the product's size can be
compared with theirs. Every point is on that person only, never on anyone else in the picture.
Give points as whole numbers from 0 to 1000: x across the picture's width (0 left edge, 1000
right edge), y down its height (0 top, 1000 bottom). Be as exact as you can: each point on the
exact pixel edge or centre named.

{BODY_POINTS}

Also say whether that person is an adult or a child, where the product is on them, and give a
tight box around the product's main part (leaving out a chain, cord or strap), in the same
0-1000 numbers.
{BOX_PRODUCT_ITSELF}

Then say whether the product's real longest side can be read off this picture: yes only when
its whole main part is inside the picture with nothing hiding the ends of its longest side
(a finger resting on it elsewhere is fine), its longest side lies roughly flat to the camera
(not pointing toward or away from it), and it keeps its own shape (not a soft thing whose shape
comes from the body or hands wearing or holding it). Give a short reason either way.
{WORN_BAND_IS_READABLE} If no
person wears or holds the product, say person "none"."""


class Point(BaseModel):
    x: int
    y: int


class Pair(BaseModel):
    first: Point
    second: Point


class Box(BaseModel):
    """A box in thousandths of the picture's width and height."""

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
    # Change when the instructions change so an older answer is never replayed.
    rules_version: int = 2


# Ordinary sizes in centimetres, as the vision model marks them. Pupils 6.3 apart (the adult
# mean, and the steadiest body size) set the others: on 7 drawn adults the narrowest neck the
# model marks came to 8.6 to 9.1 cm against the pupils, the face at the cheekbones about 13,
# the hand across the four knuckles about 8. Children (about 6 to 10 years old): about four
# fifths. A thumbnail is about 1.4 cm across (adult thumbnails run 1.2 to 1.6).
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
# With only hands in view, the thumbnail is the one part that reads steadily (3 to 5% apart
# over 3 runs on 3 pictures). Its true size varies about 12% between people, so it is used only
# when no other part measures, and such a measure is rough.
THUMBNAIL = "thumbnail"
# Parts that disagree by more than this (largest over smallest) give no measure.
MOST_DISAGREE = 1.35
# A part shorter than this many pixels is too short to measure (one pixel off is 10%).
LEAST_PART_PX = 10.0

# The most of the shop's photos measured for the product's size (`size_from_photos`).
MOST_SIZE_PHOTOS = 8
ENOUGH_SIZE_PHOTOS = 3
_PERSON_ORDER = {"hands only": 0, "body": 1, "": 2}
NO_PRODUCT = "no product found"

NO_PERSON = "no person wears or holds the product"
NO_PART = "no part of the person could be measured"
DISAGREE = "the person's parts disagree on the scale"


@dataclass(frozen=True)
class BodyScale:
    """Pixels per centimetre near the product, from the person as drawn: each part's own
    figure, the one picked (`median`, or `thumbnail` when it alone measured) and the person."""

    per_cm: float
    parts: dict[str, float]
    picked: str
    person: str

    @property
    def rough(self) -> bool:
        """Measured by the thumbnail alone."""
        return self.picked == THUMBNAIL

    def form(self) -> dict[str, object]:
        """The record kept with a picture."""
        return {
            "person": self.person,
            "parts_px_per_cm": {part: round(v, 2) for part, v in self.parts.items()},
            "picked": self.picked,
            "px_per_cm": round(self.per_cm, 2),
        }


def part_lengths(measured: Measured, width: int, height: int) -> dict[str, float]:
    """Each measured part's length in pixels of a `width` x `height` picture; parts too short
    to measure are left out."""
    lengths = {}
    for part in PARTS:
        pair = getattr(measured, part)
        if pair is None:
            continue
        across = (pair.first.x - pair.second.x) / 1000 * width
        down = (pair.first.y - pair.second.y) / 1000 * height
        length = float((across * across + down * down) ** 0.5)
        if length >= LEAST_PART_PX:
            lengths[part] = length
    return lengths


def scale_of(measured: Measured, width: int, height: int) -> BodyScale | str:
    """Pixels per centimetre at the product in a `width` x `height` picture, or why there is
    none."""
    if measured.person == "none":
        return NO_PERSON
    sizes = SIZES_CM[measured.person]
    parts = {part: px / sizes[part] for part, px in part_lengths(measured, width, height).items()}
    # A fingertip is a few pixels across and a thumb and a little finger differ by half, so it
    # is never used.
    parts.pop("fingertip", None)
    thumbnail = parts.pop(THUMBNAIL, None)
    if not parts:
        if thumbnail is not None:
            return BodyScale(thumbnail, {THUMBNAIL: thumbnail}, THUMBNAIL, measured.person)
        return NO_PART
    # A part off the others (a hand turned side-on, a neck half hidden) is dropped, farthest
    # from the median first, while the rest disagree and at least two would remain.
    while len(parts) >= 3 and max(parts.values()) / min(parts.values()) > MOST_DISAGREE:
        middle = float(median(parts.values()))
        farthest = max(parts, key=lambda part: max(parts[part] / middle, middle / parts[part]))
        parts = {part: v for part, v in parts.items() if part != farthest}
    if max(parts.values()) / min(parts.values()) > MOST_DISAGREE:
        return DISAGREE
    return BodyScale(float(median(parts.values())), parts, "median", measured.person)


def measure(job: Job, picture_key: str, *, resume_size: bool = False) -> Measured:
    """One vision call on the picture at `picture_key`, paid once for the same picture."""
    pieces = joined_pages.pieces_of(job.product)
    # The saved size is the chat's own page's product's, so of a joined product that one piece
    # is measured.
    name = pieces[0].name if pieces else product_card.card_of(job).name
    handoff = _Handoff(product_name=name)
    image = Image("The picture", picture_key)
    if resume_size:
        # A deferred product-size read must not re-send an interrupted or failed attempt.
        attempt = ModelCall.objects.filter(
            job__product_id=job.product_id,
            purpose=PURPOSE,
            handoff=handoff.model_dump(mode="json"),
            images=[{"key": image.key, "label": image.label}],
        ).last()
        if attempt is not None:
            if attempt.outcome == ModelCall.Outcome.SUCCEEDED:
                return Measured.model_validate(attempt.output)
            raise RuntimeError(attempt.error or "the previous size measure was interrupted")
    return call_model(
        job=job,
        purpose=PURPOSE,
        instructions=INSTRUCTIONS,
        handoff=handoff,
        output=Measured,
        images=[image],
        pay_once=True,
        save_intent=resume_size,
    )


def unreadable(measured: Measured) -> str:
    """Why the product's real longest side can't be read off the picture; "" when it can."""
    if measured.longest_side_readable:
        return ""
    return f"the product's longest side can't be read off this picture ({measured.readable_why})"


def person_scale(job: Job, picture_key: str) -> BodyScale | str | None:
    """The scale of the person who wears or holds the product in a frame-sized picture; a
    sentence saying why that person gives none; or None when no person does. Never raises: a
    failed call is a sentence and a developer notice."""
    try:
        measured = measure(job, picture_key)
    except Exception as error:  # A measurement never fails a picture.
        logger.warning("Job %s: person measure failed: %s", job.pk, error)
        notices.post_once(
            job,
            notices.PERSON_MEASURE_FAILED,
            f"Measuring the person in a picture failed ({type(error).__name__}: {error}); "
            "the picture goes on unmeasured.",
        )
        return f"the measure failed ({type(error).__name__})"
    if measured.person == "none":
        return None
    return unreadable(measured) or scale_of(measured, FRAME_WIDTH, FRAME_HEIGHT)


def photos_for_size(photos: Sequence[LibraryEntry]) -> list[LibraryEntry]:
    """The photos eligible for a worn or held measure, in the order they are tried."""
    return sorted(
        (
            item
            for item in photos
            if item.person in ("hands only", "body")
            or (item.person == "" and item.alone != "yes" and item.kind != "chart")
        ),
        key=lambda item: (_PERSON_ORDER[item.person], item.number),
    )[:MOST_SIZE_PHOTOS]


def size_from_photos(
    job: Job, photos: Sequence[LibraryEntry], *, resume_size: bool = False
) -> tuple[float, list[dict[str, object]]] | None:
    """The product's main part's longest side in millimetres, read from the shop's own photos
    of it worn or held. Measure photos labelled hands only, then body, then eligible
    unlabelled photos, each by library number. Keep the median from the first three successes
    across up to eight photos, rounded to 0.1 mm, along with each attempt's result or reason.
    When no photo gives a size, return None. A failed call skips its photo with a developer
    notice."""
    found: list[float] = []
    record: list[dict[str, object]] = []
    for item in photos_for_size(photos):
        try:
            with PIL.Image.open(io.BytesIO(file_store.read(item.file))) as opened:
                width, height = opened.size
            measured = (
                measure(job, item.file, resume_size=True)
                if resume_size
                else measure(job, item.file)
            )
        except Exception as error:  # A measurement never stops the look line.
            logger.warning("Job %s: photo %s size measure failed: %s", job.pk, item.number, error)
            origin = "customer's" if isinstance(item.source, CustomerPhoto) else "shop's"
            notices.post_once(
                Product.objects.get(pk=job.product_id),
                notices.PERSON_MEASURE_FAILED,
                f"Measuring the person in the {origin} photo {item.number} for the product's size "
                f"failed ({type(error).__name__}: {error}); the photo is skipped.",
            )
            record.append(
                {"photo": item.number, "measure": f"the measure failed ({type(error).__name__})"}
            )
            continue
        box = measured.product_box
        scale = (
            NO_PRODUCT if box is None else unreadable(measured) or scale_of(measured, width, height)
        )
        if isinstance(scale, str) or box is None:
            record.append({"photo": item.number, "measure": scale})
            continue
        product_px = max(
            abs(box.right - box.left) / 1000 * width, abs(box.bottom - box.top) / 1000 * height
        )
        mm = product_px / scale.per_cm * 10
        found.append(mm)
        record.append(
            {
                "photo": item.number,
                **scale.form(),
                "product_px": round(product_px, 1),
                "mm": round(mm, 1),
            }
        )
        if len(found) == ENOUGH_SIZE_PHOTOS:
            break
    if not found:
        return None
    return round(float(median(found)), 1), record
