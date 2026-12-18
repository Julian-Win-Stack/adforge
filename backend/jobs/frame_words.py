"""Burned-in caption words on a page video's frames (spec #1806, Piece 4; prototype).

Page and customer videos are often cut as social clips with words burned onto the picture.
When a video's frames are kept, one vision call finds the blocks of burned-in words or logo on
each, and whether a block lies on the product. Then, safest first:

1. a frame with words gets a clean frame of the same moment instead, when one of the
   candidates near it has none (captions change within a second or two);
2. else it is kept with its blocks stored, and a shot that uses only a part of it free of them
   (`use_shop_photo` with crop) needs nothing more;
3. else, when no block lies on the product, `ready_file` asks the picture model once to remove
   the words and code takes only the blocks' pixels from its picture; the vision call looks
   again, and the erased file is kept and reused;
4. a frame with words on the product, or words still there after the erase, is not a real
   picture (`not_real`): it can start a drawing, it can't be kept as the shot.
"""

import io
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import batched
from typing import Literal

import PIL.Image
import PIL.ImageChops
import PIL.ImageFilter
from pydantic import BaseModel, Field

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model, edit_picture
from gateway.types import BlockedBySafetyFilter, Handoff, Image

from . import notices
from .library import FrameWords, LibraryEntry, OwnerPhoto, PagePhoto, WordBlock
from .models import Job

logger = logging.getLogger(__name__)

PURPOSE = "find_frame_words"
ERASE_PURPOSE = "erase_frame_words"
# Candidates for a clean frame of the same moment: this far either side of the frame's second,
# at this step (Claude's numbers). Piece 3's sharp candidates replace these when merged.
CANDIDATE_SECONDS = 2.0
CANDIDATE_STEP = 0.5
# Stills shown in one call, and the long side they are shown at.
MOST_STILLS = 8
SHOWN_SIDE = 768
# The erase takes the model's pixels in each block grown by this share of the frame's width and
# height, feathered over half of it: tight to the words with a soft edge, since a faint patch
# showed on a plain background in the by-hand test (2 percent there).
GROW = 0.015

# From the by-hand test of Dec 17 2026 (20 frames of 8 real clips; the design thread's
# caption-test-dec17 scripts/step1.py FIND), asked for several stills at once, with packaging
# counted as the product: the picture model rewrote packaging letters inside a box.
INSTRUCTIONS = """You are shown frames of a video from a shop's product page, each labelled \
"Still N". The product is named in product_name. For each still, find every block of words, \
captions, subtitles, watermarks, account names, stickers, emoji or logos that were added on \
top of the video picture when it was edited (burned-in overlays). Words printed on the real \
product or its packaging, on clothes or on things in the filmed scene are not overlays. For \
each overlay give its box as left, top, right and bottom in percent of the still's width and \
height from its top left corner, a little larger than the overlay, its text, and on_product: \
whether the box covers any part of the product or of its packaging. Also say whether the \
still shows two or more video pictures at once, side by side or stacked (a split screen). A \
still with no overlay gets an empty list. Then say how the product is seen in the still \
(product_seen): clear when it is in the frame, in focus, and big enough that its shape and \
parts can be made out; small when it is in the frame but too small or far to make out its \
parts; blurred_or_hidden when it is in the frame but motion-blurred, out of focus, in glare, or \
mostly covered; not_in_frame when it is not in the still. And about how wide the product is, \
in percent of the still's width (product_width; 0 when it is not in the frame). Answer for \
every still."""

# Piece 18: the same look for a page photo or an owner's photo, whose words were laid on in
# editing as a video's are (captions, sale banners, badges). Same answer, same fields.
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
assert PHOTO_INSTRUCTIONS.count("photo when it was edited") == 1

# The by-hand test's erase words (scripts/step4.py), 10 of 11 erased; the overlays' texts are
# named in it.
ERASE_PROMPT = (
    "This is {what}. Caption words were added on top of it when it was edited: "
    "{texts}. Remove those added words and any shadow or outline they have, and fill where "
    "they were with what is behind them, so the picture looks as it did before the words were "
    "added. Change nothing else: keep every person, object, colour and the framing exactly as "
    "they are. Add no new text."
)

NOT_REAL_NOTE = (
    "burned-in words on the product: it can start a drawing, it can't be kept as the shot"
)
# Words the erase could not take off, or an erase or second look a filter refused (step 5).
LEFT_NOTE = (
    "burned-in words code could not erase: it can start a drawing, it can't be kept as the shot"
)
# A frame the vision model's safety filter would not look at: whether it has words is not known,
# so it is treated as words left (the design thread's finding 3, Dec 17 2026).
NOT_CHECKED_NOTE = (
    "not checked for burned-in words (the vision model's filter refused it): it can start a "
    "drawing, it can't be kept as the shot"
)

# Piece 18 changed (Julian, Dec 17 2026 11:30 PM PT): a page or owner photo is never dropped
# because of words. Told on its list line instead of the three notes above.
PHOTO_ON_PRODUCT_NOTE = (
    "Burned-in words on the product ({where}): code can't remove them, so a shot kept from this "
    "picture shows them unless the part you use leaves them out."
)
PHOTO_LEFT_NOTE = (
    "Burned-in words ({where}) that code could not erase: a shot kept from this picture shows "
    "them unless the part you use leaves them out."
)
PHOTO_NOT_CHECKED_NOTE = (
    "Not checked for burned-in words (the vision model's filter refused the look): look at the "
    "picture yourself before you keep it."
)
# The tool's answer when a kept picture holds such words in the part used.
WORDS_IN_PICTURE = (
    "Library item {number}'s burned-in words ({where}) are in this picture: code could not "
    "remove them."
)


type ProductSeen = Literal["clear", "small", "blurred_or_hidden", "not_in_frame"]


class WordsRemain(Exception):
    """The frame's burned-in words could not be taken off the part a shot uses."""


class _Block(BaseModel):
    left: float = Field(description="Percent of the still's width from its left edge.")
    top: float = Field(description="Percent of the still's height from its top edge.")
    right: float = Field(description="Percent of the still's width from its left edge.")
    bottom: float = Field(description="Percent of the still's height from its top edge.")
    text: str = Field(description="The overlay's words, or what the logo or sticker is.")
    on_product: bool = Field(
        description="Whether the box covers any part of the product or of its packaging."
    )


class _Still(BaseModel):
    still: int = Field(description="The still's number, as its label says.")
    overlays: list[_Block] = Field(description="Every burned-in overlay on it.")
    split_screen: bool = Field(description="Whether it shows two or more video pictures at once.")
    product_seen: ProductSeen = Field(description="How the product is seen in the still.")
    product_width: float = Field(
        description="About how wide the product is, in percent of the still's width; 0 when "
        "it is not in the frame."
    )


class _Found(BaseModel):
    stills: list[_Still]


class _FindHandoff(Handoff):
    product_name: str
    stills: int


def _block(found: _Block) -> WordBlock | None:
    left, right = sorted((max(0.0, min(100.0, found.left)), max(0.0, min(100.0, found.right))))
    top, bottom = sorted((max(0.0, min(100.0, found.top)), max(0.0, min(100.0, found.bottom))))
    if right - left < 0.5 or bottom - top < 0.5:
        return None
    return WordBlock(
        left=left,
        top=top,
        right=right,
        bottom=bottom,
        on_product=found.on_product,
        text=" ".join(found.text.split()),
    )


def _shown(picture: bytes, name: str) -> str:
    """A copy of `picture` at most SHOWN_SIDE on its long side, kept to show the vision call."""
    with PIL.Image.open(io.BytesIO(picture)) as opened:
        small = opened.convert("RGB")
    small.thumbnail((SHOWN_SIDE, SHOWN_SIDE))
    out = io.BytesIO()
    small.save(out, format="JPEG", quality=88)
    return file_store.save(name, out.getvalue())


def find(
    job: Job, pictures: Sequence[bytes], *, one_call: bool = False, photos: bool = False
) -> list[FrameWords]:
    """The burned-in words on each of `pictures`: one call each (as tested by hand), or with
    `one_call` all in one (a sheet of candidates). A still the vision model's safety filter
    refuses is marked `unchecked`, and is treated as words left."""
    if one_call:
        try:
            return _found(job, pictures, photos=photos)
        except BlockedBySafetyFilter:
            # One refused still refuses the whole sheet (real try, Dec 17 2026): look at each.
            if len(pictures) == 1:
                return [FrameWords(unchecked=True)]
    found = []
    for picture in pictures:
        try:
            found.extend(_found(job, [picture], photos=photos))
        except BlockedBySafetyFilter:
            found.append(FrameWords(unchecked=True))
    return found


def _found(job: Job, pictures: Sequence[bytes], *, photos: bool = False) -> list[FrameWords]:
    keys = [_shown(picture, f"jobs/{job.pk}/frame-words/still.jpg") for picture in pictures]
    answer = call_model(
        job=job,
        purpose=PURPOSE,
        instructions=PHOTO_INSTRUCTIONS if photos else INSTRUCTIONS,
        handoff=_FindHandoff(
            product_name=job.product.product_name or "the product the page sells",
            stills=len(pictures),
        ),
        output=_Found,
        images=[Image(f"Still {number}", key) for number, key in enumerate(keys, 1)],
        pay_once=True,
        # A refusal is an answer here (the frame is not checked); never sent on to OpenAI.
        retry_on_safety_filter=False,
    )
    by_still = {still.still: still for still in answer.stills}
    found = []
    for number in range(1, len(pictures) + 1):
        still = by_still.get(number)
        if still is None:
            found.append(FrameWords(unchecked=True))
            continue
        blocks = [block for block in map(_block, still.overlays) if block is not None]
        found.append(
            FrameWords(
                blocks=blocks,
                split_screen=still.split_screen,
                product_seen=still.product_seen,
                product_width=max(0.0, min(100.0, still.product_width)),
            )
        )
    return found


@dataclass(frozen=True)
class Kept:
    """A frame to keep: the second it was pulled at, its picture and the words on it."""

    second: float
    picture: bytes
    words: FrameWords


def keep_clean(
    job: Job,
    video_position: int,
    frames: Sequence[tuple[float, bytes]],
    candidates_for: Callable[[float], list[tuple[float, bytes]]] | None,
) -> list[Kept]:
    """Each of `frames` (second, picture) with the words found on it; a frame with words is
    swapped for the nearest candidate of the same moment that has none, when there is one.
    `candidates_for(second)` gives the candidates; None looks for none (a frame the safety
    filter let through only as a sample)."""
    words = find(job, [picture for _, picture in frames])
    kept = []
    for (second, picture), found in zip(frames, words, strict=True):
        if found.split_screen:
            notices.post_notice(
                job,
                notices.FRAME_WORDS,
                f"Video {video_position}'s frame at {second:g} s is a split screen (counted only).",
                Message.Level.INFO,
            )
        if not found.blocks and not found.unchecked:
            kept.append(Kept(second, picture, found))
            continue
        clean = None
        candidates = candidates_for(second) if candidates_for is not None else []
        if candidates:
            # One call judges the sheet of candidates (spec #1806 Piece 4, step 2).
            looked = find(job, [candidate for _, candidate in candidates], one_call=True)
            clean = next(
                (
                    (at, candidate, seen)
                    for (at, candidate), seen in sorted(
                        zip(candidates, looked, strict=True),
                        key=lambda pair: abs(pair[0][0] - second),
                    )
                    if not seen.blocks and not seen.unchecked
                ),
                None,
            )
        if clean is not None:
            kept.append(Kept(clean[0], clean[1], clean[2]))
            how = f"a clean frame at {clean[0]:g} s was kept instead"
        else:
            kept.append(Kept(second, picture, found))
            how = (
                "the vision model's filter refused to look at it, so it is kept only to start "
                "a drawing"
                if found.unchecked
                else "words lie on the product, so it is kept only to start a drawing"
                if any(block.on_product for block in found.blocks)
                else "kept with its word boxes; a shot crops or erases them"
            )
        what = (
            "could not be checked for burned-in words"
            if found.unchecked
            else f"has {len(found.blocks)} block(s) of burned-in words ({_where(found.blocks)})"
        )
        notices.post_notice(
            job,
            notices.FRAME_WORDS,
            f"Video {video_position}'s frame at {second:g} s {what}: {how}.",
            Message.Level.INFO,
        )
    return kept


def judge(job: Job, pictures: Sequence[bytes]) -> list[FrameWords]:
    """The burned-in words and how the product is seen on each of `pictures`, MOST_STILLS to a
    call (spec #1806 Piece 10: the words call's two more fields, no new call)."""
    found: list[FrameWords] = []
    for group in batched(pictures, MOST_STILLS, strict=False):
        found += find(job, group, one_call=True)
    return found


def swap_for_clean(
    job: Job,
    second: float,
    candidates: Sequence[tuple[float, bytes]],
    passes: Callable[[FrameWords], bool],
) -> Kept | None:
    """The candidate nearest `second` with no burned-in words that still `passes`, judged in
    one call; None when there is none (Piece 4's clean-frame swap)."""
    if not candidates:
        return None
    looked = judge(job, [candidate for _, candidate in candidates])
    for (at, candidate), seen in sorted(
        zip(candidates, looked, strict=True), key=lambda pair: abs(pair[0][0] - second)
    ):
        if not seen.blocks and not seen.unchecked and passes(seen):
            return Kept(at, candidate, seen)
    return None


def not_real(item: LibraryEntry) -> bool:
    """Whether `item`'s burned-in words lie on the product (or its packaging), stayed after an
    erase or a refused erase, or could not be looked for: then it is not a real picture,
    though it can still start a drawing."""
    if is_photo(item):
        # A photo is never dropped because of words (Piece 18, changed).
        return False
    words = item.words
    return words is not None and (
        words.remain or words.unchecked or any(block.on_product for block in words.blocks)
    )


def _where(blocks: Sequence[WordBlock]) -> str:
    places = []
    for block in blocks:
        middle_y = (block.top + block.bottom) / 2
        middle_x = (block.left + block.right) / 2
        place = (
            "top"
            if middle_y < 33
            else "bottom"
            if middle_y > 67
            else "left"
            if middle_x < 33
            else "right"
            if middle_x > 67
            else "middle"
        )
        if place not in places:
            places.append(place)
    return places[0] if len(places) == 1 else " and ".join(places)


def note(item: LibraryEntry) -> str:
    """The words fact for the item's line in the real-picture list; "" when it has none."""
    words = item.words
    if words is None:
        return ""
    if is_photo(item):
        if words.unchecked and not words.blocks:
            return PHOTO_NOT_CHECKED_NOTE
        if words.remain and words.blocks:
            return PHOTO_LEFT_NOTE.format(where=_where(words.blocks))
        on = [block for block in words.blocks if block.on_product]
        if on:
            return PHOTO_ON_PRODUCT_NOTE.format(where=_where(on))
    if words.unchecked and not words.blocks:
        return NOT_CHECKED_NOTE
    if not words.blocks:
        return ""
    if words.remain:
        return LEFT_NOTE
    if not_real(item):
        return NOT_REAL_NOTE
    if words.erased:
        return f"burned-in words at the {_where(words.blocks)}: erased by code, used without them"
    return (
        f"burned-in words at the {_where(words.blocks)}: code crops or erases them when it is used"
    )


type Box = tuple[float, float, float, float]  # left, top, right, bottom in percent


def _overlaps(block: WordBlock, box: Box) -> bool:
    left, top, right, bottom = box
    return block.left < right and block.right > left and block.top < bottom and block.bottom > top


def needs_erase(item: LibraryEntry, used_box: Box | None) -> bool:
    """Whether the part of `item` a shot uses (`used_box` in percent; None: all of it) holds
    burned-in words not erased yet: making it then calls the picture model."""
    words = item.words
    if words is None or words.erased or words.remain or words.unchecked or not_real(item):
        return False
    box = used_box or (0.0, 0.0, 100.0, 100.0)
    return any(_overlaps(block, box) and not block.on_product for block in words.blocks)


def ready_file(job: Job, item: LibraryEntry, used_box: Box | None) -> str:
    """The file to use for the part of `item` a shot uses (`used_box` in percent of its width
    and height; None: all of it); see `ready`."""
    return ready(job, item, used_box)[0]


def ready(job: Job, item: LibraryEntry, used_box: Box | None) -> tuple[str, str]:
    """The file to use for the part of `item` a shot uses, and the answer line when words that
    code could not remove are in that part ("" when none). A video frame: Piece 4's path,
    raising WordsRemain when its words can't be taken off. A page or owner photo (Piece 18,
    changed) never raises: words off the product are erased where they can be, and whatever
    can't be is used as it is and named in the line."""
    if not is_photo(item):
        return _frame_file(job, item, used_box), ""
    words = item.words
    box = used_box or (0.0, 0.0, 100.0, 100.0)
    if words is None:
        return item.file, ""
    used = [block for block in words.blocks if _overlaps(block, box)]
    if not used:
        return item.file, ""
    if words.remain or words.unchecked:
        return item.file, WORDS_IN_PICTURE.format(number=item.number, where=_where(used))
    erasable = [block for block in used if not block.on_product]
    on = [block for block in used if block.on_product]
    file = item.file
    if words.erased:
        file = words.erased
    elif erasable:
        try:
            file = _erased_and_checked(job, item, words)
        except WordsRemain:
            return item.file, WORDS_IN_PICTURE.format(number=item.number, where=_where(used))
    line = WORDS_IN_PICTURE.format(number=item.number, where=_where(on)) if on else ""
    return file, line


def _erased_and_checked(job: Job, item: LibraryEntry, words: FrameWords) -> str:
    """A photo's words off the product erased in their boxes and looked at again; the erased
    file, stored. Raises WordsRemain, marking the words left, when that fails."""
    blocks = [block for block in words.blocks if not block.on_product]
    try:
        erased = _erased(job, item, blocks)
    except BlockedBySafetyFilter as error:
        _left(job, item, words, "the picture model's filter refused the erase")
        raise WordsRemain("refused") from error
    still = find(job, [file_store.read(erased)], photos=True)[0]
    left = [block for block in still.blocks if any(_overlaps(block, _box(b)) for b in blocks)]
    if left or still.unchecked:
        _left(
            job,
            item,
            words,
            "the vision model's filter refused the second look"
            if still.unchecked
            else f"words still there after the erase ({_where(left)})",
        )
        raise WordsRemain("left")
    _store(job, item, words.model_copy(update={"erased": erased}))
    notices.post_notice(
        job,
        notices.FRAME_WORDS,
        f"Library item {item.number}: burned-in words erased ({_where(blocks)}).",
        Message.Level.INFO,
    )
    return erased


def _frame_file(job: Job, item: LibraryEntry, used_box: Box | None) -> str:
    """The file to use for the part of `item` a shot uses (`used_box` in percent of its width
    and height; None: all of it): its own file when that part holds no burned-in words, else
    the file with the words erased, erased now if it wasn't before. Raises WordsRemain when the
    frame is not a real picture (words on the product, not checked) or its words could not be
    erased; the item is then marked."""
    words = item.words
    if words is None:
        return item.file
    if not_real(item):
        raise WordsRemain(
            (
                "it has burned-in words that could not be erased"
                if words.remain
                else "it could not be checked for burned-in words"
                if words.unchecked
                else "it has burned-in words on the product"
            )
            + "; it can start a drawing instead"
        )
    box = used_box or (0.0, 0.0, 100.0, 100.0)
    if not any(_overlaps(block, box) for block in words.blocks):
        return item.file
    if words.erased:
        return words.erased
    try:
        erased = _erased(job, item, words.blocks)
    except BlockedBySafetyFilter as error:
        _left(job, item, words, "the picture model's filter refused the erase")
        raise WordsRemain(
            "its burned-in words could not be erased (the picture model's filter refused it); "
            "it can start a drawing instead"
        ) from error
    still = find(job, [file_store.read(erased)], photos=is_photo(item))[0]
    left = [block for block in still.blocks if any(_overlaps(block, _box(b)) for b in words.blocks)]
    if left or still.unchecked:
        _left(
            job,
            item,
            words,
            "the vision model's filter refused the second look"
            if still.unchecked
            else f"words still there after the erase ({_where(left)})",
        )
        raise WordsRemain(
            "its burned-in words were not confirmed gone after code erased them; it can start "
            "a drawing instead"
        )
    _store(job, item, words.model_copy(update={"erased": erased}))
    notices.post_notice(
        job,
        notices.FRAME_WORDS,
        f"Library item {item.number}: burned-in words erased ({_where(words.blocks)}).",
        Message.Level.INFO,
    )
    return erased


def _left(job: Job, item: LibraryEntry, words: FrameWords, why: str) -> None:
    """Mark `item`'s words as left on it, so it is no longer a real picture, and record why."""
    _store(job, item, words.model_copy(update={"remain": True}))
    notices.post_notice(
        job,
        notices.FRAME_WORDS,
        f"Library item {item.number}: {why}; "
        + (
            "it is used with its words where a shot needs that part."
            if is_photo(item)
            else "it is no longer a real picture."
        ),
        Message.Level.INFO,
    )


def _box(block: WordBlock) -> Box:
    return (block.left, block.top, block.right, block.bottom)


def _erased(job: Job, item: LibraryEntry, blocks: Sequence[WordBlock]) -> str:
    """`item`'s picture with the model's pixels in its word blocks only, the rest its own."""
    with PIL.Image.open(io.BytesIO(file_store.read(item.file))) as opened:
        own = opened.convert("RGB")
    texts = "; ".join(f'"{block.text}"' for block in blocks if block.text) or "a caption"
    drawn_key = edit_picture(
        job=job,
        purpose=ERASE_PURPOSE,
        prompt=ERASE_PROMPT.format(
            what="a photo" if is_photo(item) else "a frame of a video", texts=texts
        ),
        pictures=[item.file],
        keep_shape=True,
    )
    with PIL.Image.open(io.BytesIO(file_store.read(drawn_key))) as opened:
        drawn = opened.convert("RGB").resize(own.size, PIL.Image.Resampling.LANCZOS)
    return file_store.save(
        f"jobs/{job.pk}/frame-words/erased-{item.number}.jpg", _jpeg(_mixed(own, drawn, blocks))
    )


def _mixed(
    own: PIL.Image.Image, drawn: PIL.Image.Image, blocks: Sequence[WordBlock]
) -> PIL.Image.Image:
    """`own` with `drawn`'s pixels inside each block, grown by GROW and feathered."""
    width, height = own.size
    grow_x, grow_y = width * GROW, height * GROW
    mask = PIL.Image.new("L", own.size, 0)
    solid = PIL.Image.new("L", own.size, 0)
    for block in blocks:
        box = (
            max(0, round(block.left * width / 100 - grow_x)),
            max(0, round(block.top * height / 100 - grow_y)),
            min(width, round(block.right * width / 100 + grow_x)),
            min(height, round(block.bottom * height / 100 + grow_y)),
        )
        mask.paste(255, box)
        inner = (
            round(block.left * width / 100),
            round(block.top * height / 100),
            round(block.right * width / 100),
            round(block.bottom * height / 100),
        )
        solid.paste(255, inner)
    feathered = mask.filter(PIL.ImageFilter.GaussianBlur(max(1, round(min(grow_x, grow_y) / 2))))
    # The blocks themselves are always the model's: only the grown edge is feathered.
    feathered = PIL.ImageChops.lighter(feathered, solid)
    return PIL.Image.composite(drawn, own, feathered)


def _jpeg(picture: PIL.Image.Image) -> bytes:
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=92)
    return out.getvalue()


def _store(job: Job, item: LibraryEntry, words: FrameWords) -> None:
    job.product.library.filter(number=item.number).update(words=words.model_dump())


def is_photo(item: LibraryEntry) -> bool:
    """Whether `item` is a page photo or an owner's photo as sent (spec #1806 Piece 18)."""
    return isinstance(item.source, PagePhoto) or (
        isinstance(item.source, OwnerPhoto) and item.file == item.source.original
    )


def look_at_photos(job: Job, items: Sequence[LibraryEntry]) -> bool:
    """Give every page or owner photo among `items` not looked at yet the words look a video
    frame gets, MOST_STILLS to a call, and save it on its library item (spec #1806 Piece 18).
    A refused look is saved as not checked. Gives back whether any was looked at."""
    waiting = [
        item
        for item in items
        if item.words is None and is_photo(item) and file_store.exists(item.file)
    ]
    for group in batched(waiting, MOST_STILLS, strict=False):
        try:
            looked = find(
                job, [file_store.read(item.file) for item in group], one_call=True, photos=True
            )
        except OutsideServiceDown, UnreadableImage, OSError:
            # Not looked at yet: the list goes on, and the next list looks again.
            logger.warning("Job %s: page photos' words look failed", job.pk, exc_info=True)
            continue
        for item, words in zip(group, looked, strict=True):
            _store(job, item, words)
            if words.blocks or words.unchecked:
                what = (
                    "could not be checked for burned-in words"
                    if words.unchecked
                    else f"has {len(words.blocks)} block(s) of burned-in words "
                    f"({_where(words.blocks)}"
                    + ("; on the product" if any(b.on_product for b in words.blocks) else "")
                    + ")"
                )
                notices.post_notice(
                    job,
                    notices.FRAME_WORDS,
                    f"Library photo {item.number} {what}.",
                    Message.Level.INFO,
                )
    return bool(waiting)
