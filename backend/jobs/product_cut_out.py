"""Prototype (real product in scene, never merged): cut the product out of a shop photo with a
cut-out model that finds the object, not by colour difference from a plain background.

The colour cut-out (new_place.product_mask) marks only a few percent of a polished silver
product on white: its bright faces read as background. The cut-out model (IS-Net general use,
the weights the backend image downloads) finds the whole object on any background.

`rigid` keeps only the product's solid body for pasting: a chain, cord or strap is drawn by the
picture model so it fits the neck or the surface, and only the solid body keeps its real pixels.
"""

import fcntl
import hashlib
import io
import json
import os
import tempfile
import threading
from functools import cache

import cv2
import numpy as np
import numpy.typing as npt
import PIL.Image
import PIL.ImageOps
from django.conf import settings

from adforge import file_store

Pixels = npt.NDArray[np.uint8]

SIDE = 1024
MEAN = (0.485, 0.456, 0.406)
BIREFNET_STD = (0.229, 0.224, 0.225)
# A soft mask value above this is product.
SOLID = 127
# A strand thinner than this share of the product's thickest part is a chain, cord or strap.
STRAND_SHARE = 0.25
# When the solid body left after the strands are dropped is under this share of the whole
# cut-out, the product is all strands (a chain bracelet): the whole cut-out is kept.
LEAST_BODY_SHARE = 0.2
# A thin part shorter than this share of the body's longer side is a link, tail or prong.
SHORT_SHARE = 0.5
# A strand's width: the smallest disk that opens all but this share of it away.
STRAND_LEFT = 0.1
# A part of a strand this many times its width or more is a bail or a ring, kept as product.
THICKER = 1.6
# Solid pieces smaller than this share of the largest are specks or a clasp.
PIECE_SHARE = 0.1
# A product's body within this many pixels of the photo's top or bottom edge reaches it.
EDGE = 2

_lock = threading.Lock()
LOCK_FILE = os.path.join(tempfile.gettempdir(), "adforge-cut-out.lock")


@cache
def _session() -> object:
    import onnxruntime  # type: ignore[import-untyped]

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 2
    # Memory goes back after each run: one run of this model peaks near 7 GB.
    options.enable_cpu_mem_arena = False
    options.enable_mem_pattern = False
    return onnxruntime.InferenceSession(
        settings.CUT_OUT_WEIGHTS, options, providers=["CPUExecutionProvider"]
    )


def run(picture: PIL.Image.Image) -> Pixels:
    """0-255 for each pixel of `picture`: how surely it is the object."""
    small = np.asarray(
        picture.convert("RGB").resize((SIDE, SIDE), PIL.Image.Resampling.LANCZOS), np.float32
    )
    small = small / max(float(small.max()), 1e-6)
    birefnet = "birefnet" in settings.CUT_OUT_WEIGHTS.lower()
    std = np.asarray(BIREFNET_STD if birefnet else (1.0, 1.0, 1.0), np.float32)
    small = ((small - np.asarray(MEAN, np.float32)) / std).transpose(2, 0, 1)[None]
    small = np.ascontiguousarray(small, np.float32)
    session = _session()
    # One run at a time on the machine, across worker processes too (each peaks near 7 GB).
    with _lock, open(LOCK_FILE, "a") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            out = session.run(None, {session.get_inputs()[0].name: small})  # type: ignore[attr-defined]
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)
    pred = np.asarray(out[0], np.float32)[0, 0]
    if birefnet:
        pred = 1 / (1 + np.exp(-pred))
    low, high = float(pred.min()), float(pred.max())
    pred = (pred - low) / max(high - low, 1e-6)
    mask = PIL.Image.fromarray((pred * 255).astype(np.uint8), mode="L").resize(
        picture.size, PIL.Image.Resampling.LANCZOS
    )
    return np.asarray(mask, np.uint8)


def soft_mask(key: str) -> Pixels:
    """The cut-out model's soft mask of the photo stored at `key`, made once per photo."""
    data = file_store.read(key)
    # The model's file name is in the key, so a mask from an earlier model is not reused.
    model = os.path.splitext(os.path.basename(settings.CUT_OUT_WEIGHTS))[0]
    name = f"cut-outs/{model}-{hashlib.sha256(data).hexdigest()[:24]}.png"
    if file_store.exists(name):
        with PIL.Image.open(io.BytesIO(file_store.read(name))) as stored:
            return np.asarray(stored.convert("L"), np.uint8)
    with PIL.Image.open(io.BytesIO(data)) as opened:
        mask = run(PIL.ImageOps.exif_transpose(opened))
    buffer = io.BytesIO()
    PIL.Image.fromarray(mask, mode="L").save(buffer, format="PNG")
    file_store.save(name, buffer.getvalue())
    return mask


# Prototype: in a photo where the product is worn or held, the cut-out model runs on a square
# this many times the main part's longer side around it, so only the product is the subject.
AROUND = 1.25
# Only the box grown by this share of its size on each side is kept (no skin or fingers past it).
BOX_MARGIN = 0.15


def soft_mask_in(
    key: str,
    box: tuple[float, float, float, float],
    *,
    around: float = AROUND,
    margin: float = BOX_MARGIN,
) -> Pixels:
    """The cut-out model's soft mask of the product inside `box` (left, top, right, bottom as
    shares of the photo) of a worn or held photo: run on a square cut around the box, zero
    outside it; made once per photo and box."""
    data = file_store.read(key)
    model = os.path.splitext(os.path.basename(settings.CUT_OUT_WEIGHTS))[0]
    where = "-".join(f"{round(v * 1000)}" for v in box)
    if (around, margin) != (AROUND, BOX_MARGIN):
        where += f"-a{round(around * 100)}-m{round(margin * 100)}"
    name = f"cut-outs/{model}-{hashlib.sha256(data).hexdigest()[:24]}-{where}.png"
    if file_store.exists(name):
        with PIL.Image.open(io.BytesIO(file_store.read(name))) as stored:
            return np.asarray(stored.convert("L"), np.uint8)
    with PIL.Image.open(io.BytesIO(data)) as opened:
        picture = PIL.ImageOps.exif_transpose(opened).convert("RGB")
    width, height = picture.size
    left, top, right, bottom = box
    side = round(around * max((right - left) * width, (bottom - top) * height))
    side = max(16, min(side, width, height))
    middle_x, middle_y = (left + right) / 2 * width, (top + bottom) / 2 * height
    x0 = min(max(round(middle_x - side / 2), 0), width - side)
    y0 = min(max(round(middle_y - side / 2), 0), height - side)
    cut = run(picture.crop((x0, y0, x0 + side, y0 + side)))
    mask = np.zeros((height, width), np.uint8)
    mask[y0 : y0 + side, x0 : x0 + side] = cut
    grow_x, grow_y = margin * (right - left) * width, margin * (bottom - top) * height
    keep = np.zeros_like(mask)
    keep[
        max(0, round(top * height - grow_y)) : round(bottom * height + grow_y),
        max(0, round(left * width - grow_x)) : round(right * width + grow_x),
    ] = 1
    mask = mask * keep
    buffer = io.BytesIO()
    PIL.Image.fromarray(mask, mode="L").save(buffer, format="PNG")
    file_store.save(name, buffer.getvalue())
    return mask


def rigid(soft: Pixels, cut_edge: Pixels | None = None) -> Pixels:
    """0 or 255: the product without the strand (chain, cord, strap) that leads out of it.

    The body is every solid piece left when parts thinner than STRAND_SHARE of the product's
    thickest part are opened away. A thin part that is short next to the body (a link between
    parts, a tail, a prong) is product and kept whole. A long thin part is a strand: only its
    part next to the body that is clearly thicker than the strand itself (a bail, a clasp
    ring) is kept, up to where it thins to the strand. `cut_edge`: where the mask was cut off
    (a boxed cut-out); a thin part reaching it is a strand however short it looks."""
    solid = (soft > SOLID).astype(np.uint8)
    if not solid.any():
        return solid * 255
    thickest = 2 * float(cv2.distanceTransform(solid, cv2.DIST_L2, 5).max())
    size = max(3, int(round(thickest * STRAND_SHARE)) | 1)
    disk = _disk(size)
    opened = cv2.morphologyEx(solid, cv2.MORPH_OPEN, disk)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(opened)
    if count <= 1:
        return _largest(solid) * 255
    areas = stats[1:, cv2.CC_STAT_AREA]
    # Every solid piece, not only the largest: a pendant of parts joined by thin links.
    pieces = 1 + np.flatnonzero(areas >= PIECE_SHARE * areas.max())
    if cut_edge is not None and len(pieces) > 1:
        # A solid piece reaching where a boxed cut-out was cut off is chain, not product.
        reaching = set(np.unique(labels[(cut_edge > 0) & (labels > 0)]).tolist())
        inside = [p for p in pieces if p not in reaching]
        if inside:
            pieces = np.asarray(inside)
    body = np.isin(labels, pieces).astype(np.uint8)
    if body.sum() < LEAST_BODY_SHARE * solid.sum():
        return _largest(solid) * 255
    ys, xs = np.nonzero(body)
    body_side = max(int(xs.max() - xs.min()), int(ys.max() - ys.min())) + 1
    # The body's own edge, which the opening rounded off, comes back from the cut-out.
    kept = np.asarray(solid & np.asarray(cv2.dilate(body, disk), np.uint8), np.uint8)
    thin = np.asarray(solid & (1 - kept), np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(thin)
    touching = np.asarray(cv2.dilate(kept, np.ones((3, 3), np.uint8)), np.uint8)
    for label in range(1, count):
        piece = (labels == label).astype(np.uint8)
        if not (piece & touching).any():
            continue
        x, y, w, h = stats[label, :4]
        cut_off = cut_edge is not None and bool((piece & cut_edge).any())
        if max(w, h) < SHORT_SHARE * body_side and not cut_off:
            kept |= piece
            continue
        kept |= _thick_part(piece, touching)
    return np.asarray(_largest(kept) * 255, np.uint8)


def _disk(size: int) -> Pixels:
    return np.asarray(cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size)), np.uint8)


def _thick_part(strand: Pixels, body: Pixels) -> Pixels:
    """The part of a strand next to the body that is clearly thicker than the strand itself."""
    width = 3
    area = int(strand.sum())
    while width < 101 and cv2.morphologyEx(strand, cv2.MORPH_OPEN, _disk(width)).sum() > (
        STRAND_LEFT * area
    ):
        width += 2
    wider = _disk(max(3, int(round(width * THICKER)) | 1))
    thick = cv2.morphologyEx(strand, cv2.MORPH_OPEN, wider)
    count, labels, _, _ = cv2.connectedComponentsWithStats(thick)
    near = np.asarray(cv2.dilate(body, wider), np.uint8)
    out = np.zeros_like(strand)
    for label in range(1, count):
        part = (labels == label).astype(np.uint8)
        if (part & near).any():
            out |= part
    return np.asarray(strand & np.asarray(cv2.dilate(out, wider), np.uint8), np.uint8)


def _largest(mask: Pixels) -> Pixels:
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    if count <= 1:
        return np.asarray(mask, np.uint8)
    return np.asarray(labels == 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA])), np.uint8)


def _box_name(key: str) -> str:
    return f"cut-outs/box-{hashlib.sha256(file_store.read(key)).hexdigest()[:24]}.json"


def remember_box(key: str, box: tuple[float, float, float, float]) -> None:
    """Keep the main part's box for the photo at `key` (a worn or held photo's cut): its
    cut-out is then always made around that box."""
    file_store.save(_box_name(key), json.dumps(list(box)).encode())


def saved_box(key: str) -> tuple[float, float, float, float] | None:
    name = _box_name(key)
    if not file_store.exists(name):
        return None
    left, top, right, bottom = (float(v) for v in json.loads(file_store.read(name)))
    return left, top, right, bottom


# Prototype: the product is laid on the canvas with its strand (chain, cord) as the photo shows
# it out to this share of the main part's size on each side, so the picture model continues the
# real strand instead of inventing how the product hangs (a ring or loop it doesn't have).
STRAND_AROUND = 3.0
STRAND_MARGIN = 1.0


def laying_mask(key: str, soft: Pixels, body: Pixels) -> Pixels:
    """The soft mask to lay the photo at `key` with: for a worn or held photo's cut, the
    product's own soft mask plus the thin strand pieces that leave it, from a wider cut-out
    (no skin or cloth: only pieces touching the product); `soft` otherwise. Either way only the
    product's body and its strand are laid (`product_only`)."""
    box = saved_box(key)
    if box is None:
        return product_only(soft, body)
    return product_only(_with_strand_ends(key, box, soft, body), body)


# A piece outside the body with more than this share of it thicker than a strand is a blob.
BLOB_SHARE = 0.5
# A piece whose area is more than this many times its widest width squared is long: a strand.
LONG = 6.0
# Pixels around a solid piece that its soft edge spans.
SOFT_EDGE = 7


def product_only(lay: Pixels, body: Pixels) -> Pixels:
    """`lay` without what the cut-out took that is neither the product's body nor its strand: a
    solid piece apart from the body, compact, and mostly thicker than a strand (STRAND_SHARE of
    the body's thickest part, the line `rigid` draws between a strand and the product), such as
    a reflection on the floor under the product or a stand, is not laid, with its soft edge.
    Laid, the picture model draws such a piece as part of the product. A piece touching the
    body is kept (at a small cut a strand's links read as thick), and so is a long one (a fine
    chain with a gap to the body)."""
    solid = (lay > SOLID).astype(np.uint8)
    real = (body > 127).astype(np.uint8)
    if not real.any():
        return lay
    thickest = 2 * float(cv2.distanceTransform(real, cv2.DIST_L2, 5).max())
    disk = _disk(max(3, int(round(thickest * STRAND_SHARE)) | 1))
    count, labels = cv2.connectedComponents(solid & (1 - real))
    near = cv2.dilate(real, np.ones((5, 5), np.uint8))
    dropped = np.zeros(lay.shape, np.uint8)
    for label in range(1, count):
        piece = (labels == label).astype(np.uint8)
        if (piece & near).any():
            continue
        # A strand (with a bail or clasp on it) is mostly thin, or long next to its width
        # (a fine chain at a small size); a blob is mostly thick and compact.
        area = int(piece.sum())
        width = 2 * float(cv2.distanceTransform(piece, cv2.DIST_L2, 5).max())
        if area > LONG * width * width:
            continue
        thick = cv2.morphologyEx(piece, cv2.MORPH_OPEN, disk)
        if int(thick.sum()) > BLOB_SHARE * area:
            dropped |= piece
    if not dropped.any():
        return lay
    edge = _disk(2 * SOFT_EDGE + 1)
    kept = cv2.dilate((solid & (1 - dropped)) | real, edge) > 0
    gone = (cv2.dilate(dropped, edge) > 0) & ~kept
    return np.asarray(np.where(gone | (dropped > 0), 0, lay), np.uint8)


def _with_strand_ends(
    key: str, box: tuple[float, float, float, float], soft: Pixels, body: Pixels
) -> Pixels:
    wide = soft_mask_in(key, box, around=STRAND_AROUND, margin=STRAND_MARGIN)
    solid = (wide > SOLID).astype(np.uint8)
    real = (body > 127).astype(np.uint8)
    count, labels = cv2.connectedComponents(solid & (1 - real))
    near = cv2.dilate(real, np.ones((5, 5), np.uint8)) > 0
    keep = np.zeros(soft.shape, bool)
    thickest = 2 * float(cv2.distanceTransform(real, cv2.DIST_L2, 5).max())
    for label in range(1, count):
        piece = labels == label
        if not (piece & near).any():
            continue
        # A strand is thin: skin or cloth the wider cut-out took is not.
        inside = piece.astype(np.uint8)
        if 2 * float(cv2.distanceTransform(inside, cv2.DIST_L2, 5).max()) > 0.5 * thickest:
            continue
        keep |= piece
    return np.asarray(np.where(keep, np.maximum(wide, soft), soft), np.uint8)


# Share of a strand's pixels, farthest in colour from the background around it, taken as its
# own colour: a thin chain's pixels are mostly blends of its metal and what was behind it.
PUREST_SHARE = 0.15
STRAND_PURE_PX = 7.0
LEAST_PURE = 0.4
# The body's outer pixels (this many wide) take their colour from the body inside them.
FRINGE = 3


def without_fringe(photo: Pixels, lay: Pixels, body: Pixels) -> Pixels:
    """The photo (RGB) with the background colour taken out of what is laid but thin: each
    strand pixel keeps its brightness and takes the colour of the strand's purest pixels (those
    least like the background around it), and the body's outer FRINGE pixels take the colour of
    the body just inside them. A silver chain photographed over skin is laid silver, a gold
    one gold, a dark cord dark."""
    lab = cv2.cvtColor(photo, cv2.COLOR_RGB2LAB).astype(np.float32)
    laid = (lay > SOLID).astype(np.uint8)
    real = (body > 127).astype(np.uint8)
    # Every pixel laid at all outside the body, its soft halo too.
    strand = (lay > 0) & (real == 0)
    out = lab.copy()
    if (strand & (laid > 0)).any():
        ring = (cv2.dilate(laid, np.ones((7, 7), np.uint8)) > 0) & (lay < 20)
        if ring.any():
            background = np.median(lab[ring], axis=0)
            pixels = lab[strand & (laid > 0)]
            far = np.linalg.norm(pixels - background, axis=1)
            purest = np.median(pixels[far >= np.quantile(far, 1 - PUREST_SHARE)], axis=0)
            # Even the purest pixels of a strand a few pixels wide are part background: taken
            # out by how thin it is (a strand STRAND_PURE_PX wide or more holds pure pixels).
            depth = cv2.distanceTransform((strand & (laid > 0)).astype(np.uint8), cv2.DIST_L2, 3)
            wide = 2 * float(np.percentile(depth[depth > 0], 95))
            share = min(1.0, max(LEAST_PURE, wide / STRAND_PURE_PX))
            colour = background[1:] + (purest[1:] - background[1:]) / share
            out[strand, 1:] = np.clip(colour, 0, 255)
    inner = cv2.erode(real, np.ones((2 * FRINGE + 1, 2 * FRINGE + 1), np.uint8))
    fringe = (real > 0) & (inner == 0)
    if inner.any() and fringe.any():
        for channel in (1, 2):
            plane = np.clip(out[:, :, channel], 0, 255).astype(np.uint8)
            # Filled from the body's inside only, never from what is around it.
            unknown = (fringe | (real == 0)).astype(np.uint8)
            filled = cv2.inpaint(plane, unknown, 3, cv2.INPAINT_TELEA)
            out[:, :, channel][fringe] = filled[fringe]
    rgb = cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB)
    return np.asarray(rgb, np.uint8)


def body_of(
    key: str, box: tuple[float, float, float, float] | None = None
) -> tuple[Pixels, Pixels]:
    """The cut-out model's soft mask of the photo at `key` and the product's body to paste
    (`rigid`); with `box` (a worn or held photo; a remembered one is used), from the cut-out
    around the main part."""
    box = box or saved_box(key)
    if box is None:
        soft = soft_mask(key)
        return soft, rigid(soft)
    soft = soft_mask_in(key, box)
    inside = (soft > 0).astype(np.uint8)
    rows, columns = np.nonzero(inside)
    edge = np.zeros_like(inside)
    if len(rows):
        top, bottom, left, right = rows.min(), rows.max(), columns.min(), columns.max()
        frame = np.zeros_like(inside)
        frame[top : bottom + 1, left : right + 1] = 1
        edge = np.asarray(frame - cv2.erode(frame, np.ones((5, 5), np.uint8)), np.uint8)
    return soft, rigid(soft, edge)


def reaches_cut_edge(key: str, body: Pixels) -> bool:
    """For a boxed cut-out (worn or held photo): whether the body still reaches where the
    cut-out was cut off, so a chain or strand stayed in it."""
    box = saved_box(key)
    if box is None or not body.any():
        return False
    height, width = body.shape
    left, top, right, bottom = box
    grow_x, grow_y = BOX_MARGIN * (right - left) * width, BOX_MARGIN * (bottom - top) * height
    x0, y0 = max(0, round(left * width - grow_x)), max(0, round(top * height - grow_y))
    x1 = min(width, round(right * width + grow_x))
    y1 = min(height, round(bottom * height + grow_y))
    inner = np.zeros_like(body)
    inner[y0 + EDGE : y1 - EDGE, x0 + EDGE : x1 - EDGE] = 1
    band = inner == 0
    solid = (body > 0).astype(np.uint8)
    # A thin part at the cut is a strand left in; the product's own thick part may reach it.
    thickest = 2 * float(cv2.distanceTransform(solid, cv2.DIST_L2, 5).max())
    core = cv2.morphologyEx(
        solid, cv2.MORPH_OPEN, _disk(max(3, round(thickest * STRAND_SHARE) | 1))
    )
    thin = (solid > 0) & ~(cv2.dilate(core, _disk(3)) > 0)
    return bool((thin & band).any())


def reaches_top_or_bottom(body: Pixels) -> bool:
    """Whether the product's body reaches the photo's top or bottom edge (cut off there)."""
    rows = np.flatnonzero(body.any(axis=1))
    return bool(len(rows)) and (rows[0] <= EDGE or rows[-1] >= body.shape[0] - 1 - EDGE)


def save_mask(mask: Pixels, name: str) -> str:
    buffer = io.BytesIO()
    PIL.Image.fromarray(mask.astype(np.uint8), mode="L").save(buffer, format="PNG")
    return file_store.save(name, buffer.getvalue())


def open_mask(key: str) -> Pixels:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as stored:
        return np.asarray(stored.convert("L"), np.uint8)
