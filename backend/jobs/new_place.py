# mypy: ignore-errors
"""New place: a plain shop photo's real product in a drawn place and light.

The photo is laid in the tall frame on grey, the picture model draws a place and light around
the product while keeping it where it is, then code finds the model's copy of the product,
cuts the real product out of the photo and pastes its own pixels over that copy, shifted
toward the drawn copy's light so the room's warmth and shadows stay on it.

Prototype (#1500)."""

from collections.abc import Callable
from dataclasses import dataclass

import cv2
import numpy as np
import PIL.Image

from gateway.gateway import edit_picture
from jobs.models import Job

from .assembly import FRAME_HEIGHT, FRAME_WIDTH
from .real_photo import PixelsNotPasted, _saved, opened

PURPOSE = "new_place_real_photo"
PROMPT = (
    "Image 1 is a tall frame with a real product photo placed in it, on grey. Keep the product "
    "exactly as it is: the same position, size and angle, every detail, every printed word and "
    "every colour. Replace the photo's plain background and all of the grey with the scene "
    "below, so the whole frame reads as one real photograph taken in that place and light. "
    "Nothing covers any part of the product. No people, no hands, no text and no second "
    "product.\nScene: "
)
# A pixel is the product when its largest channel differs from the background colour by more.
BACKGROUND_DIFFERENCE = 28
# Neighbouring pixels this close (per channel) are one smooth stretch of background or shadow.
FLOOD_STEP = 3
# Pieces of the cut-out smaller than this share of its largest piece are specks.
SPECK_SHARE = 0.03
SMALL_HOLE_SHARE = 0.002
# Lining up: sizes tried, how far the copy may have slid (share of the frame's width), and how
# much smaller the coarse search runs.
SIZES = np.arange(0.80, 1.41, 0.02)
SLIDE = round(FRAME_WIDTH * 0.08)
COARSE = 3
LEAST_POINTS = 12
MOST_ERROR = 3.0
# The room's light is carried onto the pasted pixels over this share of the frame's width.
LIGHT_SPREAD = 0.04
LIGHT_STRENGTH = 0.85
# The pasted pixels must look like the drawing's copy under them, on average over this many
# pixels, within this much (Lab units).
AGREE_SPREAD = 6.0
MOST_UNLIKE = 30.0


@dataclass(frozen=True)
class Placed:
    """Where the photo sits on the canvas: its left, top and width in frame pixels."""

    left: int
    top: int
    width: int
    height: int


@dataclass(frozen=True)
class NewPlace:
    """The starting picture and how it was made. `lined_up` False: the model's picture was kept
    as drawn and the product in it is the model's copy."""

    file: str
    prompt: str
    placed: Placed
    lined_up: bool
    shift_x: float = 0.0
    shift_y: float = 0.0
    scale: float = 1.0
    error: float | None = None
    points: int = 0
    note: str = ""


def placement(size: tuple[int, int], share: float, centre_y: int) -> Placed:
    """The photo `size` laid `share` of the frame's width wide, centred across, its middle at
    `centre_y` percent of the frame's height (kept inside the frame)."""
    width = max(1, round(FRAME_WIDTH * share))
    height = max(1, round(size[1] * width / size[0]))
    if height > FRAME_HEIGHT:
        height = FRAME_HEIGHT
        width = max(1, round(size[0] * height / size[1]))
    left = (FRAME_WIDTH - width) // 2
    top = round(FRAME_HEIGHT * min(max(centre_y, 0), 100) / 100 - height / 2)
    top = min(max(top, 0), FRAME_HEIGHT - height)
    return Placed(left, top, width, height)


def background_colour(pixels: np.ndarray) -> np.ndarray:
    corners = pixels[[0, 0, -1, -1], [0, -1, 0, -1]].astype(np.float32)
    return np.asarray(np.median(corners, axis=0))


def product_mask(photo: np.ndarray) -> np.ndarray:
    """0/255: every photo pixel unlike its plain background, specks dropped; background the
    product encloses stays background."""
    background = background_colour(photo)
    off = np.abs(photo.astype(np.float32) - background).max(axis=2) > BACKGROUND_DIFFERENCE
    # The photo's own soft cast shadow fades smoothly out of the background; the product's
    # edge is sharp. Everything reached from the photo's border by small steps is background.
    height, width = photo.shape[:2]
    reached = np.zeros((height + 2, width + 2), np.uint8)
    blurred = cv2.GaussianBlur(photo, (0, 0), 1.0)
    step = (FLOOD_STEP,) * 3
    for x, y in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
        if not reached[y + 1, x + 1]:
            cv2.floodFill(
                blurred, reached, (x, y), (0, 0, 0), step, step,
                4 | cv2.FLOODFILL_MASK_ONLY | (255 << 8),
            )
    off &= reached[1:-1, 1:-1] == 0
    mask = off.astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8))
    if count <= 1:
        return mask
    biggest = stats[1:, cv2.CC_STAT_AREA].max()
    keep = np.zeros_like(mask)
    for label in range(1, count):
        if stats[label, cv2.CC_STAT_AREA] > SPECK_SHARE * biggest:
            keep[labels == label] = 255
    # Small background-coloured spots inside the product (a white panel's speckle) are product;
    # a big enclosed opening (the inside of a ring) stays background.
    holes = (keep == 0).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(holes, connectivity=4)
    small = SMALL_HOLE_SHARE * keep.size
    for label in range(1, count):
        x, y, w, h, area = stats[label]
        touches = x == 0 or y == 0 or x + w == keep.shape[1] or y + h == keep.shape[0]
        if not touches and area < small:
            keep[labels == label] = 255
    return keep


def touches_sides(photo_key: str) -> bool:
    """Whether the product reaches the photo's left or right edge."""
    pixels = np.asarray(opened(photo_key).convert("RGB"))
    small = cv2.resize(pixels, (200, max(1, round(200 * pixels.shape[0] / pixels.shape[1]))))
    background = background_colour(small)
    off = np.abs(small.astype(np.float32) - background).max(axis=2) > 40
    band = max(1, round(small.shape[1] * 0.02))
    return bool(off[:, :band].mean() > 0.03 or off[:, -band:].mean() > 0.03)


def make(
    job: Job,
    photo_key: str,
    place_and_light: str,
    share: float,
    centre_y: int,
    *,
    drawn_before: str | None = None,
    before_drawing: Callable[[str], None] | None = None,
    on_drawing: Callable[[], None] | None = None,
    checkpoint_key: str | None = None,
) -> NewPlace:
    """The photo at `photo_key` (maybe a sharpened copy) in a drawn place and light."""
    picture = opened(photo_key)
    placed = placement(picture.size, share, centre_y)
    prompt = PROMPT + " ".join(place_and_light.split())
    key = drawn_before
    if key is None:
        canvas = PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (128, 128, 128))
        canvas.paste(
            picture.resize((placed.width, placed.height), PIL.Image.Resampling.LANCZOS),
            (placed.left, placed.top),
        )
        canvas_file = _saved(canvas, "new-place-canvas.png")
        if before_drawing is not None:
            before_drawing(prompt)
        if on_drawing is not None:
            on_drawing()
        key = edit_picture(
            job=job, purpose=PURPOSE, prompt=prompt, pictures=[canvas_file], keep_shape=True
        )
    try:
        drawn = opened(key)
    except (OSError, PIL.Image.DecompressionBombError) as error:
        raise PixelsNotPasted("the drawn picture could not be opened") from error
    drawn = drawn.resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS)
    photo = np.asarray(picture)[:, :, ::-1].copy()  # BGR for OpenCV
    scene = np.asarray(drawn)[:, :, ::-1].copy()
    mask = product_mask(photo)
    start = np.float32(
        [
            [placed.width / photo.shape[1], 0, placed.left],
            [0, placed.height / photo.shape[0], placed.top],
        ]
    )
    found = _line_up(photo, mask, scene, start)
    if found is None or not mask.any():
        note = "too few matching points" if mask.any() else "no product found in the photo"
        file = _saved(drawn, "new-place-drawn.png", checkpoint_key=checkpoint_key)
        return NewPlace(file, prompt, placed, lined_up=False, note=note)
    matrix, error, points = found
    if error > MOST_ERROR:
        file = _saved(drawn, "new-place-drawn.png", checkpoint_key=checkpoint_key)
        return NewPlace(
            file,
            prompt,
            placed,
            lined_up=False,
            error=error,
            points=points,
            note=f"line-up error {error:.1f} px",
        )
    pasted = _pasted(photo, mask, scene, matrix)
    file = _saved(
        PIL.Image.fromarray(pasted[:, :, ::-1]), "new-place.png", checkpoint_key=checkpoint_key
    )
    centre = np.float32([photo.shape[1] / 2, photo.shape[0] / 2])
    moved = (matrix[:, :2] @ centre + matrix[:, 2]) - (start[:, :2] @ centre + start[:, 2])
    scale = float(np.hypot(matrix[0, 0], matrix[1, 0]) / start[0, 0])
    return NewPlace(
        file,
        prompt,
        placed,
        lined_up=True,
        shift_x=float(moved[0]),
        shift_y=float(moved[1]),
        scale=scale,
        error=error,
        points=points,
    )


def _line_up(
    photo: np.ndarray, mask: np.ndarray, scene: np.ndarray, start: np.ndarray
) -> tuple[np.ndarray, float, int] | None:
    """Where the drawing's copy of the product lies: a matrix from photo to frame pixels, its
    median error in pixels and the points it rests on; None when it can't be found."""
    if not mask.any():
        return None
    height, width = scene.shape[:2]
    scale0 = float(start[0, 0])
    grey_scene = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
    small_scene = cv2.resize(
        grey_scene, None, fx=1 / COARSE, fy=1 / COARSE, interpolation=cv2.INTER_AREA
    )
    centre_photo = np.float32([photo.shape[1] / 2, photo.shape[0] / 2])
    centre = start[:, :2] @ centre_photo + start[:, 2]
    best: tuple[float, np.ndarray | None] = (-1.0, None)
    for size in SIZES:
        scale = scale0 * size
        trial = np.float32(
            [
                [scale, 0, centre[0] - scale * centre_photo[0]],
                [0, scale, centre[1] - scale * centre_photo[1]],
            ]
        )
        warped = cv2.warpAffine(photo, trial, (width, height), flags=cv2.INTER_AREA)
        warped_mask = cv2.warpAffine(mask, trial, (width, height), flags=cv2.INTER_AREA)
        ys, xs = np.where(warped_mask > 127)
        if len(ys) < 50:
            continue
        top, bottom = max(SLIDE, ys.min()), min(height - SLIDE, ys.max())
        left, right = max(SLIDE, xs.min()), min(width - SLIDE, xs.max())
        if bottom - top < 20 or right - left < 20:
            continue
        template = cv2.resize(
            cv2.cvtColor(warped[top:bottom, left:right], cv2.COLOR_BGR2GRAY),
            None,
            fx=1 / COARSE,
            fy=1 / COARSE,
            interpolation=cv2.INTER_AREA,
        )
        template_mask = cv2.resize(
            warped_mask[top:bottom, left:right],
            (template.shape[1], template.shape[0]),
            interpolation=cv2.INTER_AREA,
        )
        reach = SLIDE // COARSE
        y0, x0 = (top - SLIDE) // COARSE, (left - SLIDE) // COARSE
        area = small_scene[
            y0 : y0 + template.shape[0] + 2 * reach, x0 : x0 + template.shape[1] + 2 * reach
        ]
        if area.shape[0] < template.shape[0] or area.shape[1] < template.shape[1]:
            continue
        if template.std() < 1:
            continue
        scores = cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED, mask=template_mask)
        scores[~np.isfinite(scores)] = -1
        _, value, _, at = cv2.minMaxLoc(scores)
        if value > best[0]:
            dx = (at[0] + x0) * COARSE - left
            dy = (at[1] + y0) * COARSE - top
            moved = trial.copy()
            moved[0, 2] += dx
            moved[1, 2] += dy
            best = (value, moved)
    coarse = best[1]
    if coarse is None:
        return None
    sift = cv2.SIFT_create(nfeatures=40000, contrastThreshold=0.015)
    photo_points, photo_desc = sift.detectAndCompute(
        cv2.cvtColor(photo, cv2.COLOR_BGR2GRAY), cv2.dilate(mask, np.ones((25, 25), np.uint8))
    )
    scene_points, scene_desc = sift.detectAndCompute(grey_scene, None)
    if photo_desc is None or scene_desc is None:
        return None
    where = np.float32([point.pt for point in scene_points])
    sources, targets = [], []
    for point, desc in zip(photo_points, photo_desc, strict=True):
        predicted = coarse[:, :2] @ np.float32(point.pt) + coarse[:, 2]
        near = np.where(np.linalg.norm(where - predicted, axis=1) < 14)[0]
        if len(near) == 0:
            continue
        distances = np.linalg.norm(scene_desc[near] - desc, axis=1)
        nearest = int(np.argmin(distances))
        if distances[nearest] > 300:
            continue
        sources.append(point.pt)
        targets.append(where[near[nearest]])
    if len(sources) < LEAST_POINTS:
        return None
    source_array, target_array = np.float32(sources), np.float32(targets)
    matrix, inliers = cv2.estimateAffinePartial2D(
        source_array,
        target_array,
        method=cv2.RANSAC,
        ransacReprojThreshold=2.5,
        maxIters=20000,
        confidence=0.999,
    )
    if matrix is None or inliers is None or int(inliers.sum()) < LEAST_POINTS:
        return None
    kept = inliers.ravel() == 1
    errors = np.linalg.norm(
        source_array[kept] @ matrix[:, :2].T + matrix[:, 2] - target_array[kept], axis=1
    )
    return matrix.astype(np.float32), float(np.median(errors)), int(kept.sum())


def _pasted(
    photo: np.ndarray, mask: np.ndarray, scene: np.ndarray, matrix: np.ndarray
) -> np.ndarray:
    """The photo's product pixels laid over the drawing at `matrix`, shifted toward the
    drawing's light underneath."""
    height, width = scene.shape[:2]
    scale = float(np.hypot(matrix[0, 0], matrix[1, 0]))
    flags = cv2.INTER_AREA if scale < 0.7 else cv2.INTER_LANCZOS4
    warped = cv2.warpAffine(photo, matrix, (width, height), flags=flags)
    # Edge pulled in a pixel or two, then softened.
    inner = cv2.erode(mask, np.ones((3, 3), np.uint8))
    warped_mask = cv2.warpAffine(inner, matrix, (width, height), flags=cv2.INTER_AREA)
    alpha = (cv2.GaussianBlur(warped_mask, (0, 0), 1.0).astype(np.float32) / 255.0)[..., None]

    def low(values: np.ndarray, spread: float) -> np.ndarray:
        blurred = cv2.GaussianBlur(values, (0, 0), spread)
        return blurred if blurred.ndim == 3 else blurred[..., None]

    spread = max(10.0, FRAME_WIDTH * LIGHT_SPREAD)
    weight = low(alpha, spread) + 1e-3
    scene_lab = cv2.cvtColor(scene, cv2.COLOR_BGR2LAB).astype(np.float32)
    photo_lab = cv2.cvtColor(warped, cv2.COLOR_BGR2LAB).astype(np.float32)
    shift = low(scene_lab * alpha, spread) / weight - low(photo_lab * alpha, spread) / weight
    lit_lab = np.clip(photo_lab + LIGHT_STRENGTH * shift, 0, 255)
    lit = cv2.cvtColor(lit_lab.astype(np.uint8), cv2.COLOR_LAB2BGR).astype(np.float32)
    # Where the drawing shows something else over a wide patch (the photo's own cast shadow on
    # its plain background, laid over a drawn table), the drawing stays.
    unlike = cv2.GaussianBlur(np.abs(lit_lab - scene_lab).mean(axis=2), (0, 0), AGREE_SPREAD)
    agree = (unlike < MOST_UNLIKE).astype(np.uint8) * 255
    agree = cv2.morphologyEx(agree, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    alpha = alpha * (cv2.GaussianBlur(agree, (0, 0), 2.0).astype(np.float32) / 255.0)[..., None]
    return (lit * alpha + scene.astype(np.float32) * (1 - alpha)).astype(np.uint8)
