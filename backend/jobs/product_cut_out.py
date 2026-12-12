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


def rigid(soft: Pixels) -> Pixels:
    """0 or 255: the product without the strand (chain, cord, strap) that leads out of it.

    The body is every solid piece left when parts thinner than STRAND_SHARE of the product's
    thickest part are opened away. A thin part that is short next to the body (a link between
    parts, a tail, a prong) is product and kept whole. A long thin part is a strand: only its
    part next to the body that is clearly thicker than the strand itself (a bail, a clasp
    ring) is kept, up to where it thins to the strand."""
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
    body = np.isin(labels, 1 + np.flatnonzero(areas >= PIECE_SHARE * areas.max())).astype(np.uint8)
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
        if max(w, h) < SHORT_SHARE * body_side:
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


def body_of(key: str) -> tuple[Pixels, Pixels]:
    """The cut-out model's soft mask of the photo at `key` and the product's body to paste
    (`rigid`)."""
    soft = soft_mask(key)
    return soft, rigid(soft)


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
