"""Find burned-in overlays and assess whether video stills can be starting pictures."""

import hashlib
import io
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import batched

from PIL import Image as PILImage
from pydantic import BaseModel, Field

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model
from gateway.types import BlockedBySafetyFilter, Handoff, Image, ModelRequestFailed, UnusableReply

from . import notices
from .library import FrameWords, ProductSeen, WordBlock
from .models import Job

logger = logging.getLogger(__name__)
PURPOSE = "find_frame_words"
MOST_STILLS = 8
SHOWN_SIDE = 768
CANDIDATE_STEP = 0.5
CANDIDATE_SECONDS = 2.0

INSTRUCTIONS = (
    'You are shown frames of a video from a shop\'s product page, each labelled "Still N". '
    "The product is named in product_name. For each still, find every block of words, "
    "captions, subtitles, watermarks, account names, stickers, emoji or logos that were "
    "added on top of the video picture when it was edited (burned-in overlays). Words "
    "printed on the real product or its packaging, on clothes or on things in the filmed "
    "scene are not overlays. For each overlay give its box as left, top, right and bottom "
    "in percent of the still's width and height from its top left corner, a little larger "
    "than the overlay, its text, and on_product: whether the box covers any part of the "
    "product or of its packaging. Also say whether the still shows two or more video "
    "pictures at once, side by side or stacked (a split screen). A still with no overlay "
    "gets an empty list. Then say how the product is seen in the still (product_seen): "
    "clear when it is in the frame, in focus, and big enough that its shape and parts can "
    "be made out; small when it is in the frame but too small or far to make out its parts; "
    "blurred_or_hidden when it is in the frame but motion-blurred, out of focus, in glare, "
    "or mostly covered; not_in_frame when it is not in the still. And about how wide the "
    "product is, in percent of the still's width (product_width; 0 when it is not in the "
    "frame). Answer for every still."
)


class _Overlay(BaseModel):
    left: float
    top: float
    right: float
    bottom: float
    text: str
    on_product: bool

    def to_block(self) -> WordBlock:
        left, right = sorted((_percent(self.left), _percent(self.right)))
        top, bottom = sorted((_percent(self.top), _percent(self.bottom)))
        return WordBlock(
            left=left,
            top=top,
            right=right,
            bottom=bottom,
            text=" ".join(self.text.split()),
            on_product=self.on_product,
        )


class _Still(BaseModel):
    still: int = Field(description="The number in this picture's Still N label.")
    overlays: list[_Overlay]
    split_screen: bool
    product_seen: ProductSeen
    product_width: float


class _Answer(BaseModel):
    stills: list[_Still]


class _Handoff(Handoff):
    product_name: str
    stills: int


def _percent(value: float) -> float:
    return min(100.0, max(0.0, value))


def _preview(job: Job, picture: bytes) -> str:
    fingerprint = hashlib.sha256(picture).hexdigest()

    def make() -> bytes:
        with PILImage.open(io.BytesIO(picture)) as original:
            small = original.convert("RGB")
        small.thumbnail((SHOWN_SIDE, SHOWN_SIDE), PILImage.Resampling.LANCZOS)
        data = io.BytesIO()
        small.save(data, format="JPEG", quality=88)
        return data.getvalue()

    return file_store.save_once(
        f"jobs/{job.pk}/frame-words/{fingerprint}.jpg", make, whole=file_store.whole_picture
    )


def _look(job: Job, keys: Sequence[str]) -> list[FrameWords]:
    try:
        answer = call_model(
            job=job,
            purpose=PURPOSE,
            instructions=INSTRUCTIONS,
            handoff=_Handoff(
                product_name=job.product.product_name or "the product the page sells",
                stills=len(keys),
            ),
            output=_Answer,
            images=[Image(f"Still {number}", key) for number, key in enumerate(keys, 1)],
            pay_once=True,
            retry_on_safety_filter=False,
        )
    except BlockedBySafetyFilter as error:
        # A single refused still can block the sheet. Ask about the stills individually.
        if len(keys) > 1:
            return [words for key in keys for words in _look(job, [key])]
        return _unchecked(job, len(keys), error)
    except (OutsideServiceDown, UnreadableImage, ModelRequestFailed, UnusableReply) as error:
        return _unchecked(job, len(keys), error)
    judged = {}
    repeated = set()
    for answered in answer.stills:
        if answered.still in judged:
            repeated.add(answered.still)
        judged[answered.still] = answered
    words = []
    for number in range(1, len(keys) + 1):
        still = judged.get(number)
        if still is None or number in repeated:
            words.append(FrameWords(unchecked=True))
        else:
            words.append(
                FrameWords(
                    blocks=[overlay.to_block() for overlay in still.overlays],
                    split_screen=still.split_screen,
                    product_seen=still.product_seen,
                    product_width=_percent(still.product_width),
                )
            )
    if any(each.unchecked for each in words):
        _note_unchecked(job, "The answer did not uniquely identify every still.")
    return words


def _note_unchecked(job: Job, reason: str, *, refused: bool = False) -> None:
    notices.post_notice(
        job,
        notices.FRAME_WORDS if refused else notices.FRAME_WORDS_CHECK_FAILED,
        f"Video stills could not all be checked. {reason}",
        Message.Level.INFO,
    )


def _unchecked(job: Job, count: int, error: Exception) -> list[FrameWords]:
    logger.info("Job %s: could not look at %s video still(s): %s", job.pk, count, error)
    _note_unchecked(job, str(error), refused=isinstance(error, BlockedBySafetyFilter))
    return [FrameWords(unchecked=True) for _ in range(count)]


def find(job: Job, pictures: Sequence[bytes]) -> list[FrameWords]:
    """Look at up to eight stills at once, preserving their input order."""
    return [
        words
        for batch in batched(pictures, MOST_STILLS, strict=False)
        for words in _look(job, [_preview(job, picture) for picture in batch])
    ]


@dataclass(frozen=True)
class Kept:
    second: float
    picture: bytes
    words: FrameWords


def swap_for_clean(
    job: Job,
    second: float,
    candidates: Sequence[tuple[float, bytes]],
    qualifies: Callable[[FrameWords], bool],
) -> Kept | None:
    """Take the closest qualifying still without overlays, if any."""
    nearest = sorted(candidates, key=lambda pair: (abs(pair[0] - second), pair[0]))
    for batch in batched(nearest, MOST_STILLS, strict=False):
        looked = find(job, [picture for _, picture in batch])
        for (at, picture), words in zip(batch, looked, strict=True):
            if not words.unchecked and not words.blocks and qualifies(words):
                return Kept(at, picture, words)
    return None
