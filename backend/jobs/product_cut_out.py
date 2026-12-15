"""Find the product in a shop photo with a cut-out model, and its solid body to paste (spec
#1640 part 1).

The colour cut it replaced (by difference from the photo's background) worked only on a plain
photo, and even there it marked only a few percent of a polished silver product on white: its
bright faces read as background.
The cut-out model finds the object whole, gaps between its parts open, on any background, and
for a photo where the product is worn or held it runs on a cut around the product's box.

The model is BiRefNet general lite (MIT), run on the CPU with onnxruntime. Its weights file is
downloaded when the backend image is built and checked by its hash there; `CUT_OUT_WEIGHTS`
names it. One run peaks near 7 GB, so one runs at a time on the machine and gives its memory
back after; each photo's soft mask is made once and kept.

Only the product's **solid body** (`rigid`) is ever pasted: a chain, cord or strap is drawn by
the picture model so it fits the neck or the surface. What is **laid** on the canvas for the
picture model to draw around is the body with its own strand ends (`laying_mask`), with the
photo's background taken out of its thin parts (`without_fringe`).
"""

import fcntl
import hashlib
import io
import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from functools import cache

import cv2
import numpy as np
import numpy.typing as npt
import PIL.Image
import PIL.ImageOps
from django.conf import settings

from adforge import file_store

from . import real_photo

logger = logging.getLogger(__name__)

Pixels = npt.NDArray[np.uint8]
Box = tuple[float, float, float, float]

# The model reads a square picture this many pixels wide, normalised by these.
SIDE = 1024
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)
THREADS = 2
# A soft mask value above this is product.
SOLID = 127
# A part thinner than this share of the product's thickest part is a chain, cord or strap.
STRAND_SHARE = 0.25
# A round kernel this wide or wider opens and grows a mask by counting (`_opened`); below it
# OpenCV's own morphology is faster (measured on a 3,000 px mask, 4 cores).
BIG_KERNEL = 51
# Solid pieces smaller than this share of the largest are specks or a clasp.
PIECE_SHARE = 0.1
# When the body left once the strands are dropped is under this share of the whole cut-out,
# the product is all strand (a chain bracelet): the cut-out's largest piece is kept whole.
LEAST_BODY_SHARE = 0.2
# A thin part shorter than this share of the body's longer side is a link, tail or prong.
SHORT_SHARE = 0.5
# A strand's width: the smallest disk whose opening leaves no more than this share of it.
STRAND_LEFT = 0.1
# A part of a strand this many times its width or more is a bail or a ring, kept as product.
THICKER = 1.6
# A product's body within this many pixels of the photo's top or bottom edge reaches it.
EDGE = 2

# In a worn or held photo the model runs on a square this many times the box's longer side
# (clamped per side to the photo, `cut_around`), so the product is its subject; only the box
# grown by this share of its size each way is kept, so no skin or finger past the product stays.
AROUND = 1.25
BOX_MARGIN = 0.15
# The wider cut that finds a worn product's strand ends: one body length past the box each way.
STRAND_AROUND = 3.0
STRAND_MARGIN = 1.0

# A piece apart from the body with more than this share of it thicker than a strand is a blob.
BLOB_SHARE = 0.5
# A piece whose area is more than this many times its widest width squared is long: a strand.
LONG = 6.0
# Pixels around a solid piece that its soft edge spans.
SOFT_EDGE = 7

# Share of a strand's pixels, farthest in colour from the background around it, taken as its
# own colour: a thin chain's pixels are mostly blends of its metal and what was behind it. A
# strand this many pixels wide or more holds pure pixels; a thinner one is pushed further from
# the background, by no more than 1 / LEAST_PURE.
PUREST_SHARE = 0.15
STRAND_PURE_PX = 7.0
LEAST_PURE = 0.4
# The body's outer pixels (this many wide) take their colour from the body inside them.
FRINGE = 3

# One run at a time on the machine: this file is locked around each run, by every worker.
LOCK_FILE = os.path.join(tempfile.gettempdir(), "adforge-cut-out.lock")
_running = threading.Lock()


@cache
def session() -> object:
    """The model's session, made once per process. It gives its memory back after each run."""
    import onnxruntime  # type: ignore[import-untyped]

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = THREADS
    options.enable_cpu_mem_arena = False
    options.enable_mem_pattern = False
    return onnxruntime.InferenceSession(
        settings.CUT_OUT_WEIGHTS, options, providers=["CPUExecutionProvider"]
    )


def run(picture: PIL.Image.Image) -> Pixels:
    """0 to 255 for each pixel of `picture`: how surely it is the object. One run at a time on
    the machine, across worker processes too (each run peaks near 7 GB)."""
    with _running, open(LOCK_FILE, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            return infer(picture)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def infer(picture: PIL.Image.Image) -> Pixels:
    """The model's soft mask of `picture`, at its size. Tests replace this."""
    small = np.asarray(
        picture.convert("RGB").resize((SIDE, SIDE), PIL.Image.Resampling.LANCZOS), np.float32
    )
    small = np.asarray(small / max(float(small.max()), 1e-6), np.float32)
    small = np.asarray(
        (small - np.asarray(MEAN, np.float32)) / np.asarray(STD, np.float32), np.float32
    )
    batch = np.ascontiguousarray(small.transpose(2, 0, 1)[None], np.float32)
    model = session()
    out = model.run(None, {model.get_inputs()[0].name: batch})  # type: ignore[attr-defined]
    pred = 1 / (1 + np.exp(-np.asarray(out[0], np.float32)[0, 0]))
    low, high = float(pred.min()), float(pred.max())
    pred = (pred - low) / max(high - low, 1e-6)
    mask = PIL.Image.fromarray((pred * 255).astype(np.uint8), mode="L")
    return np.asarray(mask.resize(picture.size, PIL.Image.Resampling.LANCZOS), np.uint8)


def soft_mask(key: str) -> Pixels:
    """The model's soft mask of the whole photo at `key`, upright. Made once per photo. A cut
    around a photo's pieces (jobs.photo_pieces.cut_around) gives its pieces' mask: the model
    is not run on it."""
    pieces = pieces_mask(key)
    if pieces is not None:
        return pieces
    data = file_store.read(key)
    name = f"cut-outs/{_model_name()}-{_sha24(data)}.png"
    return _kept_mask(name, lambda: run(_upright(key)))


def remember_soft_mask(key: str, mask: Pixels) -> None:
    """Keep `mask` as the cut-out model's soft mask of the photo at `key`, so `soft_mask` gives
    it and the model never runs on that photo (a turned photo keeps its upright photo's
    cut-out, turned with it). A mask already kept for the same content stands."""
    name = f"cut-outs/{_model_name()}-{_sha24(file_store.read(key))}.png"
    _kept_mask(name, lambda: np.asarray(mask, np.uint8))


def remember_pieces_mask(key: str, mask: Pixels) -> None:
    """Keep `mask` (0-255, the cut's size) as the cut-out of the cut at `key`, a cut of a shop
    photo around the pieces a shot pastes (spec #1688 part 3.6): found from the cut's own key.
    A mask already kept for that key stands."""
    _kept_mask(_pieces_name(key), lambda: np.asarray(mask, np.uint8))


def pieces_mask(key: str) -> Pixels | None:
    """The pieces' mask kept for the cut at `key` (`remember_pieces_mask`), else None."""
    name = _pieces_name(key)
    return open_mask(name) if file_store.exists(name) else None


def soft_mask_in(
    key: str, box: Box, *, around: float = AROUND, margin: float = BOX_MARGIN
) -> Pixels:
    """The model's soft mask of the product inside `box` (left, top, right, bottom as shares of
    the photo) of a worn or held photo: run on a square `around` times the box's longer side
    (clamped per side to the photo, `cut_around`), zero outside it and outside the box grown
    by `margin` of its size each way. Made once per photo and box."""
    data = file_store.read(key)
    where = "-".join(str(round(share * 1000)) for share in box)
    if (around, margin) != (AROUND, BOX_MARGIN):
        where += f"-a{round(around * 100)}-m{round(margin * 100)}"
    name = f"cut-outs/{_model_name()}-{_sha24(data)}-{where}.png"

    def make() -> Pixels:
        picture = _upright(key)
        width, height = picture.size
        cut = cut_around(picture.size, box, around)
        left, top, right, bottom = cut
        mask = np.zeros((height, width), np.uint8)
        mask[top:bottom, left:right] = run(picture.crop(cut))
        x0, y0, x1, y1 = _grown(box, margin, width, height)
        keep = np.zeros_like(mask)
        keep[y0:y1, x0:x1] = 1
        return mask * keep

    return _kept_mask(name, make)


def cut_around(size: tuple[int, int], box: Box, times: float) -> tuple[int, int, int, int]:
    """(left, top, right, bottom) in pixels of the cut around `box` (shares of a picture of
    `size`): a square `times` the box's longer side centred on it, clamped per side to the
    picture, so the cut is never smaller than the box (a rectangle up to the whole picture)."""
    width, height = size
    left, top, right, bottom = box
    side = max(16, round(times * max((right - left) * width, (bottom - top) * height)))
    cut_w, cut_h = min(side, width), min(side, height)
    middle_x, middle_y = (left + right) / 2 * width, (top + bottom) / 2 * height
    x0 = min(max(round(middle_x - cut_w / 2), 0), width - cut_w)
    y0 = min(max(round(middle_y - cut_h / 2), 0), height - cut_h)
    return x0, y0, x0 + cut_w, y0 + cut_h


def remember_box(key: str, box: Box) -> None:
    """Keep the product's main part's box for the photo at `key` (a worn or held photo): its
    cut-out is then always made around that box. A later box for the same photo replaces it."""
    name = _box_name(key)
    if file_store.exists(name):
        file_store.delete(name)
    stored = file_store.save(name, json.dumps(list(box)).encode())
    if stored != name:
        # Another save took the name first (the store never overwrites): that box stands.
        file_store.delete(stored)


def saved_box(key: str) -> Box | None:
    """The box remembered for the photo at `key`, or for another photo with the same content.
    A box file that can't be read (a save cut off) is no box: the photo is cut whole."""
    name = _box_name(key)
    if not file_store.exists(name):
        return None
    try:
        left, top, right, bottom = (float(share) for share in json.loads(file_store.read(name)))
    except (OSError, ValueError, TypeError) as error:
        logger.warning("The remembered box %s can't be read (%r)", name, error)
        return None
    return left, top, right, bottom


def body_of(key: str, box: Box | None = None) -> tuple[Pixels, Pixels]:
    """The model's soft mask of the photo at `key` and the product's solid body in it (0 or
    255). With `box`, or the photo's remembered box, from the cut-out around that box; then a
    strand reaching where the cut-out was cut off is never body.

    A cut around a photo's pieces (`pieces_mask`) is cut already: its soft mask is the pieces'
    mask (only inside the remembered box grown by BOX_MARGIN, when it has one), and every
    separate part of it keeps its own body (`rigid_per_part`)."""
    pieces = pieces_mask(key)
    box = box or saved_box(key)
    if pieces is not None and box is None:
        return pieces, rigid_per_part(pieces)
    if box is None:
        soft = soft_mask(key)
        return soft, rigid(soft)
    if pieces is not None:
        height, width = pieces.shape[:2]
        x0, y0, x1, y1 = _grown(box, BOX_MARGIN, width, height)
        soft = np.zeros_like(pieces)
        soft[y0:y1, x0:x1] = pieces[y0:y1, x0:x1]
    else:
        soft = soft_mask_in(key, box)
    inside = (soft > 0).astype(np.uint8)
    edge = np.zeros_like(inside)
    rows, columns = np.nonzero(inside)
    if len(rows):
        frame = np.zeros_like(inside)
        frame[rows.min() : rows.max() + 1, columns.min() : columns.max() + 1] = 1
        edge = np.asarray(frame - cv2.erode(frame, np.ones((5, 5), np.uint8)), np.uint8)
    if pieces is not None:
        return soft, rigid_per_part(soft, edge)
    return soft, rigid(soft, edge)


def rigid_per_part(mask: Pixels, cut_edge: Pixels | None = None) -> Pixels:
    """0 or 255: `rigid` on each separate part of `mask`, joined, so every piece of a cut around
    a photo's pieces keeps its body (two jars, two carders in two fists) and leaves its strand
    (a chain, cord or strap) for the picture model to draw. A part smaller than PIECE_SHARE of
    the biggest (a loose bit of chain, a speck), or than 16 px, is no part."""
    solid = np.asarray(mask > SOLID, np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(solid)
    body = np.zeros_like(solid)
    if count <= 1:
        return body
    least = max(16, PIECE_SHARE * int(stats[1:, cv2.CC_STAT_AREA].max()))
    for label in range(1, count):
        if stats[label, cv2.CC_STAT_AREA] < least:
            continue
        part = np.asarray((labels == label) * 255, np.uint8)
        body |= np.asarray(rigid(part, cut_edge) > SOLID, np.uint8)
    return np.asarray(body * 255, np.uint8)


def rigid(soft: Pixels, cut_edge: Pixels | None = None) -> Pixels:
    """0 or 255: the product without the strand (chain, cord, strap) that leads out of it.

    The body is every solid piece left when parts thinner than STRAND_SHARE of the product's
    thickest part are opened away (a pendant of parts joined by thin links keeps them all). A
    thin part short next to the body (a link, a tail, a prong) is product and kept whole. A
    long one is a strand: only its part next to the body clearly thicker than the strand (a
    bail, a clasp ring) is kept. `cut_edge`: where a boxed cut-out was cut off; a piece or a
    thin part reaching it is a strand however short it looks."""
    solid = (soft > SOLID).astype(np.uint8)
    if not solid.any():
        return solid
    disk = _disk(_strand_size(solid))
    opened = _opened(solid, disk)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(opened)
    if count <= 1:
        return _largest(solid) * 255
    areas = stats[1:, cv2.CC_STAT_AREA]
    pieces = 1 + np.flatnonzero(areas >= PIECE_SHARE * areas.max())
    if cut_edge is not None and len(pieces) > 1:
        reaching = set(np.unique(labels[(cut_edge > 0) & (labels > 0)]).tolist())
        inside = [piece for piece in pieces if piece not in reaching]
        if inside:
            pieces = np.asarray(inside)
    body = np.isin(labels, pieces).astype(np.uint8)
    if body.sum() < LEAST_BODY_SHARE * solid.sum():
        return _largest(solid) * 255
    ys, xs = np.nonzero(body)
    body_side = max(int(xs.max() - xs.min()), int(ys.max() - ys.min())) + 1
    # The body's own edge, which the opening rounded off, comes back from the cut-out.
    kept = solid & _grown_by(body, disk)
    thin = solid & (1 - kept)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(thin)
    touching = np.asarray(cv2.dilate(kept, np.ones((3, 3), np.uint8)), np.uint8)
    for label in range(1, count):
        piece = (labels == label).astype(np.uint8)
        if not (piece & touching).any():
            continue
        cut_off = cut_edge is not None and bool((piece & (cut_edge > 0)).any())
        if max(stats[label, 2], stats[label, 3]) < SHORT_SHARE * body_side and not cut_off:
            kept |= piece
        else:
            kept |= _thick_part(piece, touching)
    return _largest(kept) * 255


def laying_mask(key: str, soft: Pixels, body: Pixels) -> Pixels:
    """The soft mask the photo at `key` is laid on the canvas with: the product's body and its
    own strand, nothing else the cut-out took. For a worn or held photo (a remembered box) the
    strand's ends come from a wider cut-out: the thin pieces that leave the body, never skin
    or cloth. A cut around selected pieces uses its saved mask for that wider area, so other
    things do not come back. Laid without strands, the picture model invents how the product
    hangs."""
    box = saved_box(key)
    if box is None:
        return product_only(soft, body)
    return product_only(_with_strand_ends(key, box, soft, body), body)


def product_only(lay: Pixels, body: Pixels) -> Pixels:
    """`lay` without each solid piece apart from the body that is compact and mostly thicker
    than a strand (a reflection on the floor under the product, a stand), its soft edge too:
    laid, the picture model draws it as part of the product. A piece touching the body is kept,
    and so is a long one (a fine chain with a gap to the body)."""
    solid = (lay > SOLID).astype(np.uint8)
    real = (body > SOLID).astype(np.uint8)
    if not real.any():
        return lay
    disk = _disk(_strand_size(real))
    count, labels = cv2.connectedComponents(solid & (1 - real))
    near = cv2.dilate(real, np.ones((5, 5), np.uint8))
    dropped = np.zeros(lay.shape, np.uint8)
    for label in range(1, count):
        piece = (labels == label).astype(np.uint8)
        if (piece & near).any():
            continue
        area = int(piece.sum())
        if area > LONG * _width(piece) ** 2:
            continue
        if int(_opened(piece, disk).sum()) > BLOB_SHARE * area:
            dropped |= piece
    if not dropped.any():
        return lay
    edge = _disk(2 * SOFT_EDGE + 1)
    kept = _grown_by((solid & (1 - dropped)) | real, edge) > 0
    gone = ((_grown_by(dropped, edge) > 0) & ~kept) | (dropped > 0)
    return np.asarray(np.where(gone, 0, lay), np.uint8)


def without_fringe(photo: Pixels, lay: Pixels, body: Pixels) -> Pixels:
    """The photo (RGB) to lay on the canvas, with the background's colour taken out of what is
    laid but thin: every strand pixel keeps its brightness and takes the colour of the strand's
    purest pixels, pushed further from the background when the strand is too thin to hold pure
    ones; the body's outer FRINGE pixels take the colour of the body inside them. A silver chain
    photographed over skin is laid silver. The paste still uses the photo as it is."""
    lab = cv2.cvtColor(photo, cv2.COLOR_RGB2LAB).astype(np.float32)
    laid = (lay > SOLID).astype(np.uint8)
    real = (body > SOLID).astype(np.uint8)
    strand = (lay > 0) & (real == 0)
    solid_strand = strand & (laid > 0)
    out = lab.copy()
    ring = (cv2.dilate(laid, np.ones((7, 7), np.uint8)) > 0) & (lay < 20)
    if solid_strand.any() and ring.any():
        background = np.median(lab[ring], axis=0)
        pixels = lab[solid_strand]
        far = np.linalg.norm(pixels - background, axis=1)
        purest = np.median(pixels[far >= np.quantile(far, 1 - PUREST_SHARE)], axis=0)
        depth = cv2.distanceTransform(solid_strand.astype(np.uint8), cv2.DIST_L2, 3)
        wide = 2 * float(np.percentile(depth[depth > 0], 95))
        share = min(1.0, max(LEAST_PURE, wide / STRAND_PURE_PX))
        colour = background[1:] + (purest[1:] - background[1:]) / share
        out[strand, 1:] = np.clip(colour, 0, 255)
    inner = cv2.erode(real, np.ones((2 * FRINGE + 1, 2 * FRINGE + 1), np.uint8))
    fringe = (real > 0) & (inner == 0)
    if inner.any() and fringe.any():
        # Filled from the body's inside only, never from what is around it.
        unknown = (fringe | (real == 0)).astype(np.uint8)
        for channel in (1, 2):
            plane = np.clip(out[:, :, channel], 0, 255).astype(np.uint8)
            filled = cv2.inpaint(plane, unknown, 3, cv2.INPAINT_TELEA)
            out[:, :, channel][fringe] = filled[fringe]
    return np.asarray(cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB))


def save_mask(mask: Pixels, name: str) -> str:
    """Store `mask` as an 8-bit PNG and give its key."""
    return file_store.save(name, _png(mask))


def open_mask(key: str) -> Pixels:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as stored:
        return np.asarray(stored.convert("L"), np.uint8)


def _with_strand_ends(key: str, box: Box, soft: Pixels, body: Pixels) -> Pixels:
    wide = pieces_mask(key)
    if wide is None:
        wide = soft_mask_in(key, box, around=STRAND_AROUND, margin=STRAND_MARGIN)
    real = (body > SOLID).astype(np.uint8)
    count, labels = cv2.connectedComponents((wide > SOLID).astype(np.uint8) & (1 - real))
    near = cv2.dilate(real, np.ones((5, 5), np.uint8)) > 0
    thickest = _width(real)
    keep = np.zeros(soft.shape, bool)
    for label in range(1, count):
        piece = labels == label
        # A strand is thin: skin or cloth the wider cut-out took is not.
        if (piece & near).any() and _width(piece.astype(np.uint8)) <= 0.5 * thickest:
            keep |= piece
    return np.asarray(np.where(keep, np.maximum(wide, soft), soft), np.uint8)


def _thick_part(strand: Pixels, body: Pixels) -> Pixels:
    """The part of a strand next to the body clearly thicker than the strand itself."""
    width = 3
    area = int(strand.sum())
    while width < 101 and int(_opened(strand, _disk(width)).sum()) > (STRAND_LEFT * area):
        width += 2
    wider = _disk(max(3, round(width * THICKER) | 1))
    count, labels = cv2.connectedComponents(_opened(strand, wider))
    near = _grown_by(body, wider)
    out = np.zeros_like(strand)
    for label in range(1, count):
        part = (labels == label).astype(np.uint8)
        if (part & near).any():
            out |= part
    return np.asarray(strand & _grown_by(out, wider), np.uint8)


def _strand_size(solid: Pixels) -> int:
    """The round kernel that opens away a strand of this solid shape: STRAND_SHARE of its
    thickest part, odd, at least 3."""
    return max(3, round(_width(solid) * STRAND_SHARE) | 1)


def _width(solid: Pixels) -> float:
    """Twice the largest distance from a solid pixel to the nearest pixel that isn't."""
    return 2 * float(cv2.distanceTransform(solid, cv2.DIST_L2, 5).max())


def _disk(size: int) -> Pixels:
    return np.asarray(cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size)), np.uint8)


def _opened(mask: Pixels, kernel: Pixels) -> Pixels:
    """OpenCV's open of `mask` by `kernel`, pixel for pixel. A 0/1 mask and a big round kernel
    are eroded and grown by counting (`_points_on`): OpenCV's own morphology visits every kernel
    point for every pixel, 82 s for one `rigid` on a 3,000 px photo the product fills."""
    if not _by_counting(mask, kernel):
        return np.asarray(cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel), np.uint8)
    # OpenCV's erode counts outside the photo as mask: a pixel stays where the kernel holds no
    # hole, and outside holds none.
    eroded = np.asarray(_points_on(1 - mask, kernel) < 0.5, np.uint8)
    return _grown_by(eroded, kernel)


def _grown_by(mask: Pixels, kernel: Pixels) -> Pixels:
    """OpenCV's dilate of `mask` by `kernel`, pixel for pixel, by counting for a 0/1 mask and a
    big round kernel (see `_opened`). Outside the photo is empty, as in OpenCV's dilate."""
    if not _by_counting(mask, kernel):
        return np.asarray(cv2.dilate(mask, kernel), np.uint8)
    return np.asarray(_points_on(mask, kernel) > 0.5, np.uint8)


def _points_on(mask: Pixels, kernel: Pixels) -> npt.NDArray[np.float64]:
    """For each pixel, how many of the kernel's points centred there lie on the 0/1 `mask`,
    outside the photo counting as empty. One convolution, which OpenCV does by Fourier
    transform for a big kernel; in float64 each count is a whole number to far better than
    0.5 for the biggest kernel a photo gives (1,251 px, 1.2 million points; a test proves it)."""
    return np.asarray(
        cv2.filter2D(
            mask.astype(np.float64),
            cv2.CV_64F,
            kernel.astype(np.float64),
            borderType=cv2.BORDER_CONSTANT,
        ),
        np.float64,
    )


def _by_counting(mask: Pixels, kernel: Pixels) -> bool:
    """Whether counting gives OpenCV's answer here and is faster: a 0/1 uint8 mask, and a
    square kernel of odd side at least BIG_KERNEL that is the same turned half a turn (a
    round one), so OpenCV's anchor at its centre and the convolution's agree."""
    side = kernel.shape[0]
    return (
        mask.dtype == np.uint8
        and mask.ndim == 2
        and kernel.shape == (side, side)
        and side % 2 == 1
        and side >= BIG_KERNEL
        and bool(np.array_equal(kernel, kernel[::-1, ::-1]))
        and int(mask.max(initial=0)) <= 1
    )


def _largest(mask: Pixels) -> Pixels:
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    if count <= 1:
        return np.asarray(mask > 0, np.uint8)
    return np.asarray(labels == 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA])), np.uint8)


def grown_box(box: Box, width: int, height: int) -> tuple[int, int, int, int]:
    """Where a boxed cut-out may reach, in pixels of a picture `width` by `height`: `box`
    grown by BOX_MARGIN of its size each way."""
    return _grown(box, BOX_MARGIN, width, height)


def _grown(box: Box, margin: float, width: int, height: int) -> tuple[int, int, int, int]:
    """`box` grown by `margin` of its size each way, in pixels, inside the photo."""
    left, top, right, bottom = box
    grow_x, grow_y = margin * (right - left) * width, margin * (bottom - top) * height
    return (
        max(0, round(left * width - grow_x)),
        max(0, round(top * height - grow_y)),
        min(width, round(right * width + grow_x)),
        min(height, round(bottom * height + grow_y)),
    )


def _upright(key: str) -> PIL.Image.Image:
    return real_photo.opened(key)


def _kept_mask(name: str, make: Callable[[], Pixels]) -> Pixels:
    """The mask kept as `name`, or the one `make` gives, kept there."""
    made: list[Pixels] = []

    def png() -> bytes:
        made.append(make())
        return _png(made[0])

    stored = file_store.save_once(name, png, whole=file_store.whole_picture)
    return made[0] if made else open_mask(stored)


def _png(mask: Pixels) -> bytes:
    out = io.BytesIO()
    PIL.Image.fromarray(mask.astype(np.uint8), mode="L").save(out, format="PNG")
    return out.getvalue()


def _model_name() -> str:
    """The weights file's name: in each kept mask's name, so one from another model isn't used."""
    return os.path.splitext(os.path.basename(settings.CUT_OUT_WEIGHTS))[0]


def _sha24(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:24]


def _pieces_name(key: str) -> str:
    return f"cut-outs/pieces-of-{_sha24(key.encode())}.png"


def _box_name(key: str) -> str:
    return f"cut-outs/box-{_sha24(file_store.read(key))}.json"
