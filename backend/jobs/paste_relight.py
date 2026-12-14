"""Seam C of the paste flow (spec #1640 part 6): the pasted product relit to the picture's light.

A real product pasted into a drawn picture carries its studio light and looks stuck on. The core
flow (`jobs.new_place`) calls `relit_or_plain` last, on every picture in which it pasted the
real product at a place it found or chose. One picture-model call relights only the product in a
crop round it; code takes the answer back only inside the product and a margin round it (for its
contact shadow), and keeps it only when the product's outline did not move (the outline test)
and its colour did not shift (the tint test). Otherwise the plain paste is kept. One call, no
retry: measured on 10 pictures the relight was kept 7 times, and the owner ruled that good
enough to ship as it is. Nothing here depends on the kind of product.
"""

import io
import logging
from dataclasses import dataclass

import cv2
import httpx
import numpy as np
import numpy.typing as npt
import PIL.Image
from django.conf import settings

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway import catalog, gateway
from gateway.types import RefusedForMoney, RelightFailed

from . import notices
from .models import Job
from .real_paste import Floats, Pixels

logger = logging.getLogger(__name__)

PURPOSE = "relight_pasted_product"

# The crop sent: upright 2:3, CROP_HEIGHTS product heights tall and at least CROP_WIDER times
# as wide as the product, sent at SENT_SIZE. It is never smaller than LEAST_CROP (frame pixels,
# wide x tall): sent from a tiny crop blown up many times, the model sees a blurry product,
# redraws it loosely and tints it all over (a 168 x 252 crop gave a tint of 12.2, 640 x 960
# gave 2.8).
CROP_HEIGHTS = 4.0
CROP_WIDER = 1.3
LEAST_CROP = (640, 960)
SENT_SIZE = (1024, 1536)
# What is taken back from the answer: the product grown by MARGIN_SHARE of its longest side
# (at least LEAST_MARGIN px: its contact shadow and the reflections at its edge), feathered over
# FEATHER of that.
MARGIN_SHARE = 0.11
LEAST_MARGIN = 6
FEATHER = 0.5
# The outline test, in frame pixels: the scales and shifts searched. A relight passes when the
# best fit is within MOST_SCALE_OFF and MOST_SHIFT of no change, or no change scores within
# SCORE_SLACK of the best (a product with print or texture has edges everywhere, so a shifted
# outline can sit on edges as well as the true one); and the outline's median distance to the
# relit edges, and its share farther than FAR, exceed the plain paste's own by at most
# MEDIAN_SLACK and FAR_SLACK.
SCALES = tuple(round(0.94 + 0.01 * step, 2) for step in range(13))
SHIFTS = range(-6, 7)
MOST_SCALE_OFF = 0.02
MOST_SHIFT = 2
SCORE_SLACK = 0.15
MEDIAN_SLACK = 1.0
FAR = 4.0
FAR_SLACK = 0.12
# Distances to an edge counted in the outline's mean score are capped at this many px.
CAPPED = 10.0
# The tint test: a relight may mirror the scene in parts of a shiny surface, but may not tint
# the whole product. Reflections fall in different colours on different parts and leave bright
# neutral highlights, so the mean colour of the product's brightest TOP_SHARE barely moves; a
# tint moves all of it. Tuned on 4 relights: three judged good at 1.5 to 2.7, one judged tinted
# rose at 4.8.
TOP_SHARE = 0.2
TINT_MOST = 3.7
# The shares of the relight's colour change on the product tried, in order, until the tint is
# within TINT_MOST; when none is, the last stands and the tint test refuses the relight.
# Prototype (design thread (5), Dec 14): none. On the product the relight gives brightness only
# and the product keeps the photo's colour, so it stays exact: taken whole, the colour change
# turned a carder's black pin pads navy and dulled a jar's red, while brightness alone still
# looked lit in all 7 tried. Known limit: under strongly coloured light the product keeps its
# true colour.
COLOUR_SHARES = (0.0,)
# Where a stand-in paste covered the model's copy: the answer's grain (finer than COVER_BROAD
# px) is taken in full; its broad colour only by how much it differs from the cover by more than
# COVER_GLOW levels (a glow the model adds round a shiny product is less; an edge the cover
# blurred away, such as skin into wood, is more).
COVER_BROAD = 4.0
COVER_GLOW = 14.0

PROMPT = (
    "This photo shows {product}. The {short} was photographed in a studio and pasted into this "
    "photo, so its light does not match the scene and it looks pasted on. Relight ONLY the "
    "{short} so it truly belongs in this photo: the same light as falls on everything around "
    "it, with reflections of the colours around it where its surface is shiny, and a natural "
    "soft contact shadow where it rests or touches. Do NOT change the {short}'s shape, outline, "
    "size, position, angle or design. Do not change anything else in the photo."
)

# The line told with a picture whose pasted product was relit.
RELIT = (
    "code relit the pasted product to this picture's light with a picture model, and laid the "
    "photo's outline back on it to check that its shape, size and place did not move; colours "
    "of the scene seen in its shiny surface are reflections, natural, not a colour fault"
)
NOT_RELIT = "the pasted product was not relit (the plain paste was kept): {why}"

Box = tuple[int, int, int, int]


@dataclass(frozen=True)
class Fit:
    """The real outline laid on the relit picture: the best scale and shift found and its mean
    score, the score at no change, and how well the outline sits on the relit product's edges at
    no change (median distance in frame pixels and the share of points farther than FAR),
    against the plain paste's own."""

    scale: float
    dx: int
    dy: int
    best_score: float
    rest_score: float
    median: float
    far: float
    paste_median: float
    paste_far: float

    @property
    def kept(self) -> bool:
        near = (
            abs(self.scale - 1) <= MOST_SCALE_OFF + 1e-6
            and max(abs(self.dx), abs(self.dy)) <= MOST_SHIFT
        )
        return (
            (near or self.rest_score - self.best_score <= SCORE_SLACK)
            and self.median <= self.paste_median + MEDIAN_SLACK
            and self.far <= self.paste_far + FAR_SLACK
        )

    def said(self) -> str:
        return (
            f"outline best fit at scale {self.scale:.2f}, shift {self.dx},{self.dy} px "
            f"(mean {self.best_score:.2f} px, no change {self.rest_score:.2f}); at no "
            f"change {self.median:.1f} px median off the relit edges, {self.far:.0%} of it "
            f"farther than {FAR:.0f} px (the plain paste: {self.paste_median:.1f} px, "
            f"{self.paste_far:.0%})"
        )


@dataclass(frozen=True)
class Relit:
    """The picture with the relight taken back, the tests' results, and what was kept."""

    pixels: Pixels
    fit: Fit
    # How much more coloured the product's brightest pixels came out (see TINT_MOST), and the
    # share of the relight's colour change kept on the product.
    tint: float
    colour: float
    # The plain paste with only the covered surface taken from the answer, for when the tint
    # test refuses the product's relight; None when nothing was covered.
    cover_only: Pixels | None
    # The crop sent and the answer, as keys in the file store, for checking by eye.
    saved: tuple[str, ...] = ()

    @property
    def kept(self) -> bool:
        return self.fit.kept and self.tint <= TINT_MOST

    def said(self, *, cover_taken: bool) -> str:
        """The tests' numbers; `cover_taken` when the picture kept has the covered surface
        taken from the answer."""
        return (
            f"{self.fit.said()}; highlight colour moved {self.tint:.1f} (most {TINT_MOST}) "
            f"with {self.colour:.0%} of the relight's colour change kept; 1 relight call(s); "
            f"sent crop and answers: {', '.join(self.saved)}"
            + ("; the covered surface was taken from the relit crop" if cover_taken else "")
        )


def relit_or_plain(
    *,
    job: Job | None,
    picture: Pixels,
    solid: Pixels,
    matrix: Floats,
    what: str,
    covered: Floats | None,
) -> tuple[Pixels, str]:
    """`picture` (BGR, frame-sized) with its pasted product (the photo's `solid` laid by
    `matrix`) relit to the picture's light, and what was done in plain words; the plain paste
    whenever the relight is off, fails or is refused by its tests. `what` names the step for its
    notice; `covered` (0 to 1, frame-sized) is the stand-in's cover map, when the paste was a
    stand-in. A picture is never lost because of the relight."""
    if not settings.RELIGHT or not settings.FAL_KEY:
        return picture, ""
    height, width = picture.shape[:2]
    laid = cv2.warpAffine(
        solid, np.asarray(matrix, np.float32), (width, height), flags=cv2.INTER_LINEAR
    )
    mask: Pixels = np.where(np.asarray(laid) > 127, 255, 0).astype(np.uint8)
    look = (job.product.product_look if job is not None else "") or ""
    from agents.pause import StoppedByPause

    made: Relit | str
    try:
        made = _relight(job, picture, mask, prompt_for(look), covered)
    except StoppedByPause:
        # The owner paused or dropped the ad: the step stops, as before any paid request.
        raise
    except (httpx.HTTPError, OutsideServiceDown, RefusedForMoney, RelightFailed) as error:
        made = f"the relight model failed: {error}"
    except Exception as error:  # A picture is never lost because of the relight.
        logger.exception("The relight failed")
        made = f"the relight failed ({type(error).__name__}: {error})"
    if isinstance(made, Relit) and made.kept:
        if job is not None:
            cost = catalog.relight_cost_usd(catalog.MODEL_FOR_PURPOSE[PURPOSE])
            notices.post_notice(
                job,
                notices.NEW_PLACE_RELIT,
                f"{what}: the pasted product was relit (${cost:.2f}): "
                f"{made.said(cover_taken=made.cover_only is not None)}.",
                Message.Level.INFO,
            )
        return made.pixels, RELIT
    kept, why = picture, made
    if isinstance(made, Relit):
        if not made.fit.kept:
            why = f"refused by the outline test: {made.said(cover_taken=False)}"
        else:
            if made.cover_only is not None:
                kept = made.cover_only
            why = f"refused by the tint test: {made.said(cover_taken=kept is not picture)}"
    if job is not None:
        notices.post_notice(
            job,
            notices.NEW_PLACE_RELIGHT_DROPPED,
            f"{what}: the pasted product was not relit, the plain paste was kept: {why}"
            + (
                "; the covered surface round it was taken from the relight's redraw"
                if kept is not picture
                else ""
            )
            + ".",
            Message.Level.PROBLEM,
        )
    return kept, NOT_RELIT.format(why=why)


def prompt_for(look: str) -> str:
    """The relight request for a product whose look line is `look` (blank when it has none)."""
    line = " ".join(look.split()).rstrip(".")
    return PROMPT.format(
        product=f"the shop's product ({line})" if line else "the shop's product",
        short="product",
    )


def crop_for(mask: Pixels, covered: Floats | None) -> Box:
    """The crop sent round the product in `mask` (frame-sized): `crop_box` round it, or round
    it and the cover together when the cover reaches outside that."""
    box = crop_box(mask)
    if covered is None or not (covered > 0).any():
        return box
    x0, y0, x1, y1 = box
    ys, xs = np.nonzero(covered > 0)
    if xs.min() >= x0 and ys.min() >= y0 and xs.max() < x1 and ys.max() < y1:
        return box
    return crop_box(np.maximum(mask, np.where(covered > 0, 255, 0).astype(np.uint8)))


def crop_box(mask: Pixels) -> Box:
    """An upright 2:3 box (left, top, right, bottom) round what `mask` (frame-sized) marks,
    inside the frame: CROP_HEIGHTS of its heights tall, wide enough for CROP_WIDER of its
    width, at least LEAST_CROP, at most the frame."""
    height, width = mask.shape[:2]
    ys, xs = np.nonzero(mask > 127)
    tall = float((int(ys.max()) - int(ys.min()) + 1) * CROP_HEIGHTS)
    tall = max(tall, (int(xs.max()) - int(xs.min()) + 1) * CROP_WIDER * 1.5)
    tall = max(tall, LEAST_CROP[1])
    tall = min(tall, height, width * 1.5)
    wide = tall / 1.5
    middle_x, middle_y = (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2
    x0 = int(round(min(max(middle_x - wide / 2, 0), width - wide)))
    y0 = int(round(min(max(middle_y - tall / 2, 0), height - tall)))
    return x0, y0, x0 + int(round(wide)), y0 + int(round(tall))


def _relight(
    job: Job | None, scene: Pixels, mask: Pixels, prompt: str, covered: Floats | None
) -> Relit | str:
    """The relight model's answer for the crop round the product in `mask`, taken back into
    `scene`; or why there is none."""
    if not (mask > 127).any():
        return "no pasted product to relight"
    if covered is not None and not (covered > 0).any():
        covered = None
    box = crop_for(mask, covered)
    x0, y0, x1, y1 = box
    sent = cv2.resize(scene[y0:y1, x0:x1], SENT_SIZE, interpolation=cv2.INTER_LANCZOS4)
    sent_key = file_store.save("relight-sent.png", _png(np.asarray(sent, np.uint8)))
    answer_key = gateway.relight_picture(job=job, purpose=PURPOSE, prompt=prompt, picture=sent_key)
    with PIL.Image.open(io.BytesIO(file_store.read(answer_key))) as opened:
        answer = np.ascontiguousarray(np.asarray(opened.convert("RGB"))[:, :, ::-1])
    made = take_back(scene, mask, box, answer, covered)
    return Relit(
        made.pixels, made.fit, made.tint, made.colour, made.cover_only, (sent_key, answer_key)
    )


def _png(pixels: Pixels) -> bytes:
    out = io.BytesIO()
    PIL.Image.fromarray(np.ascontiguousarray(pixels[:, :, ::-1])).save(out, format="PNG")
    return out.getvalue()


# How broad the relight's change of light on the product is: this share of the product's
# longest side (3% kept the print and the warm light in the by-hand test, Dec 14).
LIGHT_SHARE = 0.03


def take_back(
    scene: Pixels, mask: Pixels, box: Box, answer: Pixels, covered: Floats | None = None
) -> Relit:
    """The relight's `answer` (BGR, any size, the crop's shape) laid over `box` of `scene`:
    only the product (`mask`, frame-sized) grown by its margin, feathered, after the answer's
    colour round it is matched to the scene's; outside the product only shadow, never a colour
    or a brightening; the product's colour change softened until the tint test passes; and
    where a stand-in covered the model's copy (`covered`, 0 to 1), the answer's surface."""
    x0, y0, x1, y1 = box
    crop = scene[y0:y1, x0:x1]
    relit = np.asarray(
        cv2.resize(answer, (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA), np.uint8
    )
    product = mask[y0:y1, x0:x1]
    fit = outline_fit(crop, relit, product)
    ys, xs = np.nonzero(product > 127)
    longest = max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1
    margin = max(LEAST_MARGIN, round(MARGIN_SHARE * longest))
    grown = cv2.dilate(
        product, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * margin + 1, 2 * margin + 1))
    )
    # The model may shift the whole crop's colour a little: match it to the scene's on a ring
    # just outside what is taken back, so the feathered edge doesn't show.
    ring = cv2.dilate(grown, np.ones((2 * margin + 1, 2 * margin + 1), np.uint8)) > 127
    ring &= grown <= 127
    shifted = relit.astype(np.float32)
    if ring.any():
        shifted += crop[ring].astype(np.float32).mean(0) - shifted[ring].mean(0)
    relit = np.clip(shifted, 0, 255).astype(np.uint8)
    alpha = cv2.GaussianBlur(grown.astype(np.float32) / 255, (0, 0), max(1.0, FEATHER * margin))
    alpha = np.maximum(alpha, (product > 127).astype(np.float32))[..., None]
    on_product = cv2.GaussianBlur((product > 127).astype(np.float32), (0, 0), 1.5)[..., None]
    # Outside the product the relight may only add shadow: the scene's own pixels darkened
    # where the answer is darker (the model lights skin round a product too, which came back
    # as a warm halo).
    lit = cv2.cvtColor(relit, cv2.COLOR_BGR2GRAY).astype(np.float32)
    own = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32)
    darker = np.clip(
        cv2.GaussianBlur(lit, (0, 0), 1.0) / np.maximum(cv2.GaussianBlur(own, (0, 0), 1.0), 1.0),
        0,
        1,
    )[..., None]
    shadowed = crop.astype(np.float32) * darker
    relit_lab = cv2.cvtColor(relit, cv2.COLOR_BGR2LAB).astype(np.float32)
    paste_lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB).astype(np.float32)
    # On the product only the answer's broad change of light is taken: the picture model
    # redraws fine print as it relights ("MAMA TEAV'S" came back "MAMAR TEAV'S", Dec 14), so
    # every letter and fine detail stays the pasted photo's. Blurred inside the product only,
    # so the background's change doesn't bleed into its edge.
    broad = _broad_change(relit_lab - paste_lab, product > 127, LIGHT_SHARE * longest)
    out = scene.copy()
    moved, colour = 0.0, COLOUR_SHARES[0]
    for colour in COLOUR_SHARES:
        # On the product: the paste with the answer's broad brightness change in full and
        # `colour` of its broad change in a and b.
        lit_lab = paste_lab + broad * np.asarray([1.0, colour, colour], np.float32)
        mixed_lab = on_product * lit_lab + (1 - on_product) * relit_lab
        toned = cv2.cvtColor(np.clip(mixed_lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
        mixed = (
            on_product * toned.astype(np.float32) + (1 - on_product) * shadowed
        ) * alpha + crop.astype(np.float32) * (1 - alpha)
        out[y0:y1, x0:x1] = np.clip(mixed, 0, 255).astype(np.uint8)
        moved = tint(scene, out, mask)
        if moved <= TINT_MOST:
            break
    cover_only = None
    if covered is not None:
        share = covered[y0:y1, x0:x1].astype(np.float32)
        surface = _surface(crop, product, share, relit, margin)
        cover = (share[..., None] * (1 - on_product)).clip(0, 1)
        laid = out[y0:y1, x0:x1].astype(np.float32)
        out[y0:y1, x0:x1] = np.clip(cover * surface + (1 - cover) * laid, 0, 255).astype(np.uint8)
        cover_only = scene.copy()
        cover_only[y0:y1, x0:x1] = np.clip(
            cover * surface + (1 - cover) * crop.astype(np.float32), 0, 255
        ).astype(np.uint8)
    return Relit(out, fit, moved, colour, cover_only)


def _broad_change(
    change: npt.NDArray[np.float32], inside: npt.NDArray[np.bool_], sigma: float
) -> npt.NDArray[np.float32]:
    """`change` blurred by `sigma` over the pixels `inside` alone (each pixel the mean of the
    inside pixels near it), so nothing outside reaches it."""
    weight = inside.astype(np.float32)
    sigma = max(1.0, sigma)
    spread = cv2.GaussianBlur(change * weight[..., None], (0, 0), sigma)
    norm = cv2.GaussianBlur(weight, (0, 0), sigma)[..., None]
    return np.asarray(spread / np.maximum(norm, 1e-3), np.float32)


def _surface(
    crop: Pixels, product: Pixels, share: npt.NDArray[np.float32], relit: Pixels, reach: int
) -> npt.NDArray[np.float32]:
    """The covered surface from the relight's answer: the cover's broad colour, the answer's
    broad colour only where it differs from it by more than a glow does (an edge the cover
    blurred), and the answer's grain in full. Broad colours are of the surface alone, the
    product left out."""
    held = (share > 0).astype(np.uint8)
    around = cv2.dilate(held, np.ones((2 * reach + 1, 2 * reach + 1), np.uint8)) > 0
    around &= (share <= 0) & (product <= 127)
    surface = relit.astype(np.float32)
    if around.any():
        surface += crop[around].astype(np.float32).mean(0) - surface[around].mean(0)
    bare = (product <= 127).astype(np.float32)[..., None]
    weight = cv2.GaussianBlur(bare, (0, 0), COVER_BROAD)[..., None] + 1e-4
    broad = cv2.GaussianBlur(surface * bare, (0, 0), COVER_BROAD) / weight
    patch = cv2.GaussianBlur(crop.astype(np.float32) * bare, (0, 0), COVER_BROAD) / weight
    apart = broad - patch
    far = np.linalg.norm(apart, axis=2, keepdims=True)
    kept = apart * np.clip(far - COVER_GLOW, 0, None) / np.maximum(far, 1e-3)
    return np.asarray(patch + kept + (surface - broad), np.float32)


def tint(before: Pixels, after: Pixels, mask: Pixels) -> float:
    """How much more coloured the product's brightest TOP_SHARE of pixels is in `after` than
    in `before` (Lab a and b, the length of their mean), inside `mask` less its edge."""
    inside = cv2.erode((mask > 127).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    if not inside.any():
        return 0.0

    def colour(picture: Pixels) -> float:
        lab = cv2.cvtColor(picture, cv2.COLOR_BGR2LAB)[inside].astype(np.float32)
        top = lab[:, 0] >= np.percentile(lab[:, 0], 100 * (1 - TOP_SHARE))
        a, b = lab[top, 1:].mean(0) - 128
        return float(np.hypot(a, b))

    return colour(after) - colour(before)


def outline_fit(paste: Pixels, relit: Pixels, mask: Pixels) -> Fit:
    """The product's outline (`mask`'s outer and inner contours) laid on `relit` at SCALES
    about its mean point and SHIFTS: the best fit, and how well it sits at no change, against
    the plain `paste`'s own edges."""
    points = _outline(mask)
    centre = points.mean(0)
    relit_edges = _edges(relit)
    far = np.minimum(
        cv2.distanceTransform((relit_edges == 0).astype(np.uint8), cv2.DIST_L2, 3), CAPPED
    )
    height, width = far.shape
    best = (np.inf, 1.0, 0, 0)
    for scale in SCALES:
        scaled = (points - centre) * scale + centre
        for dy in SHIFTS:
            for dx in SHIFTS:
                xs = np.clip(np.round(scaled[:, 0] + dx).astype(int), 0, width - 1)
                ys = np.clip(np.round(scaled[:, 1] + dy).astype(int), 0, height - 1)
                # Ties go to the smaller change.
                score = float(far[ys, xs].mean()) + 1e-3 * (abs(scale - 1) * 50 + abs(dx) + abs(dy))
                if score < best[0]:
                    best = (score, scale, dx, dy)
    at_rest = _distances(relit_edges, points)
    pasted = _distances(_edges(paste), points)
    return Fit(
        scale=best[1],
        dx=best[2],
        dy=best[3],
        best_score=float(best[0]),
        rest_score=float(np.minimum(at_rest, CAPPED).mean()),
        median=float(np.median(at_rest)),
        far=float((at_rest > FAR).mean()),
        paste_median=float(np.median(pasted)),
        paste_far=float((pasted > FAR).mean()),
    )


def _edges(picture: Pixels) -> Pixels:
    """Edges of a colour picture: Canny on each channel, joined."""
    soft = cv2.GaussianBlur(picture, (0, 0), 1.0)
    found = np.zeros(picture.shape[:2], np.uint8)
    for channel in cv2.split(soft):
        found |= np.asarray(cv2.Canny(channel, 30, 90), np.uint8)
    return found


def _outline(mask: Pixels) -> npt.NDArray[np.float32]:
    """The outer and inner outline points (x, y) of what `mask` marks."""
    contours, _ = cv2.findContours(
        (mask > 127).astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE
    )
    return np.concatenate([each[:, 0, :] for each in contours]).astype(np.float32)


def _distances(edges: Pixels, points: npt.NDArray[np.float32]) -> npt.NDArray[np.float32]:
    """Each point's distance to the nearest of `edges`."""
    far = cv2.distanceTransform((edges == 0).astype(np.uint8), cv2.DIST_L2, 3)
    height, width = far.shape
    xs = np.clip(np.round(points[:, 0]).astype(int), 0, width - 1)
    ys = np.clip(np.round(points[:, 1]).astype(int), 0, height - 1)
    return np.asarray(far[ys, xs], np.float32)
