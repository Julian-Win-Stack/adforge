"""Prototype (real product in scene, stand-in): when the picture model's copy of a product
doesn't line up with the shop's photo, the copy is treated as a stand-in. It is covered with
the surface around it and the real product is pasted over it, at the product's true size when
that is known, else at the copy's own size.

The copy fixes the place, angle, light and anything leading out of the product (a strand, a
handle, a hand); the real pixels fix the product itself. Nothing here depends on the kind of
product: a thin strand leading out of the product sets the point where the two are joined, and
with no strand that point is the product's centre.
"""

from dataclasses import dataclass

import cv2
import numpy as np
import numpy.typing as npt
import PIL.Image

from . import product_cut_out
from .assembly import FRAME_HEIGHT, FRAME_WIDTH

Pixels = npt.NDArray[np.uint8]
Floats = npt.NDArray[np.float32]

# The finder's box is grown to this share of its size on each side before the copy is cut out of
# the drawing, so a strand leading out of it is seen too.
AROUND = 0.6
# The copy is covered this share of its longest side past its soft outline (its rim, the light
# it throws and its shadow); the outer half of that fades into the surface.
COVER_GROW = 0.04
# The copy's own marks on the surface (its shadow, the light it throws) are looked for this share
# of its longest side around it; a mark differs from the surface's smooth colour by more than
# MARK_SPREAD times the surface's own spread, and at least MARK_LEAST levels.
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
# A strand's own pixels are kept on top of the real product within this share of the product's
# height of the join (the strand passes over the product there).
STRAND_OVER = 0.03
# The copy is turned to its own angle only when the two differ by more than this (degrees);
# otherwise the real product stays as photographed.
LEAST_TILT = 10.0
# A soft contact shadow under the pasted product: moved down and across by this share of its
# height, blurred by this share, this dark.
SHADOW_SHIFT = (0.012, 0.02)
SHADOW_BLUR = 1 / 60
SHADOW_DARK = 0.3
# A strand counts as split into two once its two runs are this many pixels apart.
RUN_GAP = 2
# The copy found in the drawing lies at least this share inside the finder's box.
MOST_OUTSIDE = 0.6
# The last covered picture, for a bench sheet.
LAST_COVERED: Pixels | None = None
# How much of each pixel the last cover replaced, for a bench sheet.
LAST_HOLE: Pixels | None = None


@dataclass(frozen=True)
class Product:
    """A product's own parts in a picture: its solid body with the thin parts that belong to it
    (0 or 255), the point where a strand joins it (None when none does) and its centre."""

    solid: Pixels
    join: tuple[float, float] | None
    centre: tuple[float, float]

    @property
    def anchor(self) -> tuple[float, float]:
        return self.join or self.centre

    def longest(self) -> int:
        ys, xs = np.nonzero(self.solid > 127)
        return max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1

    def angle(self) -> float:
        """The direction of the product's long axis, degrees in (-90, 90]."""
        ys, xs = np.nonzero(self.solid > 127)
        points = np.stack([xs, ys], axis=1).astype(np.float32)
        points -= points.mean(axis=0)
        _, vectors = np.linalg.eigh(np.cov(points.T))
        x, y = vectors[:, -1]
        degrees = float(np.degrees(np.arctan2(y, x)))
        return degrees - 180 if degrees > 90 else degrees + 180 if degrees <= -90 else degrees


def own_parts(soft: Pixels, body: Pixels) -> Product:
    """The product in a cut-out: the rigid `body`, plus the single thin part that leaves it and
    belongs to it, up to where that thin part splits in two (from there on it is the strand
    that holds the product). The join is the top of that part, else of the body where a strand
    touches it."""
    solid = body > 127
    ys, xs = np.nonzero(solid)
    centre = (float(xs.mean()), float(ys.mean()))
    count, labels = cv2.connectedComponents((soft > 127).astype(np.uint8))
    joined = labels == labels[ys[0], xs[0]]
    strand = joined & ~solid
    if not strand.any():
        return Product(body, None, centre)
    # The strand leaves the body where it touches it; walk away from the body along the strand,
    # keeping its single run until it splits.
    touching = cv2.dilate(solid.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool) & strand
    if not touching.any():
        return Product(body, None, centre)
    ty, tx = np.nonzero(touching)
    start_y = int(ty.min())
    middle = float(tx[ty <= start_y + 2].mean())
    step = -1 if start_y <= centre[1] else 1
    kept = solid.copy()
    join: tuple[float, float] = (middle, float(start_y))
    width = int(xs.max() - xs.min()) + 1
    y = start_y
    while 0 <= y < soft.shape[0]:
        row = np.nonzero(strand[y])[0]
        if len(row) == 0:
            break
        runs = np.split(row, np.nonzero(np.diff(row) > RUN_GAP)[0] + 1)
        near = [run for run in runs if abs(float(run.mean()) - middle) < width * 0.25]
        if len(near) != 1:
            break
        kept[y, near[0]] = True
        middle = float(near[0].mean())
        join = (middle, float(y))
        y += step
    return Product((kept * 255).astype(np.uint8), join, centre)


@dataclass(frozen=True)
class Pasted:
    pixels: Pixels
    matrix: Floats
    solid: Pixels
    copy_px: int
    real_px: float
    tilt: float
    leftover: float
    how: str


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
    copy inside `box` (shares of `scene`), the copy covered first. Size: `true_longest_px` (the
    product's longest side in frame pixels, from a person in the picture), else `true_scale`
    (photo-to-frame), else the copy's own size. Or why not."""
    height, width = scene.shape[:2]
    left, top, right, bottom = box[0] * width, box[1] * height, box[2] * width, box[3] * height
    grow = max(right - left, bottom - top) * AROUND
    x0, y0 = int(max(0, left - grow)), int(max(0, top - grow))
    x1, y1 = int(min(width, right + grow)), int(min(height, bottom + grow))
    crop = PIL.Image.fromarray(np.ascontiguousarray(scene[y0:y1, x0:x1, ::-1]))
    copy_soft = product_cut_out.run(crop)
    if copy_soft.shape[:2] != (y1 - y0, x1 - x0):
        copy_soft = cv2.resize(copy_soft, (x1 - x0, y1 - y0))
    copy_body = product_cut_out.rigid(copy_soft)
    inside = np.zeros(copy_body.shape, bool)
    inside[int(top - y0) : int(bottom - y0), int(left - x0) : int(right - x0)] = True
    count, labels = cv2.connectedComponents((copy_body > 127).astype(np.uint8))
    if count < 2:
        return "no copy of the product was found inside the finder's box"
    best = max(range(1, count), key=lambda i: int(((labels == i) & inside).sum()))
    piece = labels == best
    if int((piece & inside).sum()) < MOST_OUTSIDE * int(piece.sum()):
        return (
            "the piece the cut-out found in the finder's box reaches far outside it, so it is "
            "not the copy alone"
        )
    copy_body = ((labels == best) * 255).astype(np.uint8)
    copy = own_parts(copy_soft, copy_body)
    real = own_parts(soft, body)
    # The two join points meet when both have a strand; otherwise the centres do.
    both = copy.join is not None and real.join is not None
    copy_at = np.array(copy.anchor if both else copy.centre, np.float32) + (x0, y0)
    real_at = np.array(real.anchor if both else real.centre, np.float32)
    copy_px = copy.longest()
    if true_longest_px is not None:
        scale = true_longest_px / real.longest()
        how = "true size by the person in the picture"
    elif true_scale is not None:
        scale = true_scale
        how = "true size by the frame"
    else:
        scale = copy_px / real.longest()
        how = "the copy's own size (true size unknown)"
    tilt = copy.angle() - real.angle()
    tilt = (tilt + 90) % 180 - 90
    tilt = tilt if abs(tilt) > LEAST_TILT else 0.0
    matrix = cv2.getRotationMatrix2D((0.0, 0.0), -tilt, scale).astype(np.float32)
    matrix[:, 2] = copy_at - matrix[:, :2] @ real_at
    real_px = real.longest() * scale
    # Cover the copy (and its soft edge) with the surface round it, never on the strand's side
    # of the join, so what leads out of the product stays as drawn.
    copy_full = np.zeros((height, width), np.uint8)
    copy_full[y0:y1, x0:x1] = copy.solid
    cut = None
    if both:
        assert copy.join is not None
        join_y = int(copy.join[1] + y0)
        cut = (join_y, join_y <= copy.centre[1] + y0)
    hole, unclean = _cover_area(scene, copy_soft, copy_full, (x0, y0), copy_px, cut)
    placed = cv2.warpAffine(real.solid, matrix, (width, height), flags=cv2.INTER_LINEAR) > 127
    leftover = float(((copy_full > 127) & ~placed).sum() / max(1, placed.sum()))
    covered = _filled(scene, hole, unclean)
    global LAST_COVERED, LAST_HOLE
    LAST_COVERED = covered
    LAST_HOLE = (hole * 255).astype(np.uint8)
    # A soft contact shadow under the real product.
    alpha = (
        cv2.warpAffine(real.solid, matrix, (width, height), flags=cv2.INTER_LINEAR).astype(
            np.float32
        )
        / 255
    )
    shift = np.float32([[1, 0, SHADOW_SHIFT[0] * real_px], [0, 1, SHADOW_SHIFT[1] * real_px]])
    shadow = cv2.GaussianBlur(
        cv2.warpAffine(alpha, shift, (width, height)), (0, 0), max(1.5, SHADOW_BLUR * real_px)
    )
    shaded = (covered.astype(np.float32) * (1 - SHADOW_DARK * shadow[..., None])).clip(0, 255)
    from .new_place import _pasted

    # The light comes from the copy: where the real product reaches past the copy, the copy's
    # own middle colour stands in, so the surface round it doesn't tint the product.
    light = scene.copy()
    on_copy = copy_full > 127
    past = placed & ~on_copy
    if on_copy.any():
        light[past] = np.median(scene[on_copy], axis=0).astype(np.uint8)
    pasted, _ = _pasted(
        photo, real.solid, shaded.astype(np.uint8), matrix, whole=False, agree=False, light=light
    )
    if both:
        # The strand stays on top of the product right at the join.
        copy_strand = np.zeros((height, width), bool)
        copy_strand[y0:y1, x0:x1] = (copy_soft > 127) & ~(copy.solid > 127)
        near = np.zeros((height, width), np.uint8)
        radius = max(2, round(STRAND_OVER * real_px))
        cv2.circle(near, (int(copy_at[0]), int(copy_at[1])), radius, 1, -1)
        over = copy_strand & (near > 0)
        pasted[over] = scene[over]
    return Pasted(pasted, matrix, real.solid, copy_px, real_px, tilt, leftover, how)


def _cover_area(
    scene: Pixels,
    copy_soft: Pixels,
    copy_full: Pixels,
    at: tuple[int, int],
    copy_px: int,
    cut: tuple[int, bool] | None,
) -> tuple[Floats, npt.NDArray[np.bool_]]:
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
    count, labels = cv2.connectedComponents(seen)
    ids = np.unique(labels[body & (seen > 0)])
    near_px = max(3, round(COVER_NEAR * copy_px))
    near = cv2.dilate(body.astype(np.uint8), np.ones((2 * near_px + 1,) * 2, np.uint8)) > 0
    whole = (np.isin(labels, ids[ids > 0]) & near) | body
    whole |= _marks_beside(scene, whole, seen > 0, copy_px)
    reach = max(4, round(COVER_GROW * copy_px))
    round_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1,) * 2)
    solid_cover = cv2.dilate(whole.astype(np.uint8), round_kernel)
    # Full cover out to the reach, then a fade over as much again.
    grown = cv2.dilate(solid_cover, round_kernel)
    away_from = cv2.distanceTransform(1 - solid_cover, cv2.DIST_L2, 5)
    share = np.clip(1 - away_from / (reach + 1), 0, 1).astype(np.float32)
    share[grown == 0] = 0
    if cut is not None:
        # Nothing on the strand's side of the join is touched; beside the copy the cover fades
        # in from the join over the fade's width, so no straight seam shows along it.
        row, strand_above = cut
        rows = np.arange(height, dtype=np.float32)[:, None]
        away = (rows - row) if strand_above else (row - rows)
        fade = np.clip((away + 1) / (reach + 1), 0, 1)
        share = np.where(whole, share, np.minimum(share, fade))
        if strand_above:
            share[:row, :] = 0
        else:
            share[row + 1 :, :] = 0
    wide = max(reach, round(MARK_REACH * copy_px / 2))
    unclean = cv2.dilate(seen, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * wide + 1,) * 2))
    return share, (unclean > 0) | (grown > 0)


def _marks_beside(
    scene: Pixels, whole: npt.NDArray[np.bool_], seen: npt.NDArray[np.bool_], copy_px: int
) -> npt.NDArray[np.bool_]:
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
    count, labels = cv2.connectedComponents(marks.astype(np.uint8))
    touching = cv2.dilate(whole.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    ids = np.unique(labels[touching & marks])
    return np.isin(labels, ids[ids > 0])


def _filled(scene: Pixels, share: Floats, unclean: npt.NDArray[np.bool_]) -> Pixels:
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
    # The surface's own fine detail (grain, pores, weave): what differs from its colour a few
    # pixels round, so no larger shading or mark from elsewhere comes along with it.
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
                if not (0 <= left + dx and right + dx <= width and 0 <= top + dy):
                    continue
                if bottom + dy > height:
                    continue
                source = np.zeros_like(inside)
                source[ys + dy, xs + dx] = True
                if (source & unclean).any():
                    continue
                part = np.abs(detail[ys + dy, xs + dx])
                peak = float(np.percentile(part, 99))
                colour = float(np.abs(broad[ys + dy, xs + dx] - broad[ys, xs]).mean())
                if peak > 1.5 * rim_peak + 2 or colour > SOURCE_MOST_OFF:
                    # An edge or a mark (a seam, a mole, another thing) lies there, or another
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


def frame_size(scene: Pixels) -> bool:
    return scene.shape[:2] == (FRAME_HEIGHT, FRAME_WIDTH)
