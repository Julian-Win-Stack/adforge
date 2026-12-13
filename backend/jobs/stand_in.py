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
# The copy is covered this share of its height past its own edge (its soft edge and shadow).
COVER_GROW = 0.02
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
    reach = max(3, round(COVER_GROW * copy_px))
    hole = cv2.dilate(copy_full, np.ones((2 * reach + 1,) * 2, np.uint8))
    if both:
        assert copy.join is not None
        strand_side = copy.join[1] + y0
        if strand_side <= copy.centre[1] + y0:
            hole[: int(strand_side), :] = 0
        else:
            hole[int(strand_side) + 1 :, :] = 0
    placed = cv2.warpAffine(real.solid, matrix, (width, height), flags=cv2.INTER_LINEAR) > 127
    leftover = float(((copy_full > 127) & ~placed).sum() / max(1, placed.sum()))
    covered = _filled(scene, hole)
    global LAST_COVERED
    LAST_COVERED = covered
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


def _filled(scene: Pixels, hole: Pixels) -> Pixels:
    """The hole filled from the surface round it: its broad shading from the surface's own
    smooth colour (hole left out), its fine grain from the surface beside the hole, on the
    side whose surface is most like the hole's edge."""
    inside = hole > 0
    ys, xs = np.nonzero(inside)
    span = int(xs.max() - xs.min()) + 1
    sigma = max(4.0, span / 3)
    keep = (~inside).astype(np.float32)
    picture = scene.astype(np.float32)
    weight = cv2.GaussianBlur(keep, (0, 0), sigma)[..., None] + 1e-4
    broad = cv2.GaussianBlur(picture * keep[..., None], (0, 0), sigma) / weight
    fine_all = picture - cv2.GaussianBlur(picture, (0, 0), 2)
    best: tuple[float, npt.NDArray[np.float32]] | None = None
    for dx in (-1.3 * span, 1.3 * span, -2.0 * span, 2.0 * span):
        shift = np.float32([[1, 0, dx], [0, 1, 0]])
        moved_hole = cv2.warpAffine(hole, shift, hole.shape[::-1], borderValue=255) > 0
        source = cv2.warpAffine(fine_all, shift, hole.shape[::-1], borderMode=cv2.BORDER_REFLECT)
        overlap = float((moved_hole & inside).sum())
        spread = float(np.abs(source[inside]).mean())
        score = overlap * 1000 + abs(spread - float(np.abs(fine_all[~inside & (cv2.dilate(hole, np.ones((15, 15), np.uint8)) > 0)]).mean()))
        if best is None or score < best[0]:
            best = (score, source)
    assert best is not None
    filled = broad + best[1]
    soft = cv2.GaussianBlur(inside.astype(np.float32), (0, 0), 1.5)[..., None]
    soft = np.maximum(soft, inside[..., None].astype(np.float32))
    out = filled * soft + picture * (1 - soft)
    return np.clip(out, 0, 255).astype(np.uint8)


def _with_grain(covered: Pixels, scene: Pixels, hole: Pixels) -> Pixels:
    """The covered patch given the fine grain of the surface around it."""
    ring = cv2.dilate(hole, np.ones((15, 15), np.uint8)).astype(bool) & ~hole.astype(bool)
    if not ring.any():
        return covered
    fine = scene.astype(np.float32) - cv2.GaussianBlur(scene, (0, 0), 2).astype(np.float32)
    spread = float(fine[ring].std())
    noise = np.random.default_rng(0).normal(0, spread, covered.shape[:2])[..., None]
    out = covered.astype(np.float32) + noise * (hole[..., None] > 0)
    return np.clip(out, 0, 255).astype(np.uint8)


def frame_size(scene: Pixels) -> bool:
    return scene.shape[:2] == (FRAME_HEIGHT, FRAME_WIDTH)
