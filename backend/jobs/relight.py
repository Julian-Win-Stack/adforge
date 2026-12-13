"""Prototype (relight): the real product, once pasted into a drawn picture, is relit by a
picture model to the picture's own light, then only the product and a margin round it (for its
shadow) are taken back. Everything else stays the picture's own pixels.

The model is asked for one thing: relight the product to the scene, with reflections of what is
around it and a soft contact shadow where it rests, changing no shape, outline, size or
position. Code then checks that: the real product's outline is laid on the relit picture and
must sit on the relit product's own edges at scale 1 and no shift; otherwise the relight is
thrown away and the plain paste stays. Nothing here depends on the kind of product.
"""

import base64
import dataclasses
import io
from collections.abc import Callable
from dataclasses import dataclass

import cv2
import httpx
import numpy as np
import numpy.typing as npt
import PIL.Image
from django.conf import settings

Pixels = npt.NDArray[np.uint8]

MODEL = "fal-ai/nano-banana-pro/edit"
COST_USD = 0.15
# The crop sent: 2:3 upright, this many product heights tall (and at least this share wider
# than the product), sent at SENT_SIZE.
CROP_HEIGHTS = 4.0
# A small product's crop is never smaller than this (frame px, wide x tall): sent from a tiny
# crop upscaled many times, the model sees a blurry product on bare skin, redraws it loosely and
# tints it all over (Dec 12 test chat: 168x252 crop, tint 12.2; 640x960, tint 2.8).
LEAST_CROP = (640, 960)
CROP_WIDER = 1.3
SENT_SIZE = (1024, 1536)
# What is taken back from the relit crop: the product grown by this share of its longest side
# (its contact shadow and reflections at its edge), feathered over FEATHER of that.
MARGIN_SHARE = 0.11
LEAST_MARGIN = 6
FEATHER = 0.5
# Outline test, in frame pixels. Scales and shifts searched; a relight passes when the best
# fit is within these of no change, and the outline sits on the relit product's edges.
SCALES = tuple(round(0.94 + 0.01 * i, 2) for i in range(13))
SHIFTS = range(-6, 7)
MOST_SCALE_OFF = 0.02
MOST_SHIFT = 2
# A product with print or texture inside has edges everywhere, so a shifted outline can sit on
# edges as well as the true one: a best fit away from no change still passes when no change
# fits within this (mean outline distance, px) of it.
SCORE_SLACK = 0.15
# The outline's points: their median distance to the nearest relit edge, and the share farther
# than FAR, may not exceed what the plain paste itself scores by more than these.
MEDIAN_SLACK = 1.0
FAR = 4.0
FAR_SLACK = 0.12
# Tint test: a relight may mirror the scene in parts of a shiny surface, but may not tint the
# whole product. Reflections fall in different colours on different parts and leave bright
# neutral highlights, so the mean colour of the product's brightest TOP_SHARE barely moves; a
# tint moves all of it. The test: how much more coloured (Lab a,b, length of their mean) those
# brightest pixels are after the relight than in the paste. Tuned on 4 relights (Dec 12):
# three judged good at 1.5-2.7, one judged tinted rose at 4.8.
TOP_SHARE = 0.2
TINT_MOST = 3.7
# The shares of the relight's colour change on the product tried, in order, until the tint is
# within TINT_MOST.
COLOUR_SHARES = (1.0, 0.75, 0.5, 0.3, 0.15)

PROMPT = (
    "This photo shows {product}. The {short} was photographed in a studio and pasted into this "
    "photo, so its light does not match the scene and it looks pasted on. Relight ONLY the "
    "{short} so it truly belongs in this photo: the same light as falls on everything around "
    "it, with reflections of the colours around it where its surface is shiny, and a natural "
    "soft contact shadow where it rests or touches. Do NOT change the {short}'s shape, outline, "
    "size, position, angle or design. Do not change anything else in the photo."
)

Draw = Callable[[bytes, str], bytes]


@dataclass(frozen=True)
class Fit:
    """The real outline laid on the relit picture: the best scale and shift found, and how
    well the outline sits on the relit product's edges at no change (median distance in frame
    pixels and the share of outline points farther than FAR), against the plain paste's own."""

    scale: float
    dx: int
    dy: int
    median: float
    far: float
    paste_median: float
    paste_far: float
    # Mean outline distance (px, capped) at the best fit and at no change.
    best_score: float = 0.0
    rest_score: float = 0.0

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
    pixels: Pixels
    fit: Fit
    box: tuple[int, int, int, int]
    sent: Pixels
    back: Pixels
    # How much more coloured the product's brightest pixels came out (see TINT_MOST), and the
    # paid relight calls made.
    tint: float = 0.0
    tries: int = 1
    # The share of the relight's colour change kept on the product (1 = all of it).
    colour: float = 1.0
    # The crop sent and every answer, as files (keys in the file store), for checking by eye.
    saved: tuple[str, ...] = ()

    @property
    def kept(self) -> bool:
        return self.fit.kept and self.tint <= TINT_MOST

    def said(self) -> str:
        return (
            f"{self.fit.said()}; highlight colour moved {self.tint:.1f} (most {TINT_MOST}) "
            f"with {self.colour:.0%} of the relight's colour change kept; "
            f"{self.tries} relight call(s)"
            + (f"; sent crop and answers: {', '.join(self.saved)}" if self.saved else "")
        )


def crop_box(solid: Pixels) -> tuple[int, int, int, int]:
    """A 2:3 upright box round the product in `solid` (frame-sized, 0 or 255), inside the
    frame: about CROP_HEIGHTS product heights tall."""
    height, width = solid.shape[:2]
    ys, xs = np.nonzero(solid > 127)
    tall = (int(ys.max()) - int(ys.min()) + 1) * CROP_HEIGHTS
    tall = max(tall, (int(xs.max()) - int(xs.min()) + 1) * CROP_WIDER * 1.5)
    tall = max(tall, LEAST_CROP[1])
    tall = min(tall, height, width * 1.5)
    wide = tall / 1.5
    cx, cy = (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2
    x0 = int(round(min(max(cx - wide / 2, 0), width - wide)))
    y0 = int(round(min(max(cy - tall / 2, 0), height - tall)))
    return x0, y0, x0 + int(round(wide)), y0 + int(round(tall))


def fal_draw(picture: bytes, prompt: str) -> bytes:
    """The relit picture from fal (a paid call, COST_USD)."""
    uri = "data:image/png;base64," + base64.b64encode(picture).decode()
    with httpx.Client(timeout=300) as client:
        made = client.post(
            f"https://fal.run/{MODEL}",
            headers={"Authorization": f"Key {settings.FAL_KEY}"},
            json={"prompt": prompt, "image_urls": [uri], "num_images": 1},
        )
        made.raise_for_status()
        url = made.json()["images"][0]["url"]
        return client.get(url, timeout=120).content


def prompt_for(product: str) -> str:
    """The relight prompt for a product described as `product` (the shop's look line, or
    blank)."""
    line = " ".join(product.split()).rstrip(".")
    return PROMPT.format(
        product=f"the shop's product ({line})" if line else "the shop's product",
        short="product",
    )


def relight(scene: Pixels, solid: Pixels, prompt: str, draw: Draw | None = None) -> Relit | str:
    """`scene` (BGR, frame-sized) with the pasted product `solid` (0-255, frame-sized) relit;
    or why not. Only the product grown by its margin is taken back; the outline test decides
    whether the relight is kept at all."""
    if not (solid > 127).any():
        return "no pasted product to relight"
    x0, y0, x1, y1 = crop_box(solid)
    crop = scene[y0:y1, x0:x1]
    sent: Pixels = np.asarray(
        cv2.resize(crop, SENT_SIZE, interpolation=cv2.INTER_LANCZOS4), np.uint8
    )
    buffer = io.BytesIO()
    PIL.Image.fromarray(np.ascontiguousarray(sent[:, :, ::-1])).save(buffer, "PNG")
    draw = draw or fal_draw
    saved = [_kept_file(buffer.getvalue(), "relight-sent.png")]
    made: Relit | None = None
    for tries, asked in enumerate((prompt,), start=1):
        try:
            answer = draw(buffer.getvalue(), asked)
        except httpx.HTTPError as error:
            return f"the relight model failed: {error}"
        saved.append(_kept_file(answer, f"relight-answer-{tries}.png"))
        back = np.asarray(PIL.Image.open(io.BytesIO(answer)).convert("RGB"))[:, :, ::-1]
        made = take_back(scene, solid, (x0, y0, x1, y1), np.ascontiguousarray(back), sent)
        made = dataclasses.replace(made, tries=tries, saved=tuple(saved))
    assert made is not None
    return made


def _kept_file(content: bytes, name: str) -> str:
    """`content` kept in the file store; its key, or "" when it can't be kept."""
    from adforge import file_store

    try:
        return str(file_store.save(name, content))
    except Exception:
        return ""


def take_back(
    scene: Pixels,
    solid: Pixels,
    box: tuple[int, int, int, int],
    back: Pixels,
    sent: Pixels | None = None,
) -> Relit:
    """The relit crop `back` (any size, the crop's shape) laid over `box` of `scene`: only the
    product grown by its margin, feathered, after its broad colour round the product is matched
    to the scene's. The outline fit is measured on the crop."""
    x0, y0, x1, y1 = box
    crop = scene[y0:y1, x0:x1]
    relit: Pixels = np.asarray(
        cv2.resize(back, (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA), np.uint8
    )
    mask = solid[y0:y1, x0:x1]
    fit = outline_fit(crop, relit, mask)
    ys, xs = np.nonzero(mask > 127)
    longest = max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1
    margin = max(LEAST_MARGIN, round(MARGIN_SHARE * longest))
    grown = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * margin + 1,) * 2))
    # The model may shift the whole crop's colour a little: match it to the scene's on a ring
    # just outside what is taken back, so the feathered edge doesn't show.
    ring = cv2.dilate(grown, np.ones((2 * margin + 1,) * 2, np.uint8)) > 127
    ring &= grown <= 127
    relit_f = relit.astype(np.float32)
    if ring.any():
        relit_f += crop[ring].astype(np.float32).mean(0) - relit_f[ring].mean(0)
    alpha = cv2.GaussianBlur(grown.astype(np.float32) / 255, (0, 0), max(1.0, FEATHER * margin))
    alpha = np.maximum(alpha, (mask > 127).astype(np.float32))[..., None]
    relit_u = np.clip(relit_f, 0, 255).astype(np.uint8)
    # A tint over the limit is not refused at once: the colour change on the product itself
    # (Lab a,b against the paste) is scaled down until it is at the limit, keeping the relit
    # brightness pattern and the shadow round it in full. Only when no share passes is the
    # relight refused (by `kept`).
    on_product = cv2.GaussianBlur((mask > 127).astype(np.float32), (0, 0), 1.5)[..., None]
    # Outside the product the relight may only add shadow: the scene's own pixels darkened where
    # the relit crop is darker, never a colour or a brightening (the model lights skin round a
    # product too, which came back as a warm halo).
    lit = cv2.cvtColor(relit_u, cv2.COLOR_BGR2GRAY).astype(np.float32)
    own = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32)
    darker = np.clip(
        cv2.GaussianBlur(lit, (0, 0), 1.0) / np.maximum(cv2.GaussianBlur(own, (0, 0), 1.0), 1.0),
        0,
        1,
    )[..., None]
    shadowed = crop.astype(np.float32) * darker
    out = scene.copy()
    colour = 1.0
    for colour in COLOUR_SHARES:
        mixed_lab = cv2.cvtColor(relit_u, cv2.COLOR_BGR2LAB).astype(np.float32)
        paste_lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB).astype(np.float32)
        kept_ab = paste_lab[..., 1:] + colour * (mixed_lab[..., 1:] - paste_lab[..., 1:])
        mixed_lab[..., 1:] = on_product * kept_ab + (1 - on_product) * mixed_lab[..., 1:]
        toned = cv2.cvtColor(np.clip(mixed_lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
        mixed = (
            on_product * toned.astype(np.float32) + (1 - on_product) * shadowed
        ) * alpha + crop.astype(np.float32) * (1 - alpha)
        out[y0:y1, x0:x1] = np.clip(mixed, 0, 255).astype(np.uint8)
        moved = tint(scene, out, solid)
        if moved <= TINT_MOST:
            break
    return Relit(
        out,
        fit,
        box,
        sent if sent is not None else crop,
        relit,
        tint=moved,
        colour=colour,
    )


def tint(before: Pixels, after: Pixels, solid: Pixels) -> float:
    """How much more coloured the product's brightest TOP_SHARE of pixels is in `after` than
    in `before` (Lab a,b, the length of their mean), inside `solid` less its edge."""
    inside = cv2.erode((solid > 127).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    if not inside.any():
        return 0.0

    def colour(picture: Pixels) -> float:
        lab = cv2.cvtColor(picture, cv2.COLOR_BGR2LAB)[inside].astype(np.float32)
        top = lab[:, 0] >= np.percentile(lab[:, 0], 100 * (1 - TOP_SHARE))
        a, b = lab[top, 1:].mean(0) - 128
        return float(np.hypot(a, b))

    return colour(after) - colour(before)


def _edges(picture: Pixels) -> Pixels:
    """Edges of a colour picture: Canny on each channel, joined."""
    soft = cv2.GaussianBlur(picture, (0, 0), 1.0)
    found = np.zeros(picture.shape[:2], np.uint8)
    for channel in cv2.split(soft):
        found |= np.asarray(cv2.Canny(channel, 30, 90), np.uint8)
    return found


def _outline(mask: Pixels) -> npt.NDArray[np.float32]:
    """The outer and inner outline points of a 0-255 mask, (x, y)."""
    contours, _ = cv2.findContours(
        (mask > 127).astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE
    )
    points = np.concatenate([each[:, 0, :] for each in contours]).astype(np.float32)
    return points


def _distances(edges: Pixels, points: npt.NDArray[np.float32]) -> npt.NDArray[np.float32]:
    far = cv2.distanceTransform((edges == 0).astype(np.uint8), cv2.DIST_L2, 3)
    h, w = far.shape
    xs = np.clip(np.round(points[:, 0]).astype(int), 0, w - 1)
    ys = np.clip(np.round(points[:, 1]).astype(int), 0, h - 1)
    return np.asarray(far[ys, xs], np.float32)


def outline_fit(before: Pixels, relit: Pixels, mask: Pixels) -> Fit:
    """The real outline (`mask`'s) laid on `relit` at scales SCALES and shifts SHIFTS about its
    centre: the best fit, and how well it sits at no change, against `before` (the paste)."""
    points = _outline(mask)
    centre = points.mean(0)
    relit_edges = _edges(relit)
    far = cv2.distanceTransform((relit_edges == 0).astype(np.uint8), cv2.DIST_L2, 3)
    far = np.minimum(far, 10.0)
    h, w = far.shape
    best = (np.inf, 1.0, 0, 0)
    for scale in SCALES:
        scaled = (points - centre) * scale + centre
        for dy in SHIFTS:
            for dx in SHIFTS:
                xs = np.clip(np.round(scaled[:, 0] + dx).astype(int), 0, w - 1)
                ys = np.clip(np.round(scaled[:, 1] + dy).astype(int), 0, h - 1)
                score = float(far[ys, xs].mean())
                # Ties go to the smaller change.
                score += 1e-3 * (abs(scale - 1) * 50 + abs(dx) + abs(dy))
                if score < best[0]:
                    best = (score, scale, dx, dy)
    at_rest = _distances(relit_edges, points)
    pasted = _distances(_edges(before), points)
    rest = float(np.minimum(at_rest, 10.0).mean())
    return Fit(
        best_score=float(best[0]),
        rest_score=rest,
        scale=best[1],
        dx=best[2],
        dy=best[3],
        median=float(np.median(at_rest)),
        far=float((at_rest > FAR).mean()),
        paste_median=float(np.median(pasted)),
        paste_far=float((pasted > FAR).mean()),
    )
