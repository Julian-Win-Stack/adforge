"""Julian's video beside his note in the founding offer's box (ticket #2116). Staff put a phone
video in on the Offer page; a worker makes the one copy every phone and browser plays, and its
first frame; the box carries their public addresses. It belongs to no chat, so no chat's copy or
cleaning touches it: its files are deleted here only, when it is replaced or removed."""

import json
import logging
import subprocess
import tempfile
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_safe

from adforge import file_store, monitoring, shared_files
from adforge.media import VIDEO_FILE_ONLY, failure_detail, playback_audio_stream
from jobs import audio_loudness, phone_labels

from .models import FounderVideo

logger = logging.getLogger(__name__)

# What a phone's video arrives as, and the end of its stored name.
TYPES = {"video/mp4": "mp4", "video/quicktime": "mov"}
_FOLDER = "founder-video/"

# The copy keeps the upload's size up to this on its short edge (Julian, Dec 25 2026: "make sure
# that the resolution is good").
_SHORT_EDGE = 1080
# On Julian's own take (1080 x 1920, 34 s) this looks like the original when paused and is 11 MB.
# The ceiling only holds back a busier picture.
# Three reference pictures, so older phones' decoders take it (H.264 level 4).
_QUALITY = ["-preset", "slow", "-refs", "3", "-crf", "23", "-maxrate", "4M", "-bufsize", "8M"]
_LUFS = -16
_THREADS = 2
_PROBE_SECONDS = 120
_TIMEOUT_SECONDS = 30 * 60
# Past this the worker was stopped halfway, and nothing will finish the copy.
_STUCK_AFTER = timedelta(seconds=_TIMEOUT_SECONDS + 5 * 60)

_NOT_A_VIDEO = "This file couldn't be read as a video. Choose another one."
_NOT_MADE = "This video couldn't be made ready. Choose it again, or another one."

# How an HDR phone video becomes ordinary colours. HLG's curve was made to be read as an ordinary
# one, so only its wider colours are brought in: tone mapping it from light levels turned Julian's
# skin red. PQ's can't be read that way, so its light levels are mapped.
_HLG = "zscale=tin=bt709:t=bt709:p=bt709:m=bt709:r=tv"
_PQ = (
    "zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=mobius:desat=2,"
    "zscale=t=bt709:m=bt709:r=tv"
)
_HDR = {"arib-std-b67": _HLG, "smpte2084": _PQ}


class _NotMade(Exception):
    """No copy could be made: `told` is what staff read."""

    def __init__(self, told: str, why: str) -> None:
        super().__init__(why)
        self.told = told


def saved() -> FounderVideo | None:
    """The video shops see now."""
    ready = FounderVideo.objects.filter(ready_at__isnull=False, removed_at=None)
    return ready.order_by("-pk").first()


def for_box() -> dict[str, Any] | None:
    """What the offer's box carries of it. The addresses are new for each video, so no browser
    plays one it kept of an older one."""
    video = saved()
    if video is None:
        return None
    return {
        "id": video.pk,
        "url": f"/shared/note/{video.token}/video.mp4",
        "still": f"/shared/note/{video.token}/still.jpg",
        "seconds": video.seconds,
    }


def state() -> dict[str, Any]:
    """For the Offer page: the saved video, whether a newer one's copy is being made, and why the
    newest upload gave none."""
    newest = FounderVideo.objects.filter(removed_at=None).order_by("-pk").first()
    waiting = newest is not None and newest.ready_at is None and not newest.problem
    stuck = waiting and newest is not None and newest.uploaded_at < timezone.now() - _STUCK_AFTER
    return {
        "saved": for_box(),
        "making": waiting and not stuck,
        "problem": _NOT_MADE if stuck else newest.problem if newest is not None else "",
    }


def put_in(upload: UploadedFile[bytes]) -> None:
    """Keeps an upload and has its copy made. The saved video stays until then; an upload still
    waiting gives way to this one."""
    video = FounderVideo()
    ending = TYPES[str(upload.content_type)]
    video.upload = file_store.save_upload(f"{_FOLDER}{video.token}-sent.{ending}", upload)
    with transaction.atomic():
        for older in FounderVideo.objects.select_for_update().filter(
            ready_at=None, removed_at=None
        ):
            _drop(older)
        video.save()
        from . import tasks

        transaction.on_commit(partial(tasks.make_founder_video.delay, video.pk))


def take_out() -> None:
    with transaction.atomic():
        for video in FounderVideo.objects.select_for_update().filter(removed_at=None):
            _drop(video)


def _drop(video: FounderVideo) -> None:
    """Its row stays, for the looks that name it; its files go once this is saved for good."""
    files = [key for key in (video.upload, video.file, video.still) if key]
    video.removed_at = timezone.now()
    video.upload = video.file = video.still = ""
    video.save()
    for key in files:
        transaction.on_commit(partial(file_store.delete, key), robust=True)


def make(video_id: int) -> None:
    """Makes the copy and still of an upload, then shows them to shops in place of the saved
    video. When it can't, the saved one stays and the Offer page says why."""
    video = FounderVideo.objects.filter(pk=video_id, ready_at=None, removed_at=None).first()
    # One the Offer page already called failed must not go live hours later.
    if video is None or video.uploaded_at < timezone.now() - _STUCK_AFTER:
        return
    made: dict[str, Any] = {}
    try:
        with tempfile.TemporaryDirectory() as folder:
            copy, still = Path(folder) / "copy.mp4", Path(folder) / "still.jpg"
            made["seconds"] = _encode(file_store.path_of(video.upload), copy, still)
            made["file"] = file_store.save_file(f"{_FOLDER}{video.token}.mp4", copy)
            made["still"] = file_store.save_file(f"{_FOLDER}{video.token}.jpg", still)
    except (_NotMade, OSError, subprocess.SubprocessError) as failed:
        told = failed.told if isinstance(failed, _NotMade) else _NOT_MADE
        monitoring.failed("founder_video_not_made", failure_detail(failed))
        FounderVideo.objects.filter(pk=video_id).update(problem=told)
        return
    with transaction.atomic():
        video = FounderVideo.objects.select_for_update().get(pk=video_id)
        gone = video.removed_at is not None
        sent, video.upload = video.upload, ""
        video.file, video.still, video.seconds = made["file"], made["still"], made["seconds"]
        if gone:  # Removed, or another one put in, while this was made.
            _drop(video)
            return
        video.ready_at = timezone.now()
        video.save()
        for older in FounderVideo.objects.select_for_update().filter(
            pk__lt=video.pk, removed_at=None
        ):
            _drop(older)
        transaction.on_commit(partial(file_store.delete, sent), robust=True)


def _encode(sent: Path, copy: Path, still: Path) -> float:
    """Writes the copy and its first frame, and answers how many seconds it plays."""
    short = f"min(1,{_SHORT_EDGE}/min(iw,ih))"
    scale = f"scale=w='trunc(iw*{short}/2)*2':h='trunc(ih*{short}/2)*2':flags=lanczos"
    colours = _HDR.get(_transfer(sent))
    picture = ",".join([scale, *([colours] if colours else []), "format=yuv420p"])
    track = playback_audio_stream(sent, timeout=_PROBE_SECONDS)
    sound = ["-an"]
    if track is not None:
        louder = audio_loudness.peak_limited_gain(_gain(sent), audio_loudness.ENCODING_PEAK_DBTP)
        sound = ["-map", f"0:{track}", "-af", louder, "-ac", "2", "-c:a", "aac", "-b:a", "160k"]
    _ffmpeg(
        [*VIDEO_FILE_ONLY, "-i", str(sent), "-map", "0:v:0", "-vf", picture]
        # A phone writes where it was filmed into the file, and this one is public.
        + ["-map_metadata", "-1", "-map_chapters", "-1", "-fpsmax", "30"]
        + ["-c:v", "libx264", *_QUALITY, "-threads", str(_THREADS), *sound]
        + ["-movflags", "+faststart", str(copy)]
    )
    made = phone_labels.probe(copy)
    if made is None or made.level > phone_labels.PHONE_LEVEL or made.seconds <= 0:
        raise _NotMade(_NOT_MADE, f"the copy came out as {made}")
    _ffmpeg(["-i", str(copy), "-frames:v", "1", "-q:v", "3", str(still)])
    return round(made.seconds, 1)


def _transfer(sent: Path) -> str:
    """How the picture's light is written, by the name ffmpeg gives it; blank when not said."""
    probed = subprocess.run(
        [settings.FFPROBE, "-v", "error", *VIDEO_FILE_ONLY, "-select_streams", "v:0"]
        + ["-show_entries", "stream=color_transfer", "-of", "json", str(sent)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_PROBE_SECONDS,
    )
    streams = json.loads(probed.stdout or b"{}").get("streams")
    if probed.returncode != 0 or not streams:
        raise _NotMade(_NOT_A_VIDEO, "ffprobe found no picture in the upload")
    return str(streams[0].get("color_transfer", ""))


def _gain(sent: Path) -> float:
    """How many dB bring the sound to an ordinary speech loudness."""
    try:
        levels = audio_loudness.measure(sent)
    except audio_loudness.MeasurementFailed:
        logger.exception("Couldn't measure the founder video's sound: it is kept as sent")
        return 0.0
    return _LUFS - levels.integrated if levels.audible else 0.0


def _ffmpeg(arguments: list[str]) -> None:
    subprocess.run(
        [settings.FFMPEG, "-nostdin", "-y", "-loglevel", "error", *arguments],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_TIMEOUT_SECONDS,
        check=True,
    )


@require_safe
def public_file(request: HttpRequest, token: str, name: str) -> HttpResponse | FileResponse:
    """GET /shared/note/<token>/video.mp4 or still.jpg, with no sign-in: the box shows signed out
    on the pay link's page and on a sent ad's."""
    video = get_object_or_404(FounderVideo, token=token, removed_at=None, ready_at__isnull=False)
    key = {"video.mp4": video.file, "still.jpg": video.still}.get(name)
    if not key:
        raise Http404
    return shared_files.send(request, key)
