"""Seam A of the paste flow (spec #1640 part 3): the picture model's copy of the product didn't
line up tightly with the photo, or wasn't found.

The core flow (`jobs.new_place`) calls `paste_not_lined_up` when `find_copy` gave no fit, or a
fit over the error limit. The picture model often draws its copy a little different (stretched,
turned, its parts moved against each other) or small and far from where it was laid, so no
tight fit exists. Then, in order:

1. the best same-shape fit by matching points (`loose_fit`), when it is sane (`loose_insane`);
2. else the product lined up by its outline on the drawing's edges (`shape_fit`), or by its
   outline inside the box where the copy finder saw the copy (`boxed_fit`);

and the real product is pasted at that fit over the drawing, with the copy's leftover beside it
covered by the surface around it (`paste_anyway`). When no fit is found, or the leftover is too
much to cover, it gives the reason and the flow hands over to the stand-in (seam S).
"""

import logging
from dataclasses import dataclass
from functools import partial

import cv2
import numpy as np
import numpy.typing as npt

from .product_look import Box
from .real_paste import (
    Fit,
    Floats,
    Locate,
    PasteAgain,
    Pixels,
    box_in_frame,
    floats,
    pasted,
    scale_of,
)

logger = logging.getLogger(__name__)

# The best same-shape fit (part 3.2): SIFT on the photo inside the body and on the picture; a
# match counts under LOOSE_RATIO of the second best; RANSAC partial affine.
MOST_SIFT_POINTS = 40000
SIFT_CONTRAST = 0.015
LOOSE_RATIO = 0.85
LOOSE_THRESHOLD = 6.0
LOOSE_LEAST_POINTS = 8
# The cut round a guess is enlarged to about this many pixels on its longer side, at most
# MOST_ENLARGE times; a cut under LEAST_CUT px a side is skipped.
LOOSE_CUT_SIDE = 1000
MOST_ENLARGE = 4.0
LEAST_CUT = 16

# A copy left reaching past a fit by more than this share of the fitted body's longer side (at
# least WHOLE_COPY_LEAST_PX) means the fit lies inside a bigger copy (part 3.3, 3.6).
WHOLE_COPY_SHARE = 0.12
WHOLE_COPY_LEAST_PX = 3.0

# The copy's leftover (part 3.5): looked for this share of the body's height around it; a pixel
# is the copy's when it differs this much (Lab) from the surroundings and is this close to one of
# the product's own colours; grown by LEFTOVER_GROW of the body's height (at least 2 px).
LEFTOVER_REACH = 0.12
LEFTOVER_FROM_SURROUNDINGS = 12.0
LEFTOVER_PRODUCT_COLOUR = 28.0
LEFTOVER_GROW = 0.02
# A piece apart from the body smaller than this share of its area is the surface's own texture.
LEFTOVER_SPECK_SHARE = 0.03
# A leftover over this share of the body's area is not covered, unless it is a thin rim: its
# RIM_SHARE percentile within MOST_RIM px of the body. (A small soft copy drawn a little larger
# leaves such a rim: a 38 px cross, 76% of its area, 4.8 px thick.)
MOST_LEFTOVER_SHARE = 0.5
MOST_RIM = 6.0
RIM_SHARE = 95

# Textured (part 3.5): the mean fine detail (grey less a blur of TEXTURE_BLUR) over a ring
# TEXTURE_RING_FROM to TEXTURE_RING_TO px outside the cover. Measured: woven linen 6.1; skin,
# plain knit and box card 1.8 to 2.9.
TEXTURE_BLUR = 1.5
TEXTURE_RING_FROM = 3
TEXTURE_RING_TO = 16
TEXTURE_LEAST = 4.5
# The textured cover: a donor searched COVER_REACH times the piece's size away (at least
# COVER_LEAST_REACH px), compared over a COVER_RING px ring, shaded from the smooth fill at
# COVER_SHADE_BLUR, blended over COVER_FEATHER px; the body's soft edge shows COVER_UNDER_EDGE px.
COVER_REACH = 3
COVER_LEAST_REACH = 40
COVER_RING = 6
COVER_SHADE_BLUR = 4.0
COVER_FEATHER = 2.0
COVER_UNDER_EDGE = 3

# Lined up by the outline (part 3.6): the look search's sizes of the laid size, the best places;
# the outline tried at these sizes and turns around a place, on a cut enlarged so the product is
# about SHAPE_DETAIL px across; Canny edges; distances capped at SHAPE_FARTHEST.
SHAPE_SIZES = np.arange(0.4, 1.61, 0.05)
SHAPE_TRIES = 3
SHAPE_NEAR_SIZES = np.arange(0.85, 1.16, 0.03)
SHAPE_TURNS = range(-12, 13, 2)
SHAPE_DETAIL = 200
SHAPE_EDGE_LOW, SHAPE_EDGE_HIGH = 20, 60
SHAPE_FARTHEST = 10.0
# A place passes this close to the edges on average and with this share on the copy. Measured
# over two chats of a small cross: copies 0.23 to 0.60 px off and 0.93 to 1.00 covered; wrong
# places 0.66 px or more off, or at most 0.58 covered, or 0.90 covered but 2 px or more off.
SHAPE_MOST_OFF = 1.0
SHAPE_LEAST_COVER = 0.85

# Inside the finder's box (part 3.7): the outline at these sizes of the size the box implies; the
# fitted body's middle must stay inside the box grown by BOXED_MARGIN of its side.
BOXED_SIZES = np.arange(0.6, 1.45, 0.1)
BOXED_MARGIN = 0.25

# Prototype (design thread (5), Dec 14): an outline fit inside the finder's box is refused when
# the box agrees with the size the product was laid at (BOX_AGREES of it) but the fit is much
# smaller (under LEAST_BOXED_SHARE of it): the outline then sits on a part of the copy, such as a
# carder's pin pad inside the drawn carder. Measured on every outline fit of 22 test chats: 7
# fits, 5 judged right all kept (rings fit at 0.13 of the laid size where the finder's box was
# small too, 0.18 to 0.26), the 1 false one refused (box 0.80, fit 0.44 of the laid size); its
# paste-again (fit 1.34) can't happen without it.
BOX_AGREES = (0.7, 1.4)
LEAST_BOXED_SHARE = 0.7

BY_OUTLINE = "by its outline"
IN_THE_BOX = "by its outline inside the box where the copy finder saw it"

Mask = npt.NDArray[np.bool_]


@dataclass(frozen=True)
class LoosePaste:
    """The real product pasted at `fit`: the picture, how the copy was found (`found`, which
    ends with `, after: {why}`), what was off and what was covered in plain words (`loose`),
    and how to paste the product again at another matrix (for a resize, seam B)."""

    picture: Pixels
    fit: Fit
    found: str
    loose: str
    paste_again: PasteAgain


def paste_not_lined_up(
    *,
    photo: Pixels,
    body: Pixels,
    scene: Pixels,
    start: Floats,
    too_loose: Fit | None,
    why: str,
    locate: Locate | None,
    drawing: str,
) -> LoosePaste | str:
    """The real product of `photo` (its `body`) pasted over the drawing `scene` (stored at
    `drawing`) when its copy didn't line up tightly, or why not. `start` lays the photo where
    it was put; `too_loose` is the fit found over the error limit (None when nothing was found);
    `why` says why it isn't lined up; `locate` boxes the copy when nothing else finds it. The
    reason is what follows `why` (the flow joins them)."""
    said = ""
    fit = loose_fit(photo, body, scene, start, None if too_loose is None else too_loose.matrix)
    if fit is not None and (insane := loose_insane(photo, body, scene, start, fit)):
        said = f"the best same-shape fit {insane}"
        fit = None
    paste_again: PasteAgain = partial(_again, photo, body)
    after = f"{why}; {said}" if said else why
    if fit is not None:
        picture, leftover = paste_anyway(photo, body, scene, fit.matrix)
        if picture is not None:
            off = "" if too_loose is None else f" (off by {too_loose.error:.1f} px at one fit)"
            return LoosePaste(
                picture=picture,
                fit=fit,
                found=f"best same-shape fit, after: {after}",
                loose=(
                    f"the model's copy didn't line up at one same-shape fit{off}, so the real "
                    f"product was pasted at its best fit ({fit.points} matching points) and the "
                    f"copy's leftover beside it was covered ({leftover:.0%} of the product's "
                    "area)"
                ),
                paste_again=paste_again,
            )
    shaped = shape_or_boxed_fit(photo, body, scene, start, locate, drawing)
    if isinstance(shaped, str):
        return _joined(said, shaped)
    fit, how = shaped
    picture, leftover = paste_anyway(photo, body, scene, fit.matrix)
    if picture is None:
        return _joined(
            said,
            f"the copy's leftover beside the real product would be {leftover:.0%} of its area "
            "and thicker than a thin rim, too much to cover",
        )
    where = "" if how == BY_OUTLINE else " inside the box where a vision check saw the model's copy"
    return LoosePaste(
        picture=picture,
        fit=fit,
        found=f"{how}, after: {after}",
        loose=(
            f"too few matching points, so it was lined up by its outline{where} "
            f"({fit.error:.1f} px off the drawing's edges); the real product was pasted there "
            f"and the copy's leftover beside it was covered ({leftover:.0%} of the product's "
            "area)"
        ),
        paste_again=paste_again,
    )


def _joined(said: str, reason: str) -> str:
    return f"{said}; {reason}" if said else reason


def _again(photo: Pixels, body: Pixels, scene: Pixels, matrix: Floats) -> Pixels | None:
    """A loose paste pasted again over `scene` at `matrix` (after a resize), its leftover
    covered; None when the leftover is too much to cover."""
    return paste_anyway(photo, body, scene, matrix)[0]


# --- The best same-shape fit (part 3.2, 3.3) ---


def loose_fit(
    photo: Pixels, body: Pixels, scene: Pixels, start: Floats, near: Floats | None
) -> Fit | None:
    """The best same-shape fit (shift, turn, one scale) of the photo's product body onto a
    drawn copy that doesn't line up tightly: on an enlarged cut around where it was found
    (`near`) and where it was laid (`start`), and over the whole frame; the one on the most
    points. None when no copy is matched."""
    height, width = scene.shape[:2]
    tries: list[Fit] = []
    for guess in (near, start):
        if guess is None:
            continue
        left, top, right, bottom = box_in_frame(body, guess)
        side = 2 * max(right - left, bottom - top)
        middle_x, middle_y = (left + right) / 2, (top + bottom) / 2
        x0, y0 = max(0, round(middle_x - side / 2)), max(0, round(middle_y - side / 2))
        x1, y1 = min(width, round(middle_x + side / 2)), min(height, round(middle_y + side / 2))
        if x1 - x0 < LEAST_CUT or y1 - y0 < LEAST_CUT:
            continue
        times = min(MOST_ENLARGE, max(1.0, LOOSE_CUT_SIDE / max(x1 - x0, y1 - y0)))
        cut = cv2.resize(
            scene[y0:y1, x0:x1], None, fx=times, fy=times, interpolation=cv2.INTER_CUBIC
        )
        found = _loose_match(photo, body, np.ascontiguousarray(cut))
        if found is not None:
            back = floats(
                np.hstack(
                    [found.matrix[:, :2] / times, (found.matrix[:, 2] / times + [x0, y0])[:, None]]
                )
            )
            tries.append(Fit(back, found.error / times, found.points))
    whole = _loose_match(photo, body, scene)
    if whole is not None:
        tries.append(whole)
    return max(tries, key=lambda fit: fit.points) if tries else None


def _loose_match(photo: Pixels, body: Pixels, picture: Pixels) -> Fit | None:
    sift = cv2.SIFT.create(nfeatures=MOST_SIFT_POINTS, contrastThreshold=SIFT_CONTRAST)
    photo_points, photo_descriptors = sift.detectAndCompute(
        cv2.cvtColor(photo, cv2.COLOR_BGR2GRAY), (body > 127).astype(np.uint8) * 255
    )
    picture_points, picture_descriptors = sift.detectAndCompute(
        cv2.cvtColor(picture, cv2.COLOR_BGR2GRAY), None
    )
    if photo_descriptors is None or picture_descriptors is None or len(picture_points) < 2:
        return None
    pairs = cv2.BFMatcher().knnMatch(photo_descriptors, picture_descriptors, k=2)
    good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < LOOSE_RATIO * p[1].distance]
    if len(good) < LOOSE_LEAST_POINTS:
        return None
    sources = floats([photo_points[m.queryIdx].pt for m in good])
    targets = floats([picture_points[m.trainIdx].pt for m in good])
    matrix, inliers = cv2.estimateAffinePartial2D(
        sources,
        targets,
        method=cv2.RANSAC,
        ransacReprojThreshold=LOOSE_THRESHOLD,
        maxIters=20000,
        confidence=0.999,
    )
    if matrix is None or inliers is None or int(inliers.sum()) < LOOSE_LEAST_POINTS:
        return None
    fitted = floats(matrix)
    kept = inliers.ravel() > 0
    errors = np.linalg.norm(sources[kept] @ fitted[:, :2].T + fitted[:, 2] - targets[kept], axis=1)
    return Fit(fitted, float(np.median(errors)), int(kept.sum()))


def loose_insane(photo: Pixels, body: Pixels, scene: Pixels, start: Floats, fit: Fit) -> str:
    """Why a loose same-shape fit is no fit, or "": a size outside the look search's sizes of
    where it was laid (a few chance matches on a pendant's tip gave 0.01 to 0.02 of it), or the
    copy left reaching past it (the copy is bigger than the fit)."""
    size = scale_of(fit.matrix) / scale_of(start)
    if not SHAPE_SIZES.min() <= size <= SHAPE_SIZES.max():
        return f"was {size:.2f} of the laid size"
    past, _ = copy_past(photo, body, scene, fit.matrix)
    if past > _allowed(body, fit.matrix):
        return f"left the copy reaching {past:.0f} px past it"
    return ""


def _allowed(body: Pixels, matrix: Floats) -> float:
    """How far the copy may reach past the body fitted at `matrix`."""
    left, top, right, bottom = box_in_frame(body, matrix)
    return max(WHOLE_COPY_LEAST_PX, WHOLE_COPY_SHARE * max(right - left, bottom - top))


def copy_past(
    photo: Pixels, body: Pixels, scene: Pixels, matrix: Floats
) -> tuple[float, tuple[int, int, int, int] | None]:
    """How far (frame pixels) the solid part of the drawing's copy under the real product laid
    at `matrix` reaches past the product's box, on its worst side, and that copy's box (left,
    top, right, bottom); (0, None) when no copy is seen there."""
    height, width = scene.shape[:2]
    left, top, right, bottom = box_in_frame(body, matrix)
    side = max(right - left, bottom - top, 1)
    x0, y0 = max(0, left - side), max(0, top - side)
    x1, y1 = min(width, right + side), min(height, bottom + side)
    if x1 <= x0 or y1 <= y0:
        return 0.0, None
    real = _warped(body, matrix, (width, height))[y0:y1, x0:x1]
    if not real.any():
        return 0.0, None
    lab = _lab(scene[y0:y1, x0:x1])
    edge = np.ones(real.shape, bool)
    edge[2:-2, 2:-2] = False
    surroundings = np.median(lab[edge], axis=0)
    # The copy's colour is the drawing's under the fitted body (the fit sits on the copy).
    core = cv2.erode(real.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    copy_colour = np.median(lab[core if core.any() else real], axis=0)
    to_copy = np.linalg.norm(lab - copy_colour, axis=2)
    to_surroundings = np.linalg.norm(lab - surroundings, axis=2)
    copy = ((to_copy < to_surroundings) & (to_surroundings > LEFTOVER_FROM_SURROUNDINGS)).astype(
        np.uint8
    )
    # Strands (a chain, a cord) are thin: opened away, the solid copy stays.
    k = max(2, round(0.08 * min(right - left, bottom - top)))
    solid = cv2.morphologyEx(copy, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    _, labels = cv2.connectedComponents(solid)
    touching = [int(v) for v in np.unique(labels[real & (solid > 0)]) if v]
    if not touching:
        return 0.0, None
    ys, xs = np.nonzero(np.isin(labels, touching))
    rys, rxs = np.nonzero(real)
    past = max(
        int(rxs.min() - xs.min()),
        int(xs.max() - rxs.max()),
        int(rys.min() - ys.min()),
        int(ys.max() - rys.max()),
        0,
    )
    box = (x0 + int(xs.min()), y0 + int(ys.min()), x0 + int(xs.max()) + 1, y0 + int(ys.max()) + 1)
    return float(past), box


# --- Paste at a loose fit and cover the leftover (part 3.5) ---


def paste_anyway(
    photo: Pixels, body: Pixels, scene: Pixels, matrix: Floats
) -> tuple[Pixels | None, float]:
    """The real product pasted at a loose fit, the real shape winning over the copy's
    everywhere, and the copy's leftover beside it covered: the picture and the leftover's area
    as a share of the real body's. No picture when the leftover is over MOST_LEFTOVER_SHARE and
    thicker than a MOST_RIM rim, or when a textured cover finds no clean patch."""
    height, width = scene.shape[:2]
    real = _warped(body, matrix, (width, height)).astype(np.uint8)
    if not real.any():
        return None, 1.0
    hole = _leftover(scene, photo, body, real)
    share = float(hole.sum()) / float(real.sum())
    if share > MOST_LEFTOVER_SHARE and _rim(hole, real) > MOST_RIM:
        return None, share
    clean: Pixels | None = scene
    if hole.any():
        # The copy under the real body is no source for the fill.
        area = hole | real
        clean = (
            _covered(scene, area, real)
            if textured(scene, area, real)
            else _smoothed(scene, area, real)
        )
    if clean is None:
        return None, share
    out, _ = pasted(photo, body, clean, matrix, agree=False, light=scene)
    return out, share


def _leftover(scene: Pixels, photo: Pixels, body: Pixels, real: Pixels) -> Pixels:
    """Pixels of the model's copy left beside the pasted real body (`real`, a 0/1 frame mask):
    near it, unlike the surroundings and like one of the product's own colours. A piece running
    on out of reach (a chain) is left, and so is a small speck apart from the body (the
    surface's own texture: freckles, pores)."""
    ys, _ = np.nonzero(real)
    tall = int(ys.max() - ys.min())
    reach = max(3, round(tall * LEFTOVER_REACH))
    near = cv2.dilate(real, _disk(reach)) > 0
    wider = cv2.dilate(near.astype(np.uint8), _disk(reach)) > 0
    lab = _lab(scene)
    surroundings = np.median(lab[wider & ~near], axis=0)
    unlike = np.linalg.norm(lab - surroundings, axis=2) > LEFTOVER_FROM_SURROUNDINGS
    centres = _colours(photo, body, 8)
    like = np.zeros(real.shape, bool)
    like[wider] = _nearest(lab[wider], centres) < LEFTOVER_PRODUCT_COLOUR
    copy = (unlike & like & wider & (real == 0)).astype(np.uint8)
    count, labels = cv2.connectedComponents(copy)
    running = np.unique(labels[copy.astype(bool) & ~near])
    kept = (labels > 0) & ~np.isin(labels, running)
    touching = np.unique(labels[cv2.dilate(real, np.ones((5, 5), np.uint8)) > 0])
    sizes = np.bincount(labels.ravel(), minlength=count)
    specks = np.nonzero(sizes < LEFTOVER_SPECK_SHARE * float(real.sum()))[0]
    kept &= ~(np.isin(labels, specks) & ~np.isin(labels, touching))
    grow = max(2, round(tall * LEFTOVER_GROW))
    grown = cv2.dilate(kept.astype(np.uint8), _disk(grow)) > 0
    return np.asarray(grown & (real == 0), np.uint8)


def _rim(hole: Pixels, real: Pixels) -> float:
    """How far the leftover reaches out from the real body (frame pixels, RIM_SHARE
    percentile)."""
    if not hole.any():
        return 0.0
    away = cv2.distanceTransform((real == 0).astype(np.uint8), cv2.DIST_L2, 3)
    return float(np.percentile(away[hole > 0], RIM_SHARE))


def textured(scene: Pixels, hole: Pixels, keep_off: Pixels) -> bool:
    """Whether the surface around the cover (`hole`, beside `keep_off`) is textured (a weave, a
    knit, a grain that a smooth fill turns into streaks)."""
    taken = (np.maximum(keep_off, hole) > 0).astype(np.uint8)
    ring = (cv2.dilate(taken, _disk(TEXTURE_RING_TO)) > 0) & (
        cv2.dilate(taken, _disk(TEXTURE_RING_FROM)) == 0
    )
    if not ring.any():
        return False
    grey = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY).astype(np.float32)
    detail = grey - cv2.GaussianBlur(grey, (0, 0), TEXTURE_BLUR)
    return float(np.abs(detail[ring]).mean()) >= TEXTURE_LEAST


def _smoothed(scene: Pixels, hole: Pixels, keep_off: Pixels) -> Pixels:
    """The cover on a smooth surface: `hole` filled from the picture around it, with the grain
    of a nearby patch added back so skin or cloth doesn't go flat; `keep_off` (the real body)
    and the hole are never a donor."""
    filled = cv2.inpaint(scene, hole * 255, 5, cv2.INPAINT_TELEA).astype(np.float32)
    grain = scene.astype(np.float32) - cv2.GaussianBlur(scene, (0, 0), 1.5).astype(np.float32)
    ys, xs = np.nonzero(hole)
    span = max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1
    blocked = cv2.dilate(np.maximum(keep_off, hole), np.ones((7, 7), np.uint8)) > 0
    height, width = hole.shape
    best: tuple[npt.NDArray[np.intp], npt.NDArray[np.intp]] | None = None
    best_bad = -1
    for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (-1, -1), (1, -1), (-1, 1)):
        sy = np.clip(ys + dy * span, 0, height - 1)
        sx = np.clip(xs + dx * span, 0, width - 1)
        bad = int(blocked[sy, sx].sum())
        if best is None or bad < best_bad:
            best, best_bad = (sy, sx), bad
    out = filled.copy()
    if best is not None:
        out[ys, xs] = filled[ys, xs] + grain[best]
    return np.asarray(np.clip(out, 0, 255), np.uint8)


def _covered(scene: Pixels, hole: Pixels, keep_off: Pixels) -> Pixels | None:
    """`hole` covered with the surface around it: under `keep_off` (the real body, pasted over
    it later) a smooth fill; each visible piece copied from a nearby patch of the same surface
    whose texture lines up with the ring around the piece, shaded like the smooth fill. None
    when a visible piece has no clean patch near it (a smear would show)."""
    filled = cv2.inpaint(scene, hole * 255, 5, cv2.INPAINT_TELEA).astype(np.float32)
    visible = (hole > 0) & (cv2.erode(keep_off, _disk(COVER_UNDER_EDGE)) == 0)
    if not visible.any():
        return np.asarray(np.clip(filled, 0, 255), np.uint8)
    source = scene.astype(np.float32)
    detail = source - cv2.GaussianBlur(source, (0, 0), COVER_SHADE_BLUR)
    shade = cv2.GaussianBlur(filled, (0, 0), COVER_SHADE_BLUR)
    taken = (np.maximum(keep_off, hole) > 0).astype(np.uint8)
    blocked = cv2.dilate(taken, np.ones((3, 3), np.uint8)).astype(np.float32)
    height, width = hole.shape
    out = filled.copy()
    count, labels = cv2.connectedComponents(visible.astype(np.uint8), connectivity=8)
    for label in range(1, count):
        piece = (labels == label).astype(np.uint8)
        ys, xs = np.nonzero(piece)
        top, bottom = (
            max(0, int(ys.min()) - COVER_RING),
            min(height, int(ys.max()) + COVER_RING + 1),
        )
        left, right = max(0, int(xs.min()) - COVER_RING), min(width, int(xs.max()) + COVER_RING + 1)
        box_piece = piece[top:bottom, left:right]
        ring = (cv2.dilate(box_piece, _disk(COVER_RING)) > 0) & (taken[top:bottom, left:right] == 0)
        used = ((box_piece > 0) | ring).astype(np.float32)
        reach = max(COVER_LEAST_REACH, COVER_REACH * max(bottom - top, right - left))
        y0, y1 = max(0, top - reach), min(height, bottom + reach)
        x0, x1 = max(0, left - reach), min(width, right + reach)
        if y1 - y0 < bottom - top + 1 or x1 - x0 < right - left + 1:
            return None
        window = np.ascontiguousarray(detail[y0:y1, x0:x1])
        if ring.any():
            template = np.ascontiguousarray(detail[top:bottom, left:right])
            mask = np.ascontiguousarray(np.repeat(ring.astype(np.float32)[:, :, None], 3, axis=2))
            # Correlation, not difference: a flat patch would beat a textured one whose weave is
            # a little off, and a flat cover is the smear this replaces.
            likeness = cv2.matchTemplate(window, template, cv2.TM_CCORR_NORMED, mask=mask)
            cost = 1.0 - np.nan_to_num(likeness, nan=-1.0)
        else:
            # A piece closed in by the product has no surface round it: the nearest patch.
            rows = np.arange(y1 - y0 - (bottom - top) + 1, dtype=np.float32) + y0 - top
            cols = np.arange(x1 - x0 - (right - left) + 1, dtype=np.float32) + x0 - left
            cost = rows[:, None] ** 2 + cols[None, :] ** 2
        overlap = cv2.matchTemplate(np.ascontiguousarray(blocked[y0:y1, x0:x1]), used, cv2.TM_CCORR)
        cost[overlap > 0.5] = np.inf
        if not np.isfinite(cost).any():
            return None
        dy, dx = np.unravel_index(int(np.argmin(cost)), cost.shape)
        sy, sx = y0 + int(dy), x0 + int(dx)
        made = (
            shade[top:bottom, left:right] + detail[sy : sy + bottom - top, sx : sx + right - left]
        )
        # Blended over COVER_FEATHER px from the surface left as it is.
        kept = (taken[top:bottom, left:right] == 0) & (box_piece == 0)
        inside = cv2.distanceTransform((~kept).astype(np.uint8), cv2.DIST_L2, 3)
        weight = np.clip(inside / COVER_FEATHER, 0.0, 1.0)[:, :, None]
        blend = weight * made + (1 - weight) * source[top:bottom, left:right]
        out[top:bottom, left:right] = np.where(
            box_piece[:, :, None] > 0, blend, out[top:bottom, left:right]
        )
    return np.asarray(np.clip(out, 0, 255), np.uint8)


# --- Lined up by its outline (part 3.6) and inside the finder's box (part 3.7) ---


def shape_or_boxed_fit(
    photo: Pixels,
    body: Pixels,
    scene: Pixels,
    start: Floats,
    locate: Locate | None,
    drawing: str,
) -> tuple[Fit, str] | str:
    """`shape_fit`; when it finds nothing and a finder is given, `boxed_fit` inside the box
    the finder gives for the drawing at `drawing`. The fit and how, or why not."""
    shaped = shape_fit(photo, body, scene, start)
    if not isinstance(shaped, str):
        return shaped, BY_OUTLINE
    if locate is None:
        return shaped
    try:
        box = locate(drawing)
    except Exception as error:  # The finder is extra: a failed call never loses the picture.
        logger.exception("The copy finder failed on %s", drawing)
        return f"{shaped}; the copy finder failed ({type(error).__name__})"
    if box is None:
        return f"{shaped}; the copy finder saw no copy"
    boxed = boxed_fit(photo, body, scene, box, turn=_turn(start))
    if isinstance(boxed, str):
        return f"{shaped}; {boxed}"
    part = _on_a_part(body, scene, box, start, boxed)
    if part:
        return f"{shaped}; {part}"
    return boxed, IN_THE_BOX


def _on_a_part(body: Pixels, scene: Pixels, box: Box, start: Floats, fit: Fit) -> str:
    """Why the outline fit inside the finder's box lies on a part of the copy, not the whole of
    it, else "": the box agrees with the laid size but the fit is far smaller."""
    laid = scale_of(start)
    if laid <= 0:
        return ""
    height, width = scene.shape[:2]
    side = max((box.right - box.left) * width, (box.bottom - box.top) * height)
    box_share = side / (_longest(body) * laid)
    fit_share = scale_of(fit.matrix) / laid
    if BOX_AGREES[0] <= box_share <= BOX_AGREES[1] and fit_share < LEAST_BOXED_SHARE:
        return (
            f"the outline fit in the copy finder's box was {fit_share:.2f} of the laid size "
            f"while the box was {box_share:.2f} of it, so it sat on a part of the copy"
        )
    return ""


def shape_fit(photo: Pixels, body: Pixels, scene: Pixels, start: Floats) -> Fit | str:
    """For a product with too few matching points: its copy found by look over the whole
    drawing, then lined up by the outline on the drawing's edges (shift, one size, a small
    turn). The fit (error = the outline's mean distance off the edges, points = outline points)
    or why it was not accepted."""
    outline = _outline(body)
    turn = _turn(start)
    tried: list[tuple[Floats, float, float]] = []
    for scale, x, y in _look_places(photo, body, scene, start):
        matrix, off = _outline_fit(outline, body, scene, scale, x, y, turn)
        tried.append((matrix, off, _copy_cover(photo, body, scene, matrix)))
    if not tried:
        return "no copy of its shape found"
    return _passing(photo, body, scene, outline, tried, turn, "by shape")


def boxed_fit(
    photo: Pixels, body: Pixels, scene: Pixels, box: Box, *, turn: float = 0.0
) -> Fit | str:
    """The outline lined up on the drawing's edges inside `box` (shares of the frame), where
    the copy finder saw the model's copy, turned about `turn` degrees as the product was laid;
    accepted on the same terms as `shape_fit`. The fit, or why not."""
    height, width = scene.shape[:2]
    left, top = box.left * width, box.top * height
    right, bottom = box.right * width, box.bottom * height
    middle_x, middle_y = (left + right) / 2, (top + bottom) / 2
    side = max(right - left, bottom - top, 2.0)
    grow = BOXED_MARGIN * side
    outline = _outline(body)
    tried: list[tuple[Floats, float, float]] = []
    for size in BOXED_SIZES:
        matrix, off = _outline_fit(
            outline, body, scene, side / _longest(body) * size, middle_x, middle_y, turn
        )
        x0, y0, x1, y1 = box_in_frame(body, matrix)
        fitted_x, fitted_y = (x0 + x1) / 2, (y0 + y1) / 2
        if not (
            left - grow <= fitted_x <= right + grow and top - grow <= fitted_y <= bottom + grow
        ):
            continue
        tried.append((matrix, off, _copy_cover(photo, body, scene, matrix)))
    if not tried:
        return "in the box where the copy was seen, no outline fit stayed inside it"
    return _passing(photo, body, scene, outline, tried, turn, "in the box where the copy was seen")


def _passing(
    photo: Pixels,
    body: Pixels,
    scene: Pixels,
    outline: Floats,
    tried: list[tuple[Floats, float, float]],
    turn: float,
    where: str,
) -> Fit | str:
    """Of the outline fits `tried` (matrix, off, cover), the one `_covering` keeps among those
    that pass; else why none passed, `where` they were tried."""
    good = [t for t in tried if t[1] <= SHAPE_MOST_OFF and t[2] >= SHAPE_LEAST_COVER]
    if good:
        return _covering(photo, body, scene, outline, good, turn)
    _, off, cover = min(tried, key=lambda t: t[1])
    if not np.isfinite(off):
        return f"{where}, no outline fit could be tried"
    return (
        f"{where}, the closest outline was {off:.1f} px off the drawing's edges and "
        f"{cover:.0%} of it on the copy"
    )


def _turn(start: Floats) -> float:
    """The turn (degrees) of the matrix the product was laid or last pasted at."""
    return float(np.degrees(np.arctan2(start[1, 0], start[0, 0])))


def _longest(body: Pixels) -> float:
    ys, xs = np.nonzero(body > 127)
    return float(max(xs.max() - xs.min(), ys.max() - ys.min()) + 1)


def _outline(body: Pixels) -> Floats:
    contours, _ = cv2.findContours(
        (body > 127).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE
    )
    return floats(np.vstack([contour[:, 0, :] for contour in contours]))


def _look_places(
    photo: Pixels, body: Pixels, scene: Pixels, start: Floats
) -> list[tuple[float, float, float]]:
    """The best places (scale, middle x, middle y) of the photo's product over the whole
    drawing by its look, at SHAPE_SIZES of where it was laid, best first and apart."""
    photo, body = _turned(photo, body, _turn(start))
    ys, xs = np.nonzero(body > 127)
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    grey = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
    part = cv2.cvtColor(photo[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    part_mask = np.asarray((body[y0:y1, x0:x1] > 127) * 255, np.uint8)
    found: list[tuple[float, float, float, float]] = []
    for size in SHAPE_SIZES:
        scale = scale_of(start) * size
        width, height = max(8, round((x1 - x0) * scale)), max(8, round((y1 - y0) * scale))
        if height >= grey.shape[0] or width >= grey.shape[1]:
            continue
        template = cv2.resize(part, (width, height), interpolation=cv2.INTER_AREA)
        template_mask = cv2.resize(part_mask, (width, height), interpolation=cv2.INTER_AREA)
        if template.std() < 1:
            continue
        scores = cv2.matchTemplate(grey, template, cv2.TM_CCOEFF_NORMED, mask=template_mask)
        scores[~np.isfinite(scores)] = -1
        for _ in range(SHAPE_TRIES):
            _, score, _, at = cv2.minMaxLoc(scores)
            found.append((score, scale, at[0] + width / 2, at[1] + height / 2))
            cv2.rectangle(
                scores, (at[0] - width, at[1] - height), (at[0] + width, at[1] + height), -1, -1
            )
    found.sort(reverse=True)
    kept: list[tuple[float, float, float, float]] = []
    for each in found:
        apart = max(x1 - x0, y1 - y0) * each[1]
        if all(np.hypot(each[2] - k[2], each[3] - k[3]) > apart for k in kept):
            kept.append(each)
        if len(kept) == SHAPE_TRIES:
            break
    return [(scale, x, y) for _, scale, x, y in kept]


def _turned(photo: Pixels, body: Pixels, turn: float) -> tuple[Pixels, Pixels]:
    """The photo and its body turned `turn` degrees (as a matrix with that turn lays them in
    the frame) on a canvas big enough to hold them; as they are when not turned."""
    if abs(turn) < 0.5:
        return photo, body
    height, width = body.shape
    side = int(np.ceil(np.hypot(height, width)))
    # The frame's y axis points down, so a matrix's turn of +t degrees is OpenCV's -t.
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), -turn, 1.0)
    matrix[:, 2] += [(side - width) / 2, (side - height) / 2]
    size = (side, side)
    return (
        np.asarray(cv2.warpAffine(photo, matrix, size, flags=cv2.INTER_LINEAR), np.uint8),
        np.asarray(cv2.warpAffine(body, matrix, size, flags=cv2.INTER_NEAREST), np.uint8),
    )


def _outline_fit(
    outline: Floats,
    body: Pixels,
    scene: Pixels,
    scale: float,
    x: float,
    y: float,
    turn: float = 0.0,
) -> tuple[Floats, float]:
    """The outline's best shift, size and turn (within SHAPE_TURNS of `turn` degrees) on the
    drawing's edges around (x, y): the fit (photo to frame pixels) and the outline's mean
    distance to the edges in frame pixels (infinite when no try fitted in the cut)."""
    side = (_longest(body) - 1) * scale
    height, width = scene.shape[:2]
    x0, y0 = int(max(0, x - side)), int(max(0, y - side))
    x1, y1 = int(min(width, x + side)), int(min(height, y + side))
    best_off, best = float("inf"), floats([[scale, 0, x], [0, scale, y]])
    if x1 - x0 < 2 or y1 - y0 < 2:
        return best, best_off
    times = max(1.0, min(MOST_ENLARGE, SHAPE_DETAIL / max(side, 1.0)))
    cut = cv2.resize(scene[y0:y1, x0:x1], None, fx=times, fy=times, interpolation=cv2.INTER_CUBIC)
    grey = cv2.GaussianBlur(cv2.cvtColor(cut, cv2.COLOR_BGR2GRAY), (0, 0), 1.0)
    edges = cv2.Canny(grey, SHAPE_EDGE_LOW, SHAPE_EDGE_HIGH)
    distance = np.minimum(
        cv2.distanceTransform((edges == 0).astype(np.uint8), cv2.DIST_L2, 3), SHAPE_FARTHEST
    ).astype(np.float32)
    middle = outline.mean(axis=0)
    for size in SHAPE_NEAR_SIZES:
        for near_turn in SHAPE_TURNS:
            angle = np.deg2rad(turn + near_turn)
            turned = floats([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]) * (
                scale * size * times
            )
            moved = (outline - middle) @ turned.T
            corner = np.floor(moved.min(axis=0)).astype(int)
            spots = np.round(moved - corner).astype(int)
            rows, cols = spots[:, 1].max() + 1, spots[:, 0].max() + 1
            if rows >= distance.shape[0] or cols >= distance.shape[1]:
                continue
            template = np.zeros((rows, cols), np.float32)
            template[spots[:, 1], spots[:, 0]] = 1
            costs = cv2.matchTemplate(distance, template, cv2.TM_CCORR) / template.sum()
            off, _, at, _ = cv2.minMaxLoc(costs)
            off /= times
            if off < best_off:
                shift = -(middle @ turned.T) - corner + floats(at)
                in_cut = np.vstack([np.hstack([turned, shift[:, None]]), [0, 0, 1]])
                to_frame = floats([[1 / times, 0, x0], [0, 1 / times, y0], [0, 0, 1]])
                best_off, best = off, floats((to_frame @ in_cut)[:2])
    return best, best_off


def _copy_cover(photo: Pixels, body: Pixels, scene: Pixels, matrix: Floats) -> float:
    """The share of the real product's area, laid at `matrix`, that falls on pixels unlike
    the drawing around it and like one of the product's own colours (the model's copy)."""
    height, width = scene.shape[:2]
    real = _warped(body, matrix, (width, height))
    if not real.any():
        return 0.0
    ys, _ = np.nonzero(real)
    reach = max(3, (int(ys.max()) - int(ys.min())) // 4)
    ring = (cv2.dilate(real.astype(np.uint8), _disk(reach)) > 0) & ~real
    lab = _lab(scene)
    surroundings = np.median(lab[ring], axis=0)
    # Measured on the body less its outermost frame pixel: a copy drawn a pixel smaller leaves
    # that edge on the skin or cloth, a large share of a product only 20 to 40 px tall.
    core = cv2.erode(real.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    inside = lab[core if core.any() else real]
    unlike = np.linalg.norm(inside - surroundings, axis=1) > LEFTOVER_FROM_SURROUNDINGS
    near = _nearest(inside, _colours(photo, body, 6)) < LEFTOVER_PRODUCT_COLOUR
    return float((unlike & near).mean())


def _covering(
    photo: Pixels,
    body: Pixels,
    scene: Pixels,
    outline: Floats,
    good: list[tuple[Floats, float, float]],
    turn: float,
) -> Fit | str:
    """Of the outline fits that pass, the closest one that covers the whole copy; else the
    outline fitted again at the size and place of the copy it lay inside, when that passes;
    else why not. (At 10 to 20 px a real product fitted smaller inside the model's bigger copy
    also lies on the copy's edges and colour, so the copy would show round the real pixels.)"""
    ys, xs = np.nonzero(body > 127)
    body_w, body_h = float(xs.max() - xs.min() + 1), float(ys.max() - ys.min() + 1)
    worst = 0.0
    for matrix, off, _ in sorted(good, key=lambda t: t[1]):
        past, copy_box = copy_past(photo, body, scene, matrix)
        if past <= _allowed(body, matrix) or copy_box is None:
            return Fit(matrix, off, len(outline))
        worst = max(worst, past)
        left, top, right, bottom = copy_box
        scale = max((right - left) / body_w, (bottom - top) / body_h)
        again, again_off = _outline_fit(
            outline, body, scene, scale, (left + right) / 2, (top + bottom) / 2, turn
        )
        if again_off > SHAPE_MOST_OFF or _copy_cover(photo, body, scene, again) < SHAPE_LEAST_COVER:
            continue
        if copy_past(photo, body, scene, again)[0] <= _allowed(body, again):
            return Fit(again, again_off, len(outline))
    return (
        f"its outline fitted only inside a bigger copy ({worst:.0f} px of the copy past it), "
        "and no fit covered the whole copy"
    )


# --- Shared ---


def _warped(body: Pixels, matrix: Floats, size: tuple[int, int]) -> Mask:
    return np.asarray(cv2.warpAffine(body, matrix, size, flags=cv2.INTER_LINEAR) > 127)


def _lab(pixels: Pixels) -> Floats:
    return np.asarray(cv2.cvtColor(pixels, cv2.COLOR_BGR2LAB), np.float32)


def _disk(radius: int) -> Pixels:
    return np.asarray(cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1,) * 2), np.uint8)


def _colours(photo: Pixels, body: Pixels, count: int) -> Floats:
    """`count` k-means centres (Lab) of the photo's product colours, from about 20,000 pixels."""
    own = _lab(photo)[body > 127]
    sample = np.ascontiguousarray(own[:: max(1, len(own) // 20000)])
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
    _, _, centres = cv2.kmeans(
        sample, min(count, len(sample)), None, criteria, 2, cv2.KMEANS_PP_CENTERS
    )
    return floats(centres)


def _nearest(values: Floats, centres: Floats) -> Floats:
    return floats(np.min(np.linalg.norm(values[:, None, :] - centres[None, :, :], axis=2), axis=1))
