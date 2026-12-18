"""Find burned-in overlays and assess whether video stills can be starting pictures."""

import hashlib
import io
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import batched

from PIL import Image as PILImage
from PIL import ImageChops, ImageFilter
from pydantic import BaseModel, Field, ValidationError

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model, edit_picture
from gateway.models import ModelCall
from gateway.types import (
    AnswerTookTooLong,
    BlockedBySafetyFilter,
    Handoff,
    Image,
    ModelRequestFailed,
    UnusableReply,
)

from . import notices
from .job_locks import ERASE_FRAME_WORDS_LOCK, one_at_a_time
from .library import FrameWords, LibraryEntry, LookFrame, ProductSeen, WordBlock, entry
from .models import Job

logger = logging.getLogger(__name__)
PURPOSE = "find_frame_words"
ERASE_CHECK_PURPOSE = "check_erased_frame_words"
MOST_STILLS = 8
SHOWN_SIDE = 768
CANDIDATE_STEP = 0.5
CANDIDATE_SECONDS = 2.0

type Box = tuple[float, float, float, float]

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


def _preview(job: Job, picture: bytes, *, shared: bool = False) -> str:
    fingerprint = hashlib.sha256(picture).hexdigest()

    def make() -> bytes:
        with PILImage.open(io.BytesIO(picture)) as original:
            small = original.convert("RGB")
        small.thumbnail((SHOWN_SIDE, SHOWN_SIDE), PILImage.Resampling.LANCZOS)
        data = io.BytesIO()
        small.save(data, format="JPEG", quality=88)
        return data.getvalue()

    folder = "frame-words/erase-checks" if shared else f"jobs/{job.pk}/frame-words"
    return file_store.save_once(f"{folder}/{fingerprint}.jpg", make, whole=file_store.whole_picture)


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


ERASE_PURPOSE = "erase_frame_words"
GROW = 0.015
ERASE_PROMPT = (
    "This is {what}. Caption words were added on top of it when it was edited: {texts}. "
    "Remove those added words and any shadow or outline they have, and fill where they were "
    "with what is behind them, so the picture looks as it did before the words were added. "
    "Change nothing else: keep every person, object, colour and the framing exactly as they "
    "are. Add no new text."
)
NOT_REAL_NOTE = (
    "burned-in words on the product: it can start a drawing, it can't be kept as the shot"
)
LEFT_NOTE = (
    "burned-in words code could not erase: it can start a drawing, it can't be kept as the shot"
)
NOT_CHECKED_NOTE = (
    "not checked for burned-in words (the vision model's filter refused it): "
    "it can start a drawing, it can't be kept as the shot"
)
ALL_OF_FRAME: Box = (0, 0, 100, 100)


class WordsRemain(Exception):
    """A video frame's burned-in words prevent using it as a real shot."""


def not_real(item: LibraryEntry) -> bool:
    """Only video frames lose real-picture eligibility because of burned-in words."""
    return rejected_reason(item) != ""


def rejected_reason(item: LibraryEntry) -> str:
    words = item.words
    if not isinstance(item.source, LookFrame) or words is None:
        return ""
    if words.remain:
        return words.erase_failure or "its burned-in words could not be erased"
    if words.unchecked:
        return "it could not be checked for burned-in words"
    if any(block.on_product for block in words.blocks):
        return "it has burned-in words on the product"
    return ""


def _where(blocks: Sequence[WordBlock]) -> str:
    places: list[str] = []
    for block in blocks:
        x = (block.left + block.right) / 2
        y = (block.top + block.bottom) / 2
        if y < 33:
            place = "top"
        elif y > 67:
            place = "bottom"
        elif x < 33:
            place = "left"
        elif x > 67:
            place = "right"
        else:
            place = "middle"
        if place not in places:
            places.append(place)
    return " and ".join(places)


def note(item: LibraryEntry) -> str:
    """The burned-in words fact on a real-picture list row."""
    words = item.words
    if not isinstance(item.source, LookFrame) or words is None:
        return ""
    if words.remain:
        return LEFT_NOTE
    if words.unchecked:
        return NOT_CHECKED_NOTE
    if not words.blocks:
        return ""
    if not_real(item):
        return NOT_REAL_NOTE
    where = _where(words.blocks)
    if words.erased:
        return f"burned-in words at the {where}: erased by code, used without them"
    return f"burned-in words at the {where}: code crops or erases them when it is used"


def _overlaps(block: WordBlock, box: Box) -> bool:
    left, top, right, bottom = box
    return block.left < right and block.right > left and block.top < bottom and block.bottom > top


def _uses_words(words: FrameWords, used_box: Box | None) -> bool:
    return any(_overlaps(block, used_box or ALL_OF_FRAME) for block in words.blocks)


def needs_erase(item: LibraryEntry, used_box: Box | None) -> bool:
    """Whether this fit can need a paid edit and should run in the background."""
    words = item.words
    return (
        isinstance(item.source, LookFrame)
        and words is not None
        and not not_real(item)
        and _uses_words(words, used_box)
        and (not words.erased or not file_store.exists(words.erased))
    )


def ready_file(job: Job, item: LibraryEntry, used_box: Box | None) -> str:
    """Return the frame for this fit, erasing captions only when its crop would show them."""
    if not isinstance(item.source, LookFrame) or item.words is None:
        return item.file
    row = job.product.library.filter(number=item.number, file=item.file)
    latest = row.first()
    if latest is not None:
        item = entry(latest)
    if reason := rejected_reason(item):
        raise WordsRemain(reason)
    if item.words is None or not _uses_words(item.words, used_box):
        return item.file

    # Multiple scenes and ads can start from the same library item. Read the saved result
    # again after acquiring the lock, since a different worker may have erased it.
    with one_at_a_time(ERASE_FRAME_WORDS_LOCK, f"{job.product_id}:{item.number}"):
        latest = row.first()
        if latest is not None:
            item = entry(latest)
        if reason := rejected_reason(item):
            raise WordsRemain(reason)
        words = item.words
        assert words is not None
        if words.erased and file_store.used(words.erased):
            return words.erased
        try:
            drawn = _drawn(job, item, words.blocks)
            erased = _mixed_file(item, drawn, words.blocks)
            _verify_erase(job, erased)
        except BlockedBySafetyFilter as error:
            reason = "the picture model's filter refused to erase its burned-in words"
            _mark_left(job, item, words, reason)
            raise WordsRemain(reason) from error
        except WordsRemain as error:
            _mark_left(job, item, words, str(error))
            raise
        row.update(words=words.model_copy(update={"erased": erased}).model_dump(mode="json"))
        notices.post_notice(
            job,
            notices.FRAME_WORDS,
            f"Library item {item.number}: burned-in words erased ({_where(words.blocks)}).",
            Message.Level.INFO,
        )
        return erased


def _mark_left(job: Job, item: LibraryEntry, words: FrameWords, reason: str) -> None:
    job.product.library.filter(number=item.number, file=item.file).update(
        words=words.model_copy(
            update={"remain": True, "erase_failure": reason, "erased": ""}
        ).model_dump(mode="json")
    )
    notices.post_notice(
        job, notices.FRAME_WORDS, f"Library item {item.number}: {reason}.", Message.Level.INFO
    )


def _drawn(job: Job, item: LibraryEntry, blocks: Sequence[WordBlock]) -> str:
    """Use the recorded picture-model output when a worker stopped after the edit was paid."""
    calls = ModelCall.objects.filter(
        job__product_id=job.product_id, purpose=ERASE_PURPOSE, handoff__pictures=[item.file]
    )
    recorded = calls.filter(outcome=ModelCall.Outcome.SUCCEEDED).first()
    if recorded is not None and recorded.output:
        return str(recorded.output["file"])
    if calls.filter(outcome=ModelCall.Outcome.STARTED).exists():
        raise WordsRemain("the earlier erase could not be confirmed after the worker stopped")
    if calls.filter(error__startswith=f"{BlockedBySafetyFilter.__name__}:").exists():
        raise WordsRemain("the picture model's filter refused to erase its burned-in words")
    texts = "; ".join(f'"{block.text}"' for block in blocks if block.text) or "a caption"
    return edit_picture(
        job=job,
        purpose=ERASE_PURPOSE,
        prompt=ERASE_PROMPT.format(what="a frame of a video", texts=texts),
        pictures=[item.file],
        keep_shape=True,
        retry_on_safety_filter=False,
    )


def _verify_erase(job: Job, erased: str) -> None:
    """Check the result once across all ads that share this product's library."""
    key = _preview(job, file_store.read(erased), shared=True)
    shown = Image("Still 1", key)
    checks = ModelCall.objects.filter(
        job__product_id=job.product_id,
        purpose=ERASE_CHECK_PURPOSE,
        images=[{"label": shown.label, "key": shown.key}],
    )
    prior = checks.order_by("created_at", "pk").first()
    unconfirmed = "the second look could not confirm that its words were gone"
    filter_refusal = f"{unconfirmed} because the vision model's filter refused it"
    if prior is None:
        try:
            answer = call_model(
                job=job,
                purpose=ERASE_CHECK_PURPOSE,
                instructions=INSTRUCTIONS,
                handoff=_Handoff(
                    product_name=job.product.product_name or "the product the page sells",
                    stills=1,
                ),
                output=_Answer,
                images=[shown],
                single_attempt=True,
                retry_on_safety_filter=False,
                save_intent=True,
            )
        except BlockedBySafetyFilter as error:
            raise WordsRemain(filter_refusal) from error
        except (
            AnswerTookTooLong,
            OutsideServiceDown,
            UnreadableImage,
            ModelRequestFailed,
            UnusableReply,
        ) as error:
            raise WordsRemain(unconfirmed) from error
    elif prior.outcome == ModelCall.Outcome.SUCCEEDED and prior.output is not None:
        try:
            answer = _Answer.model_validate(prior.output)
        except ValidationError as error:
            raise WordsRemain(unconfirmed) from error
    elif prior.error.startswith(f"{BlockedBySafetyFilter.__name__}:"):
        raise WordsRemain(filter_refusal)
    else:
        raise WordsRemain("the earlier caption check could not be confirmed")
    if len(answer.stills) != 1 or answer.stills[0].still != 1:
        raise WordsRemain(unconfirmed)
    if overlays := answer.stills[0].overlays:
        left = _where([overlay.to_block() for overlay in overlays])
        raise WordsRemain(f"words were still there after the erase ({left})")


def _mixed_file(item: LibraryEntry, drawn: str, blocks: Sequence[WordBlock]) -> str:
    stamp = hashlib.sha256(f"{item.file}:{drawn}".encode()).hexdigest()

    def make() -> bytes:
        try:
            with PILImage.open(io.BytesIO(file_store.read(item.file))) as original:
                own = original.convert("RGB")
            with PILImage.open(io.BytesIO(file_store.read(drawn))) as edit:
                altered = edit.convert("RGB").resize(own.size, PILImage.Resampling.LANCZOS)
        except (OSError, PILImage.DecompressionBombError) as error:
            raise WordsRemain("an image needed to erase its words could not be opened") from error
        result = io.BytesIO()
        _mixed(own, altered, blocks).save(result, format="PNG")
        return result.getvalue()

    return file_store.save_once(
        f"frame-words/erased-{stamp}.png", make, whole=file_store.whole_picture
    )


def _mixed(
    own: PILImage.Image, altered: PILImage.Image, blocks: Sequence[WordBlock]
) -> PILImage.Image:
    width, height = own.size
    grow_x, grow_y = width * GROW, height * GROW
    expanded = PILImage.new("L", own.size)
    core = PILImage.new("L", own.size)
    for block in blocks:
        left, top = block.left * width / 100, block.top * height / 100
        right, bottom = block.right * width / 100, block.bottom * height / 100
        expanded.paste(
            255,
            (
                max(0, round(left - grow_x)),
                max(0, round(top - grow_y)),
                min(width, round(right + grow_x)),
                min(height, round(bottom + grow_y)),
            ),
        )
        core.paste(255, (round(left), round(top), round(right), round(bottom)))
    blurred = expanded.filter(ImageFilter.GaussianBlur(min(grow_x, grow_y) / 2))
    # Keep the blur inside the grown boxes, and replace every pixel of the actual caption.
    feathered = ImageChops.darker(expanded, blurred)
    mask = ImageChops.lighter(feathered, core)
    return PILImage.composite(altered, own, mask)
