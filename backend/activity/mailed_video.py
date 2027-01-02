"""The video a shop's feedback is about, for the email that tells staff of it: the answer under
a shared link (answer_mail.py) and the answer to the Post question (staff_mail.py)."""

import logging
import tempfile
from pathlib import Path

from accounts.emails import EmailVideo
from adforge import file_store
from adforge.media import frame_jpeg
from chat.models import Attachment
from jobs.product_videos import file_duration, first_frame_time

from . import timeline

logger = logging.getLogger(__name__)

# Resend takes 40 MB an email, and an attachment grows by about 37% on its way.
MOST_BYTES = 25_000_000


def of(video: Attachment) -> EmailVideo | None:
    """The clean video, never its preview copy. None when its file is gone or can't be read:
    the email must go all the same, so nothing here raises."""
    try:
        if not file_store.exists(video.file):
            return None
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "video.mp4"
            file_store.copy_to(video.file, file)
            still = frame_jpeg(file, first_frame_time(file_duration(file) or 0))
            data = file.read_bytes() if file.stat().st_size <= MOST_BYTES else None
    except Exception:
        logger.exception("Couldn't put the video %s in an email to staff", video.file)
        return None
    name = timeline.video_name(video.ad, video.scene).capitalize()
    return EmailVideo(name=f"{name}.mp4", data=data, still=still)
