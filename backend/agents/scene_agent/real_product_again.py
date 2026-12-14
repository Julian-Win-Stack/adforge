"""The shop's real product stays real in every later picture (spec #1640 part 8).

An edit or an end picture is a new drawing the picture model makes from a starting picture: it
redraws the whole frame, so a pasted real product becomes the model's copy again, and a clip
pinned between a real first frame and a look-alike last frame morphs. So when the picture it is
made from holds the shop's real product (a pasted picture, or a shop photo fitted to the frame,
whatever else the photo shows), code finds the model's copy in the new drawing and pastes the
real product over it again (`jobs/new_place.py:find_and_paste`). When that can't be done the
model's drawing is kept and the Producer is told why.
"""

import io
import logging
from dataclasses import dataclass
from functools import partial

import cv2
import numpy as np
import PIL.Image

from adforge import file_store
from chat.models import Message
from jobs import body_measure, new_place, notices, product_cut_out, real_photo
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.drawn_size import product_mm
from jobs.models import ProducedItem
from jobs.real_paste import as_picture, bgr

from . import new_place_photo
from .picture_check import PICTURE_HEIGHT, PRODUCT_HEIGHT, REAL_PRODUCT

logger = logging.getLogger(__name__)

# How a shop photo was fitted to the frame (silent.PhotoFit's `how`), not put in a new place.
FITTED = ("cropped", "extended")
# A cut-out covering more of the frame than this is not one product (a person, a scene).
MOST_BODY_SHARE = 0.5
NO_MOVE = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]

NOT_HELD = "the picture it was made from holds no fitted shop photo"
NO_BODY = "the cut-out found no product in the fitted shop photo"
TOO_BIG = (
    "the cut-out of the fitted shop photo covers more than half the frame, so it is not one product"
)
EDIT_COPY = (
    "The product in this picture is now the picture model's copy, because code couldn't find it "
    "to paste the real product again ({why})."
)
END_COPY = (
    "The product in this end picture is the picture model's copy: code couldn't find it to "
    "paste the real product again ({why})."
)
# The name of the photo with each separate thing moved to where a new drawing has it.
RE_LAID = "re-laid-photo.png"
# The record keys an edit carries over from the picture it edits, so it is known for the same
# shop photo (`real_photo`), made the same way (`how`) and with as many of its own pixels.
CARRIED = ("how", "real_photo", "own_pixels")


@dataclass(frozen=True)
class Pasted:
    """The real product pasted again: the new picture's key and the record keys that say where
    (`holds_paste` then sees it), how the copy was found, and what was done about size and
    light."""

    file: str
    record: dict[str, object]


def holds_real(picture: ProducedItem | None) -> bool:
    """Whether `picture` holds the shop's real product: pasted by code, or a shop photo fitted
    to the frame."""
    return new_place_photo.holds_paste(picture) or holds_own_photo(picture)


def holds_own_photo(picture: ProducedItem | None) -> bool:
    """Whether `picture` is a shop photo still in the product's library, fitted to the frame by
    crop or extend, whatever the library says about what else the photo shows."""
    if picture is None:
        return False
    form = (picture.sent or {}).get("form") or {}
    if form.get("how") not in FITTED or form.get("real_photo") is None:
        return False
    return picture.job.product.library.filter(number=form["real_photo"]).exists()


def paste_into(source: ProducedItem, key: str, name: str) -> Pasted | str:
    """The picture at `key`, which the model made from `source` (an edit or an end picture),
    with the real product `source` holds pasted again over the model's copy, saved as `name`;
    or why not (the caller then keeps the model's drawing)."""
    form = (source.sent or {}).get("form") or {}
    made_from = form
    if not new_place_photo.holds_paste(source):
        fitted = _own_photo_paste(source)
        if isinstance(fitted, str):
            return not_pasted(source, name, fitted)
        form = fitted
    if _things_may_move(made_from):
        form = {**form, **_each_by_itself(form, key)}
    job = source.job
    true_scale = form.get("true_scale")
    found = new_place.find_and_paste(
        str(form["pasted_photo"]),
        str(form["body_mask"]),
        key,
        np.asarray(form["matrix"], np.float32),
        name=name,
        true_scale=float(true_scale) if isinstance(true_scale, int | float) else None,
        job=job,
        # With people in the scene, this picture's person sets the product's true size: the
        # camera may have moved since the picture it was made from.
        measure_person=partial(body_measure.person_scale, job) if form.get("in_scene") else None,
        mm=product_mm(job),
    )
    if isinstance(found, str):
        return not_pasted(source, name, found)
    return Pasted(
        file=found.file,
        record={
            "body_box": [int(edge) for edge in found.body_box],
            "matrix": [[float(value) for value in row] for row in found.matrix],
            "body_mask": found.body_mask,
            "pasted_photo": form["pasted_photo"],
            "found": found.found,
            # Kept so every later picture is brought to the same size.
            "true_scale": form.get("true_scale"),
            "warp": list(found.warp) if found.warp is not None else None,
            "sized": found.sized,
            "relit": found.relit,
        },
    )


def told(source: ProducedItem, record: dict[str, object]) -> tuple[str, ...]:
    """What the Producer is told after the real product was pasted again into a picture made
    from `source`: the pasted fact, then what was done about its size and light."""
    number = ((source.sent or {}).get("form") or {}).get("real_photo")
    return (
        new_place_photo.pasted_fact(number),
        *(f"In this picture {record[key]}." for key in ("sized", "relit") if record.get(key)),
    )


def measured(record: dict[str, object]) -> dict[str, object]:
    """The ruling keys that mark the picture as holding the real product and say how tall it
    is in the frame (read by the film rule, small_in_frame)."""
    box = record.get("body_box")
    if not isinstance(box, list | tuple) or len(box) != 4:
        return {}
    return {
        REAL_PRODUCT: True,
        PRODUCT_HEIGHT: int(box[3]) - int(box[1]),
        PICTURE_HEIGHT: FRAME_HEIGHT,
    }


def carried(source: ProducedItem, record: dict[str, object]) -> dict[str, object]:
    """The record keys an edit keeps from `source` and from its paste, so it counts as
    holding the real product for every later step."""
    form = (source.sent or {}).get("form") or {}
    return {**{key: form[key] for key in CARRIED if key in form}, **record}


def not_pasted(source: ProducedItem, name: str, why: str) -> str:
    """Record that the real product wasn't pasted again into `name`, made from `source`, and
    give why."""
    notices.post_notice(
        source.job,
        notices.REAL_PRODUCT_NOT_PASTED_AGAIN,
        f"Scene {source.scene.number if source.scene else '?'}: {name} made from picture "
        f"{source.pk} didn't get the real product pasted again: {why}.",
        Message.Level.PROBLEM,
        scene=source.scene.number if source.scene else None,
    )
    return why


def things(body: np.ndarray) -> list[np.ndarray]:
    """The separate things of a body (0 or 255): each connected piece at least PIECE_SHARE of
    the biggest, 0 or 255 on its own. Things that touch are one piece, so one thing."""
    count, labels, stats, _ = cv2.connectedComponentsWithStats((body > 0).astype(np.uint8))
    if count <= 1:
        return []
    areas = stats[1:, cv2.CC_STAT_AREA]
    return [
        (labels == piece).astype(np.uint8) * 255
        for piece in 1 + np.flatnonzero(areas >= product_cut_out.PIECE_SHARE * areas.max())
    ]


def _things_may_move(form: dict[str, object]) -> bool:
    """Whether the things of the picture this form records may be placed by themselves (spec
    #1688 part 15.1): a shop photo fitted to the frame, or an edit of one, with no true size
    and no people setting it."""
    return form.get("how") in FITTED and form.get("true_scale") is None and not form.get("in_scene")


def _each_by_itself(form: dict[str, object], key: str) -> dict[str, object]:
    """When the body to paste again holds several separate things and each one lines up on
    its own in the new drawing at `key`, a re-laid photo with each thing moved to where the
    drawing has it, its joined body, and no move: the record keys the flow then pastes from
    (spec #1688 part 15). The picture model doesn't keep loose things rigid among themselves
    when it redraws a frame, so one fit for all of them can leave a thing beside its copy (two
    lids). Nothing (the flow runs on the joined body as before) when there is only one thing
    or any one thing has no line-up of its own: all or nothing."""
    try:
        photo = bgr(
            real_photo.opened_or_raise(
                str(form["pasted_photo"]), real_photo.PixelsNotPasted, "the photo"
            )
        )
        drawn = real_photo.opened_or_raise(key, real_photo.PixelsNotPasted, "the picture")
        body = product_cut_out.open_mask(str(form["body_mask"]))
    except real_photo.PixelsNotPasted, OSError:
        return {}  # The flow says it couldn't open a file.
    separate = things(body)
    if len(separate) <= 1:
        logger.info("One thing in the fitted shop photo: it is pasted again as one body")
        return {}
    scene = bgr(drawn.resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS))
    near = np.asarray(form["matrix"], np.float32)
    matrices: list[np.ndarray] = []
    errors: list[str] = []
    for number, thing in enumerate(separate, start=1):
        found, _ = new_place.find_copy(photo, thing, scene, near)
        if not isinstance(found, str):
            found = new_place._not_collapsed(found, near)
        if isinstance(found, str) or found.error > new_place.most_error(thing, found.matrix):
            why = found if isinstance(found, str) else f"line-up error {found.error:.1f} px"
            logger.info(
                "%d things of the fitted shop photo, placed together: thing %d has no line-up "
                "of its own (%s)",
                len(separate),
                number,
                why,
            )
            return {}
        matrices.append(found.matrix)
        errors.append(f"{found.error:.2f}")
    re_laid = np.zeros((FRAME_HEIGHT, FRAME_WIDTH, 3), np.uint8)
    joined = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), np.uint8)
    size = (FRAME_WIDTH, FRAME_HEIGHT)
    for thing, matrix in zip(separate, matrices, strict=True):
        moved = cv2.warpAffine(photo, matrix, size, flags=cv2.INTER_LANCZOS4)
        solid = cv2.warpAffine(thing, matrix, size, flags=cv2.INTER_LINEAR) > product_cut_out.SOLID
        re_laid[solid] = moved[solid]
        joined[solid] = 255
    photo_key = real_photo.save_picture(as_picture(re_laid), RE_LAID)
    # The cut-out model never runs on the re-laid photo: its cut-out is the body just built.
    product_cut_out.remember_soft_mask(photo_key, joined)
    logger.info(
        "%d things of the fitted shop photo, each placed by itself (line-up errors %s px)",
        len(separate),
        ", ".join(errors),
    )
    return {
        "pasted_photo": photo_key,
        "body_mask": product_cut_out.save_mask(joined, "re-laid-body.png"),
        "matrix": NO_MOVE,
    }


def _every_thing(soft: np.ndarray, body: np.ndarray) -> np.ndarray:
    """The body of every separate thing in a fitted shop photo (three jars on a ledge), not only
    the biggest one `body` holds: each piece of the soft cut-out at least PIECE_SHARE of the
    biggest is made solid on its own (its strands opened away) and joined to `body`. The photo
    is fitted where it is, so the things keep their places and are found together."""
    solid = (soft > product_cut_out.SOLID).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(solid)
    if count <= 2:
        return body
    areas = stats[1:, cv2.CC_STAT_AREA]
    joined = body > 0
    for piece in 1 + np.flatnonzero(areas >= product_cut_out.PIECE_SHARE * areas.max()):
        joined |= product_cut_out.rigid(np.where(labels == piece, soft, 0).astype(soft.dtype)) > 0
    return joined.astype(np.uint8) * 255


def _own_photo_paste(source: ProducedItem) -> dict[str, object] | str:
    """For a shop photo fitted to the frame: the picture itself as the photo to paste from, the
    body of every separate thing in it as the cut-out model finds them, laid where it is (no
    move). Why not when it isn't such a picture, or its body is empty or too big to be one
    product."""
    if not holds_own_photo(source):
        return NOT_HELD
    try:
        with PIL.Image.open(io.BytesIO(file_store.read(source.file))) as opened:
            frame = opened.convert("RGB").resize(
                (FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS
            )
        key = real_photo.save_picture(frame, "fitted-before-edit.png")
        soft, body = product_cut_out.body_of(key)
        body = _every_thing(soft, body)
    except Exception as error:  # The model's drawing is kept, with the reason.
        logger.exception("The fitted shop photo's product could not be cut out")
        return f"the fitted shop photo's product could not be cut out ({type(error).__name__})"
    if not body.any():
        return NO_BODY
    if body.mean() / 255 > MOST_BODY_SHARE:
        return TOO_BIG
    return {
        "pasted_photo": key,
        "body_mask": product_cut_out.save_mask(body, "fitted-body.png"),
        "matrix": NO_MOVE,
    }
