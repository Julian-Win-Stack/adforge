"""Find and prepare burned-in overlays in real photos and video stills."""

import hashlib
import io
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import batched

from PIL import Image as PILImage
from PIL import ImageChops, ImageFilter, ImageOps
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
    RefusedForMoney,
    UnusableReply,
)

from . import notices
from .job_locks import ERASE_FRAME_WORDS_LOCK, LOOK_AT_PHOTO_WORDS_LOCK, one_at_a_time
from .library import (
    CustomerPhoto,
    FrameWords,
    LibraryEntry,
    LookFrame,
    OwnerPhoto,
    PagePhoto,
    ProductSeen,
    WordBlock,
    entry,
    shown_as_it_is,
)
from .models import Job, LibraryItem

logger = logging.getLogger(__name__)
PURPOSE = "find_frame_words"
PHOTO_PURPOSE = "find_photo_words"
ERASE_CHECK_PURPOSE = "check_erased_frame_words"
PHOTO_ERASE_CHECK_PURPOSE = "check_erased_photo_words"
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


PHOTO_INSTRUCTIONS = (
    INSTRUCTIONS.replace(
        "You are shown frames of a video from a shop's product page",
        "You are shown photos from a shop's product page or sent by the shop",
    )
    .replace(
        "added on top of the video picture when it was edited (burned-in overlays).",
        "added on top of the photo when it was edited (burned-in overlays), such as a caption, "
        "a sale banner, a badge or a price.",
    )
    .replace("(a split screen)", "(a split screen or a collage)")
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
            upright = ImageOps.exif_transpose(original).convert("RGBA")
            backdrop = PILImage.new("RGBA", upright.size, "white")
            backdrop.alpha_composite(upright)
            small = backdrop.convert("RGB")
        small.thumbnail((SHOWN_SIDE, SHOWN_SIDE), PILImage.Resampling.LANCZOS)
        data = io.BytesIO()
        small.save(data, format="JPEG", quality=88)
        return data.getvalue()

    folder = "frame-words/erase-checks" if shared else f"jobs/{job.pk}/frame-words"
    return file_store.save_once(f"{folder}/{fingerprint}.jpg", make, whole=file_store.whole_picture)


def _look(job: Job, keys: Sequence[str], *, photos: bool = False) -> list[FrameWords | None]:
    try:
        answer = call_model(
            job=job,
            purpose=PHOTO_PURPOSE if photos else PURPOSE,
            instructions=PHOTO_INSTRUCTIONS if photos else INSTRUCTIONS,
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
            return [words for key in keys for words in _look(job, [key], photos=photos)]
        _note_unchecked(job, str(error), refused=True, photos=photos)
        return [FrameWords(unchecked=True)]
    except (
        OutsideServiceDown,
        UnreadableImage,
        ModelRequestFailed,
        UnusableReply,
        RefusedForMoney,
    ) as error:
        if not photos and isinstance(error, RefusedForMoney):
            raise
        _note_unchecked(job, str(error), photos=photos)
        return [None if photos else FrameWords(unchecked=True) for _ in keys]
    judged = {}
    repeated = set()
    for answered in answer.stills:
        if answered.still in judged:
            repeated.add(answered.still)
        judged[answered.still] = answered
    words: list[FrameWords | None] = []
    for number in range(1, len(keys) + 1):
        still = judged.get(number)
        if still is None or number in repeated:
            words.append(None if photos else FrameWords(unchecked=True))
        else:
            words.append(
                FrameWords(
                    blocks=[overlay.to_block() for overlay in still.overlays],
                    split_screen=still.split_screen,
                    product_seen=still.product_seen,
                    product_width=_percent(still.product_width),
                )
            )
    if any(each is None or each.unchecked for each in words):
        _note_unchecked(job, "The answer did not uniquely identify every still.", photos=photos)
    return words


def _note_unchecked(job: Job, reason: str, *, refused: bool = False, photos: bool = False) -> None:
    source = "Library photos" if photos else "Video stills"
    logger.info("Job %s: %s could not all be checked: %s", job.pk, source, reason)
    notices.post_notice(
        job,
        notices.FRAME_WORDS if refused else notices.FRAME_WORDS_CHECK_FAILED,
        f"{source} could not all be checked. {reason}",
        Message.Level.INFO,
    )


def find(job: Job, pictures: Sequence[bytes]) -> list[FrameWords]:
    """Look at up to eight stills at once, preserving their input order."""
    return [
        words or FrameWords(unchecked=True)
        for batch in batched(pictures, MOST_STILLS, strict=False)
        for words in _look(job, [_preview(job, picture) for picture in batch])
    ]


def is_photo(item: LibraryEntry) -> bool:
    return isinstance(item.source, (PagePhoto, CustomerPhoto)) or (
        isinstance(item.source, OwnerPhoto) and item.file == item.source.original
    )


def look_at_photos(job: Job, items: Sequence[LibraryEntry]) -> bool:
    """Save the caption check for the listed page, customer and original owner photos."""
    candidates = [item for item in items if item.words is None and is_photo(item)]
    if not candidates:
        return False
    with one_at_a_time(LOOK_AT_PHOTO_WORDS_LOCK, str(job.product_id)):
        pending = {
            row.number: row
            for row in job.product.library.filter(
                number__in=[item.number for item in candidates], words__isnull=True
            )
        }
        previews: list[tuple[LibraryItem, str]] = []
        for item in candidates:
            row = pending.get(item.number)
            if row is None or row.file != item.file:
                continue
            try:
                if (data := file_store.read_if_kept(item.file)) is not None:
                    previews.append((row, _preview(job, data)))
            except (OSError, PILImage.DecompressionBombError) as error:
                _note_unchecked(job, f"Library photo {item.number}: {error}", photos=True)
        for batch in batched(previews, MOST_STILLS, strict=False):
            checked = _look(job, [key for _, key in batch], photos=True)
            for (row, _), words in zip(batch, checked, strict=True):
                if words is None:
                    continue
                saved = LibraryItem.objects.filter(
                    pk=row.pk, file=row.file, words__isnull=True
                ).update(words=words.model_dump(mode="json"))
                if saved and words.blocks:
                    notices.post_notice(
                        job,
                        notices.FRAME_WORDS,
                        f"Library photo {row.number} has burned-in words ({_where(words.blocks)}).",
                        Message.Level.INFO,
                    )
    # Reload even if another reader saved the verdict while this call waited for the lock.
    return True


def draw_source_words(job: Job, item: LibraryEntry) -> LibraryEntry:
    """Read or fill the overlay check before a drawing model sees a real source in full."""
    if item.words is not None:
        return item
    row = job.product.library.filter(number=item.number, file=item.file)
    if is_photo(item):
        look_at_photos(job, [item])
    elif isinstance(item.source, LookFrame):
        with one_at_a_time(LOOK_AT_PHOTO_WORDS_LOCK, str(job.product_id)):
            if row.filter(words__isnull=True).exists():
                try:
                    if data := file_store.read_if_kept(item.file):
                        (words,) = find(job, [data])
                        row.filter(words__isnull=True).update(words=words.model_dump(mode="json"))
                except (OSError, PILImage.DecompressionBombError) as error:
                    _note_unchecked(job, f"Library frame {item.number}: {error}")
    saved = row.first()
    return entry(saved) if saved is not None else item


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
# Told when a fitted starting picture keeps a shop photo's burned-in words: those were added by
# whoever made the photo (callouts, captions, badges), so filming cannot hold them.
FILMED_WORDS = (
    "Added words like these don't survive filming: a camera move carries words near the "
    "edges out of the frame, and the video model redraws small letters in every frame. "
    "Before you film from this picture, erase them from it and write those words on the "
    "words page, which draws them sharp over the moving clip."
)
PHOTO_ON_PRODUCT_NOTE = (
    "Burned-in words on the product ({where}): code can't remove them, so a shot kept "
    "from this picture shows them unless the part you use leaves them out."
)
PHOTO_LEFT_NOTE = (
    "Burned-in words ({where}) that code could not erase: a shot kept from this picture "
    "shows them unless the part you use leaves them out."
)
PHOTO_NOT_CHECKED_NOTE = (
    "Not checked for burned-in words (the vision model's filter refused the look): "
    "look at the picture yourself before you keep it."
)
WORDS_IN_PICTURE = (
    "Library item {number}'s burned-in words ({where}) are in this picture: "
    "code could not remove them. " + FILMED_WORDS
)
SOURCE_PHOTO_WORDS = (
    "The source used from library item {number} still shows burned-in words ({where}). "
    + FILMED_WORDS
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
    photo = is_photo(item)
    if words is None or (not photo and not isinstance(item.source, LookFrame)):
        return ""
    if shown_as_it_is(item):
        return ""
    if photo:
        if words.unchecked:
            return PHOTO_NOT_CHECKED_NOTE
        if words.remain:
            return PHOTO_LEFT_NOTE.format(where=_where(words.blocks)) if words.blocks else ""
        if on_product := [block for block in words.blocks if block.on_product]:
            return PHOTO_ON_PRODUCT_NOTE.format(where=_where(on_product))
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


def _kept_words(words: FrameWords, used_box: Box | None) -> list[WordBlock]:
    box = used_box or ALL_OF_FRAME
    return [block for block in words.blocks if _overlaps(block, box)]


def _can_erase(item: LibraryEntry, used_box: Box | None) -> bool:
    words = item.words
    return bool(
        (is_photo(item) or isinstance(item.source, LookFrame))
        and words is not None
        and not words.remain
        and not words.unchecked
        and not not_real(item)
        # The words on a screen or a page are what the picture shows.
        and not shown_as_it_is(item)
        and any(not block.on_product for block in _kept_words(words, used_box))
    )


def needs_erase(item: LibraryEntry, used_box: Box | None) -> bool:
    """Whether this fit can need a paid edit and should run in the background."""
    words = item.words
    return bool(
        words
        and _can_erase(item, used_box)
        and (not words.erased or not file_store.exists(words.erased))
    )


def _words_left(
    item: LibraryEntry, used_box: Box | None, *, erased: bool = False, source_note: bool
) -> str:
    # The words on a screen or a page are what the picture shows.
    if not is_photo(item) or item.words is None or shown_as_it_is(item):
        return ""
    if item.words.unchecked:
        return PHOTO_NOT_CHECKED_NOTE
    left = [block for block in _kept_words(item.words, used_box) if not erased or block.on_product]
    template = SOURCE_PHOTO_WORDS if source_note else WORDS_IN_PICTURE
    return template.format(number=item.number, where=_where(left)) if left else ""


def _ready_without_edit(
    item: LibraryEntry, used_box: Box | None, *, source_note: bool
) -> tuple[str, str] | None:
    if reason := rejected_reason(item):
        raise WordsRemain(reason)
    if not _can_erase(item, used_box):
        return item.file, _words_left(item, used_box, source_note=source_note)
    if item.words and item.words.erased and file_store.used(item.words.erased):
        return item.words.erased, _words_left(item, used_box, erased=True, source_note=source_note)
    return None


def ready_file(job: Job, item: LibraryEntry, used_box: Box | None) -> str:
    """Return only the source file prepared for a kept shot."""
    return ready(job, item, used_box)[0]


def ready(
    job: Job, item: LibraryEntry, used_box: Box | None, *, source_note: bool = False
) -> tuple[str, str]:
    """Return the fitted source and a fact about any photo words that remain in the used area."""
    if item.words is None or not (is_photo(item) or isinstance(item.source, LookFrame)):
        return item.file, ""
    row = job.product.library.filter(number=item.number, file=item.file)
    if latest := row.first():
        item = entry(latest)
    if prepared := _ready_without_edit(item, used_box, source_note=source_note):
        return prepared

    # Multiple scenes and ads can start from the same item. The saved edit and verdict
    # belong to the library row, so check both again after acquiring its lock.
    with one_at_a_time(ERASE_FRAME_WORDS_LOCK, f"{job.product_id}:{item.number}"):
        if latest := row.first():
            item = entry(latest)
        if prepared := _ready_without_edit(item, used_box, source_note=source_note):
            return prepared
        words = item.words
        assert words is not None
        try:
            erased = _erase_and_check(job, item, words)
        except BlockedBySafetyFilter as error:
            reason = "the picture model's filter refused to erase its burned-in words"
            _mark_left(job, item, words, reason)
            if not is_photo(item):
                raise WordsRemain(reason) from error
        except WordsRemain as error:
            _mark_left(job, item, words, str(error))
            if not is_photo(item):
                raise
        except (
            OutsideServiceDown,
            RefusedForMoney,
            ModelRequestFailed,
            UnusableReply,
            UnreadableImage,
            OSError,
        ) as error:
            if not is_photo(item):
                raise
            _mark_left(
                job, item, words, f"could not erase its burned-in words ({error})", failed=True
            )
        else:
            row.update(words=words.model_copy(update={"erased": erased}).model_dump(mode="json"))
            notices.post_notice(
                job,
                notices.FRAME_WORDS,
                f"Library item {item.number}: burned-in words erased "
                f"({_where([block for block in words.blocks if not block.on_product])}).",
                Message.Level.INFO,
            )
            return erased, _words_left(item, used_box, erased=True, source_note=source_note)
        return item.file, _words_left(item, used_box, source_note=source_note)


def _erase_and_check(job: Job, item: LibraryEntry, words: FrameWords) -> str:
    photo = is_photo(item)
    erasable = [block for block in words.blocks if not block.on_product]
    protected = [block for block in words.blocks if block.on_product]
    drawn = _drawn(job, item, erasable)
    erased = _mixed_file(item, drawn, erasable, protected)
    _verify_erase(job, erased, photo_blocks=erasable if photo else None, protected=protected)
    return erased


def _mark_left(
    job: Job, item: LibraryEntry, words: FrameWords, reason: str, *, failed: bool = False
) -> None:
    job.product.library.filter(number=item.number, file=item.file).update(
        words=words.model_copy(
            update={"remain": True, "erase_failure": reason, "erased": ""}
        ).model_dump(mode="json")
    )
    notices.post_notice(
        job,
        notices.PHOTO_WORDS_ERASE_FAILED if failed else notices.FRAME_WORDS,
        f"Library item {item.number}: {reason}.",
        Message.Level.INFO,
    )


def _drawn(job: Job, item: LibraryEntry, blocks: Sequence[WordBlock]) -> str:
    """Use the recorded picture-model output when a worker stopped after the edit was paid."""
    calls = ModelCall.objects.filter(
        job__product_id=job.product_id, purpose=ERASE_PURPOSE, handoff__pictures=[item.file]
    )
    texts = "; ".join(f'"{block.text}"' for block in blocks if block.text) or "a caption"
    what = "a shop photo" if is_photo(item) else "a frame of a video"
    prompt = ERASE_PROMPT.format(what=what, texts=texts)
    if is_photo(item):
        calls = calls.filter(handoff__prompt=prompt)
    recorded = calls.filter(outcome=ModelCall.Outcome.SUCCEEDED).first()
    if recorded is not None and recorded.output:
        return str(recorded.output["file"])
    if calls.filter(outcome=ModelCall.Outcome.STARTED).exists():
        raise WordsRemain("the earlier erase could not be confirmed after the worker stopped")
    if calls.filter(error__startswith=f"{BlockedBySafetyFilter.__name__}:").exists():
        raise WordsRemain("the picture model's filter refused to erase its burned-in words")
    return edit_picture(
        job=job,
        purpose=ERASE_PURPOSE,
        prompt=prompt,
        pictures=[item.file],
        keep_shape=True,
        retry_on_safety_filter=False,
    )


def _verify_erase(
    job: Job,
    erased: str,
    *,
    photo_blocks: Sequence[WordBlock] | None = None,
    protected: Sequence[WordBlock] = (),
) -> None:
    """Check the result once across all ads that share this product's library."""
    key = _preview(job, file_store.read(erased), shared=True)
    shown = Image("Still 1", key)
    purpose = PHOTO_ERASE_CHECK_PURPOSE if photo_blocks is not None else ERASE_CHECK_PURPOSE
    checks = ModelCall.objects.filter(
        job__product_id=job.product_id,
        purpose=purpose,
        images=[{"label": shown.label, "key": shown.key}],
    )
    prior = checks.order_by("created_at", "pk").first()
    unconfirmed = "the second look could not confirm that its words were gone"
    filter_refusal = f"{unconfirmed} because the vision model's filter refused it"
    if prior is None:
        try:
            answer = call_model(
                job=job,
                purpose=purpose,
                instructions=PHOTO_INSTRUCTIONS if photo_blocks is not None else INSTRUCTIONS,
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
    left = [overlay.to_block() for overlay in answer.stills[0].overlays]
    if photo_blocks is not None:
        left = _unremoved_photo_words(left, photo_blocks, protected)
    if left:
        raise WordsRemain(f"words were still there after the erase ({_where(left)})")


def _word_box(block: WordBlock, *, padding: float = 0) -> Box:
    return (
        max(0.0, block.left - padding),
        max(0.0, block.top - padding),
        min(100.0, block.right + padding),
        min(100.0, block.bottom + padding),
    )


def _unremoved_photo_words(
    remaining: Sequence[WordBlock],
    erased: Sequence[WordBlock],
    protected: Sequence[WordBlock],
) -> list[WordBlock]:
    pasted = [_word_box(block, padding=GROW * 100) for block in erased]
    return [
        block
        for block in remaining
        if any(_overlaps(block, box) for box in pasted)
        and not any(
            old.left <= block.left
            and old.top <= block.top
            and old.right >= block.right
            and old.bottom >= block.bottom
            and old.text.casefold() == block.text.casefold()
            for old in protected
        )
    ]


def _image_box(bounds: Box, width: int, height: int) -> tuple[int, int, int, int]:
    left, top, right, bottom = bounds
    return (
        round(left * width / 100),
        round(top * height / 100),
        round(right * width / 100),
        round(bottom * height / 100),
    )


def _mixed_file(
    item: LibraryEntry,
    drawn: str,
    blocks: Sequence[WordBlock],
    protected: Sequence[WordBlock],
) -> str:
    stamp_source = f"{item.file}:{drawn}"
    if is_photo(item):
        stamp_source += repr((blocks, protected))
    stamp = hashlib.sha256(stamp_source.encode()).hexdigest()

    def make() -> bytes:
        try:
            with PILImage.open(io.BytesIO(file_store.read(item.file))) as original:
                upright = ImageOps.exif_transpose(original)
                mode = (
                    "RGBA" if "A" in upright.getbands() or "transparency" in upright.info else "RGB"
                )
                own = upright.convert(mode)
            with PILImage.open(io.BytesIO(file_store.read(drawn))) as edit:
                altered = ImageOps.exif_transpose(edit).convert(mode)
                altered = altered.resize(own.size, PILImage.Resampling.LANCZOS)
        except (OSError, PILImage.DecompressionBombError) as error:
            raise WordsRemain("an image needed to erase its words could not be opened") from error
        result = io.BytesIO()
        _mixed(own, altered, blocks, protected).save(result, format="PNG")
        return result.getvalue()

    return file_store.save_once(
        f"frame-words/erased-{stamp}.png", make, whole=file_store.whole_picture
    )


def _mixed(
    own: PILImage.Image,
    altered: PILImage.Image,
    blocks: Sequence[WordBlock],
    protected: Sequence[WordBlock],
) -> PILImage.Image:
    width, height = own.size
    grow_x, grow_y = width * GROW, height * GROW
    expanded = PILImage.new("L", own.size)
    core = PILImage.new("L", own.size)
    for block in blocks:
        expanded.paste(255, _image_box(_word_box(block, padding=GROW * 100), width, height))
        core.paste(255, _image_box(_word_box(block), width, height))
    blurred = expanded.filter(ImageFilter.GaussianBlur(min(grow_x, grow_y) / 2))
    # Keep the blur inside the grown boxes, and replace every pixel of the actual caption.
    feathered = ImageChops.darker(expanded, blurred)
    mask = ImageChops.lighter(feathered, core)
    for block in protected:
        mask.paste(0, _image_box(_word_box(block), width, height))
    return PILImage.composite(altered, own, mask)
