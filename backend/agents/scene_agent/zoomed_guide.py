"""Prototype (#1587 round 3, never merged): for a tiny product, an enlarged cut of its main
part from the shop's real photos (a "guide"), made once per product, for the first drawing,
the picture check, the product redraw and the owner's "the product looks wrong" fix.

The small true crop shows a tiny product's main part only some 35 px tall, so the drawing
guesses its shape, the check cannot see a wrong part and the redraw guesses again. A square
four times the main part's longer side, enlarged to 1024 px, shows it about 250 px tall."""

import io
import json
import logging
from dataclasses import dataclass

import PIL.Image
import PIL.ImageOps

from adforge import file_store
from gateway.gateway import call_model
from gateway.types import Handoff, Image
from jobs import as_the_product, notices, product_card, product_look
from jobs.models import Job

logger = logging.getLogger(__name__)

PURPOSE = "find_product_in_photo"
SIDE = 1024
CUT_TIMES = 4
# A guide whose main part has fewer real pixels than this on its longer side adds no shape.
SMALLEST_PART = 60
# A drawn main part shorter than this gets a zoomed cut beside the guides in the check.
CHECK_BELOW = 150
MOST_GUIDES = 2
# A tiny product whose main part is under this share of the starting picture's height is told
# the video fact (#1587, one cross necklace, Dec 11 2026: 59 px of 2048 thinned within seconds,
# 118 px held; in the filmed ads 36 to 73 px of 1920 thinned, 82 px and up held).
SMALL_IN_FRAME = 0.045

FIND_INSTRUCTIONS = """Find the product named in the handoff in this real photo of it. Give a
tight box around the product's main part only: the part that carries its shape (such as a
pendant, a charm or the head of a tool), leaving out any chain, cord or strap that leads to
it. Give it as shares of the photo's width and height, 0 to 1 (left, top, right, bottom). If
the product is not in the photo, give a box of zero size."""

SHAPE_LINE = (
    "an enlarged real photo of the product's main part, for its exact shape and proportions: "
    "every part as wide and as thick as there, and no part it does not show. It is enlarged; "
    "the product's true size is in the other photos."
)
COLOUR_NOTE = " It shows the product's true colour."

CHECK_LINE = (
    "The last pictures are an enlarged cut of the product in the picture to check, then "
    "enlarged real photos of the product at about the same scale. They are enlarged many "
    "times beyond how the ad shows the product. Judge question 1's shape on them like this."
    " Look over the whole surface of the product in the cut first. Fail it for a part the "
    "real product does not have, such as an added ring, loop, stub or stone, or a hole or "
    "dark dot on its surface, even a small one; for a missing part; or for clearly "
    "different proportions: a part about a fifth or more thinner, slimmer, shorter or wider"
    " than in the real photos, such as a thin, wire-like piece where the real one is a "
    "solid block. Do not fail it for a smaller difference in proportions that only shows at"
    " this enlargement: a part a little slimmer, straighter, squarer or less tapered, or "
    "links a little bigger or smaller. A real photo's light can shift its colour, so a "
    "slight tint does not fail it; a clearly different colour or material than the other "
    "product photos show does."
)


class _FindHandoff(Handoff):
    product_name: str
    photo: int


@dataclass(frozen=True)
class Guide:
    file: str
    photo: int
    part_pixels: int
    true_colour: bool

    def line(self) -> str:
        return SHAPE_LINE + (COLOUR_NOTE if self.true_colour else "")


def is_tiny(job: Job) -> bool:
    return bool(product_card.tiny_line(job.product))


def _open(key: str) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        return PIL.ImageOps.exif_transpose(opened).convert("RGB")


def _save(picture: PIL.Image.Image, name: str) -> str:
    data = io.BytesIO()
    picture.save(data, format="PNG")
    return file_store.save(name, data.getvalue())


def square(size: tuple[int, int], box: product_look.Box) -> tuple[int, int, int]:
    """(left, top, side) of a square CUT_TIMES the box's longer side, inside the picture."""
    width, height = size
    box_w = (box.right - box.left) * width
    box_h = (box.bottom - box.top) * height
    side = min(round(CUT_TIMES * max(box_w, box_h)), width, height)
    centre_x = (box.left + box.right) / 2 * width
    centre_y = (box.top + box.bottom) / 2 * height
    left = min(max(round(centre_x - side / 2), 0), width - side)
    top = min(max(round(centre_y - side / 2), 0), height - side)
    return left, top, side


def zoomed(key: str, box: product_look.Box, name: str) -> str:
    """The square around `box` in the picture `key`, enlarged to SIDE, saved as `name`."""
    picture = _open(key)
    left, top, side = square(picture.size, box)
    cut = picture.crop((left, top, left + side, top + side)).resize(
        (SIDE, SIDE), PIL.Image.Resampling.LANCZOS
    )
    return _save(cut, name)


def height(key: str) -> int:
    return _open(key).size[1]


def part_pixels(key: str, box: product_look.Box) -> int:
    width, height = _open(key).size
    return round(max((box.right - box.left) * width, (box.bottom - box.top) * height))


def _find_in_photo(job: Job, key: str, number: int) -> product_look.Box | None:
    box = call_model(
        job=job,
        purpose=PURPOSE,
        instructions=FIND_INSTRUCTIONS,
        handoff=_FindHandoff(product_name=product_card.card_of(job).name, photo=number),
        output=product_look.Found,
        images=[Image(f"Real photo {number}", key)],
        pay_once=True,
    ).box
    left, right = sorted((max(0.0, box.left), min(1.0, box.right)))
    top, bottom = sorted((max(0.0, box.top), min(1.0, box.bottom)))
    if right - left < 0.002 or bottom - top < 0.002:
        return None
    return product_look.Box(left=left, top=top, right=right, bottom=bottom)


def find_main_part(job: Job, key: str, number: int) -> product_look.Box | None:
    """The box of the product's main part in a real photo of it, or None (one vision call,
    paid once)."""
    return _find_in_photo(job, key, number)


FIND_COPY_INSTRUCTIONS = """Image 1 is the shop's photo of the product named in the
handoff. Image 2 is a picture with a copy of that product drawn into it, maybe at another size,
place or turn, and maybe small. Find the copy in Image 2. Give a tight box around its main part
only: the part that carries its shape (such as a pendant, a charm or the head of a tool),
leaving out any chain, cord or strap that leads to it. Give it as shares of Image 2's width and
height, 0 to 1 (left, top, right, bottom). If no copy of the product is in Image 2, give a box
of zero size."""


class _FindCopyHandoff(Handoff):
    product_name: str


def find_copy_box(
    job: Job, photo_key: str, picture_key: str
) -> tuple[float, float, float, float] | None:
    """Prototype (real product in scene): the box (shares of the picture: left, top, right,
    bottom) of the product's copy that the picture model drew in `picture_key`, from the
    product's photo at `photo_key`; None when not found (one vision call, paid once)."""
    box = call_model(
        job=job,
        purpose=PURPOSE,
        instructions=FIND_COPY_INSTRUCTIONS,
        handoff=_FindCopyHandoff(product_name=product_card.card_of(job).name),
        output=product_look.Found,
        images=[Image("Image 1", photo_key), Image("Image 2", picture_key)],
        pay_once=True,
    ).box
    left, right = sorted((max(0.0, box.left), min(1.0, box.right)))
    top, bottom = sorted((max(0.0, box.top), min(1.0, box.bottom)))
    if right - left < 0.002 or bottom - top < 0.002:
        return None
    return left, top, right, bottom


def _record_key(job: Job) -> str:
    return f"products/{job.product_id}/zoom-guides/record.json"


def guides(job: Job) -> list[Guide]:
    """The product's guides, made once per product (none for a product that isn't tiny)."""
    if not is_tiny(job):
        return []
    record = _record_key(job)
    if file_store.exists(record):
        return [Guide(**each) for each in json.loads(file_store.read(record))]
    made = _make(job)
    file_store.save(record, json.dumps([each.__dict__ for each in made]).encode())
    return made


def _make(job: Job) -> list[Guide]:
    photos = as_the_product.real_photos(job)
    sent = as_the_product.chosen(job, job.product_photos).photos
    true_colour = sent[0].number if sent else None
    found: list[tuple[int, str, product_look.Box, int]] = []
    for item in photos:
        try:
            box = _find_in_photo(job, item.file, item.number)
        except Exception as error:  # a guide is extra: a failed find leaves it out
            logger.warning(
                "Job %s: guide finder failed on photo %s: %s", job.pk, item.number, error
            )
            continue
        if box is not None:
            found.append((item.number, item.file, box, part_pixels(item.file, box)))
    usable = [each for each in found if each[3] >= SMALLEST_PART]
    chosen: list[tuple[int, str, product_look.Box, int]] = []
    if usable:
        chosen.append(max(usable, key=lambda each: each[3]))
        colour = next((each for each in usable if each[0] == true_colour), None)
        if colour is not None and colour[0] != chosen[0][0]:
            chosen.append(colour)
    if not chosen:
        notices.post_once(
            job,
            notices.ZOOM_GUIDE_MISSING,
            "No enlarged guide of the tiny product was made: its main part was not found, or "
            f"is under {SMALLEST_PART} px, in every real photo "
            f"({', '.join(f'photo {n}: {px} px' for n, _, _, px in found) or 'none found'}).",
        )
        return []
    return [
        Guide(
            file=zoomed(file, box, f"products/{job.product_id}/zoom-guides/photo-{number}.png"),
            photo=number,
            part_pixels=pixels,
            true_colour=number == true_colour,
        )
        for number, file, box, pixels in chosen[:MOST_GUIDES]
    ]


def safe_guides(job: Job) -> list[Guide]:
    """`guides`, or none when making them fails (the drawing goes on as before)."""
    try:
        return guides(job)
    except Exception as error:
        logger.warning("Job %s: no zoomed guide: %s", job.pk, error)
        return []


def drawn_cut(job: Job, key: str, made: list[Guide], name: str) -> tuple[str, int] | None:
    """A zoomed cut of the product in the drawn picture `key` and its main part's height in
    px there; None when it is not found."""
    from .product_repair import find

    box = find(job, key, [guide.file for guide in made], "zoomed check")
    if box is None:
        return None
    height = round((box.bottom - box.top) * _open(key).size[1])
    return zoomed(key, box, name), height


def _small(ruling: dict[str, object] | None) -> tuple[int, int] | None:
    """The measured main part's height and the picture's, when under SMALL_IN_FRAME."""
    px = (ruling or {}).get("product_height_px")
    full = (ruling or {}).get("picture_height_px")
    if not isinstance(px, int) or not isinstance(full, int) or not full:
        return None
    return (px, full) if px / full < SMALL_IN_FRAME else None


def _measured(px: int, full: int) -> str:
    share = f"{px / full:.1%}"
    return f"The product's main part is about {px} px tall here ({share} of the picture's height)."


# Prototype: the fact for a starting picture holding the shop's real product.
REAL_PRODUCT_FILM_FACT = (
    "This picture holds the shop's real product. The video model redraws the product's small "
    "parts within a second unless the clip's last frame is pinned to a close picture made from "
    "the real product, so film it pinned: with end_picture, or with show_close_frame, its "
    "close_frame and a push in, the action kept small."
)


def small_in_frame_line(ruling: dict[str, object] | None) -> str:
    """The video fact for a starting picture whose tiny product the check measured small, or
    that holds the shop's real product."""
    from jobs.product_card import VIDEO_FACT

    if (ruling or {}).get("real_product") is True:
        return f" {REAL_PRODUCT_FILM_FACT}"
    small = _small(ruling)
    if small is None:
        return ""
    return (
        f" {_measured(*small)} {VIDEO_FACT} To pin it, film with end_picture, or with "
        "show_close_frame, its close_frame and a push in."
    )


def small_in_frame_refusal(job: Job, ruling: dict[str, object] | None) -> str:
    """Why an unpinned clip of a tiny product measured small in its starting picture is refused
    (prototype #1587, Julian Dec 11 2026: told the fact at planning and in the starting-picture
    answer, the agent still filmed two such shots unpinned in test chat 60521465 and the product
    thinned by 3 s); blank when it may be filmed."""
    from jobs.product_card import VIDEO_FACT

    if (ruling or {}).get("real_product") is True:
        # Prototype (real product in scene, Dec 11 2026): a starting picture holding the shop's
        # real product is refused unpinned whatever its size: 0 of 2 such unpinned clips held
        # the product, 6 of 6 pinned ones did.
        return f"Not filmed, nothing was charged. {REAL_PRODUCT_FILM_FACT}"
    small = _small(ruling)
    # Drawn pictures of products of 30 mm and more stay untouched.
    if small is None or not is_tiny(job):
        return ""
    return (
        f"Not filmed, nothing was charged. {_measured(*small)} {VIDEO_FACT} Film it one of two "
        "ways: draw a starting picture with the product about twice as big in the frame, or pin "
        "the last frame to a close picture of the product (end_picture, or show_close_frame with "
        "its close_frame and a push in) with the action kept small."
    )
