"""Cut a stretch of a video the shop owner sent into an ad's clip, as it was filmed (spec
#1608): its seconds, scaled to cover the ad's tall frame and cropped, never squashed, keeping
the part of the picture asked for, with its own sound or none."""

import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from django.conf import settings

from adforge import file_store

from .assembly import FRAME_HEIGHT, FRAME_RATE, FRAME_WIDTH, AssemblyFailed, has_sound, seconds_of

type Part = Literal["middle", "left side", "right side", "top", "bottom"]

# Where the kept frame sits in the covered picture, as ffmpeg's crop reads x and y.
_CROP_AT: dict[Part, tuple[str, str]] = {
    "middle": ("(iw-ow)/2", "(ih-oh)/2"),
    "left side": ("0", "(ih-oh)/2"),
    "right side": ("iw-ow", "(ih-oh)/2"),
    "top": ("(iw-ow)/2", "0"),
    "bottom": ("(iw-ow)/2", "ih-oh"),
}
# libx264's quality for the cut: 18 or lower looks like the source; a preset no faster than
# medium keeps the detail ffmpeg's faster presets drop.
QUALITY = "18"
PRESET = "medium"
# Shorter than one frame of the ad, a stretch shows nothing.
SHORTEST = 1 / FRAME_RATE


class CannotPlay(ValueError):
    """The stretch asked for cannot play: says why, in words for the Producer."""


class CutFailed(CannotPlay):
    """ffmpeg couldn't cut the stretch: a failure, not the seconds asked for."""


@dataclass(frozen=True)
class Stretch:
    start: float
    end: float
    # The video's own length, as ffprobe reads it.
    video_seconds: float

    @property
    def seconds(self) -> float:
        return round(self.end - self.start, 3)


def stretch(video: Path, start: float, end: float) -> Stretch:
    """The seconds asked for, the end fitted to the video's length; refuses a stretch that
    cannot play."""
    if end <= start:
        raise CannotPlay(f"the end ({end:g} s) must come after the start ({start:g} s).")
    try:
        length = round(seconds_of(video), 3)
    except (AssemblyFailed, KeyError, ValueError) as error:
        raise CannotPlay("the video can't be read.") from error
    if start >= length - SHORTEST:
        raise CannotPlay(
            f"the video is {length:g} s long, so nothing of {start:g} to {end:g} s is inside it."
        )
    kept = Stretch(start=start, end=min(end, length), video_seconds=length)
    if kept.seconds < SHORTEST:
        raise CannotPlay(
            f"{start:g} to {end:g} s is shorter than one frame of the ad ({SHORTEST:g} s)."
        )
    return kept


def has_own_sound(video: Path) -> bool:
    """Whether the video carries a sound track; one that can't be read has none to play."""
    try:
        return has_sound(video)
    except AssemblyFailed, KeyError, ValueError:
        return False


def has_room(video: Path, part: Part) -> bool:
    """Whether covering the tall frame leaves room to move toward `part`: a wide video has
    room across, a tall one up and down."""
    if part == "middle":
        return True
    width, height = _size(video)
    wide = width * FRAME_HEIGHT > height * FRAME_WIDTH
    return wide == (part in ("left side", "right side"))


def cut(video: Path, kept: Stretch, part: Part, *, sound: bool, name: str) -> str:
    """Cut `kept` from `video` at the ad's frame size and rate, keeping `part` of the
    picture, with the video's own sound only when `sound`; gives the stored file's key."""
    x, y = _CROP_AT[part]
    picture = (
        f"scale={FRAME_WIDTH}:{FRAME_HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={FRAME_WIDTH}:{FRAME_HEIGHT}:{x}:{y},setsar=1,fps={FRAME_RATE}"
    )
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "footage.mp4"
        audio = ["-c:a", "aac", "-b:a", "192k"] if sound and has_own_sound(video) else ["-an"]
        made = subprocess.run(
            [
                settings.FFMPEG,
                "-nostdin",
                "-y",
                "-loglevel",
                "error",
                "-ss",
                f"{kept.start:.3f}",
                "-t",
                f"{kept.seconds:.3f}",
                "-i",
                str(video),
                "-vf",
                picture,
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                # The owner's own footage must not look compressed (Julian, Dec 11 2026).
                "-crf",
                QUALITY,
                "-preset",
                PRESET,
                *audio,
                "-movflags",
                "+faststart",
                str(out),
            ],  # fmt: skip
            capture_output=True,
            text=True,
            timeout=600,
        )
        if made.returncode != 0 or not out.exists():
            raise CutFailed(f"the video couldn't be cut: {made.stderr.strip()[-300:]}")
        return file_store.save_file(name, out)


def _size(video: Path) -> tuple[int, int]:
    """The picture's width and height as it plays: a phone video turned a quarter keeps its
    turn as side data, and ffmpeg plays it turned."""
    probed = subprocess.run(
        [settings.FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries"]
        + ["stream=width,height:stream_side_data=rotation", "-of", "json", str(video)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    try:
        stream = json.loads(probed.stdout)["streams"][0]
        width, height = int(stream["width"]), int(stream["height"])
    except (ValueError, KeyError, IndexError) as error:
        raise CannotPlay("the video can't be read.") from error
    turned = any(
        abs(int(side.get("rotation", 0))) % 180 == 90 for side in stream.get("side_data_list", [])
    )
    return (height, width) if turned else (width, height)


def clock(seconds: float) -> str:
    """A time in the video as the owner reads it: "0:12", or "0:03.5" between seconds."""
    minutes, rest = divmod(round(seconds, 1), 60)
    whole = f"{rest:04.1f}" if rest != int(rest) else f"{int(rest):02d}"
    return f"{int(minutes)}:{whole}"
