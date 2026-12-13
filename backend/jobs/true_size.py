"""True size by a smooth resize: the picture is scaled around the product (spec #1640 part 5).

The picture model draws a product bigger or smaller than its true size (a 9 mm cross 1.2 to
1.7 times, a 64 mm pendant 0.67 to 0.82 times; 15 tries). Cutting its copy down and covering
the rest left a sticker, so the picture is instead resized smoothly around the product: inside
a disc it is scaled, beyond a larger circle it is untouched, and between them it eases, so the
chain, shadow and light drawn with the product move with it.

Pure picture functions with no dependency on any paste, so the pasted product's size and a
drawn product next to a person both use them.
"""

from collections.abc import Sequence

import cv2
import numpy as np
import numpy.typing as npt

Pixels = npt.NDArray[np.uint8]
Floats = npt.NDArray[np.float32]
# A warp as recorded: centre x, centre y, scale, inner radius, outer radius.
Warp = tuple[float, float, float, float, float]

# A soft cut-out mask pixel above this is the product's (the cut-out's own solid threshold).
SOLID = 127

# A product within this of its true size by the frame is left alone.
WARP_TOLERANCE = 0.10
# Measured against the person as drawn, the measure itself varies up to about 13% between
# runs, so a product within this of its true size by the person is left alone.
BODY_TOLERANCE = 0.15
# Measured by a thumbnail alone (rough: thumbnails vary about 12% between people), a product
# within this many times its true size either way is left alone.
THUMBNAIL_LEAST_OFF = 1.3
# The warp corrects the size at most this far (true size over size now); past it the shading
# of skin streaks toward the product (0.45 did, 0.62 to 0.71 stayed clean), so the rest is told.
WARP_LEAST = 0.6
WARP_MOST = 1.6
# A product is never shrunk below this length (frame pixels): smaller, it is a dot.
TRUE_SIZE_LEAST_PX = 14
# The scaled disc reaches this many times the product's farthest point from the warp's centre:
# more round the strand point (the product hangs off to one side), less round its own middle.
WARP_INNER = 1.3
WARP_INNER_OWN_CENTRE = 1.15
# The ring between the scaled disc and the untouched picture may stretch the picture along the
# radius by at most this much.
WARP_MOST_STRETCH = 1.6
# A ring ends before the first strong edge across it (a wall, a neckline, a table edge): an
# edge inside the ring would bend.
WARP_EDGE_STRENGTH = 8.0
WARP_EDGE_MARGIN = 1.1
WARP_EDGE_ARC = 20
WARP_EDGE_BLUR = 2.0
WARP_SUPERSAMPLE = 2
# A strand piece shorter than this share of the body's longest side is edge fuzz.
STRAND_LEAST_SHARE = 0.2


def near_enough(goal: float, *, by_person: bool, rough: bool = False) -> bool:
    """Whether a product `goal` (true size over size now) from its true size is left as it is:
    within the tolerance of how it was measured."""
    if rough:
        return max(goal, 1 / goal) <= THUMBNAIL_LEAST_OFF
    return abs(goal - 1) <= (BODY_TOLERANCE if by_person else WARP_TOLERANCE)


def floored(now: float, true: float) -> float:
    """The length (frame pixels) a product `now` long is brought to when `true` long is its
    true size: the true size, but never shrunk below TRUE_SIZE_LEAST_PX."""
    if true >= TRUE_SIZE_LEAST_PX or true >= now:
        return true
    return min(now, float(TRUE_SIZE_LEAST_PX))


def strand_anchor(soft: Pixels, body: Pixels) -> Floats:
    """The photo point (x, y) where a strand the cut-out took off the body (a chain, cord or
    strap) meets it, so a hanging product keeps its place on the drawn chain when its size
    changes; the body's box middle when it has no strand."""
    real = (body > SOLID).astype(np.uint8)
    ys, xs = np.nonzero(real)
    middle = np.array([(xs.min() + xs.max() + 1) / 2, (ys.min() + ys.max() + 1) / 2], np.float32)
    longest = max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1
    strand = ((soft > SOLID) & (real == 0)).astype(np.uint8)
    count, labels = cv2.connectedComponents(strand)
    ring = (cv2.dilate(real, np.ones((5, 5), np.uint8)) > 0) & (real == 0)
    meeting = np.zeros(real.shape, bool)
    for label in range(1, count):
        piece = labels == label
        py, px = np.nonzero(piece)
        # A strand runs on away from the body; edge fuzz around the body does not.
        if max(int(py.max() - py.min()), int(px.max() - px.min())) + 1 < (
            STRAND_LEAST_SHARE * longest
        ):
            continue
        meeting |= piece & ring
    if not meeting.any():
        return middle
    my, mx = np.nonzero(meeting)
    return np.array([mx.mean(), my.mean()], np.float32)


def _smooth(t: Floats) -> Floats:
    t = np.clip(t, 0.0, 1.0)
    return np.asarray(t * t * t * (t * (6 * t - 15) + 10), np.float32)


def _source_radius(rho: Floats, scale: float, inner: float, outer: float) -> Floats:
    """For a radius `rho` in the warped picture, the radius in the picture it is taken from."""
    shrunk = scale * inner
    ease = _smooth((rho - shrunk) / (outer - shrunk))
    ring = inner + (rho - shrunk) * (outer - inner) / (outer - shrunk)
    source = np.where(rho <= shrunk, rho / scale, (1 - ease) * ring + ease * rho)
    return np.asarray(np.where(rho >= outer, rho, source), np.float32)


def ring_stretch(scale: float, inner: float, outer: float) -> float:
    """How much the ring stretches or squeezes the picture along the radius, at worst
    (1 = no change)."""
    rho = np.linspace(scale * inner, outer, 400, dtype=np.float32)
    along = np.maximum(np.gradient(_source_radius(rho, scale, inner, outer), rho), 1e-6)
    return float(np.maximum(along, 1 / along).max())


def edge_free_radius(picture: Pixels, centre: tuple[float, float], start: float) -> float:
    """The radius from `centre`, past `start`, of the first strong edge across the radius
    that holds over WARP_EDGE_ARC degrees (a wall or neckline does; a thin chain or a speck
    crossing the ring does not); infinity when there is none."""
    grey = cv2.GaussianBlur(
        cv2.cvtColor(picture, cv2.COLOR_RGB2GRAY).astype(np.float32), (0, 0), WARP_EDGE_BLUR
    )
    gx = cv2.Sobel(grey, cv2.CV_32F, 1, 0, ksize=3) / 8
    gy = cv2.Sobel(grey, cv2.CV_32F, 0, 1, ksize=3) / 8
    height, width = grey.shape
    cx, cy = centre
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
    dx, dy = xs - cx, ys - cy
    rho = np.sqrt(dx * dx + dy * dy) + 1e-6
    across = np.abs(gx * dx + gy * dy) / rho
    reach = int(min(np.hypot(max(cx, width - cx), max(cy, height - cy)), 4 * start + 400))
    # Samples beyond the picture are left as they are in `dst` (no edge there), so it starts
    # at zero: without it they are whatever memory held.
    polar = cv2.warpPolar(
        across,
        (reach, 360),
        (cx, cy),
        reach,
        cv2.WARP_POLAR_LINEAR | cv2.INTER_LINEAR,
        dst=np.zeros((360, reach), np.float32),
    )
    polar = cv2.blur(polar, (1, 5), borderType=cv2.BORDER_WRAP)
    arc = (polar > WARP_EDGE_STRENGTH).sum(axis=0)
    radii = np.arange(reach, dtype=np.float32)
    strong = np.nonzero((radii > start) & (arc >= WARP_EDGE_ARC))[0]
    return float(radii[strong[0]]) if len(strong) else float("inf")


def _ring_for(
    picture: Pixels, centre: tuple[float, float], scale: float, inner: float
) -> tuple[float | None, str]:
    """The smallest outer radius whose ring stretches at most WARP_MOST_STRETCH, ends before
    the first strong edge across it and stays inside the picture; None and why when none."""
    limit = WARP_EDGE_MARGIN * edge_free_radius(picture, centre, inner)
    height, width = picture.shape[:2]
    border = min(centre[0], centre[1], width - 1 - centre[0], height - 1 - centre[1])
    outer = inner * max(1.2, scale + 0.2)
    while outer <= limit and outer <= inner * 12:
        if ring_stretch(scale, inner, outer) <= WARP_MOST_STRETCH:
            if outer > border:
                return None, f"the picture's border {max(border, 0):.0f} px away would bend"
            return outer, ""
        outer *= 1.05
    if outer > limit:
        return None, f"an edge {limit / WARP_EDGE_MARGIN:.0f} px away would bend"
    return None, "the ring would stretch too much"


def warp_ring(
    picture: Pixels,
    centres: Sequence[tuple[Floats, float]],
    points: Floats,
    scale: float,
) -> tuple[float, float, float, float] | str:
    """For the first centre (frame point, inner share) whose disc round the product `points`
    gets a clean ring: centre x, centre y, inner and outer radius. Else why none did."""
    why = []
    for point, share in centres:
        cx, cy = (float(v) for v in point)
        inner = share * float(np.hypot(points[:, 0] - cx, points[:, 1] - cy).max())
        outer, reason = _ring_for(picture, (cx, cy), scale, inner)
        if outer is not None:
            return cx, cy, inner, outer
        why.append(reason)
    return "; ".join(why)


def warp_about(
    picture: Pixels, centre: tuple[float, float], scale: float, inner: float, outer: float
) -> Pixels:
    """`picture` scaled by `scale` about `centre` inside the disc of source radius `inner`,
    easing back to no change at radius `outer` and untouched beyond it. Drawn at
    WARP_SUPERSAMPLE times the size and shrunk back, so fine lines stay clean."""
    height, width = picture.shape[:2]
    cx, cy = centre
    x0, x1 = max(0, int(cx - outer - 3)), min(width, int(np.ceil(cx + outer + 3)))
    y0, y1 = max(0, int(cy - outer - 3)), min(height, int(np.ceil(cy + outer + 3)))
    if x1 - x0 < 2 or y1 - y0 < 2:
        return picture
    times = WARP_SUPERSAMPLE
    big = cv2.resize(picture, (width * times, height * times), interpolation=cv2.INTER_CUBIC)
    ys, xs = np.mgrid[y0 * times : y1 * times, x0 * times : x1 * times].astype(np.float32)
    dx, dy = xs - cx * times, ys - cy * times
    rho = np.sqrt(dx * dx + dy * dy) + 1e-6
    source = _source_radius(rho, scale, inner * times, outer * times)
    map_x = np.asarray(cx * times + dx / rho * source, np.float32)
    map_y = np.asarray(cy * times + dy / rho * source, np.float32)
    warped = big.copy()
    warped[y0 * times : y1 * times, x0 * times : x1 * times] = cv2.remap(
        big, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
    )
    out = cv2.resize(warped, (width, height), interpolation=cv2.INTER_AREA)
    # Beyond `outer` the warp moves nothing, so those pixels are the picture's own (the round
    # trip through the larger size would soften them slightly).
    py, px = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    moved = np.hypot(px - cx, py - cy) <= outer
    result = picture.copy()
    region = result[y0:y1, x0:x1]
    region[moved] = out[y0:y1, x0:x1][moved]
    return np.asarray(result, np.uint8)


def warp_box(
    picture: Pixels, box: tuple[float, float, float, float], goal: float
) -> tuple[Pixels, Warp] | str:
    """A drawn picture warped by `goal` (clamped to WARP_LEAST..WARP_MOST) around the product
    in `box` (left, top, right, bottom in frame pixels): first about the box's top middle,
    where a hanging product meets its chain, then about its middle. The picture and the warp;
    or why no warp fits."""
    left, top, right, bottom = box
    scale = float(np.clip(goal, WARP_LEAST, WARP_MOST))
    corners = np.array([[left, top], [right, top], [left, bottom], [right, bottom]], np.float32)
    middle = np.array([(left + right) / 2, (top + bottom) / 2], np.float32)
    hang = np.array([(left + right) / 2, top], np.float32)
    ring = warp_ring(picture, [(hang, WARP_INNER), (middle, WARP_INNER_OWN_CENTRE)], corners, scale)
    if isinstance(ring, str):
        return ring
    cx, cy, inner, outer = ring
    out = warp_about(picture, (cx, cy), scale, inner, outer)
    return out, recorded(cx, cy, scale, inner, outer)


def recorded(cx: float, cy: float, scale: float, inner: float, outer: float) -> Warp:
    """A warp as it is recorded: rounded to 1, 1, 3, 1, 1 decimals."""
    return (round(cx, 1), round(cy, 1), round(scale, 3), round(inner, 1), round(outer, 1))


# Said when the product is within the tolerance of its true size next to the person as drawn.
ABOUT_RIGHT = "the product is about its real size next to the person as drawn"


def beside_person(*, rough: bool) -> str:
    """How a size next to the person is said."""
    return " next to the person as drawn" + (", measured by their thumbnail" if rough else "")


def resized_line(drawn: float, left: float, beside: str) -> str:
    """What code did: the product was drawn `drawn` times its true size, and `left` (true size
    over size now) is still to go after the resize."""
    still = (
        f"; it is still {1 / left:.2f} times its true size, as far as a resize goes cleanly"
        if abs(left - 1) > 0.02
        else ""
    )
    return (
        f"the model drew the product {drawn:.2f} times its true size{beside}, so code resized "
        f"the picture around it smoothly, with its chain, shadow and light{still}"
    )


def cannot_line(drawn: float, why: str, beside: str) -> str:
    """No warp fits: the product's size as drawn, as a fact."""
    return (
        f"the product is drawn about {drawn:.2f} times its real size{beside}; code can't "
        f"resize it here without bending what is drawn close to it ({why}), so it stays as drawn"
    )


def grow_back_line(drawn: float, why: str) -> str:
    """No warp fits a product drawn smaller than its true size next to the person: said with
    the frame's words, and a redraw comes out about the same size."""
    return (
        f"the product is drawn at about {drawn:.2f} of its real size against the people and "
        "things around it; code can't correct that here without bending what is drawn close "
        f"to it ({why}), and a redraw comes out about the same size, so it stays as drawn"
    )
