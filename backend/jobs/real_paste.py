"""The tight paste of a shop photo's real product pixels over the picture model's copy, and what
the paste steps share (spec #1640 part 2.8).

The core flow (`jobs.new_place`) and its seams (`paste_not_lined_up`, `paste_over_copy`,
`paste_size`, `paste_relight`) all speak in these terms: a **fit** lays photo pixels in the
frame by a 2 x 3 matrix (shift, turn, one scale); the photo's product **body** is a 0/255 mask
of the photo (`jobs.product_cut_out.rigid`); pictures are BGR pixel arrays.
"""

from collections.abc import Callable
from dataclasses import dataclass

import cv2
import numpy as np
import numpy.typing as npt
import PIL.Image

from . import body_measure, product_cut_out
from .assembly import FRAME_HEIGHT, FRAME_WIDTH
from .product_look import Box

Pixels = npt.NDArray[np.uint8]
Floats = npt.NDArray[np.float32]

# Boxes the picture model's copy of the product in a drawing (by the drawing's key), as shares
# of the drawing; None when it isn't there. May raise: the caller says why.
Locate = Callable[[str], Box | None]
# Measures the person who wears or holds the product in a frame-sized picture (by its key):
# their scale, why they give none, or None when no person does (`body_measure.person_scale`).
MeasurePerson = Callable[[str], body_measure.BodyScale | str | None]
# Pastes the real product again over a picture at a matrix: the pasted picture, or None when
# that can't be done (a loose paste whose leftover can't be covered).
PasteAgain = Callable[[Pixels, Floats], Pixels | None]

# The room's light is carried onto the pasted pixels over this share of the frame's width.
LIGHT_SPREAD = 0.04
LIGHT_STRENGTH = 0.85
# Where the lit pixels and the drawing differ by more than this (Lab units) on average over this
# many pixels, the drawing stays: that is the photo's leftover shadow, not product.
AGREE_SPREAD = 6.0
MOST_UNLIKE = 30.0
# A product laid smaller than this share of its photo is first shrunk with averaging.
PRE_SHRINK = 0.7
# The cut-out's outermost photo pixels blend the product with what was behind it in the photo
# (skin in a worn photo, cloth or a hand): pasted, that shows as a thin dark or pink outline. In
# a band this many photo pixels inside the cut-out's edge, a pixel nearer in colour to what lies
# just outside the cut-out than to the product's own colours takes the nearest clean product
# pixel's colour, and so does every pixel outside it within EDGE_REACH: the soft edge, the
# Lanczos warp and the shrink before a small paste all sample past the edge.
EDGE_BAND = 4
EDGE_REACH = 10
# The softest edge a pasted product gets, in frame pixels (blur sigma), however small it is laid.
EDGE_SOFT_LEAST = 0.5
# The model's copy is looked for this far around the real body, as a share of its longer side.
SLIVER_REACH = 0.08


@dataclass(frozen=True)
class Fit:
    """Photo pixels to frame pixels (a 2x3 matrix), the median distance in frame pixels between
    where it sends each matched photo point and where that point was found in the drawing, and
    how many matches the fit rests on."""

    matrix: Floats
    error: float
    points: int


def floats(values: object) -> Floats:
    return np.asarray(values, np.float32)


def bgr(picture: PIL.Image.Image) -> Pixels:
    return np.ascontiguousarray(np.asarray(picture.convert("RGB"), np.uint8)[:, :, ::-1])


def as_picture(pixels: Pixels) -> PIL.Image.Image:
    """BGR pixels as a picture to save."""
    return PIL.Image.fromarray(np.ascontiguousarray(pixels[:, :, ::-1]))


def at(matrix: Floats, point: Floats) -> Floats:
    return np.asarray(matrix[:, :2] @ point + matrix[:, 2], np.float32)


def scale_of(matrix: Floats) -> float:
    """The matrix's one scale."""
    return float(np.hypot(matrix[0, 0], matrix[1, 0]))


def rows(matrix: Floats) -> tuple[tuple[float, ...], ...]:
    """The matrix as it is recorded."""
    return tuple(tuple(float(v) for v in row) for row in matrix)


def box_in_frame(body: Pixels, matrix: Floats) -> tuple[int, int, int, int]:
    """The product body's box (left, top, right, bottom) in the frame at `matrix`: the box of
    its four box corners sent through the matrix, rounded."""
    ys, xs = np.nonzero(body)
    corners = floats(
        [
            [xs.min(), ys.min()],
            [xs.max() + 1, ys.min()],
            [xs.min(), ys.max() + 1],
            [xs.max() + 1, ys.max() + 1],
        ]
    )
    placed = corners @ matrix[:, :2].T + matrix[:, 2]
    left, top = placed.min(axis=0)
    right, bottom = placed.max(axis=0)
    return round(float(left)), round(float(top)), round(float(right)), round(float(bottom))


def known_box(body: Pixels, matrix: Floats) -> Locate:
    """A finder that answers where the body lies at `matrix`, as shares of the frame, with no
    call: the copy's place is already known."""
    left, top, right, bottom = box_in_frame(body, matrix)
    box = Box(
        left=left / FRAME_WIDTH,
        top=top / FRAME_HEIGHT,
        right=right / FRAME_WIDTH,
        bottom=bottom / FRAME_HEIGHT,
    )
    return lambda _key: box


def pasted(
    photo: Pixels,
    mask: Pixels,
    scene: Pixels,
    matrix: Floats,
    *,
    whole: bool = False,
    agree: bool = True,
    light: Pixels | None = None,
) -> tuple[Pixels, float]:
    """The photo's product pixels (`mask`) laid over the drawing at `matrix`, shifted toward the
    drawing's light underneath (read from `light` when given); with the share of the product
    where the drawing was kept because it differed widely (`agree`; with False the real shape
    wins everywhere). `whole`: slivers of the model's copy left beside the real body are filled
    from around them."""
    height, width = scene.shape[:2]
    scale = scale_of(matrix)
    photo = clean_edge(photo, mask)
    # The edge is pulled in a pixel, then softened.
    inner = cv2.erode(mask, np.ones((3, 3), np.uint8))
    if scale < PRE_SHRINK:
        # The warp samples without averaging, so a product laid much smaller is first shrunk
        # with averaging (photo and mask), and only then moved: no jagged outline or grain.
        photo = np.asarray(
            cv2.resize(photo, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), np.uint8
        )
        inner = np.asarray(
            cv2.resize(inner, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), np.uint8
        )
        matrix = floats(np.hstack([matrix[:, :2] / scale, matrix[:, 2:]]))
    warped = cv2.warpAffine(photo, matrix, (width, height), flags=cv2.INTER_LANCZOS4)
    warped_mask = cv2.warpAffine(inner, matrix, (width, height), flags=cv2.INTER_LINEAR)
    # The soft edge is one photo pixel wide at most: a product shrunk from its photo is already
    # smoothed by the shrink, and a wider fade would spread its edge colour out as a pale glow.
    soft = max(EDGE_SOFT_LEAST, min(1.0, scale))
    alpha = (cv2.GaussianBlur(warped_mask, (0, 0), soft).astype(np.float32) / 255.0)[..., None]

    def low(values: Floats, spread: float) -> Floats:
        blurred = np.asarray(cv2.GaussianBlur(values, (0, 0), spread), np.float32)
        return blurred if blurred.ndim == 3 else blurred[..., None]

    spread = max(10.0, FRAME_WIDTH * LIGHT_SPREAD)
    weight = low(alpha, spread) + 1e-3
    scene_lab = cv2.cvtColor(scene if light is None else light, cv2.COLOR_BGR2LAB).astype(
        np.float32
    )
    photo_lab = cv2.cvtColor(warped, cv2.COLOR_BGR2LAB).astype(np.float32)
    shift = (low(scene_lab * alpha, spread) - low(photo_lab * alpha, spread)) / weight
    lit_lab = np.clip(photo_lab + LIGHT_STRENGTH * shift, 0, 255)
    lit = cv2.cvtColor(lit_lab.astype(np.uint8), cv2.COLOR_LAB2BGR).astype(np.float32)
    unlike = cv2.GaussianBlur(np.abs(lit_lab - scene_lab).mean(axis=2), (0, 0), AGREE_SPREAD)
    agreed = cv2.morphologyEx(
        (unlike < MOST_UNLIKE).astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8)
    )
    if not agree:
        agreed = np.full_like(agreed, 255)
    kept = (cv2.GaussianBlur(agreed, (0, 0), 2.0).astype(np.float32) / 255.0)[..., None]
    product = alpha[..., 0] > 0.5
    drawn_share = float((kept[..., 0][product] < 0.5).mean()) if product.any() else 0.0
    alpha = alpha * kept
    out = lit * alpha + scene.astype(np.float32) * (1 - alpha)
    picture = np.asarray(np.clip(out, 0, 255), np.uint8)
    if whole:
        picture = cover_slivers(picture, scene, np.asarray(warped_mask, np.uint8))
    return picture, drawn_share


def clean_edge(photo: Pixels, mask: Pixels) -> Pixels:
    """`photo` with the colour of what was behind the product taken out of its edge band and
    of the pixels just outside it."""
    product = (mask > 127).astype(np.uint8)
    cross = np.ones((2 * EDGE_BAND + 1,) * 2, np.uint8)
    core = cv2.erode(product, cross) > 0
    outside = (cv2.dilate(product, cross) > 0) & (product == 0)
    if not core.any() or not outside.any():
        return photo
    lab = cv2.cvtColor(photo, cv2.COLOR_BGR2LAB).astype(np.float32)
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)

    def colours(where: npt.NDArray[np.bool_], count: int) -> Floats:
        sample = np.ascontiguousarray(lab[where][:: max(1, int(where.sum()) // 20000)])
        count = min(count, len(sample))
        _, _, centres = cv2.kmeans(sample, count, None, criteria, 2, cv2.KMEANS_PP_CENTERS)
        return floats(centres)

    def nearest(values: Floats, centres: Floats) -> Floats:
        return floats(np.min(np.linalg.norm(values[:, None, :] - centres[None], axis=2), axis=1))

    band = (product > 0) & ~core
    values = lab[band]
    behind = nearest(values, colours(outside, 4)) < nearest(values, colours(core, 6))
    dirty = np.zeros(band.shape, bool)
    dirty[band] = behind
    # Past the edge too, as far as the warp and the soft edge can sample the photo.
    reach = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * EDGE_REACH + 1,) * 2)
    dirty |= (cv2.dilate(product, reach) > 0) & (product == 0)
    _, labels = cv2.distanceTransformWithLabels(
        np.asarray(~core, np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL
    )
    ys, xs = np.nonzero(core)
    # Each core pixel has its own label, in scan order, numbered from 1.
    order = np.zeros(int(labels.max()) + 1, np.int64)
    order[labels[ys, xs]] = np.arange(len(ys))
    taken = order[labels[dirty]]
    cleaned = photo.copy()
    cleaned[dirty] = photo[ys[taken], xs[taken]]
    return cleaned


def cover_slivers(picture: Pixels, scene: Pixels, real: Pixels) -> Pixels:
    """Where the model's copy of the product sticks out past the pasted real body (`real`, in
    the frame), that thin ring is filled from the picture around it, so no double edge is left.
    The copy is found by the cut-out model on the drawing; a part of it that runs on out of
    reach (a chain, a cord) is no sliver. When the cut-out model fails, `picture` as it is."""
    body = real > 127
    if not body.any():
        return picture
    ys, xs = np.nonzero(body)
    side = max(int(xs.max() - xs.min()), int(ys.max() - ys.min())) + 1
    reach = max(3, round(side * SLIVER_REACH))
    height, width = scene.shape[:2]
    x0, x1 = max(0, int(xs.min()) - 2 * reach), min(width, int(xs.max()) + 2 * reach)
    y0, y1 = max(0, int(ys.min()) - 2 * reach), min(height, int(ys.max()) + 2 * reach)
    try:
        copy = np.zeros(body.shape, bool)
        copy[y0:y1, x0:x1] = (
            product_cut_out.run(as_picture(scene[y0:y1, x0:x1])) > product_cut_out.SOLID
        )
    except Exception:  # A cut-out that fails leaves the paste as it is.
        return picture
    near = cv2.dilate(body.astype(np.uint8), np.ones((2 * reach + 1,) * 2, np.uint8)) > 0
    kept_real = cv2.dilate(body.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    outside = copy & ~near
    parts = (copy & ~kept_real).astype(np.uint8)
    _, labels = cv2.connectedComponents(parts)
    running = np.unique(labels[cv2.dilate(outside.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0])
    slivers = ((labels > 0) & ~np.isin(labels, running) & near).astype(np.uint8)
    if not slivers.any():
        return picture
    grown = np.asarray(cv2.dilate(slivers, np.ones((3, 3), np.uint8)), np.uint8)
    slivers = grown & (~body).astype(np.uint8)
    return np.asarray(cv2.inpaint(picture, slivers * 255, 5, cv2.INPAINT_TELEA), np.uint8)
