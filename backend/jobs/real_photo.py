"""Fit a shop's original photo to the tall frame for a silent scene.

A crop keeps the product in frame when the photo gives it room. For an extension, the
picture model continues the background above and below. Its copy of the photo can shift or
change size, so code matches the original along both edges and bends the drawing to line
up before it blends the original pixels back into the middle."""

import io
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
import PIL.Image
import PIL.ImageChops
import PIL.ImageFilter
import PIL.ImageOps
import PIL.ImageStat

from adforge import file_store
from gateway.gateway import edit_picture
from jobs.models import Job

from .assembly import FRAME_HEIGHT, FRAME_WIDTH

TALL = FRAME_WIDTH / FRAME_HEIGHT
# Older tool calls without a fit choice crop only if this share of a wide photo survives.
LEAST_WIDTH_KEPT = 0.8
# How far the extended picture's shape may be from the tall frame's before the photo's
# pixels can't be laid back where they were.
SHAPE_TOLERANCE = 0.05
# The share of the shown photo height that fades into each drawn band.
FEATHER_SHARE = 0.04
# Lining the drawing up under the photo. Along each of the photo's top and bottom edges, a
# strip this share of its height, from the edge inward, is cut into this many pieces,
# and each piece is looked for in the drawing at most this share of the frame's width away:
# first in both shrunk this many times, then to the pixel.
EDGE_SHARE = 0.06
PIECES_PER_EDGE = 4
MOST_DRIFT = 0.08
SHRINK = 4
REACH = round(FRAME_WIDTH * MOST_DRIFT)
# A piece plainer than this (the spread of its colours, 0 to 255) has nothing to line up by,
# such as a clear sky or a plain backdrop: no seam can show in it either.
LEAST_DETAIL = 6.0
# A piece is found only when its best place matches it this much better than a typical place
# does (its mean difference at most this share of the typical one). A direction (across, or up
# and down) is trusted only when moving off the best place by a few pixels that way spoils the
# match at least this share as much as moving the other way does: a line running across
# matches just as well moved along itself, so it says how far up or down it is, not across.
FOUND_SHARE = 0.4
SURE_SHARE = 0.3
# The pieces along one edge must agree to this many pixels on how far up or down the copy is
# (a copy is moved or resized as a whole); pieces that disagree matched by chance, and the edge
# is left as drawn.
MOST_SPREAD = 8
# A copy off by less than this many pixels all along the edges is left as drawn: a seam that
# small doesn't show, and a match is only sure to a pixel or two.
LEAST_OFF = 2.5

EXTEND_PROMPT = (
    "Image 1 is a product photo placed in the middle of a tall frame, with empty grey bands "
    "above and below it. Fill only the empty bands: continue the photo's own background, "
    "surface, light and colours outward, seamlessly, so the whole frame reads as one tall "
    "photo. Add no new objects, no text, no people and no second product. Leave the photo in "
    "the middle exactly as it is."
)


class PhotoNotFitted(Exception):
    """The photo can't be fitted to the tall frame; the message says why."""


class PixelsNotPasted(Exception):
    """The extended picture came back in a shape the photo's pixels can't be laid back on."""


class OriginalNotReadable(Exception):
    """The close frame cannot reuse the original photo's pixels."""


FitMethod = Literal["cropped", "extended"]
FitChoice = Literal["crop", "extend"]
Edge = Literal["top", "bottom"]
type Box = tuple[int, int, int, int]


@dataclass(frozen=True)
class Fitted:
    """The starting picture made from the photo, and how: "cropped" by code alone, or
    "extended" by the picture model with the photo's pixels pasted back. `unaligned` names the
    photo's edges ("top", "bottom") along which the drawing's copy of the photo could not be
    found, so it was pasted where the picture model drew it and a seam may show there."""

    file: str
    how: FitMethod
    unaligned: tuple[Edge, ...] = ()
    prompt: str = ""
    feather: int | None = None


@dataclass(frozen=True)
class DetailSource:
    """The full-size photo and how it was placed in the starting frame."""

    picture: PIL.Image.Image
    how: FitMethod
    focus_x: int
    focus_y: int
    feather: int | None = None


@dataclass(frozen=True)
class DetailCrop:
    """Native photo coordinates and the rows they replace within the fitted frame."""

    original_box: Box
    top: int
    bottom: int


def needs_extension(photo: str, method: FitChoice) -> bool:
    """Whether an explicit fit choice will ask the picture model to add any pixels."""
    if method == "crop":
        return False
    try:
        width, height = opened(photo).size
    except OSError, PIL.Image.DecompressionBombError:
        # Let fit give the reason for a photo it cannot open.
        return False
    return width / height > TALL


def extension_edges(photo: str) -> tuple[Edge, ...]:
    """Edges beside which the tall frame leaves room for an extension band."""
    try:
        picture = opened(photo)
    except OSError, PIL.Image.DecompressionBombError:
        return ()
    return _band_edges(_shown_height(picture))


def _band_edges(height: int) -> tuple[Edge, ...]:
    missing = FRAME_HEIGHT - height
    if missing > 1:
        return ("top", "bottom")
    return ("bottom",) if missing == 1 else ()


def detail_source(
    key: str, how: FitMethod, focus_x: int, focus_y: int, *, feather: int | None = None
) -> DetailSource:
    """The photo at `key` placed as the starting frame placed it, so a close frame is cut from,
    and counts, the photo's own pixels whatever its size. `key` may also be a copy of that
    photo at another size: the placement is kept in proportions of the picture."""
    try:
        original = opened(key)
    except (OSError, PIL.Image.DecompressionBombError) as error:
        raise OriginalNotReadable(str(error)) from error
    return DetailSource(original, how, focus_x, focus_y, feather)


def detail_crop(box: Box, source: DetailSource) -> DetailCrop | None:
    """Map the fitted crop to the original pixels we can paste back into it."""
    picture = source.picture
    left, top, right, bottom = box
    if source.how == "cropped":
        x, y, end_x, end_y = _crop_box(picture.size, source.focus_x, source.focus_y)
        kept_width, kept_height = end_x - x, end_y - y
        original_box = (
            x + round(left * kept_width / FRAME_WIDTH),
            y + round(top * kept_height / FRAME_HEIGHT),
            x + round(right * kept_width / FRAME_WIDTH),
            y + round(bottom * kept_height / FRAME_HEIGHT),
        )
        return DetailCrop(original_box, top, bottom)

    shown_height = _shown_height(picture)
    shown_top = (FRAME_HEIGHT - shown_height) // 2
    # Saved extensions without a feather width used the old fixed-row mask.
    feather = source.feather if source.feather is not None else min(24, shown_height // 10)
    photo_top = max(top, shown_top + feather)
    photo_bottom = min(bottom, shown_top + shown_height - feather)
    if photo_top >= photo_bottom:
        return None

    original_box = (
        round(left * picture.width / FRAME_WIDTH),
        round((photo_top - shown_top) * picture.height / shown_height),
        round(right * picture.width / FRAME_WIDTH),
        round((photo_bottom - shown_top) * picture.height / shown_height),
    )
    return DetailCrop(original_box, photo_top, photo_bottom)


def sharpen_detail(close: PIL.Image.Image, box: Box, source: DetailSource) -> PIL.Image.Image:
    """Restore original photo pixels, leaving drawn bands and their feathered seams intact."""
    details = detail_crop(box, source)
    if details is None:
        return close
    _, top, _, bottom = box
    out_top = round((details.top - top) * close.height / (bottom - top))
    out_bottom = round((details.bottom - top) * close.height / (bottom - top))
    sharp = source.picture.crop(details.original_box).resize(
        (close.width, out_bottom - out_top), PIL.Image.Resampling.LANCZOS
    )
    close.paste(sharp, (0, out_top))
    return close


def fit(
    job: Job,
    photo: str,
    focus_x: int = 50,
    focus_y: int = 50,
    extended: str | None = None,
    *,
    method: FitChoice | None = None,
    continues_above: str = "",
    continues_below: str = "",
    on_drawing: Callable[[], None] | None = None,
    before_extension: Callable[[str], None] | None = None,
    checkpoint_key: str | None = None,
) -> Fitted:
    """The photo at `photo` fitted to the tall frame: cropped around `focus_x`, `focus_y`
    (percent of its width and height) or extended with drawn bands. Old calls without a
    choice use the former width rule. `extended` reuses bands previously drawn for the call."""
    picture = opened_or_raise(photo, PhotoNotFitted, "the photo file")
    box = _fit_crop_box(picture.size, method, focus_x, focus_y)
    if box is not None:
        return Fitted(_tall(picture.crop(box), checkpoint_key=checkpoint_key), "cropped")
    prompt = EXTEND_PROMPT
    if continues_above and continues_below:
        prompt += f"\nAbove the photo: {continues_above}\nBelow the photo: {continues_below}"
    file, unaligned = _extended(
        job,
        picture,
        extended,
        prompt,
        on_drawing=on_drawing,
        before_extension=before_extension,
        checkpoint_key=checkpoint_key,
    )
    return Fitted(
        file,
        "extended",
        unaligned=unaligned,
        prompt=prompt,
        feather=feather_rows(_shown_height(picture)),
    )


def _extended(
    job: Job,
    picture: PIL.Image.Image,
    drawn_before: str | None,
    prompt: str,
    *,
    on_drawing: Callable[[], None] | None = None,
    before_extension: Callable[[str], None] | None = None,
    checkpoint_key: str | None = None,
) -> tuple[str, tuple[Edge, ...]]:
    """`picture` whole across the tall frame's width, the bands above and below drawn by the
    picture model (or `drawn_before`) and lined up under it, and its own pixels pasted back
    over the middle; with the edges along which the drawing could not be lined up."""
    shown = _across(picture)
    top = (FRAME_HEIGHT - shown.height) // 2
    key = drawn_before
    if key is None:
        canvas = PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (128, 128, 128))
        canvas.paste(shown, (0, top))
        canvas_file = save_picture(canvas, "real-photo-canvas.png")
        if before_extension is not None:
            before_extension(prompt)
        if on_drawing is not None:
            on_drawing()
        key = edit_picture(
            job=job,
            purpose="extend_real_photo",
            prompt=prompt,
            pictures=[canvas_file],
            keep_shape=True,
        )
    drawn = opened_or_raise(key, PixelsNotPasted, "the extended picture")
    if abs(drawn.width / drawn.height - TALL) > SHAPE_TOLERANCE:
        raise PixelsNotPasted(f"the extended picture came back {drawn.width}x{drawn.height}")
    drawn = drawn.resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS)
    drawn, unaligned = _lined_up(drawn, shown, top)
    drawn.paste(shown, (0, top), _feathered(shown.height))
    visible = _band_edges(shown.height)
    return (
        save_picture(drawn, "real-photo-extended.png", checkpoint_key=checkpoint_key),
        tuple(edge for edge in unaligned if edge in visible),
    )


@dataclass(frozen=True)
class _Found:
    """Where one piece of the photo's edge strip was found in the drawing: the drawing's copy
    is `dx`, `dy` pixels off the photo there (None: not sure that way), around column `x`."""

    x: float
    dx: float | None
    dy: float | None


type _Offset = tuple[float, float]  # across, up and down


def _lined_up(
    drawn: PIL.Image.Image, shown: PIL.Image.Image, top: int
) -> tuple[PIL.Image.Image, tuple[Edge, ...]]:
    """`drawn` bent so its copy of `shown` (pasted from row `top`) lies under it along the
    photo's top and bottom edges, the bands' outer edges kept where they are; with the edges
    along which the copy could not be found (each left as drawn)."""
    height = shown.height
    strip = max(SHRINK * 8, round(height * EDGE_SHARE))
    if height < 3 * strip:
        return drawn, ()
    grey_drawn = drawn.convert("L")
    rows: dict[Edge, int] = {"top": top, "bottom": top + height - strip}
    found: dict[Edge, list[_Found]] = {}
    unaligned: list[Edge] = []
    for edge, row in rows.items():
        pieces = _pieces_found(grey_drawn, shown, top, row, strip)
        if pieces is None:
            unaligned.append(edge)
        found[edge] = pieces or []
    # The drawing is bent between columns at the pieces found, so each piece's own offset is
    # undone where it was found, whatever the others' (two strands crossing the edge may
    # each be off their own way).
    columns = sorted(
        {0, FRAME_WIDTH, *(round(piece.x) for each in found.values() for piece in each)}
    )
    across = {edge: _along(pieces, columns, across=True) for edge, pieces in found.items()}
    up_down = {edge: _along(pieces, columns, across=False) for edge, pieces in found.items()}
    # Measured through the middle of each strip; carried on to the photo's very edges along
    # the change from one strip to the other, as a copy drawn bigger or smaller is off by
    # more the farther from its middle.
    middles = {edge: row + strip / 2 for edge, row in rows.items()}
    for direction in (across, up_down):
        upper, lower = direction["top"], direction["bottom"]
        if upper is not None and lower is not None:
            direction["top"], direction["bottom"] = _carried_to_the_edges(
                upper, lower, middles, top, top + height
            )
    nothing = [0.0] * len(columns)
    offsets = {
        edge: list(zip(across[edge] or nothing, up_down[edge] or nothing, strict=True))
        for edge in rows
    }
    if all(abs(value) < LEAST_OFF for each in offsets.values() for at in each for value in at):
        return drawn, tuple(unaligned)
    bent = _bent(drawn, top, top + height, columns, offsets["top"], offsets["bottom"])
    return bent, tuple(unaligned)


def _carried_to_the_edges(
    upper: list[float], lower: list[float], middles: dict[Edge, float], top: int, bottom: int
) -> tuple[list[float], list[float]]:
    """Offsets measured at the strips' `middles` carried on to the photo's `top` and `bottom`
    rows along the change between them."""
    span = middles["bottom"] - middles["top"]
    before, after = middles["top"] - top, bottom - middles["bottom"]
    changes = [(low - up) / span for up, low in zip(upper, lower, strict=True)]
    return (
        [up - change * before for up, change in zip(upper, changes, strict=True)],
        [low + change * after for low, change in zip(lower, changes, strict=True)],
    )


def _along(pieces: Sequence[_Found], columns: Sequence[int], *, across: bool) -> list[float] | None:
    """How far off the drawing is at each of `columns`, across or up and down, from the
    pieces sure of it: straight between them, held beyond the outer ones; None if none is."""
    points = sorted(
        (piece.x, value)
        for piece in pieces
        if (value := piece.dx if across else piece.dy) is not None
    )
    if not points:
        return None
    values = []
    for column in columns:
        if column <= points[0][0]:
            values.append(points[0][1])
        elif column >= points[-1][0]:
            values.append(points[-1][1])
        else:
            (x0, v0), (x1, v1) = next(
                (left, right)
                for left, right in zip(points, points[1:], strict=False)
                if left[0] <= column <= right[0]
            )
            values.append(v0 + (v1 - v0) * (column - x0) / (x1 - x0))
    return values


def _pieces_found(
    drawn: PIL.Image.Image, shown: PIL.Image.Image, top: int, row: int, strip: int
) -> list[_Found] | None:
    """Where each piece of the photo's strip from frame row `row`, `strip` rows tall, lies in
    the (grey) drawing; None when some piece has detail to be found by and none was found
    for sure, or the pieces found disagree."""
    small_drawn = drawn.resize(
        (FRAME_WIDTH // SHRINK, FRAME_HEIGHT // SHRINK), PIL.Image.Resampling.BOX
    )
    found: list[_Found] = []
    detailed = False
    # Kept in from the sides by the reach, so every place a piece is looked for is drawn.
    width = (FRAME_WIDTH - 2 * REACH) // PIECES_PER_EDGE
    for piece in range(PIECES_PER_EDGE):
        left = REACH + piece * width
        box = (left, row, left + width, row + strip)
        own = shown.crop((box[0], box[1] - top, box[2], box[3] - top))
        if max(PIL.ImageStat.Stat(own).stddev) < LEAST_DETAIL:
            continue
        detailed = True
        place = _place(small_drawn, own.convert("L"), box)
        if place is not None and (place.dx is not None or place.dy is not None):
            found.append(_place_refined(drawn, own.convert("L"), box, place))
    up_down = [piece.dy for piece in found if piece.dy is not None]
    if up_down:
        middle = statistics.median(up_down)
        if any(abs(dy - middle) > MOST_SPREAD for dy in up_down):
            return None
    if detailed and not found:
        return None
    return found


def _difference(drawn: PIL.Image.Image, own: PIL.Image.Image, box: Box) -> float:
    """How far `own` is from the drawing's pixels at `box`: their mean difference."""
    cut = drawn.crop(box)
    return float(PIL.ImageStat.Stat(PIL.ImageChops.difference(own, cut)).mean[0])


def _moved(box: Box, dx: int, dy: int) -> Box:
    return (box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy)


def _place(small_drawn: PIL.Image.Image, own: PIL.Image.Image, box: Box) -> _Found | None:
    """Where `own` (the photo's pixels at frame `box`) best matches the shrunk drawing, to
    within `SHRINK` pixels; None when no place matches it clearly better than the rest."""
    small_own = own.resize((own.width // SHRINK, own.height // SHRINK), PIL.Image.Resampling.BOX)
    left, upper = box[0] // SHRINK, box[1] // SHRINK
    small_box = (left, upper, left + small_own.width, upper + small_own.height)
    steps = range(-(REACH // SHRINK), REACH // SHRINK + 1)
    scores = {
        (dx, dy): _difference(small_drawn, small_own, _moved(small_box, dx, dy))
        for dy in steps
        for dx in steps
    }
    (best_dx, best_dy), best = min(scores.items(), key=lambda each: each[1])
    typical = statistics.median(scores.values())
    # At the edge of where it was looked for, it may lie farther still.
    if best > FOUND_SHARE * typical or max(abs(best_dx), abs(best_dy)) > steps[-1] - 2:
        return None

    def spoiled(along: Sequence[tuple[int, int]]) -> float:
        return min(scores[(best_dx + x, best_dy + y)] for x, y in along) - best

    across, up_and_down = spoiled([(-2, 0), (2, 0)]), spoiled([(0, -2), (0, 2)])
    most = max(across, up_and_down)
    sure_across = across > 0 and across >= SURE_SHARE * most
    sure_up_and_down = up_and_down > 0 and up_and_down >= SURE_SHARE * most
    # Along a line, its best place may lie anywhere: sure only one way, it is looked for that
    # way alone, the other kept at nought, so a slanting strand is matched in its own rows.
    edge = steps[-1] - 2
    if sure_across and not sure_up_and_down:
        best_dx = min(steps, key=lambda dx: scores[(dx, 0)])
        sure_across = abs(best_dx) <= edge
    elif sure_up_and_down and not sure_across:
        best_dy = min(steps, key=lambda dy: scores[(0, dy)])
        sure_up_and_down = abs(best_dy) <= edge
    return _Found(
        x=box[0] + _detail_middle(own),
        dx=SHRINK * best_dx if sure_across else None,
        dy=SHRINK * best_dy if sure_up_and_down else None,
    )


def _detail_middle(own: PIL.Image.Image) -> float:
    """The column of `own` its detail centres on: a piece is matched by its detail, so where
    the drawing is off by different amounts across it, the match says how far off it is
    there."""
    edges = own.filter(PIL.ImageFilter.FIND_EDGES)
    # Squared, as a match by mean difference is ruled by the strongest edges.
    strength = PIL.ImageChops.multiply(edges, edges)
    columns = strength.resize((own.width, 1), PIL.Image.Resampling.BOX)
    weights = list(columns.tobytes())
    total = sum(weights)
    if not total:
        return own.width / 2
    return sum(x * weight for x, weight in enumerate(weights)) / total


def _place_refined(drawn: PIL.Image.Image, own: PIL.Image.Image, box: Box, near: _Found) -> _Found:
    """`near` made exact to the pixel in the full-size drawing, its unsure directions kept
    unsure."""
    start_x, start_y = round(near.dx or 0), round(near.dy or 0)
    xs = range(start_x - SHRINK, start_x + SHRINK + 1) if near.dx is not None else [0]
    ys = range(start_y - SHRINK, start_y + SHRINK + 1) if near.dy is not None else [0]
    dx, dy = min(
        ((x, y) for y in ys for x in xs),
        key=lambda moved: _difference(drawn, own, _moved(box, *moved)),
    )
    return _Found(
        x=near.x,
        dx=float(dx) if near.dx is not None else None,
        dy=float(dy) if near.dy is not None else None,
    )


def _bent(
    drawn: PIL.Image.Image,
    photo_top: int,
    photo_bottom: int,
    columns: Sequence[int],
    top_offsets: Sequence[_Offset],
    bottom_offsets: Sequence[_Offset],
) -> PIL.Image.Image:
    """`drawn` with each pixel taken from where the drawing's copy of the photo is off by
    `top_offsets` along the photo's top edge and `bottom_offsets` along its bottom edge (one
    at each of `columns`, straight between them), the offset easing to none toward the
    frame's top and bottom edges: the bands are stretched or squeezed a little, never cut."""
    upper_band, lower_band = photo_top, FRAME_HEIGHT - photo_bottom
    none = [(0.0, 0.0)] * len(columns)
    rows = [
        (0, none, 0),
        (photo_top, top_offsets, upper_band),
        (photo_bottom, bottom_offsets, lower_band),
        (FRAME_HEIGHT, none, 0),
    ]
    margin = REACH + max(upper_band, lower_band) // 2 + 1
    padded = _mirrored(drawn, margin)

    def source(at: int, row: int, offsets: Sequence[_Offset], band: int) -> list[float]:
        dx, dy = offsets[at]
        # Never pulled farther than half the band, so the band is never turned inside out,
        # nor farther across than a piece was looked for.
        dx = min(max(dx, -REACH), REACH)
        dy = min(max(dy, -band / 2), band / 2)
        return [columns[at] + dx + margin, row + dy + margin]

    mesh = []
    for (upper, upper_offsets, upper_size), (lower, lower_offsets, lower_size) in zip(
        rows, rows[1:], strict=False
    ):
        if lower <= upper:
            continue
        for left in range(len(columns) - 1):
            right = left + 1
            quad = (
                source(left, upper, upper_offsets, upper_size)
                + source(left, lower, lower_offsets, lower_size)
                + source(right, lower, lower_offsets, lower_size)
                + source(right, upper, upper_offsets, upper_size)
            )
            mesh.append(((columns[left], upper, columns[right], lower), tuple(quad)))
    return padded.transform(
        (FRAME_WIDTH, FRAME_HEIGHT),
        PIL.Image.Transform.MESH,
        mesh,
        resample=PIL.Image.Resampling.BICUBIC,
    )


def _mirrored(picture: PIL.Image.Image, margin: int) -> PIL.Image.Image:
    """`picture` with `margin` more pixels on every side, each its nearby pixels mirrored."""
    width, height = picture.size
    padded = PIL.Image.new(picture.mode, (width + 2 * margin, height + 2 * margin))
    padded.paste(picture, (margin, margin))
    flip_across = PIL.Image.Transpose.FLIP_LEFT_RIGHT
    padded.paste(picture.crop((0, 0, margin, height)).transpose(flip_across), (0, margin))
    padded.paste(
        picture.crop((width - margin, 0, width, height)).transpose(flip_across),
        (width + margin, margin),
    )
    flip_up = PIL.Image.Transpose.FLIP_TOP_BOTTOM
    full_width = width + 2 * margin
    padded.paste(padded.crop((0, margin, full_width, 2 * margin)).transpose(flip_up), (0, 0))
    padded.paste(
        padded.crop((0, height, full_width, height + margin)).transpose(flip_up),
        (0, height + margin),
    )
    return padded


def _feathered(height: int) -> PIL.Image.Image:
    """Fade the source photo only at edges that meet a drawn band."""
    mask = PIL.Image.new("L", (FRAME_WIDTH, height), 255)
    feather = feather_rows(height)
    edges = _band_edges(height)
    for row in range(feather):
        progress = row / feather
        # Ease into and out of the blend so both ends of the fade are soft.
        value = round(255 * progress**2 * (3 - 2 * progress))
        for edge in edges:
            y = row if edge == "top" else height - 1 - row
            mask.paste(value, (0, y, FRAME_WIDTH, y + 1))
    return mask


def feather_rows(height: int) -> int:
    """How many rows at each edge of a pasted photo `height` rows tall are faded."""
    return round(height * FEATHER_SHARE)


def _across(picture: PIL.Image.Image) -> PIL.Image.Image:
    return picture.resize((FRAME_WIDTH, _shown_height(picture)), PIL.Image.Resampling.LANCZOS)


def _shown_height(picture: PIL.Image.Image) -> int:
    return max(1, round(picture.height * FRAME_WIDTH / picture.width))


def _tall(cut: PIL.Image.Image, *, checkpoint_key: str | None = None) -> str:
    return save_picture(
        cut.resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS),
        "real-photo.png",
        checkpoint_key=checkpoint_key,
    )


def _start(size: int, kept: int, centre: int) -> int:
    """Where a crop `kept` long starts along a side `size` long, centred on `centre` percent
    and kept inside the photo."""
    start = round(size * min(max(centre, 0), 100) / 100 - kept / 2)
    return min(max(start, 0), size - kept)


def used_share(
    photo: str, method: FitChoice | None, focus_x: int, focus_y: int
) -> tuple[float, float, float, float] | None:
    """The part a fit uses, as percentages of the original frame. None means all of it."""
    try:
        width, height = opened(photo).size
    except OSError, PIL.Image.DecompressionBombError:
        return None
    box = _fit_crop_box((width, height), method, focus_x, focus_y)
    if box is None:
        return None
    left, top, right, bottom = box
    return (100 * left / width, 100 * top / height, 100 * right / width, 100 * bottom / height)


def source_width(
    size: tuple[int, int], method: FitChoice | None, focus_x: int, focus_y: int
) -> int:
    """How many horizontal source pixels fill the frame with this fit."""
    crop = _fit_crop_box(size, method, focus_x, focus_y)
    return size[0] if crop is None else crop[2] - crop[0]


def _fit_crop_box(
    size: tuple[int, int], method: FitChoice | None, focus_x: int, focus_y: int
) -> Box | None:
    width, height = size
    left, _, right, _ = box = _crop_box(size, focus_x, focus_y)
    if (
        method == "crop"
        or width / height <= TALL
        or (method is None and right - left >= width * LEAST_WIDTH_KEPT)
    ):
        return box
    return None


def _crop_box(size: tuple[int, int], focus_x: int, focus_y: int) -> Box:
    width, height = size
    if width / height <= TALL:
        kept = round(width / TALL)
        top = _start(height, kept, focus_y)
        return (0, top, width, top + kept)
    kept = round(height * TALL)
    left = _start(width, kept, focus_x)
    return (left, 0, left + kept, height)


def opened(key: str) -> PIL.Image.Image:
    """The picture at `key` upright, as a phone's note in it says, with any see-through
    background laid on white."""
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        upright = PIL.ImageOps.exif_transpose(opened).convert("RGBA")
    flat = PIL.Image.new("RGBA", upright.size, "white")
    flat.alpha_composite(upright)
    return flat.convert("RGB")


def opened_or_raise(key: str, failure: type[Exception], what: str) -> PIL.Image.Image:
    """`opened`, raising `failure` saying `what` could not be opened."""
    try:
        return opened(key)
    except (OSError, PIL.Image.DecompressionBombError) as error:
        raise failure(f"{what} could not be opened") from error


def save_picture(picture: PIL.Image.Image, name: str, *, checkpoint_key: str | None = None) -> str:
    def png() -> bytes:
        out = io.BytesIO()
        picture.save(out, format="PNG")
        return out.getvalue()

    if checkpoint_key is not None:
        return file_store.save_once(checkpoint_key, png, whole=file_store.whole_picture)
    return file_store.save(name, png())


# The photo's four corners give its plain background colour. A band this share of the photo's
# height at its top or bottom reaches the product when more than `EDGE_PRODUCT_SHARE` of its
# pixels differ from that colour by over `BACKGROUND_DIFFERENCE` in some channel (0-255).
EDGE_BAND_SHARE = 0.02
BACKGROUND_DIFFERENCE = 40
EDGE_PRODUCT_SHARE = 0.03
# The photo is read at this width to judge its edges.
EDGE_READ_WIDTH = 200


def touches_top_or_bottom(photo: str) -> bool:
    """Whether something other than a plain background reaches the photo's top or bottom edge.
    For a photo of the product alone on a plain background that something is the product, and
    extending the photo would make the picture model draw more of it. Corners that differ from
    each other mean there is no plain background, so the photo counts as reaching its edges."""
    return bool(_edges_reached(photo) & {"top", "bottom"})


def touches_left_or_right(photo: str) -> bool:
    """Whether something other than a plain background reaches the photo's left or right edge,
    read as `touches_top_or_bottom` reads the top and bottom."""
    return bool(_edges_reached(photo) & {"left", "right"})


def _edges_reached(photo: str) -> set[str]:
    """The photo's edges something other than its plain background reaches: all four when its
    corners differ, none for a photo that cannot be opened (fit gives the reason)."""
    try:
        picture = opened(photo)
    except OSError, PIL.Image.DecompressionBombError:
        return set()
    small = picture.resize(
        (EDGE_READ_WIDTH, max(1, round(EDGE_READ_WIDTH * picture.height / picture.width)))
    )
    pixels = np.asarray(small, dtype=np.int16)
    corners = pixels[[0, 0, -1, -1], [0, -1, 0, -1]]
    background = np.median(corners, axis=0)
    if np.abs(corners - background).max() > BACKGROUND_DIFFERENCE:
        return {"top", "bottom", "left", "right"}
    rows = max(1, round(pixels.shape[0] * EDGE_BAND_SHARE))
    columns = max(1, round(pixels.shape[1] * EDGE_BAND_SHARE))

    def reached(band: np.ndarray) -> bool:
        unlike = np.abs(band - background).max(axis=2) > BACKGROUND_DIFFERENCE
        return bool(unlike.mean() > EDGE_PRODUCT_SHARE)

    bands = {
        "top": pixels[:rows],
        "bottom": pixels[-rows:],
        "left": pixels[:, :columns],
        "right": pixels[:, -columns:],
    }
    return {edge for edge, band in bands.items() if reached(band)}


def cut_instead_of_extended(photo: str, alone: str, method: FitChoice | None) -> bool:
    """Whether code cuts a plain photo the call asks to extend, because its product reaches
    the photo's top or bottom edge."""
    return method == "extend" and alone == "yes" and touches_top_or_bottom(photo)
