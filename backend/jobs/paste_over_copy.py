"""Seam S of the paste flow (spec #1640 part 4, the seam in part 2.11): the stand-in paste. The
picture model's copy of the product is covered with the surface around it and the real product
pasted over its place.

The core flow (`jobs.new_place`) calls `paste_over_copy` when seam A gave a reason (the copy
didn't line up at all), or when seam B can't bring the product to its true size by a smooth
resize (then `locate` answers the copy's known place with no call).

The copy fixes the place, the angle, the light and whatever leads out of the product (a chain,
a handle, a hand); the real pixels fix the product itself. Nothing here depends on the kind of
product: a thin strand leading out of the product sets the point where copy and real product
are joined, and with no strand that point is the product's centre.
"""

import logging
from dataclasses import dataclass

import cv2
import numpy as np
import numpy.typing as npt
import PIL.Image

from . import body_measure, product_cut_out
from .real_paste import Floats, Locate, MeasurePerson, Pixels, floats, pasted

logger = logging.getLogger(__name__)

Mask = npt.NDArray[np.bool_]

# The finder's box is grown by this share of its longer side on each side before the copy is
# cut out of the drawing, so a strand leading out of it is seen too.
AROUND = 0.6
# The copy found in the drawing lies at least this share inside the finder's box.
MOST_OUTSIDE = 0.6
# The copy is covered this share of its longest side past its outline (its rim, the light it
# throws and its shadow); a fade as wide again blends the cover into the surface.
COVER_GROW = 0.04
# The copy's own marks on the surface (its shadow, the light it throws) are looked for this
# share of its longest side around it; a mark differs from the surface's smooth colour by more
# than MARK_SPREAD times the surface's own spread, and at least MARK_LEAST levels.
MARK_REACH = 0.2
MARK_SPREAD = 2.5
MARK_LEAST = 5.0
# The surface whose grain is copied into the cover differs from the cover's own shading by at
# most this many levels on average (else it is another surface, like cloth beside skin).
SOURCE_MOST_OFF = 12.0
# The grain copied into the cover is what differs from the surface's colour within this many
# pixels; larger shading comes from the surface right round the cover.
DETAIL_SIZE = 6.0
# What the cut-out sees at this strength or more counts as the copy, its soft rim included.
COVER_SOFT = 24
# Parts the cut-out sees joined to the copy count as the copy within this share of its longest
# side of its body (thin links between parts, a soft rim), never anything further.
COVER_NEAR = 0.15
# The strand's own pixels are kept on top of the real product within this share of the
# product's longest side of the join (the strand passes over the product there).
STRAND_OVER = 0.03
# The real product is turned to the copy's angle only when the two differ by more than this
# (degrees); otherwise it stays as photographed.
LEAST_TILT = 10.0
# A soft contact shadow under the pasted product: moved right and down by these shares of its
# longest side, blurred by this share of it, this dark.
SHADOW_SHIFT = (0.012, 0.02)
SHADOW_BLUR = 1 / 60
SHADOW_DARK = 0.3
# A strand counts as split in two once its two runs are more than this many pixels apart.
RUN_GAP = 2
# A run of the strand belongs to the walk when its middle is within this share of the body's
# width of the walk's middle.
RUN_NEAR = 0.25

NO_FINDER = "no finder to box the model's copy"
FINDER_FAILED = "the finder failed ({error})"
NOT_SEEN = "the finder didn't see the model's copy"
NO_COPY = "no copy of the product was found inside the finder's box"
NOT_THE_COPY = (
    "the piece the cut-out found in the finder's box reaches far outside it, so it is not the "
    "copy alone"
)
BY_PERSON = "true size by the person in the picture"
BY_FRAME = "true size by the frame"
OWN_SIZE = "the copy's own size (true size unknown)"
SAID = (
    "the model's copy didn't line up with the photo, so it was covered and the real product "
    "pasted over it at {how}; the copy was {ratio:.2f} of that size"
)
TURNED = " and turned {tilt:.0f} degrees"


@dataclass(frozen=True)
class StandIn:
    """The real product pasted over the covered copy: the picture, photo pixels to frame pixels
    where it was pasted (`matrix`), the photo's pasted `solid` (body plus its own thin part,
    0/255), what was done in plain words (`loose`), whether it was pasted at a true size
    (`true_size`), and the cover map (0..1 a frame pixel, how much the cover replaced) for the
    relight (seam C)."""

    picture: Pixels
    matrix: Floats
    solid: Pixels
    loose: str
    true_size: bool
    covered: Floats | None


def paste_over_copy(
    *,
    photo_key: str,
    photo: Pixels,
    soft: Pixels,
    body: Pixels,
    scene: Pixels,
    drawing: str,
    why: str,
    locate: Locate | None,
    measure_person: MeasurePerson | None,
    mm: float | None,
    true_scale: float | None,
    by_person: bool,
) -> StandIn | str:
    """The real product of the photo at `photo_key` (`photo`, its cut-out's `soft` mask and its
    `body`) pasted over the copy in the drawing `scene` (stored at `drawing`), or why not.
    `why` says why the stand-in is asked; `locate` boxes the copy (by the copy finder, or at its
    known place); the size is by the person `measure_person` measures (with the product's
    longest side `mm`), else `true_scale` (photo to frame; set by a person when `by_person`),
    else the copy's own."""
    if locate is None:
        return NO_FINDER
    try:
        box = locate(drawing)
    except Exception as error:  # The drawing is kept, with the reason.
        logger.exception("The stand-in's copy finder failed (%s, after: %s)", photo_key, why)
        return FINDER_FAILED.format(error=type(error).__name__)
    if box is None:
        return NOT_SEEN
    longest_px = None
    if measure_person is not None and mm:
        measured = measure_person(drawing)
        if isinstance(measured, body_measure.BodyScale):
            longest_px = mm / 10 * measured.per_cm
    if longest_px is None and by_person and true_scale is not None:
        longest_px = true_scale * _longest(body)
    done = paste_over(
        photo,
        soft,
        body,
        scene,
        (box.left, box.top, box.right, box.bottom),
        true_longest_px=longest_px,
        true_scale=true_scale,
    )
    if isinstance(done, str):
        return done
    said = SAID.format(how=done.how, ratio=done.copy_px / done.real_px)
    if done.tilt:
        said += TURNED.format(tilt=done.tilt)
    return StandIn(
        picture=done.picture,
        matrix=done.matrix,
        solid=done.solid,
        loose=said,
        true_size=done.how != OWN_SIZE,
        covered=done.covered,
    )


@dataclass(frozen=True)
class Product:
    """A product's own parts in a picture: its solid body with the thin part that belongs to it
    (0/255), the point where a strand joins it (None when none does) and its centre."""

    solid: Pixels
    join: tuple[float, float] | None
    centre: tuple[float, float]

    def longest(self) -> int:
        return _longest(self.solid)

    def angle(self) -> float:
        """The direction of the product's long axis, degrees in (-90, 90]."""
        ys, xs = np.nonzero(self.solid > 127)
        points = np.stack([xs, ys], axis=1).astype(np.float64)
        points -= points.mean(axis=0)
        _, vectors = np.linalg.eigh(np.cov(points.T))
        x, y = vectors[:, -1]
        return _within_half_turn(float(np.degrees(np.arctan2(y, x))))


def own_parts(soft: Pixels, body: Pixels) -> Product:
    """The product in a cut-out: the rigid `body`, plus the single thin part that leaves it and
    belongs to it, up to where that part splits in two (from there on it is the strand that
    holds the product). The join is the far end of that part, else where the strand touches
    the body; None when no strand touches it."""
    solid = body > 127
    ys, xs = np.nonzero(solid)
    centre = (float(xs.mean()), float(ys.mean()))
    _, labels = cv2.connectedComponents((soft > 127).astype(np.uint8))
    touched = np.unique(labels[solid])
    strand = np.isin(labels, touched[touched > 0]) & ~solid
    touching = (cv2.dilate(solid.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0) & strand
    if not touching.any():
        return Product(body, None, centre)
    ty, tx = np.nonzero(touching)
    start = int(ty.min())
    middle = float(tx[ty <= start + 2].mean())
    step = -1 if start <= centre[1] else 1
    width = int(xs.max() - xs.min()) + 1
    kept = solid.copy()
    join = (middle, float(start))
    row = start
    while 0 <= row < soft.shape[0]:
        found = np.nonzero(strand[row])[0]
        if not len(found):
            break
        runs = np.split(found, np.nonzero(np.diff(found) > RUN_GAP)[0] + 1)
        near = [run for run in runs if abs(float(run.mean()) - middle) < width * RUN_NEAR]
        if len(near) != 1:
            break
        kept[row, near[0]] = True
        middle = float(near[0].mean())
        join = (middle, float(row))
        row += step
    return Product((kept * 255).astype(np.uint8), join, centre)


@dataclass(frozen=True)
class Pasted:
    """A stand-in paste: the picture, photo to frame `matrix`, the real `solid` pasted, the
    copy's and the pasted product's longest sides in frame pixels, the turn (degrees), the
    share of the copy not under the pasted product, how the size was set in words, and the
    cover map (0..1)."""

    picture: Pixels
    matrix: Floats
    solid: Pixels
    copy_px: int
    real_px: float
    tilt: float
    leftover: float
    how: str
    covered: Floats


def paste_over(
    photo: Pixels,
    soft: Pixels,
    body: Pixels,
    scene: Pixels,
    box: tuple[float, float, float, float],
    *,
    true_longest_px: float | None = None,
    true_scale: float | None = None,
) -> Pasted | str:
    """The real product of `photo` (its cut-out `soft`, rigid `body`) pasted over the model's
    copy inside `box` (left, top, right, bottom as shares of `scene`), the copy covered first.
    Size: `true_longest_px` (the product's longest side in frame pixels), else `true_scale`
    (photo to frame), else the copy's own size. Or why not."""
    height, width = scene.shape[:2]
    # A copy cut by the frame's edge has a box past it (a known place is not clipped).
    left, right = (min(max(share, 0.0), 1.0) * width for share in (box[0], box[2]))
    top, bottom = (min(max(share, 0.0), 1.0) * height for share in (box[1], box[3]))
    grow = max(right - left, bottom - top) * AROUND
    x0, y0 = int(max(0, left - grow)), int(max(0, top - grow))
    x1, y1 = int(min(width, right + grow)), int(min(height, bottom + grow))
    crop = PIL.Image.fromarray(np.ascontiguousarray(scene[y0:y1, x0:x1, ::-1]))
    copy_soft = product_cut_out.run(crop)
    if copy_soft.shape[:2] != (y1 - y0, x1 - x0):
        copy_soft = np.asarray(cv2.resize(copy_soft, (x1 - x0, y1 - y0)), np.uint8)
    copy_body = product_cut_out.rigid(copy_soft)
    inside = np.zeros(copy_body.shape, bool)
    inside[int(top - y0) : int(bottom - y0), int(left - x0) : int(right - x0)] = True
    count, labels = cv2.connectedComponents((copy_body > 127).astype(np.uint8))
    if count < 2:
        return NO_COPY
    best = max(range(1, count), key=lambda i: int(((labels == i) & inside).sum()))
    piece = labels == best
    if int((piece & inside).sum()) < MOST_OUTSIDE * int(piece.sum()):
        return NOT_THE_COPY
    copy = own_parts(copy_soft, (piece * 255).astype(np.uint8))
    real = own_parts(soft, body)
    # The two joins meet when both have a strand; otherwise the centres do.
    both = copy.join is not None and real.join is not None
    copy_at = np.asarray(copy.join if both and copy.join else copy.centre, np.float32) + (x0, y0)
    real_at = np.asarray(real.join if both and real.join else real.centre, np.float32)
    copy_px = copy.longest()
    if true_longest_px is not None:
        scale = true_longest_px / real.longest()
        how = BY_PERSON
    elif true_scale is not None:
        scale = true_scale
        how = BY_FRAME
    else:
        scale = copy_px / real.longest()
        how = OWN_SIZE
    tilt = _within_half_turn(copy.angle() - real.angle())
    tilt = tilt if abs(tilt) > LEAST_TILT else 0.0
    matrix = cv2.getRotationMatrix2D((0.0, 0.0), -tilt, scale).astype(np.float32)
    matrix[:, 2] = copy_at - matrix[:, :2] @ real_at
    real_px = real.longest() * scale
    copy_full = np.zeros((height, width), np.uint8)
    copy_full[y0:y1, x0:x1] = copy.solid
    # Nothing on the strand's side of the copy's join is covered: what leads out of the product
    # stays as drawn.
    cut = None
    if both and copy.join is not None:
        join_row = int(copy.join[1] + y0)
        cut = (join_row, join_row <= copy.centre[1] + y0)
    share, unclean = _cover_area(scene, copy_soft, copy_full, (x0, y0), copy_px, cut)
    lay = cv2.warpAffine(real.solid, matrix, (width, height), flags=cv2.INTER_LINEAR)
    placed = lay > 127
    leftover = float(((copy_full > 127) & ~placed).sum() / max(1, int(placed.sum())))
    covered = _filled(scene, share, unclean)
    # A soft contact shadow under the real product.
    alpha = lay.astype(np.float32) / 255
    shift = floats([[1, 0, SHADOW_SHIFT[0] * real_px], [0, 1, SHADOW_SHIFT[1] * real_px]])
    shadow = cv2.GaussianBlur(
        cv2.warpAffine(alpha, shift, (width, height)), (0, 0), max(1.5, SHADOW_BLUR * real_px)
    )
    shaded = np.clip(covered.astype(np.float32) * (1 - SHADOW_DARK * shadow[..., None]), 0, 255)
    # The light comes from the copy: where the real product reaches past the copy, the copy's
    # middle colour stands in, so the surface beside a small copy doesn't tint the product.
    light = scene.copy()
    on_copy = copy_full > 127
    if on_copy.any():
        light[placed & ~on_copy] = np.median(scene[on_copy], axis=0).astype(np.uint8)
    picture, _ = pasted(
        photo, real.solid, shaded.astype(np.uint8), matrix, whole=False, agree=False, light=light
    )
    if both:
        # The strand stays on top of the product right at the join.
        strand = np.zeros((height, width), bool)
        strand[y0:y1, x0:x1] = (copy_soft > 127) & ~(copy.solid > 127)
        near = np.zeros((height, width), np.uint8)
        radius = max(2, round(STRAND_OVER * real_px))
        cv2.circle(near, (int(copy_at[0]), int(copy_at[1])), radius, 1, -1)
        over = strand & (near > 0)
        picture[over] = scene[over]
    return Pasted(picture, matrix, real.solid, copy_px, real_px, tilt, leftover, how, share)


def _cover_area(
    scene: Pixels,
    copy_soft: Pixels,
    copy_full: Pixels,
    at: tuple[int, int],
    copy_px: int,
    cut: tuple[int, bool] | None,
) -> tuple[Floats, Mask]:
    """How much of each pixel the cover replaces (1 over the copy, fading to 0 at the cover's
    edge), and every pixel that is not plain surface (the copy, the strand, their rims). The
    copy is its body plus every part the cut-out sees joined to it near the body (thin links, a
    soft rim) and its marks on the surface beside it, grown past its outline. With `cut` (the
    join's row, and whether the strand is above it) nothing on the strand's side of the join is
    touched."""
    height, width = copy_full.shape
    x0, y0 = at
    seen = np.zeros((height, width), np.uint8)
    seen[y0 : y0 + copy_soft.shape[0], x0 : x0 + copy_soft.shape[1]] = copy_soft >= COVER_SOFT
    body = copy_full > 127
    _, labels = cv2.connectedComponents(seen)
    ids = np.unique(labels[body & (seen > 0)])
    near_px = max(3, round(COVER_NEAR * copy_px))
    near = cv2.dilate(body.astype(np.uint8), np.ones((2 * near_px + 1,) * 2, np.uint8)) > 0
    whole = (np.isin(labels, ids[ids > 0]) & near) | body
    whole |= _marks_beside(scene, whole, seen > 0, copy_px)
    reach = max(4, round(COVER_GROW * copy_px))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1,) * 2)
    solid_cover = cv2.dilate(whole.astype(np.uint8), kernel)
    # Full cover out to the reach, then a fade over as much again.
    grown = cv2.dilate(solid_cover, kernel)
    away = cv2.distanceTransform(1 - solid_cover, cv2.DIST_L2, 5)
    share = np.clip(1 - away / (reach + 1), 0, 1).astype(np.float32)
    share[grown == 0] = 0
    if cut is not None:
        # Beside the copy the cover fades in from the join over the fade's width, so no straight
        # seam shows along it; the strand's side of the join is not touched.
        row, strand_above = cut
        rows = np.arange(height, dtype=np.float32)[:, None]
        past = (rows - row) if strand_above else (row - rows)
        fade = np.clip((past + 1) / (reach + 1), 0, 1)
        share = np.where(whole, share, np.minimum(share, fade)).astype(np.float32)
        if strand_above:
            share[: max(0, row), :] = 0
        else:
            share[row + 1 :, :] = 0
    wide = max(reach, round(MARK_REACH * copy_px / 2))
    unclean = cv2.dilate(seen, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * wide + 1,) * 2))
    return share, (unclean > 0) | (grown > 0)


def _marks_beside(scene: Pixels, whole: Mask, seen: Mask, copy_px: int) -> Mask:
    """The copy's marks on the surface right beside it (the shadow it casts, the light it
    throws): what touches the copy and stands out from the surface's smooth colour by far more
    than the surface's own spread."""
    reach = max(4, round(MARK_REACH * copy_px))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1,) * 2)
    beside = cv2.dilate(whole.astype(np.uint8), kernel) > 0
    further = cv2.dilate(beside.astype(np.uint8), kernel) > 0
    picture = cv2.GaussianBlur(scene.astype(np.float32), (0, 0), 3.0)
    keep = (~(beside | seen)).astype(np.float32)
    sigma = max(4.0, 2.0 * reach)
    weight = cv2.GaussianBlur(keep, (0, 0), sigma)[..., None] + 1e-4
    broad = cv2.GaussianBlur(picture * keep[..., None], (0, 0), sigma) / weight
    off = np.linalg.norm(picture - broad, axis=2)
    surface = further & ~beside & ~seen
    if not surface.any():
        return np.zeros_like(whole)
    spread = float(np.median(off[surface])) * 1.4826
    marks = beside & ~whole & ~seen & (off > max(MARK_LEAST, MARK_SPREAD * spread))
    _, labels = cv2.connectedComponents(marks.astype(np.uint8))
    touching = cv2.dilate(whole.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    ids = np.unique(labels[touching & marks])
    return np.isin(labels, ids[ids > 0])


def _filled(scene: Pixels, share: Floats, unclean: Mask) -> Pixels:
    """The cover laid over the picture by `share`: the surface's broad shading from the plain
    surface around it (what is not plain surface left out), and its own detail (grain, pores,
    weave) copied from the nearest stretch of plain surface that looks most like the rim."""
    inside = share > 0
    ys, xs = np.nonzero(inside)
    if not len(ys):
        return scene.copy()
    left, right, top, bottom = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    span_x, span_y = right - left, bottom - top
    sigma = max(4.0, min(span_x, span_y) / 3)
    picture = scene.astype(np.float32)
    keep = (~unclean).astype(np.float32)
    weight = cv2.GaussianBlur(keep, (0, 0), sigma)[..., None] + 1e-4
    broad = cv2.GaussianBlur(picture * keep[..., None], (0, 0), sigma) / weight
    # The surface's own fine detail: what differs from its colour a few pixels round, so no
    # larger shading or mark from elsewhere comes along with it.
    near_weight = cv2.GaussianBlur(keep, (0, 0), DETAIL_SIZE)[..., None] + 1e-4
    near = cv2.GaussianBlur(picture * keep[..., None], (0, 0), DETAIL_SIZE) / near_weight
    detail = (picture - near) * keep[..., None]
    rim = (cv2.dilate(inside.astype(np.uint8), np.ones((15, 15), np.uint8)) > 0) & ~unclean
    rim_spread = float(np.abs(detail[rim]).mean()) if rim.any() else 0.0
    rim_peak = float(np.percentile(np.abs(detail[rim]), 99)) if rim.any() else 0.0
    height, width = inside.shape
    best: tuple[float, int, int] | None = None
    for fx in (0.0, 0.6, 1.15, 1.5, 2.0, 2.6):
        for fy in (0.0, -0.5, 0.5, -1.0, 1.0, -1.5, 1.5):
            for side in (-1, 1):
                dx, dy = round(side * fx * span_x), round(fy * span_y)
                if left + dx < 0 or right + dx > width or top + dy < 0 or bottom + dy > height:
                    continue
                if unclean[ys + dy, xs + dx].any():
                    continue
                part = np.abs(detail[ys + dy, xs + dx])
                peak = float(np.percentile(part, 99))
                colour = float(np.abs(broad[ys + dy, xs + dx] - broad[ys, xs]).mean())
                if peak > 1.5 * rim_peak + 2 or colour > SOURCE_MOST_OFF:
                    # An edge or a mark lies there (a seam, a mole, another thing), or another
                    # surface (cloth beside skin).
                    continue
                score = (
                    abs(float(part.mean()) - rim_spread)
                    + 0.25 * max(0.0, peak - rim_peak)
                    + 0.1 * colour
                    + 0.01 * (abs(dx) + abs(dy)) / max(span_x, span_y)
                )
                if best is None or score < best[0]:
                    best = (score, dx, dy)
    cover = broad.copy()
    if best is not None:
        _, dx, dy = best
        cover[ys, xs] += detail[ys + dy, xs + dx]
    else:
        spread = float(detail[rim].std()) if rim.any() else 0.0
        cover[ys, xs] += np.random.default_rng(0).normal(0, spread, (len(ys), 1))
    blend = share[..., None]
    out = cover * blend + picture * (1 - blend)
    return np.clip(out, 0, 255).astype(np.uint8)


def _longest(mask: Pixels) -> int:
    """The longer side of the mask's box, in pixels."""
    ys, xs = np.nonzero(mask > 127)
    return max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1


def _within_half_turn(degrees: float) -> float:
    """`degrees` as the same direction of a line, in (-90, 90]."""
    folded = (degrees + 90) % 180 - 90
    return 90.0 if folded == -90 else folded
