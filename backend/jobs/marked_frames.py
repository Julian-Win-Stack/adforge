"""An owner's marked video frame and the close-up of each box."""

import io
import json
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from math import ceil
from pathlib import Path

from django.conf import settings
from PIL import Image, ImageDraw

from adforge.media import VIDEO_FILE_ONLY

ORANGE = "#ff5f3a"
CLOSE_UP_WIDTH = 900
_TIMEOUT = 60


@dataclass(frozen=True)
class Box:
    """A rectangle measured from the top-left as fractions of the picture."""

    x: float
    y: float
    w: float
    h: float

    def pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        """Top-left, width and height in pixels, cut back to the picture's edges."""
        left = _edge(self.x, width)
        top = _edge(self.y, height)
        return left, top, _edge(self.x + self.w, width) - left, _edge(self.y + self.h, height) - top


def _edge(fraction: float, size: int) -> int:
    return min(size, max(0, round(fraction * size)))


@dataclass(frozen=True)
class MarkedFrame:
    """JPEGs in display order and the whole picture's dimensions."""

    whole: bytes
    close_ups: tuple[bytes, ...]
    width: int
    height: int


class MarkedFrameError(Exception):
    """The video's picture could not be read."""


def mark_frame(video: Path, at: float, boxes: Sequence[Box]) -> MarkedFrame:
    """Make the whole marked picture and close-ups for the moment in the video."""
    try:
        file = str(video.resolve())
        second = _shown_second(file, at)
        cut = subprocess.run(
            [settings.FFMPEG, "-nostdin", "-v", "error", "-ss", f"{second:.6f}", *VIDEO_FILE_ONLY]
            + ["-i", file, "-map", "0:V:0", "-frames:v", "1", "-c:v", "png", "-f", "image2pipe"]
            + ["pipe:1"],
            capture_output=True,
            check=True,
            timeout=_TIMEOUT,
        )
        with Image.open(io.BytesIO(cut.stdout)) as picture:
            picture.load()
    except (OSError, subprocess.SubprocessError, ValueError, Image.DecompressionBombError) as error:
        raise MarkedFrameError("Couldn't read a picture from the marked video.") from error
    whole, close_ups = draw_marks(picture, boxes)
    return MarkedFrame(_jpeg(whole), tuple(_jpeg(crop) for crop in close_ups), *whole.size)


def _shown_second(file: str, at: float) -> float:
    """Find the frame already on screen at `at`, including the last frame at EOF."""
    probed = subprocess.run(
        [
            settings.FFPROBE,
            "-v",
            "error",
            *VIDEO_FILE_ONLY,
            "-select_streams",
            "V:0",
            "-show_frames",
        ]
        + [
            "-show_entries",
            "format=start_time:frame=best_effort_timestamp_time",
            "-of",
            "json",
            file,
        ],
        capture_output=True,
        check=True,
        timeout=_TIMEOUT,
    )
    details = json.loads(probed.stdout)
    # Playback starts at zero even if the file's first timestamp is offset.
    origin = float(details.get("format", {}).get("start_time", 0))
    seconds = [
        round(float(frame["best_effort_timestamp_time"]) - origin, 6)
        for frame in details.get("frames", [])
        if "best_effort_timestamp_time" in frame
    ]
    if not seconds:
        raise ValueError("The video has no frame timestamps.")
    return max((second for second in seconds if second <= at), default=min(seconds))


def _jpeg(picture: Image.Image) -> bytes:
    saved = io.BytesIO()
    picture.save(saved, format="JPEG", quality=95, subsampling=0)
    return saved.getvalue()


def draw_marks(
    picture: Image.Image, boxes: Sequence[Box]
) -> tuple[Image.Image, tuple[Image.Image, ...]]:
    """Draw on a copy of the frame and cut each close-up from the marked copy."""
    whole = picture.convert("RGB")
    draw = ImageDraw.Draw(whole)
    orange = max(5, whole.width // 170)
    white = max(3, whole.width // 270)
    pixel_boxes = [box.pixels(*whole.size) for box in boxes]
    for x, y, w, h in pixel_boxes:
        if not w or not h:
            continue
        left, top = x - orange // 2, y - orange // 2
        right, bottom = x + w - 1 + (orange - 1) // 2, y + h - 1 + (orange - 1) // 2
        draw.rectangle(
            (left - white, top - white, right + white, bottom + white),
            outline="white",
            width=white,
        )
        draw.rectangle((left, top, right, bottom), outline=ORANGE, width=orange)
        if left + orange <= right - orange and top + orange <= bottom - orange:
            draw.rectangle(
                (left + orange, top + orange, right - orange, bottom - orange),
                outline="white",
                width=white,
            )
    return whole, tuple(_close_up(whole, *box) for box in pixel_boxes)


def _close_up(picture: Image.Image, x: int, y: int, w: int, h: int) -> Image.Image:
    width, height = picture.size
    crop_width = min(width, max(2 * w, ceil(width / 3)))
    crop_height = min(height, max(2 * h, ceil(width / 4)))
    left = min(max(0, x + (w - crop_width) // 2), width - crop_width)
    top = min(max(0, y + (h - crop_height) // 2), height - crop_height)
    cropped = picture.crop((left, top, left + crop_width, top + crop_height))
    output_height = max(1, round(crop_height * CLOSE_UP_WIDTH / crop_width))
    return cropped.resize((CLOSE_UP_WIDTH, output_height), Image.Resampling.LANCZOS)
