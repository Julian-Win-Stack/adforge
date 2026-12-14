"""Start a scene from a plain shop photo's real product in a new place (#1510).

A plain photo (the product alone on a plain background) shown as it is looks like a catalogue
page. So the product stays where the photo has it, the picture model draws the place and light
the Producer writes around it, and code pastes the photo's own product pixels back
(jobs/new_place.py). The picture is checked as any starting picture is, beside the shop photo.

With `real_product_in_scene` (spec #1640 part 7) the Producer may ask for the shop's real
product in any shot, people too: code cuts the product out of a shop photo (a worn or held one
is first cut around the product, never smaller than it), lays it at its true size by the frame
when the product's real size is known, the picture model draws the scene and its people around
it, and code pastes the photo's own pixels of the product's solid body back over the model's
copy.
"""

import dataclasses
import io
import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

import cv2
import numpy as np
import PIL.Image

from adforge import file_store
from agents.loop import Refused
from agents.models import ToolCall
from chat import picture_progress
from chat.models import Message
from gateway.types import BlockedBySafetyFilter
from jobs import (
    body_measure,
    cut_and_send,
    library,
    library_items,
    new_place,
    notices,
    on_screen_check,
    photo_pieces,
    photo_quality,
    product_cut_out,
    product_guides,
    real_photo,
    scene_pictures,
    sharpen,
    step_lines,
)
from jobs import cast as ad_cast
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.drawn_size import product_mm
from jobs.models import Job, ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.plan_form import PHOTO_DETAIL_FACT

from .draw_starting_picture import WHICH_PRODUCT, current_picture, keep_picture
from .paid_picture import mark_picture_request, recover_picture
from .photos import SelectedPhoto
from .picture_check import PICTURE_HEIGHT, PRODUCT_HEIGHT, REAL_PRODUCT, check

logger = logging.getLogger(__name__)

HOW = "new_place"
FACT = (
    "A plain shop photo (the product alone on a plain background) shown as it is looks like a "
    "catalogue page. So for such a photo code keeps the real product exactly where the photo "
    "has it, the picture model draws the place and light you write around it, and code pastes "
    "the photo's own product pixels back. The product can only appear in the view the photo has."
)
# Word for word from spec #1688 part 6.1. Its sentences on the photo's light predate the
# relight (spec #1640 part 6); Julian chose to keep them as they are.
IN_SCENE_FACT = (
    "real_product_in_scene puts the shop's real product into a scene the picture model "
    "draws around it, people allowed: code cuts the product out of a shop photo (the "
    "product alone on any background, or worn or held: then only the product is cut, "
    "without skin, fingers or the chain), lays it in the frame at the size "
    "frame_shows_cm makes (photo_width when the product's real size is unknown), where "
    "photo_middle and photo_across say and turned by photo_turn, the picture model "
    "draws the scene you write in place_and_light around it, and code pastes the "
    "photo's own pixels of the product's solid body back over the model's copy. A "
    "chain, cord or strap is drawn by the model so it fits the scene, and so are the "
    "person, the hands, the pose, the place and the light. So the photo's pose, chain "
    "length and who wears it do not matter: it fits any shot that sees the product's "
    "main part from the same side as the photo does, people and hands included: a "
    "pendant on a neck, a bottle on a table, a box handed over, a board held up, a tool "
    "in use. A hand may hold the product: the picture model draws the fingers gripping "
    "it at its edges, and where the drawing differs widely from the photo (fingers in "
    "front) code keeps the drawing. A big product can be laid bigger than the frame "
    "(photo_width over 100) so the frame shows only the part you place in it. The "
    "picture model sees the cast portraits and, for scenes named in match_scenes, those "
    "shots' current pictures, so people, clothes, hair, room and light stay matched to "
    "other shots of the ad by naming them there. The pasted product keeps its photo's "
    "angle, light and reflections: a polished product shows the place it was "
    "photographed in, a product photographed at an angle stays at that angle, and light "
    "that changes its colour (warm light making silver look gold) gives a wrong-colour "
    "product. So for a shot on a person, a photo of the product straight-on in plain "
    "light (a white or studio background, a size chart's product picture) pastes "
    "cleanly, and one taken at an angle or outdoors comes out turned or pale. "
    f"{PHOTO_DETAIL_FACT}"
    " Things may lie on a pasted product or be held in front of it (wool on a carder's "
    "pins, food on a board, a hand): code pastes the real product only where it is "
    "still seen and keeps them as drawn, so something covering part of it is no reason "
    "to draw it."
)
# Julian, Dec 13 2026 10:38 PM PT ("Yes, both parts"): told where the picture is written.
HAND_CONTACT_FACT = (
    "The video model makes up any contact the starting picture does not show (a hand "
    "drawn behind a piece it is meant to take ends up grabbing through it), so write a "
    "hand that holds or is about to move the product already touching it from the "
    "camera's side: fingers and thumbs on its front near the edges, or closed on the "
    "near edge of the piece it takes. Code has the picture model redraw such a hand "
    "that way after the paste."
)
# The cut of a worn or held photo is CROP_AROUND times its main part's longer side, so the
# part is about a third of it (the prototype's text said 60 percent; its code cuts at 3 times).
# Where that is more than the photo, the cut stops at the photo's edges (`cut_around`).
CUT_WIDTH_FACT = (
    "For a worn or held photo with real_product_in_scene, the photo laid is a square cut "
    "around the product (its main part's longer side is about a third of the cut; where the "
    "photo ends sooner, the cut stops at the photo's edges), not the whole photo. When the "
    "product's real size is known, frame_shows_cm sets its size, not photo_width."
)
FRAME_CM_FACT = (
    "With real_product_in_scene, for a product whose real size is known: how many centimetres "
    "of the real scene the frame's width shows where the product is. Code lays the product at "
    "the size its real millimetres make at that framing and tells the picture model the same "
    "scale, so people, hands and faces are drawn to it; photo_width is then not used for size. "
    "As a guide: fingertips about 8, a hand about 15, a neck and collarbones about 25, head and "
    "shoulders about 45, waist up about 70, two people side by side about 120."
)
FRAME_CM_BLANK = (
    "Give frame_shows_cm: how many centimetres of the real scene the frame's width shows where "
    "the product is (a neck and collarbones about 25, head and shoulders about 45). Code lays "
    "the real product at the size its {mm:g} mm make at that framing."
)
NOT_IN_SCENE = (
    "Library photo {number} can't put the real product in the scene: it needs a photo "
    "whose product the cut-out finds (alone, worn or held). Choose such a photo, or "
    "leave real_product_in_scene off."
)
NO_PLACE = (
    "Library photo {number} is put in a scene drawn around the real product. Write the scene "
    "in place_and_light, or give the scene a product_setting."
)
MATCH_WITHOUT_BOX = (
    "match_scenes is used only with real_product_in_scene. Turn that on, or leave match_scenes "
    "empty."
)
LEAST_WIDTH = 30
# A product laid in a scene with people may be small in the frame (a pendant on a neck).
LEAST_WIDTH_IN_SCENE = 5
MOST_WIDTH = 100
# The real product in a scene may be laid bigger than the frame: a part view of a big product.
MOST_WIDTH_IN_SCENE = 300
# How far photo_middle and photo_across may put the photo's middle outside the frame (percent).
MOST_OFF = 100
# Degrees the real product may be turned in the picture's plane, either way.
MOST_TURN = 180.0
# Other shots of the ad the picture model keeps this one matched to.
MOST_MATCHED = 2
MATCH_LINE = (
    "another shot of this ad: keep the same people, their clothes and hair, the room and the "
    "light; don't copy its framing, its pose or its product."
)
# A worn or held photo is cut to a square this many times its main part's longer side around
# it (clamped per side to the photo), and that cut is used as the photo.
CROP_AROUND = 3.0
# The real scene a frame's width shows, in cm.
LEAST_FRAME_CM = 3.0
MOST_FRAME_CM = 400.0
# The product is never laid shorter than this (frame pixels): below it the cut-out shrinks to a
# blob that neither the picture model nor the line-up can hold as a product.
LEAST_PRODUCT_PX = 6
# Under this length the product's design can't show; the answer says so.
SMALL_PRODUCT_PX = 14
# Typical adult sizes (cm across) told to the picture model as shares of the frame's width.
BODY_SIZES = (
    ("fingertip", 1.6),
    ("hand across the palm", 8.0),
    ("neck", 11.0),
    ("head", 15.0),
    ("shoulders", 40.0),
)


def is_new_place(original: library.LibraryEntry, scene: Scene, asked: bool = False) -> bool:
    """A plain photo whose product is clear of its top and bottom edges, starting a shot that
    shows the product with no person and no hand, is always put in a new place. One whose
    product reaches those edges is cut, because the model would draw more product; a shot with
    a person or a hand crops or extends its photo as before. When the call `asked` for the real
    product in the scene, a photo that fits it (`in_scene_photo`) is put in a new place, people
    allowed."""
    if asked:
        return in_scene_photo(original, scene)
    return scene.on_screen == "product" and not scene.saved_person_in_shot and is_plain(original)


def in_scene_photo(original: library.LibraryEntry, scene: Scene) -> bool:
    """Whether the photo can hold the real product in a scene at all (`in_scene_verdict`): a
    photo that cuts the product off at its top or bottom, or has a thin part at the cut's edge,
    fits too (spec #1688 part 6.5); the part the photo has is pasted, exact."""
    return not in_scene_verdict(original, scene.job).startswith(BLOCKS)


# A verdict starting with this can't hold the real product however it is laid.
BLOCKS = "no:"


def in_scene_verdict(original: library.LibraryEntry, job: Job | None = None) -> str:
    """ "" when the photo's product is whole in it; "top" or "bottom" when the photo cuts it
    off at that edge (kept for tests and notices: the photo fits all the same); else BLOCKS
    and why. A photo of the product alone (any background), or a worn or held photo's cut
    around its main part (`in_scene_entry`). Any error is a "no", with a notice once."""
    try:
        if (
            original.alone != "yes"
            and product_cut_out.saved_box(original.file) is None
            and product_cut_out.pieces_mask(original.file) is None
        ):
            return f"{BLOCKS} the product's main part wasn't found in it"
        _, body = product_cut_out.body_of(original.file)
        if not body.any():
            return f"{BLOCKS} no product was found in it"
        rows = np.flatnonzero(body.any(axis=1))
        edge = product_cut_out.EDGE
        if rows[0] <= edge:
            return "top"
        if rows[-1] >= body.shape[0] - 1 - edge:
            return "bottom"
        return ""
    except Exception as error:
        logger.warning("Photo %s not checked for the real product: %s", original.number, error)
        if job is not None:
            notices.post_once(
                job,
                notices.IN_SCENE_PHOTO_FAILED,
                f"Library photo {original.number} couldn't be cut out for the real product in "
                f"the scene, so it was refused as not fitting ({error}).",
            )
        return f"{BLOCKS} it couldn't be cut out ({error})"


def in_scene_entry(job: Job, original: library.LibraryEntry) -> library.LibraryEntry:
    """For real_product_in_scene: a photo where the product is worn or held becomes a cut of
    the photo around the product's main part (found by the finder, paid once per photo): a
    square CROP_AROUND times its longer side, clamped per side to the photo, so the cut always
    keeps the whole part. Its box is remembered so the cut-out is made only around it: no skin,
    finger or cloth comes along. A photo of the product alone, one already cut, or one whose
    main part isn't found is returned as it is. A cut around the photo's pieces (`with_pieces`)
    is cut already. The cut's top-left corner in the photo is remembered (photo_pieces.origin).
    """
    if (
        original.alone == "yes"
        or product_cut_out.saved_box(original.file) is not None
        or product_cut_out.pieces_mask(original.file) is not None
    ):
        return original
    try:
        found = product_guides.find_main_part(job, original.file, original.number)
    except Exception as error:
        logger.warning("Main part not found in photo %s: %s", original.number, error)
        notices.post_once(
            job,
            notices.IN_SCENE_PHOTO_FAILED,
            f"Finding the product in library photo {original.number} to cut a worn or held "
            f"photo around it failed, so the whole photo was used ({error}).",
        )
        return original
    if found is None:
        return original
    picture = product_guides.open_picture(original.file)
    width, height = picture.size
    x0, y0, x1, y1 = product_cut_out.cut_around(
        picture.size, (found.left, found.top, found.right, found.bottom), CROP_AROUND
    )
    buffer = io.BytesIO()
    picture.crop((x0, y0, x1, y1)).save(buffer, format="PNG")
    key = file_store.save(f"in-scene/photo-{original.number}.png", buffer.getvalue())
    photo_pieces.remember_origin(key, x0, y0)
    cut_w, cut_h = x1 - x0, y1 - y0
    product_cut_out.remember_box(
        key,
        (
            (found.left * width - x0) / cut_w,
            (found.top * height - y0) / cut_h,
            (found.right * width - x0) / cut_w,
            (found.bottom * height - y0) / cut_h,
        ),
    )
    return original.model_copy(update={"file": key})


# With no piece named, the pieces give way to today's cut-out when the two bodies share this
# much of their joined area (spec #1688 part 3.5 step 9).
PIECES_AGREE = 0.9
# Another thing (a hand, a leaf, a prop) covering more than this share of today's body means
# today's cut-out carries it, and the pieces win.
SLIVER = 0.003
# A piece takes today's cut-out's own edge within this share of the photo's longer side
# around it, when today's cut-out covers this much of the piece's middle where it looked.
EDGE_REACH = 0.006
CUT_OUT_COVERS = 0.8
# A worn or held photo's box carries over to the pieces' cut only when each chosen piece lies
# this much inside it: a box around one of two carders would drop the other.
PIECE_IN_BOX = 0.8


def with_pieces(
    job: Job,
    original: library.LibraryEntry,
    named: list[str],
    failed: Exception | None = None,
) -> tuple[library.LibraryEntry | None, str]:
    """For real_product_in_scene (spec #1688 part 3.5): the photo as a cut around the product
    pieces the shot pastes (`named` letters, else every product piece), whose cut-out is
    exactly their masks, so props, hands and pieces not chosen never come along; and what to
    tell the Producer. None leaves the photo to today's path (`in_scene_entry`): no fal key,
    the split failed or found no product (a developer notice; the Producer is told nothing),
    or, with no piece named, today's cut-out agrees with the pieces and holds nothing else.
    `failed` is how this photo's split failed earlier in the same call, if it did."""
    if not photo_pieces.can_split():
        return None, ""
    try:
        if failed is not None and photo_pieces.kept(original.file) is None:
            # This photo's split already failed in this call: not paid for again.
            raise failed
        pieces = photo_pieces.split(job, original.file, original.number)
    except Exception as error:
        logger.warning("Library photo %s not split: %s", original.number, error)
        notices.post_notice(
            job,
            notices.PHOTO_SPLIT_FAILED,
            f"Library photo {original.number} wasn't split into its separate things, so "
            f"today's cut-out was used: {error}",
            Message.Level.PROBLEM,
        )
        return None, ""
    picked, unknown = photo_pieces.chosen(pieces, named)
    if not picked:
        notices.post_notice(
            job,
            notices.PHOTO_SPLIT_FAILED,
            f"Library photo {original.number}'s split found no piece that is the product, so "
            "today's cut-out was used.",
            Message.Level.PROBLEM,
        )
        return None, ""
    chosen = [piece for _, piece in picked]
    note = " ".join(
        filter(
            None,
            (
                _pieces_note(original.number, pieces, picked, unknown, named),
                photo_pieces.covered(chosen),
            ),
        )
    )
    today = original if original.alone == "yes" else in_scene_entry(job, original)
    at = None if today.file == original.file else photo_pieces.origin(today.file)
    edged = _with_cut_out_edges(original.file, today.file, at, chosen, pieces)
    cut = photo_pieces.cut_around(original.file, original.number, chosen, edged)
    _carry_box(original.file, today.file, at, cut, chosen)
    if not any(name.strip() for name in named):
        comparable = today.file == original.file or at is not None
        others = [piece for piece in pieces if piece not in chosen]
        if (
            comparable
            and _agrees(today.file, at, cut)
            and not _others_inside(today.file, at, others)
        ):
            return None, note
    return original.model_copy(update={"file": cut}), note


def _pieces_note(
    number: int,
    pieces: list[photo_pieces.Piece],
    picked: list[tuple[str, photo_pieces.Piece]],
    unknown: list[str],
    named: list[str],
) -> str:
    said = ", ".join(f"{letter}) {piece.name}" for letter, piece in picked)
    if unknown:
        return (
            f"Library photo {number} has no piece {', '.join(unknown)}, so every piece of the "
            f"product was pasted: {said}."
        )
    if len(photo_pieces.product_pieces(pieces)) > 1 and not any(n.strip() for n in named):
        return (
            f"Pasted every piece of the product in library photo {number} together, as "
            f"photographed: {said}. photo_pieces pastes just the ones you name."
        )
    if len(pieces) > 1 or any(name.strip() for name in named):
        return f"Pasted piece {said} of library photo {number}."
    return ""


def _today_in_photo(
    photo_size: tuple[int, int], today: str, at: tuple[int, int] | None
) -> tuple[np.ndarray, np.ndarray]:
    """Today's soft mask placed in the photo's pixels, and where today's cut-out looked at all:
    the whole photo; or the finder's cut where it sits; or, when that cut has a remembered
    box, the box grown by BOX_MARGIN."""
    width, height = photo_size
    soft, _ = product_cut_out.body_of(today)
    if at is None:
        if soft.shape != (height, width):
            soft = np.asarray(cv2.resize(soft, (width, height)), np.uint8)
        return soft, np.ones((height, width), bool)
    x0, y0 = at
    ours = np.zeros((height, width), np.uint8)
    looked = np.zeros((height, width), bool)
    part = soft[: height - y0, : width - x0]
    ours[y0 : y0 + part.shape[0], x0 : x0 + part.shape[1]] = part
    box = product_cut_out.saved_box(today)
    if box is None:
        looked[y0 : y0 + part.shape[0], x0 : x0 + part.shape[1]] = True
    else:
        gx0, gy0, gx1, gy1 = product_cut_out.grown_box(box, soft.shape[1], soft.shape[0])
        looked[y0 + gy0 : y0 + gy1, x0 + gx0 : x0 + gx1] = True
    return ours, looked


def _with_cut_out_edges(
    photo: str,
    today: str,
    at: tuple[int, int] | None,
    chosen: list[photo_pieces.Piece],
    pieces: list[photo_pieces.Piece],
) -> np.ndarray | None:
    """0-255 at the photo's size: each chosen piece with today's cut-out's own fine edge (of
    `today`, the photo or a cut of it at `at`) where today's cut-out covers its middle, its
    middle always whole; every thing not chosen cleared outside the chosen pieces' own masks.
    When this fails, the chosen pieces' own joint mask (None: `cut_around` makes it)."""
    try:
        joint = photo_pieces.joint_mask(photo, chosen)
        height, width = joint.shape
        if today != photo and at is None:
            raise ValueError("where today's cut sits in the photo is not known")
        ours, looked = _today_in_photo((width, height), today, at)
        reach = max(3, round(EDGE_REACH * max(height, width)))
        near = np.ones((2 * reach + 1, 2 * reach + 1), np.uint8)
        edged = np.zeros((height, width), np.uint8)
        for piece in chosen:
            own = photo_pieces.joint_mask(photo, [piece])
            core = cv2.erode(own.astype(np.uint8), near) > 0
            seen = (core if core.any() else own) & looked
            covers = (seen & (ours > product_cut_out.SOLID)).sum() / max(int(seen.sum()), 1)
            if seen.any() and covers >= CUT_OUT_COVERS:
                around = cv2.dilate(own.astype(np.uint8), near) > 0
                edged = np.maximum(edged, np.where(around, ours, 0).astype(np.uint8))
                edged = np.maximum(edged, core.astype(np.uint8) * 255)
            else:
                edged = np.maximum(edged, own.astype(np.uint8) * 255)
        others = [piece for piece in pieces if piece not in chosen]
        if others:
            edged[photo_pieces.joint_mask(photo, others) & ~joint] = 0
        return edged
    except Exception as error:
        logger.warning("The pieces of %s didn't get today's cut-out's edge: %s", photo, error)
        return None


def _carry_box(
    photo: str,
    today: str,
    at: tuple[int, int] | None,
    cut: str,
    chosen: list[photo_pieces.Piece],
) -> None:
    """A worn or held photo: today's finder cut's main-part box, moved onto the cut around the
    pieces (the same place in the photo) and remembered for it, so the pieces' body leaves a
    chain or strap out as today's does; only when each chosen piece has PIECE_IN_BOX of its
    mask inside the box grown by BOX_MARGIN."""
    box = product_cut_out.saved_box(today)
    where = photo_pieces.origin(cut)
    if box is None or at is None or where is None:
        return
    today_w, today_h = real_photo.opened(today).size
    gx0, gy0, gx1, gy1 = product_cut_out.grown_box(box, today_w, today_h)
    for piece in chosen:
        own = photo_pieces.joint_mask(photo, [piece])
        inside = own[at[1] + gy0 : at[1] + gy1, at[0] + gx0 : at[0] + gx1].sum()
        if inside < PIECE_IN_BOX * max(int(own.sum()), 1):
            return
    cut_w, cut_h = real_photo.opened(cut).size
    left, top, right, bottom = box
    product_cut_out.remember_box(
        cut,
        (
            (at[0] + left * today_w - where[0]) / cut_w,
            (at[1] + top * today_h - where[1]) / cut_h,
            (at[0] + right * today_w - where[0]) / cut_w,
            (at[1] + bottom * today_h - where[1]) / cut_h,
        ),
    )


def _placed(body: np.ndarray, at: tuple[int, int], size: tuple[int, int]) -> np.ndarray:
    """True where `body` is, placed with its top-left corner at `at` in a picture of `size`."""
    width, height = size
    out = np.zeros((height, width), bool)
    x0, y0 = at
    part = body[: max(0, height - y0), : max(0, width - x0)] > product_cut_out.SOLID
    out[y0 : y0 + part.shape[0], x0 : x0 + part.shape[1]] = part
    return out


def _agrees(today: str, at: tuple[int, int] | None, cut: str) -> bool:
    """Whether today's body (of `today`, the photo or a cut of it at `at`) and the body of the
    cut around the pieces, each placed where it sits in the photo, share at least PIECES_AGREE
    of their joined area. A comparison that fails is a no."""
    try:
        _, ours = product_cut_out.body_of(today)
        _, theirs = product_cut_out.body_of(cut)
        where = photo_pieces.origin(cut)
        if where is None:
            return False
        x0, y0 = at or (0, 0)
        size = (
            max(x0 + ours.shape[1], where[0] + theirs.shape[1]),
            max(y0 + ours.shape[0], where[1] + theirs.shape[0]),
        )
        a, b = _placed(ours, (x0, y0), size), _placed(theirs, where, size)
        joined = int((a | b).sum())
        return bool(joined) and float((a & b).sum() / joined) >= PIECES_AGREE
    except Exception as error:
        logger.warning("The pieces weren't compared with the cut-out of %s: %s", today, error)
        return False


def _others_inside(
    today: str, at: tuple[int, int] | None, others: list[photo_pieces.Piece]
) -> bool:
    """Whether another thing's mask (a hand, a leaf, a prop) covers more than SLIVER of today's
    body's pixels. A comparison that fails is a yes."""
    if not others:
        return False
    try:
        _, body = product_cut_out.body_of(today)
        ours = body > product_cut_out.SOLID
        height, width = ours.shape
        x0, y0 = at or (0, 0)
        for piece in others:
            mask = product_cut_out.open_mask(piece.mask) > product_cut_out.SOLID
            if at is None and mask.shape != ours.shape:
                mask = (
                    cv2.resize(
                        mask.astype(np.uint8), (width, height), interpolation=cv2.INTER_NEAREST
                    )
                    > 0
                )
            else:
                mask = mask[y0 : y0 + height, x0 : x0 + width]
            if mask.shape == ours.shape and int((mask & ours).sum()) > SLIVER * max(
                int(ours.sum()), 1
            ):
                return True
        return False
    except Exception as error:
        logger.warning("Other things weren't compared with the cut-out of %s: %s", today, error)
        return True


ON_SCREEN_PASTED = (
    "The on-screen check found this about library photo {number}, whose real product is "
    "pasted as it is: {reason}"
)
ON_SCREEN_SHOT = (
    "The on-screen check found this about library photo {number}, used as the shot itself: {reason}"
)


def on_screen_line(job: Job, item: library.LibraryEntry, *, pasted: bool) -> str:
    """What the Producer is told when the on-screen check failed the library photo `item`
    (spec #1688 part 6.6): the check never refuses a shop photo in use_shop_photo, whose
    product is `pasted` into a new place or which is the shot itself. Empty when it passed or
    has no verdict."""
    verdict = on_screen_check.verdicts_for_files(job, [item.file]).get(item.file)
    if verdict is None or verdict.passes:
        return ""
    words = ON_SCREEN_PASTED if pasted else ON_SCREEN_SHOT
    return words.format(number=item.number, reason=verdict.reason)


def library_file(job: Job, number: int, fallback: str) -> str:
    """The file of library item `number` as the library holds it (not a cut of it)."""
    held = {item.number: item.file for item in library_items.originals(job)}
    return held.get(number, fallback)


def cut_product_height(original: library.LibraryEntry, share: float) -> int | None:
    """For a worn or held photo's cut (`in_scene_entry`): how tall the product's main part is
    in the frame when the cut is laid `share` of the frame's width; None for other photos."""
    box = product_cut_out.saved_box(original.file)
    if box is None:
        return None
    width, height = real_photo.opened(original.file).size
    _, top, _, bottom = box
    # The cut is laid `share` of the frame's width; a cut clamped to its photo is not square.
    return round((bottom - top) * share * FRAME_WIDTH * height / width)


def current_scene_picture(job: Job, number: int) -> ProducedItem | str:
    """Scene `number`'s latest finished starting picture with a file, or why there is none to
    match."""
    scene = job.scenes.filter(number=number).first()
    if scene is None:
        return f"the ad has no scene {number}"
    picture = (
        scene.produced.filter(
            kind=ProducedItem.Kind.STARTING_PICTURE, step__status=SceneStep.Status.FINISHED
        )
        .exclude(file="")
        .order_by("-created_at", "-pk")
        .first()
    )
    if picture is None:
        return f"scene {number} has no starting picture yet"
    if why := scene_pictures.mismatch(picture, scene):
        return f"scene {number}'s starting picture is out of date: {why}"
    return picture


def matched_refusal(job: Job, scene: int, numbers: list[int]) -> str:
    """Why match_scenes can't be used as given, before any paid call; empty when it can."""
    if len(numbers) > MOST_MATCHED:
        return f"Name at most {MOST_MATCHED} scenes in match_scenes."
    if scene in numbers:
        return "match_scenes names other scenes of this ad, not this one."
    if len(set(numbers)) != len(numbers):
        return "Name each scene in match_scenes once."
    for number in numbers:
        found = current_scene_picture(job, number)
        if isinstance(found, str):
            return (
                f"match_scenes can't use scene {number}: {found}. Name a scene with a current "
                "starting picture, or leave it out."
            )
    return ""


def matched(job: Job, numbers: list[int]) -> list[tuple[str, str]]:
    """The (picture key, line) of each named scene's current picture, for the picture model."""
    pictures = []
    for number in numbers:
        found = current_scene_picture(job, number)
        if isinstance(found, ProducedItem):
            pictures.append((found.file, f"scene {number}'s picture, {MATCH_LINE}"))
    return pictures


def people_pictures(scene: Scene, match_scenes: list[int]) -> list[tuple[str, str]]:
    """The (picture key, line) of each cast member in the scene with a portrait, then of each
    matched scene's current picture."""
    cast = {member.name: member for member in ad_cast.members(scene.job)}
    people: list[tuple[str, str]] = []
    for name, item in ad_cast.scene_portraits(scene).items():
        member = cast.get(name)
        identity = f" ({member.identity()})" if member is not None else ""
        people.append(
            (
                item.file,
                f"the face and appearance of {name}{identity}, who is in the scene; take only "
                "the person from it.",
            )
        )
    return people + matched(scene.job, match_scenes)


def scale_line(frame_cm: float) -> str:
    """The scale in body terms for the picture model, in place of the real-size line: the up to
    three largest adult sizes that fit the framing, as shares of the frame's width."""
    fitting = [(name, cm) for name, cm in BODY_SIZES if cm / frame_cm <= 1.0]
    named = sorted(fitting, key=lambda each: -each[1])[:3] or [BODY_SIZES[0]]
    shares = "; ".join(
        f"{name} (about {cm:g} cm) about {round(cm / frame_cm * 100)}%" for name, cm in named
    )
    return (
        f" The frame's width shows about {frame_cm:g} cm of the real scene, so these parts of "
        f"an adult span this much of the frame's width: {shares}. Draw every person, hand and "
        "face at that scale, and keep the product exactly the size and place it has on the "
        "canvas: that is its real size."
    )


def is_plain(original: library.LibraryEntry) -> bool:
    """The product alone on a plain background, clear of the photo's top and bottom edges."""
    return original.alone == "yes" and not real_photo.touches_top_or_bottom(original.file)


def own_detail(measurement: photo_quality.PhotoMeasure) -> float:
    """The photo's real detail across, counted as the detail check counts it (an enlarged photo
    holds fewer than its size)."""
    return measurement.measured_width / measurement.enlargement


@dataclass(frozen=True)
class Laying:
    """Where the photo is laid in the frame: `share` of the frame's width, its middle at
    `centre_y` percent of the frame's height; the photo's `size`, and what code changed from
    the call."""

    share: float
    centre_y: int
    size: tuple[int, int]
    changed: tuple[str, ...] = ()
    # The frame's width in real cm when code set the size from frame_shows_cm (true size), and
    # the share of the frame's width its size wants before it is capped at the full width.
    frame_cm: float | None = None
    wanted_share: float = 0.0
    # Where the photo's middle is across, in percent of the frame's width, and the degrees it
    # is turned in the picture's plane, counter-clockwise (spec #1688 part 6.3).
    centre_x: int = 50
    turn: float = 0.0

    @property
    def placed(self) -> new_place.Placed:
        return new_place.placement(self.size, self.share, self.centre_y, self.centre_x)

    def own_pixels(self, measurement: photo_quality.PhotoMeasure) -> int:
        """The photo's own pixels across the whole frame, counted as the detail check counts
        them (an enlarged photo holds fewer than its size): its real detail across, spread
        over the share of the frame's width it is laid at."""
        return round(own_detail(measurement) * FRAME_WIDTH / self.placed.width)

    def sharpens(self, asked: bool) -> bool:
        """Whether the picture is made from the photo's sharpened copy: the box is on and the
        photo is narrower than the width it is laid at. A photo too big for the sharpening
        model to take quickly is used as it is."""
        width, height = self.size
        return asked and width < self.placed.width and width * height <= sharpen.MOST_PIXELS


def reaches_sides(original: library.LibraryEntry, cut_out: bool) -> bool:
    """Whether the product reaches the photo's left or right edge: by the cut-out model's body
    for the real product in a scene (any background), else by the plain background."""
    if not cut_out:
        return real_photo.touches_left_or_right(original.file)
    _, body = product_cut_out.body_of(original.file)
    columns = np.flatnonzero(body.any(axis=0))
    edge = product_cut_out.EDGE
    return bool(len(columns)) and (columns[0] <= edge or columns[-1] >= body.shape[1] - 1 - edge)


def laying(
    original: library.LibraryEntry,
    width: int | None,
    middle: int | None,
    least: int = LEAST_WIDTH,
    across: int | None = None,
    turn: float | None = None,
) -> Laying | None:
    """How the photo is laid for the call's `width` (percent of the frame's width, at least
    `least`), `middle` (percent of its height), `across` (percent of its width) and `turn`
    (degrees); None when the photo cannot be opened (making it says why). Under LEAST_WIDTH the
    photo is the real product in a scene: its reach to the sides is judged on its cut-out
    body, it may be laid up to MOST_WIDTH_IN_SCENE wide, its middle outside the frame, and
    turned. Otherwise it is centred across and never turned."""
    try:
        size = real_photo.opened(original.file).size
    except OSError, PIL.Image.DecompressionBombError:
        return None
    in_scene = least < LEAST_WIDTH
    changed: list[str] = []
    asked = MOST_WIDTH if width is None else width
    percent = min(max(asked, least), MOST_WIDTH_IN_SCENE if in_scene else MOST_WIDTH)
    if percent != asked:
        changed.append(f"Code set photo_width to {percent}.")
    if percent < MOST_WIDTH and reaches_sides(original, in_scene):
        percent = MOST_WIDTH
        changed.append(
            f"Code laid library photo {original.number} across the full width, because the "
            "product reaches its left or right edge."
        )
    low, high = (-MOST_OFF, 100 + MOST_OFF) if in_scene else (0, 100)
    centre_y = 50 if middle is None else min(max(middle, low), high)
    if middle is not None and centre_y != middle:
        changed.append(f"Code set photo_middle to {centre_y}.")
    centre_x, turned = 50, 0.0
    if in_scene:
        centre_x = 50 if across is None else min(max(across, low), high)
        if across is not None and centre_x != across:
            changed.append(f"Code set photo_across to {centre_x}.")
        turned = _turn(turn)
    return Laying(percent / 100, centre_y, size, tuple(changed), centre_x=centre_x, turn=turned)


def _turn(turn: float | None) -> float:
    """The call's turn, in degrees, clamped to -MOST_TURN..MOST_TURN; blank is 0."""
    return 0.0 if turn is None else max(-MOST_TURN, min(MOST_TURN, float(turn)))


def true_size_laying(
    original: library.LibraryEntry,
    mm: float,
    frame_cm: float,
    width: int | None,
    middle: int | None,
    across: int | None = None,
    turn: float | None = None,
) -> Laying | None:
    """The photo laid so its product's solid body is as long as `mm` makes it in a frame whose
    width shows `frame_cm` of the real scene (spec #1640 part 5.2); None when the photo cannot
    be opened or has no body (making it says why)."""
    try:
        size = real_photo.opened(original.file).size
        _, body = product_cut_out.body_of(original.file)
    except OSError, PIL.Image.DecompressionBombError:
        return None
    rows, columns = np.nonzero(body)
    if not len(rows):
        return None
    longest = max(int(rows.max() - rows.min()) + 1, int(columns.max() - columns.min()) + 1)
    changed: list[str] = []
    cm = min(max(frame_cm, LEAST_FRAME_CM), MOST_FRAME_CM)
    if cm != frame_cm:
        changed.append(
            f"Code set frame_shows_cm to {cm:g}: a frame's width shows between "
            f"{LEAST_FRAME_CM:g} and {MOST_FRAME_CM:g} cm of a real scene."
        )
    wanted = mm / 10 / cm * FRAME_WIDTH
    target = min(max(wanted, LEAST_PRODUCT_PX), FRAME_WIDTH)
    wanted_share = wanted * size[0] / (longest * FRAME_WIDTH)
    share = min(target * size[0] / (longest * FRAME_WIDTH), MOST_WIDTH_IN_SCENE / 100)
    centre_y = 50 if middle is None else min(max(middle, -MOST_OFF), 100 + MOST_OFF)
    if middle is not None and centre_y != middle:
        changed.append(f"Code set photo_middle to {centre_y}.")
    centre_x = 50 if across is None else min(max(across, -MOST_OFF), 100 + MOST_OFF)
    placed = new_place.placement(size, share, centre_y, centre_x)
    length = round(longest * placed.width / size[0])
    changed.append(
        f"Code laid the product {length} px long: its real {mm:g} mm in a frame showing {cm:g} cm."
    )
    if wanted > FRAME_WIDTH or length < round(target) - 1:
        changed.append(
            f"At this framing the real product would be {round(wanted)} px long, more than "
            f"the photo laid at {MOST_WIDTH_IN_SCENE}% of the frame's width gives, so it is laid "
            "at that."
        )
    elif wanted < LEAST_PRODUCT_PX:
        changed.append(
            f"At this framing the real product would be under {LEAST_PRODUCT_PX} px, so code "
            f"laid it at {LEAST_PRODUCT_PX} px."
        )
    if length < SMALL_PRODUCT_PX:
        changed.append(
            f"At this framing the real product is only {length} px long, so its design can't "
            "show; a closer framing (fewer cm) shows it."
        )
    if width is not None:
        changed.append("photo_width was not used: frame_shows_cm sets the size.")
    return Laying(
        share,
        centre_y,
        size,
        tuple(changed),
        cm,
        wanted_share,
        centre_x=centre_x,
        turn=_turn(turn),
    )


def _drawn(
    call: ToolCall,
    step: SceneStep,
    original: library.LibraryEntry,
    photo: str,
    place_and_light: str,
    laid: Laying,
    in_scene: bool,
    match_scenes: list[int],
) -> new_place.NewPlace:
    """The picture model's place drawn around `photo`, its product's own pixels pasted back;
    a drawing made for this step before a worker restart is reused, not paid for again. With
    the real product `in_scene`, the cast portraits and `match_scenes`' pictures are sent too,
    and the person in the picture is measured for the product's size."""
    scene = step.scene
    drawn = recover_picture(step, new_place.PURPOSE)
    on_drawing: Callable[[], None] | None = None
    if not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists():
        on_drawing = partial(
            picture_progress.start, call, f"{FRAME_WIDTH}x{FRAME_HEIGHT}", step=step
        )
    try:
        return new_place.make(
            scene.job,
            photo,
            place_and_light,
            laid.share,
            laid.centre_y,
            centre_x=laid.centre_x,
            people=people_pictures(scene, match_scenes) if in_scene else (),
            no_people=not in_scene,
            scale=scale_line(laid.frame_cm) if laid.frame_cm is not None else None,
            true_size=laid.frame_cm is not None,
            measure_person=partial(body_measure.person_scale, scene.job) if in_scene else None,
            mm=product_mm(scene.job) if in_scene else None,
            drawn_before=str(drawn.output["file"]) if drawn and drawn.output else None,
            before_drawing=partial(mark_picture_request, step),
            on_drawing=on_drawing,
            checkpoint_key=f"new-place-step-{step.pk}.png",
            scene_number=scene.number,
        )
    except BlockedBySafetyFilter as error:
        notices.post_refused_by_the_filter(
            scene.job, f"library item {original.number}", "its new place wasn't drawn"
        )
        raise Refused(
            f"Library item {original.number}'s new place couldn't be drawn because the "
            "picture service's safety filter refused it."
        ) from error


def widest_keeping(
    measurement: photo_quality.PhotoMeasure, floor: int, least: int = LEAST_WIDTH
) -> int | None:
    """The widest photo_width, in whole percent, that keeps `floor` own pixels across the
    frame; None when even the narrowest, `least`, does not."""
    widest = min(MOST_WIDTH, int(own_detail(measurement) * 100 / floor))
    return widest if widest >= least else None


def _keep_sharpened_cut(original: str, sharpened: str) -> None:
    """Carry the selected pieces and any main-part box to the doubled photo."""
    if (box := product_cut_out.saved_box(original)) is not None:
        product_cut_out.remember_box(sharpened, box)
    if (pieces := product_cut_out.pieces_mask(original)) is not None:
        height, width = pieces.shape
        doubled = cv2.resize(
            pieces, (width * sharpen.SCALE, height * sharpen.SCALE), interpolation=cv2.INTER_LINEAR
        )
        product_cut_out.remember_pieces_mask(sharpened, np.asarray(doubled, np.uint8))


def make(
    call: ToolCall,
    window: SceneAgentRun,
    original: library.LibraryEntry,
    place_and_light: str,
    laid: Laying,
    *,
    asked_sharpen: bool,
    step: SceneStep,
    in_scene: bool = False,
    match_scenes: list[int] | None = None,
) -> ProducedItem:
    """The starting picture: the shop photo (or its sharpened copy) in the drawn place and
    light (the whole scene, people too, when the real product is `in_scene`), checked beside
    the shop photo and kept with how it was made. Raises real_photo.PixelsNotPasted when the
    photo or the drawing can't be opened."""
    matching = list(match_scenes or [])
    scene = step.scene
    number = original.number
    photo, sharpened = original.file, False
    with step_lines.showing(
        scene.job, step_lines.MAKING_STARTING_PICTURE, scene_step=step, detail=call.why
    ):
        if laid.sharpens(asked_sharpen):
            try:
                photo = sharpen.doubled(
                    original.file,
                    sharpen.telling(scene.job, scene.number, number),
                    job=scene.job,
                )
                sharpened = True
                _keep_sharpened_cut(original.file, photo)
            except sharpen.SharpeningFailed as error:
                notices.post_notice(
                    scene.job,
                    notices.CLOSE_FRAME_NOT_SHARPENED,
                    f"Scene {scene.number}: put library item {number} in a new place from its "
                    f"own pixels because the photo couldn't be sharpened ({error}).",
                    Message.Level.PROBLEM,
                    scene=scene.number,
                )
        if laid.turn:
            photo, laid = turned(photo, laid)
        made = _drawn(call, step, original, photo, place_and_light, laid, in_scene, matching)
    told = [sharpen.SHARPENED] if sharpened else []
    if made.lined_up and made.note:
        told.append(
            f"In this picture {made.note}, where the photo's pixels differed widely from it."
        )
    if made.lined_up and made.found.startswith(new_place.STAND_IN):
        notices.post_notice(
            scene.job,
            notices.NEW_PLACE_STAND_IN,
            f"Scene {scene.number}: library item {number}: {made.loose} ({made.found}).",
            Message.Level.PROBLEM,
            scene=scene.number,
        )
    if not made.lined_up:
        notices.post_notice(
            scene.job,
            notices.NEW_PLACE_NOT_LINED_UP,
            f"Scene {scene.number}: the picture model's copy of library item {number} in its "
            f"new place couldn't be lined up with the photo ({made.note}), so the drawing was "
            "kept as it is.",
            Message.Level.PROBLEM,
            scene=scene.number,
        )
        told.append(
            f"The product in this picture is the picture model's copy of library photo "
            f"{number}, not the photo's own pixels: code couldn't line the two up."
        )
    photos = [
        SelectedPhoto(
            file=original.file,
            line="Image 1: the shop's own product photo",
            library_number=number,
            # The library's own file, also when a worn or held photo was used as a cut around
            # the product: the picture stays current until that library photo changes.
            original_file=library_file(scene.job, number, original.file),
        )
    ]
    colour = cut_and_send.planned_colour(scene)
    ruling = check(
        scene.job,
        made.file,
        photos,
        scene_step=step,
        colour=colour,
        starting=scene,
        making="starting picture",
    )
    if made.lined_up and made.body_box is not None:
        told.append(pasted_fact(number, None if made.error is None else round(made.error, 1)))
        told.extend(
            f"In this picture {words}." for words in (made.loose, made.sized, made.relit) if words
        )
        # Marked by code for the film rule (small_in_frame) and the later steps; the Producer
        # reads it in words, not in the ruling.
        ruling = {
            **held(ruling),
            REAL_PRODUCT: True,
            PRODUCT_HEIGHT: made.body_box[3] - made.body_box[1],
            PICTURE_HEIGHT: FRAME_HEIGHT,
        }
    placed = made.placed
    measurement = photo_quality.measure_file(scene.job, original.file)
    return keep_picture(
        call,
        made.file,
        prompt=made.prompt,
        ruling=ruling,
        photos=photos,
        colour=colour,
        form={
            "real_photo": number,
            "how": HOW,
            "place_and_light": place_and_light,
            "placed": [placed.left, placed.top, placed.width, placed.height],
            # Only a lined-up picture holds the photo's own pixels.
            "own_pixels": (laid.own_pixels(measurement) if made.lined_up and measurement else None),
            "lined_up": made.lined_up,
            "shift": [round(made.shift_x, 1), round(made.shift_y, 1)],
            "scale": round(made.scale, 3),
            "line_up_error": None if made.error is None else round(made.error, 2),
            "line_up_points": made.points,
            "sharpen": asked_sharpen,
            "sharpened": sharpened,
            "pasted_scale": round(made.pasted_scale, 3),
            "warp": made.warp,
            "sized": made.sized,
            "true_scale": made.true_scale,
            "body_size": made.person,
            "in_scene": in_scene,
            "match_scenes": matching,
            "matrix": made.matrix,
            "body_mask": made.body_mask,
            "pasted_photo": made.photo,
            "body_box": made.body_box,
            "found": made.found,
            "relit": made.relit,
        },
        previous_picture=current_picture(call),
        window=window,
        step=step,
        code_changes=tuple(told),
    )


def turned(photo: str, laid: Laying) -> tuple[str, Laying]:
    """The photo turned `laid.turn` degrees counter-clockwise in the picture's plane, nothing
    cut off, its new corners filled with its own border colour, and the laying that keeps the
    product as wide as asked (spec #1688 part 6.4). The upright photo's cut-out goes with it,
    turned, never made again: cut again, the filled corners read as part of the product (a
    brown patch round a pouch, Dec 13 2026). A worn or held photo's box is turned with it."""
    picture = real_photo.opened(photo).convert("RGB")
    pixels = np.asarray(picture)
    border = np.concatenate([pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]])
    fill = tuple(int(value) for value in np.median(border, axis=0))
    out = picture.rotate(
        laid.turn, resample=PIL.Image.Resampling.BICUBIC, expand=True, fillcolor=fill
    )
    buffer = io.BytesIO()
    out.save(buffer, format="PNG")
    stem = photo.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    key = file_store.save(f"in-scene/{stem}-turned-{laid.turn:g}.png", buffer.getvalue())
    box = product_cut_out.saved_box(photo)
    pieces = product_cut_out.pieces_mask(photo)
    if pieces is not None or box is None:
        mask = pieces if pieces is not None else product_cut_out.soft_mask(photo)
        soft = PIL.Image.fromarray(mask.astype(np.uint8), mode="L")
        turned_mask = np.asarray(
            soft.rotate(
                laid.turn, resample=PIL.Image.Resampling.BILINEAR, expand=True, fillcolor=0
            ),
            np.uint8,
        )
        if pieces is None:
            product_cut_out.remember_soft_mask(key, turned_mask)
        else:
            product_cut_out.remember_pieces_mask(key, turned_mask)
    if box is not None:
        width, height = picture.size
        corners = np.array(
            [
                [box[0] * width, box[1] * height],
                [box[2] * width, box[1] * height],
                [box[0] * width, box[3] * height],
                [box[2] * width, box[3] * height],
            ]
        ) - [width / 2, height / 2]
        angle = np.deg2rad(laid.turn)
        # The picture library turns counter-clockwise with y pointing down.
        turn = np.array([[np.cos(angle), np.sin(angle)], [-np.sin(angle), np.cos(angle)]])
        moved = corners @ turn.T + [out.size[0] / 2, out.size[1] / 2]
        product_cut_out.remember_box(
            key,
            (
                max(0.0, moved[:, 0].min() / out.size[0]),
                max(0.0, moved[:, 1].min() / out.size[1]),
                min(1.0, moved[:, 0].max() / out.size[0]),
                min(1.0, moved[:, 1].max() / out.size[1]),
            ),
        )
    share = laid.share * out.size[0] / picture.size[0]
    return key, dataclasses.replace(laid, share=share, size=out.size)


def holds_paste(picture: ProducedItem | None) -> bool:
    """Whether `picture`'s product is the shop's real pixels pasted by code: its record keeps
    the matrix, the body's mask and the photo it was pasted from."""
    form = ((picture.sent or {}).get("form") or {}) if picture is not None else {}
    return bool(form.get("matrix") and form.get("body_mask") and form.get("pasted_photo"))


def pasted_fact(number: object, error: float | None = None) -> str:
    """The told fact after the real product was pasted by code."""
    off = f", lined up to {error} px" if error is not None else ""
    return (
        f"{WHICH_PRODUCT}library photo {number}'s own pixels, pasted by code over the picture "
        f"model's copy, where the model drew it{off}. Its shape and details are the photo's, "
        "not redrawn."
    )


def held(ruling: dict[str, object]) -> dict[str, object]:
    """The check's ruling on a picture whose product is the shop photo's own pixels: it is not
    failed for the product looking unlike its photos (measured: the check flagged pasted real
    pixels for the photo's own light and the scene's reflections), and the check's words are
    kept. Its other answers stand."""
    answers = ruling.get("answers")
    if not isinstance(answers, dict) or not isinstance(answers.get("product_same"), dict):
        return ruling
    same = answers["product_same"]
    if same.get("passes"):
        return ruling
    answers = {
        **answers,
        "product_same": {
            "passes": True,
            "says": "Passed by code: the product is the shop photo's own pixels pasted over "
            f"the model's copy. The check had said: {same.get('says', '')}",
        },
    }
    others = [a for k, a in answers.items() if k != "product_same" and isinstance(a, dict)]
    status = "passed" if all(a.get("passes") for a in others) else ruling.get("status")
    return {**ruling, "answers": answers, "status": status}
