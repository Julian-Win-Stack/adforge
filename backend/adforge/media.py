"""Media properties needed when preparing a kept video for playback or a model."""

import json
import subprocess
from pathlib import Path

from django.conf import settings

# Read only the kept file. A file that is really a playlist must not fetch other links.
VIDEO_FILE_ONLY = (
    "-protocol_whitelist",
    "file",
    "-format_whitelist",
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm",
)

_FRAME_SECONDS = 120


def playback_audio_stream(file: Path, *, timeout: int) -> int | None:
    """Use the track marked as default for playback, falling back to the first audio track."""
    probed = subprocess.run(
        [settings.FFPROBE, "-v", "error", *VIDEO_FILE_ONLY, "-select_streams", "a"]
        + ["-show_entries", "stream=index:stream_disposition=default", "-of", "json", str(file)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        check=True,
    )
    streams = json.loads(probed.stdout)["streams"]
    if not streams:
        return None
    track = next((stream for stream in streams if stream["disposition"]["default"]), streams[0])
    return int(track["index"])


def failure_detail(failed: BaseException) -> str:
    """Why an ffmpeg run failed, for a developer: the end of what it said, or the error itself."""
    said = failed.stderr if isinstance(failed, subprocess.CalledProcessError) else None
    detail = said.decode(errors="replace").strip() if isinstance(said, bytes) else str(failed)
    return detail[-500:] or type(failed).__name__


def frame_jpeg(file: Path, at: float) -> bytes:
    """The frame `at` seconds into the video, as a JPEG. Raises RuntimeError when there is none."""
    ran = subprocess.run(
        [settings.FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{at:g}"]
        + [*VIDEO_FILE_ONLY, "-i", str(file), "-frames:v", "1", "-f", "image2"]
        + ["-vcodec", "mjpeg", "pipe:1"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_FRAME_SECONDS,
    )
    if ran.returncode != 0 or not ran.stdout:
        raise RuntimeError(f"ffmpeg failed: {ran.stderr.decode(errors='replace')[-2000:]}")
    return ran.stdout
