"""Join scene clips with their own sound, written captions, overlays and music, each cut
short of the silence before the ad's first word and after a clip's last."""

import difflib
import functools
import io
import json
import math
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import PIL.Image
import PIL.ImageDraw
import PIL.ImageFont
from django.conf import settings

from jobs import audio_loudness, music_ending
from jobs.card_parts import (
    PICTURES,
    CardParts,
    Part,
    PartKind,
    Size,
    badge_colour,
    card_colour,
    rgb_of,
    sale_end_words,
)
from jobs.music_audio import MusicTiming, read_music
from jobs.music_ending import MusicJoin
from jobs.music_mix import DEFAULT_MUSIC_MIX, MusicMix

# The music rises only in a pause of at least this long: not between words, at a breath, or
# in a quick gap between two lines, where it would pump up and down.
MUSIC_RISES_AFTER_SECONDS = 0.5

# The music dips over this long, ending as the voice starts, and swells back over this long
# once it stops: smooth, never a jump. It dips faster, so the first word is never covered.
MUSIC_DIP_SECONDS = 0.2
MUSIC_SWELL_SECONDS = 0.5

# Hold the mix under this sample peak before loudness normalization and for the fallback
# when it cannot be measured. The AAC encoder can overshoot its input's peaks slightly.
MIX_PEAK = 0.89

# Music that runs out before the ad ends fades out over this long rather than stopping dead.
MUSIC_FADE_SECONDS = 2
MUSIC_END_FADE_SECONDS = 1.2
# A repeat of the track shorter than this, at the ad's end, plays on without a fade.
REPEAT_SLIVER_SECONDS = 0.25
MUSIC_PLAYBACK_RATE = 48000

# How many words a caption shows at once, at most: few enough to read at a glance.
CAPTION_WORDS = 3

# Shared portrait frame and playback rate for every stored and newly made clip.
FRAME_WIDTH, FRAME_HEIGHT = 1080, 1920
FRAME_RATE = 25

# The part of the frame TikTok and Reels leave uncovered (spec #401): their buttons and text
# cover the bottom 380 px and the top 220 px. Captions sit above the one and the overlay
# below the other, and the end card fits between them.
SAFE_TOP = 220
SAFE_BOTTOM = FRAME_HEIGHT - 380
# Google Ads gives Shorts a right-hand safety margin of 10% (docs/what-makes-a-good-ad.md).
SAFE_RIGHT = FRAME_WIDTH // 10

# Assembly re-encodes the whole ad, which takes a while for a long one at full size.
TIMEOUT_SECONDS = 600

# Encode the pictures once, before the mix is measured. The final mux copies them.
VIDEO_ENCODING = (
    "-c:v",
    "libx264",
    "-preset",
    "veryfast",
    "-pix_fmt",
    "yuv420p",
)


# A silent clip may come back this much shorter than the voice laid over it, about a frame
# or two, as a video's length is counted in frames: its last frame is held to make it up.
CLIP_SHORT_BY_AT_MOST_SECONDS = 0.1


@dataclass(frozen=True)
class Cut:
    """The part of a scene's clip's picture the ad keeps and where it plays in the ad, the
    same for its voice, in seconds, and the scene's overlay, drawn while its picture plays:
    blank for none. A picture that plays longer than the part kept holds its last frame; one
    that plays not at all (start and end the same) is said entirely over the scene before,
    its overlay drawn while it is said. A cut with `sounded` false keeps only the picture.
    Without a clip, the cut is a plain stretch for the words page.
    """

    scene: int
    clip: int | None
    clip_start: float
    clip_end: float
    start: float
    end: float
    overlay: str
    voice_clip_start: float
    voice_clip_end: float
    voice_start: float
    voice_end: float
    sounded: bool = True


@dataclass(frozen=True)
class Caption:
    """A few words drawn along the bottom of the ad, and when they show, in seconds."""

    text: str
    start: float
    end: float


@dataclass(frozen=True)
class EndCard:
    """The card the ad ends on, after its last scene (spec #783): the `card`'s parts, drawn
    from `start` to `end`, in seconds, over the music alone."""

    card: CardParts
    start: float
    end: float


def end_card_after(cuts: Sequence[Cut], seconds: float, card: CardParts) -> EndCard:
    """The end card, played for `seconds` after the last of `cuts`, showing `card`."""
    start = cuts[-1].end
    return EndCard(card=card, start=start, end=round(start + seconds, 3))


# The fonts the end card is drawn in, kept in the repo with their licence (SIL Open Font
# License, fonts/LICENSE-Inter.txt) so every machine draws the same thing with nothing to
# install: ffmpeg is pointed at the folder (join's `fontsdir`), which holds font files only,
# as it tries to load every file in it, and row widths are measured with the same files.
FONTS = Path(__file__).parent / "fonts" / "inter"
FONT_FILES = {
    "Inter ExtraBold": "Inter-ExtraBold.ttf",
    "Inter Bold": "Inter-Bold.ttf",
    "Inter SemiBold": "Inter-SemiBold.ttf",
    "Inter Medium": "Inter-Medium.ttf",
}


@functools.cache
def _font(name: str, size: int) -> PIL.ImageFont.FreeTypeFont:
    return PIL.ImageFont.truetype(FONTS / FONT_FILES[name], size)


def text_width(text: str, font: str, size: int) -> float:
    """How wide `text` is drawn in `font` at `size` px, measured with the font itself."""
    return _font(font, size).getlength(text)


@functools.cache
def _em() -> float:
    """libass draws a font so its ascent and descent together fill the size it is given, which
    for Inter is a little over its em: the size to give it for each px of a CSS font size."""
    ascent, descent = _font("Inter Medium", 1000).getmetrics()
    return (ascent + descent) / 1000


# The end card's layout, from the approved mock-up (spec #783), for a FRAME_WIDTH by
# FRAME_HEIGHT frame: inside the safe area with padding inside it and margins at the sides.
CARD_TOP = SAFE_TOP + 40
CARD_BOTTOM = SAFE_BOTTOM - 40
CARD_MARGIN = 60
CARD_WIDTH = FRAME_WIDTH - 2 * CARD_MARGIN
CARD_MIDDLE = FRAME_WIDTH // 2
PHOTOS = frozenset({PartKind.PHOTO, PartKind.SECOND_PHOTO})


@dataclass(frozen=True)
class _Look:
    """How a kind of words is drawn: font, size in px and line height, as a share of it."""

    font: str
    size: int
    line: float


HEADLINE_LOOK = _Look("Inter ExtraBold", 76, 1.12)
PRICE_LOOK = _Look("Inter ExtraBold", 122, 1.0)
OLD_PRICE_LOOK = _Look("Inter Medium", 56, 1.21)
BADGE_LOOK = _Look("Inter Bold", 46, 1.21)
SALE_END_LOOK = _Look("Inter SemiBold", 42, 1.21)
LINE_LOOK = _Look("Inter Medium", 44, 1.32)
# The badge's padding around its words, top and bottom then each side; the gap between the
# price, the old price and the badge; between photos side by side; a photo's corners.
BADGE_PADDING = (12, 28)
PRICE_ROW_GAP = 22
PHOTOS_GAP = 24
PHOTO_CORNER = 32
# The old price and the lines of words are grey and soft dark grey; the badge's words white.
OLD_PRICE_GREY = "#8b918d"
SOFT_GREY = "#4a4f4c"
WHITE = "#ffffff"
# The most rows each kind of words may take before it is drawn smaller.
MOST_ROWS = {
    PartKind.HEADLINE: 2,
    PartKind.SMALL_LINE: 2,
    PartKind.SHOP_LINE: 1,
    PartKind.EXTRA_LINE: 2,
    PartKind.SALE_END: 1,
}
LINE_LOOKS = {
    PartKind.HEADLINE: HEADLINE_LOOK,
    PartKind.SMALL_LINE: LINE_LOOK,
    PartKind.SHOP_LINE: LINE_LOOK,
    PartKind.EXTRA_LINE: LINE_LOOK,
    PartKind.SALE_END: SALE_END_LOOK,
}
# Words that need more rows than they have, or a word too wide for a row, are drawn smaller,
# never below this size.
SMALLEST_TEXT = 28
# Words that need more rows than they have even at SMALLEST_TEXT, broken across rows, are
# drawn smaller still, never below this size, rather than taking more rows.
LEAST_TEXT = 16
# What each size step does: words are drawn at this share of their size; a logo is this tall;
# a photo is given at least this share of the card's height, the text drawn smaller to make
# room, and a small photo is drawn at SMALL_PHOTO of the height it is given.
TEXT_SCALE = {Size.SMALL: 0.8, Size.NORMAL: 1.0, Size.LARGE: 1.25}
LOGO_HEIGHT = {Size.SMALL: 90, Size.NORMAL: 120, Size.LARGE: 160}
PHOTO_SHARE = {Size.SMALL: 0.25, Size.NORMAL: 0.4, Size.LARGE: 0.75}
SMALL_PHOTO = 0.75
# Text that would not fit is drawn smaller in steps of this much, down to LEAST_SCALE.
SCALE_STEP = 0.05
LEAST_SCALE = 0.3


def _gap_after(kind: PartKind, next_kind: PartKind) -> int:
    """The space between a part and the next, as the mock-up spaces them."""
    if kind in PICTURES:
        return 40
    if kind == PartKind.HEADLINE:
        return 30
    if kind == PartKind.PRICE:
        return 10 if next_kind == PartKind.SALE_END else 34
    if kind == PartKind.SALE_END:
        return 26
    # Lines of words follow one another with no more space than their line height gives.
    return 0 if next_kind in LINE_LOOKS and next_kind != PartKind.HEADLINE else 30


@dataclass(frozen=True)
class Words:
    """One row of words on the end card: its text, font, size in px and colour; its centre;
    its row's height; which of the card's parts of words it belongs to, counted from 0 in
    the order they are drawn, which sets when it pops in; whether it is crossed out; and the
    fill of the pill drawn behind it, blank for none."""

    text: str
    font: str
    size: int
    colour: str
    middle_x: float
    middle_y: float
    height: float
    order: int
    struck: bool = False
    pill: str = ""

    @property
    def width(self) -> float:
        return text_width(self.text, self.font, self.size)

    @property
    def left(self) -> float:
        return self.middle_x - self.width / 2

    @property
    def right(self) -> float:
        return self.middle_x + self.width / 2

    @property
    def top(self) -> float:
        return self.middle_y - self.height / 2

    @property
    def bottom(self) -> float:
        return self.middle_y + self.height / 2


@dataclass(frozen=True)
class PictureBox:
    """Where a picture part is drawn: the box it is fitted into, keeping its shape. A photo
    gets rounded corners; a logo is drawn as it is."""

    kind: PartKind
    file: str
    left: int
    top: int
    width: int
    height: int


@dataclass(frozen=True)
class PartPlace:
    """The top and bottom of the room a drawn part takes on the card."""

    kind: PartKind
    top: float
    bottom: float


@dataclass(frozen=True)
class CardLayout:
    """Where everything on the end card goes: each drawn part's room, in order, its words
    and its pictures."""

    parts: tuple[PartPlace, ...]
    words: tuple[Words, ...]
    pictures: tuple[PictureBox, ...]


@dataclass(frozen=True)
class _Block:
    """A part of words laid out from its own top: its height and its rows, each with its
    centre's height below that top."""

    kind: PartKind
    height: float
    rows: tuple[tuple[Words, float], ...]


def end_card_layout(card: CardParts) -> CardLayout:
    """Lay out the parts the `card` draws, top to bottom in its order, inside the card's
    room in the safe area: each part of words at its size, made smaller when its words need
    more rows than it has; photos next to each other in the order share a row, and the
    photos take what height the rest leave, at least their share of the card, the words
    drawn smaller to make room. A part not drawn leaves no gap."""
    drawn = card.drawn()
    # Photos next to each other in the order are drawn side by side in one row.
    rows: list[list[Part]] = []
    for part in drawn:
        if part.kind in PHOTOS and rows and rows[-1][0].kind in PHOTOS:
            rows[-1].append(part)
        else:
            rows.append([part])
    room = CARD_BOTTOM - CARD_TOP
    photo_rows = [row for row in rows if row[0].kind in PHOTOS]
    photo_room = sum(max(PHOTO_SHARE[part.size] for part in row) for row in photo_rows) * room

    def fixed(scale: float) -> tuple[list[_Block | None], float]:
        """The parts of words at `scale`, the room taken by them, the logos and the gaps."""
        blocks: list[_Block | None] = []
        order = 0
        taken = 0.0
        for number, row in enumerate(rows):
            kind = row[0].kind
            if kind in PICTURES:
                blocks.append(None)
                if kind == PartKind.LOGO:
                    taken += LOGO_HEIGHT[row[0].size] * scale
            else:
                block = _block(row[0], scale, card.accent, order)
                order += 1
                blocks.append(block)
                taken += block.height
            if number + 1 < len(rows):
                taken += _gap_after(kind, rows[number + 1][0].kind) * scale
        return blocks, taken

    scale = 1.0
    blocks, taken = fixed(scale)
    while taken + photo_room > room and scale - SCALE_STEP >= LEAST_SCALE:
        scale = round(scale - SCALE_STEP, 2)
        blocks, taken = fixed(scale)
    photo_height = max(2.0, (room - taken) / len(photo_rows)) if photo_rows else 0.0
    top = float(CARD_TOP) if photo_rows else CARD_TOP + max(0.0, room - taken) / 2
    places: list[PartPlace] = []
    words: list[Words] = []
    pictures: list[PictureBox] = []
    for number, (row, block) in enumerate(zip(rows, blocks, strict=True)):
        kind = row[0].kind
        if block is not None:
            height = block.height
            words += [replace(word, middle_y=top + below) for word, below in block.rows]
        elif kind == PartKind.LOGO:
            height = LOGO_HEIGHT[row[0].size] * scale
            pictures.append(
                PictureBox(kind, row[0].file, CARD_MARGIN, round(top), CARD_WIDTH, round(height))
            )
        else:
            height = photo_height
            pictures += _photo_boxes(row, top, height)
        places += [PartPlace(part.kind, top, top + height) for part in row]
        top += height
        if number + 1 < len(rows):
            top += _gap_after(kind, rows[number + 1][0].kind) * scale
    return CardLayout(tuple(places), tuple(words), tuple(pictures))


def _photo_boxes(row: Sequence[Part], top: float, height: float) -> list[PictureBox]:
    """The boxes of photos side by side in a row `height` tall from `top`, sharing its width;
    a small photo drawn smaller in the middle of its box."""
    width = (CARD_WIDTH - PHOTOS_GAP * (len(row) - 1)) / len(row)
    boxes = []
    for number, part in enumerate(row):
        left = CARD_MARGIN + number * (width + PHOTOS_GAP)
        share = SMALL_PHOTO if part.size == Size.SMALL else 1.0
        boxes.append(
            PictureBox(
                part.kind,
                part.file,
                round(left + width * (1 - share) / 2),
                round(top + height * (1 - share) / 2),
                max(2, round(width * share)),
                max(2, round(height * share)),
            )
        )
    return boxes


def _block(part: Part, scale: float, accent: str, order: int) -> _Block:
    """`part`'s words laid out from its own top, at `scale` of their size."""
    if part.kind == PartKind.PRICE:
        return _price_block(part, scale, accent, order)
    look = LINE_LOOKS[part.kind]
    text = sale_end_words(part.ends) if part.kind == PartKind.SALE_END and part.ends else part.text
    colour = {
        PartKind.HEADLINE: accent,
        PartKind.SALE_END: badge_colour(accent),
    }.get(part.kind, SOFT_GREY)
    size = max(1, round(look.size * TEXT_SCALE[part.size] * scale))
    rows, size = _wrapped(" ".join(text.split()), look.font, size, MOST_ROWS[part.kind])
    height = round(size * look.line)
    return _Block(
        part.kind,
        height * len(rows),
        tuple(
            (
                Words(row, look.font, size, colour, CARD_MIDDLE, 0.0, height, order),
                height * (number + 0.5),
            )
            for number, row in enumerate(rows)
        ),
    )


def _price_block(part: Part, scale: float, accent: str, order: int) -> _Block:
    """The price row: the price, then the old price crossed out and the "% off" badge when it
    has them, side by side and centred, all drawn smaller together if they'd be too wide."""
    pieces = [(" ".join(part.text.split()), PRICE_LOOK, accent, False, "")]
    if part.old_price.strip():
        pieces.append((" ".join(part.old_price.split()), OLD_PRICE_LOOK, OLD_PRICE_GREY, True, ""))
    if part.percent is not None:
        pieces.append((f"{part.percent}% off", BADGE_LOOK, WHITE, False, badge_colour(accent)))
    factor = TEXT_SCALE[part.size] * scale
    while True:
        sizes = [max(1, round(look.size * factor)) for _, look, *_ in pieces]
        widths = [
            text_width(text, look.font, size) + (2 * BADGE_PADDING[1] * factor if pill else 0)
            for (text, look, _, _, pill), size in zip(pieces, sizes, strict=True)
        ]
        across = sum(widths) + PRICE_ROW_GAP * factor * (len(pieces) - 1)
        if across <= CARD_WIDTH or min(sizes) <= 1:
            break
        factor *= 0.95
    heights = [
        size * look.line + (2 * BADGE_PADDING[0] * factor if pill else 0)
        for (_, look, _, _, pill), size in zip(pieces, sizes, strict=True)
    ]
    height = round(max(heights))
    x = CARD_MIDDLE - across / 2
    placed = []
    for (text, look, colour, struck, pill), size, width, row in zip(
        pieces, sizes, widths, heights, strict=True
    ):
        placed.append(
            (
                Words(text, look.font, size, colour, x + width / 2, 0.0, row, order, struck, pill),
                height / 2,
            )
        )
        x += width + PRICE_ROW_GAP * factor
    return _Block(PartKind.PRICE, height, tuple(placed))


def _wrapped(text: str, font: str, size: int, most_rows: int) -> tuple[list[str], int]:
    """`text` in rows that fit CARD_WIDTH at `size`, measured with the font, at most
    `most_rows` of them: smaller, down to SMALLEST_TEXT, when the words need more rows or a
    word is too wide for one; then a word too wide is broken across rows, and the words are
    made smaller still, down to LEAST_TEXT, to keep to `most_rows`. Words are never cut: what
    still needs more rows at LEAST_TEXT takes them."""
    smallest = min(size, SMALLEST_TEXT)
    least = min(size, LEAST_TEXT)
    while True:
        rows = _rows(text, font, size, break_words=size <= smallest)
        wide = any(text_width(row, font, size) > CARD_WIDTH for row in rows)
        if not wide and (len(rows) <= most_rows or size <= least):
            return rows, size
        if wide and size <= smallest:
            # Only a word too wide for a row is left, and it is now broken across rows.
            return rows, size
        size -= 2


def _rows(text: str, font: str, size: int, *, break_words: bool) -> list[str]:
    """`text`'s words in rows no wider than CARD_WIDTH, a word too wide for a row left on
    its own, or, with `break_words`, broken across rows."""
    rows: list[str] = []
    for word in text.split():
        pieces = [word]
        if break_words and text_width(word, font, size) > CARD_WIDTH:
            pieces = []
            for letter in word:
                if pieces and text_width(pieces[-1] + letter, font, size) <= CARD_WIDTH:
                    pieces[-1] += letter
                else:
                    pieces.append(letter)
        for piece in pieces:
            joined = f"{rows[-1]} {piece}" if rows else piece
            if rows and piece is pieces[0] and text_width(joined, font, size) <= CARD_WIDTH:
                rows[-1] = joined
            else:
                rows.append(piece)
    return rows


def flat_photo(data: bytes) -> bytes:
    """A product photo as the end card draws it: its first frame as a PNG with no
    transparency, see-through parts white. Raises ValueError for a file that isn't a
    picture."""
    picture = picture_of(data)
    flat = PIL.Image.new("RGB", picture.size, (255, 255, 255))
    flat.paste(picture, mask=picture.getchannel("A"))
    written = io.BytesIO()
    flat.save(written, format="PNG")
    return written.getvalue()


def picture_of(data: bytes) -> PIL.Image.Image:
    """The first frame of a picture file, with its transparency. Raises ValueError for a file
    that isn't a picture."""
    try:
        with PIL.Image.open(io.BytesIO(data)) as opened:
            return opened.convert("RGBA")
    except (OSError, PIL.Image.DecompressionBombError, ValueError) as unreadable:
        raise ValueError(f"the photo can't be read as a picture: {unreadable}") from unreadable


def end_card_picture(card: CardParts, pictures: Mapping[str, bytes]) -> bytes:
    """The end card's picture as a PNG, its words drawn over it later: the card's faintly
    tinted white, with each picture part, read from `pictures` by its file key, fitted into
    its box, keeping its shape: a photo flat on white with rounded corners, a logo exactly as
    it is, see-through parts and all. Raises ValueError for a picture that can't be read."""
    canvas = PIL.Image.new("RGBA", (FRAME_WIDTH, FRAME_HEIGHT), rgb_of(card_colour(card.accent)))
    for box in end_card_layout(card).pictures:
        picture = picture_of(pictures[box.file])
        if box.kind != PartKind.LOGO:
            flat = PIL.Image.new("RGBA", picture.size, (255, 255, 255, 255))
            flat.alpha_composite(picture)
            picture = flat
        fit = min(box.width / picture.width, box.height / picture.height)
        size = (max(1, round(picture.width * fit)), max(1, round(picture.height * fit)))
        picture = picture.resize(size, PIL.Image.Resampling.LANCZOS)
        if box.kind != PartKind.LOGO:
            picture.putalpha(_rounded(size, round(PHOTO_CORNER)))
        at = (box.left + (box.width - size[0]) // 2, box.top + (box.height - size[1]) // 2)
        canvas.alpha_composite(picture, at)
    written = io.BytesIO()
    canvas.convert("RGB").save(written, format="PNG")
    return written.getvalue()


def _rounded(size: tuple[int, int], corner: int) -> PIL.Image.Image:
    """A mask the `size` of a picture with its corners rounded, drawn large and shrunk so
    the curves are smooth."""
    large = PIL.Image.new("L", (size[0] * 4, size[1] * 4), 0)
    PIL.ImageDraw.Draw(large).rounded_rectangle(
        (0, 0, large.width - 1, large.height - 1), radius=corner * 4, fill=255
    )
    return large.resize(size, PIL.Image.Resampling.LANCZOS)


def website_of(url: str) -> str:
    """The website a product's link is on, as an ad writes it: its host, without "www."."""
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


class AssemblyFailed(Exception):
    """ffmpeg couldn't put the ad together. Says what ffmpeg said."""


class AssemblyTimedOut(AssemblyFailed):
    """ffmpeg or ffprobe took too long: a later try may finish."""


class InvalidCutWindow(AssemblyFailed):
    """The selected part of a saved clip has no picture the ad can draw."""


# The ad's first word is said within this many seconds of its start: a longer silence at the
# start of the first clip is cut, leaving OPENING_BREATH_SECONDS before the word (spec #401).
FIRST_WORD_WITHIN_SECONDS = 0.3
OPENING_BREATH_SECONDS = 0.05


def minimum_film_seconds(*, opening: bool) -> float:
    """The shortest window for a filmed scene, before trimming a spoken line."""
    return 1.5 if opening else 2.0


def opening_silence(first_word_start: float | None, clip_seconds: float) -> float:
    """How much of the first clip's start to cut so the ad's first word comes within
    FIRST_WORD_WITHIN_SECONDS: none when it already does, or when no word time is known."""
    if first_word_start is None or not math.isfinite(first_word_start):
        return 0.0
    if first_word_start <= FIRST_WORD_WITHIN_SECONDS or first_word_start >= clip_seconds:
        return 0.0
    return round(first_word_start - OPENING_BREATH_SECONDS, 3)


# A clip plays at most this long after its last word, picture and sound alike: longer is dead
# air, a silent stall after she's done talking (#442; round 12's AeroPress scene 3 held 1.6 s).
# Every clip Julian passed in rounds 11 and 12 kept 0.45 s or less, so they play as before.
AFTER_LAST_WORD_SECONDS = 0.5


def closing_silence_end(last_word_end: float | None, clip_seconds: float) -> float:
    """Where a clip's kept part ends: AFTER_LAST_WORD_SECONDS after its last word, or at the
    clip's end when that comes sooner or no usable word time is known."""
    if last_word_end is None or not math.isfinite(last_word_end):
        return clip_seconds
    if last_word_end <= 0 or last_word_end >= clip_seconds:
        return clip_seconds
    return round(min(clip_seconds, last_word_end + AFTER_LAST_WORD_SECONDS), 3)


def spoken_clip_bounds(
    begin: float, seconds: float, opening_cut: float, last_word: float | None
) -> tuple[float, float]:
    """The source window after removing the silence before and after a spoken cut."""
    return begin + opening_cut, closing_silence_end(last_word, begin + seconds)


def last_word_end(words: Sequence[Mapping[str, Any]]) -> float | None:
    """When a transcript's last word ends, in seconds from its clip's start: None when it has
    no words or the last has no number for its end."""
    end = words[-1].get("end") if words else None
    return float(end) if isinstance(end, (int, float)) and not isinstance(end, bool) else None


def usable_last_word(end: float | None, clip_seconds: float) -> bool:
    """Whether a last word's end is a time inside its clip, give or take the frame or two a
    clip's length is counted short by."""
    return (
        end is not None
        and math.isfinite(end)
        and 0 < end <= clip_seconds + CLIP_SHORT_BY_AT_MOST_SECONDS
    )


def whole_word_window(
    start: float, end: float, words: Sequence[Mapping[str, Any]], *, clip_seconds: float
) -> tuple[float, float]:
    """Move an edge inside speech out to the gap before or after the whole word."""
    spans = sorted(
        (max(0.0, first), min(clip_seconds, past))
        for word in words
        for first, past in [(word.get("start"), word.get("end"))]
        if isinstance(first, (int, float))
        and isinstance(past, (int, float))
        and math.isfinite(first)
        and math.isfinite(past)
        and first < past
    )
    for first, past in reversed(spans):
        if first < start < past:
            start = first
    for first, past in spans:
        if first < end < past:
            end = past
    return start, end


def planned_cuts(
    scenes: Sequence[tuple[int, int | None, float, str]],
    *,
    opening_cut: float = 0.0,
    last_words: Sequence[float | None] = (),
    sounded: Sequence[bool] = (),
    clip_starts: Sequence[float] = (),
    clip_end_limits: Sequence[float | None] = (),
) -> list[Cut]:
    """Each scene's number, clip, duration and overlay, played with its own sound one after
    another: the first clip from `opening_cut` seconds in, and each clip up to
    AFTER_LAST_WORD_SECONDS after its last word, from `last_words` (the end of each clip's
    last word, None when unknown), picture and sound alike. A clip with no word time plays to
    its end. For a music-only cut the duration is already fitted to its plan, and
    `sounded` marks it for silence. `clip_starts` can move each cut into its saved clip;
    durations and the opening trim are then measured from that point. `clip_end_limits`
    caps the final source cut at a known clean end, including after rounding."""
    planned = []
    start = 0.0
    for number, (scene, clip, seconds, overlay) in enumerate(scenes):
        sound = clip is not None and (not sounded or sounded[number])
        begin = clip_starts[number] if clip_starts else 0.0
        last_word = last_words[number] if number < len(last_words) else None
        if sound:
            cut_from, cut_to = spoken_clip_bounds(
                begin, seconds, opening_cut if number == 0 else 0.0, last_word
            )
        else:
            cut_from, cut_to = begin, round(begin + seconds, 3)
        if clip_end_limits and (limit := clip_end_limits[number]) is not None:
            cut_to = min(cut_to, limit)
        end = round(start + cut_to - cut_from, 3)
        planned.append(
            Cut(
                scene=scene,
                clip=clip,
                clip_start=cut_from if clip is not None else 0.0,
                clip_end=cut_to if clip is not None else 0.0,
                start=start,
                end=end,
                overlay=overlay,
                voice_clip_start=cut_from if sound else 0.0,
                voice_clip_end=cut_to if sound else 0.0,
                voice_start=start,
                voice_end=end,
                sounded=sound,
            )
        )
        start = end
    return planned


def timed_script(line: str, heard: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The line's own words, as the script writes them, each timed from the words heard: the
    transcriber may write a word differently ("Beard Brand" for "Beardbrand", "$14.99" for
    "fourteen ninety-nine"), but it knows when each was said. The voice is trusted to say
    the line as written."""
    written = line.split()
    matched = difflib.SequenceMatcher(
        None,
        [_plain(word) for word in written],
        [_plain(word["text"]) for word in heard],
        autojunk=False,
    )
    timed: list[dict[str, Any]] = []
    for kind, first, past, heard_first, heard_past in matched.get_opcodes():
        if kind == "equal":
            timed += [
                {"text": word, "start": said["start"], "end": said["end"]}
                for word, said in zip(
                    written[first:past], heard[heard_first:heard_past], strict=True
                )
            ]
        elif kind == "replace":
            # Heard differently: the written words share the time the heard ones took.
            timed += _spread(
                written[first:past], heard[heard_first]["start"], heard[heard_past - 1]["end"]
            )
        elif kind == "delete":
            # Not heard at all: the written words go in the gap between their neighbours.
            gap_start = timed[-1]["end"] if timed else heard[0]["start"]
            gap_end = heard[heard_first]["start"] if heard_first < len(heard) else gap_start
            timed += _spread(written[first:past], gap_start, max(gap_start, gap_end))
        # Words heard that the line doesn't have ("insert") aren't shown.
    return _none_left_untimed(timed)


def _none_left_untimed(timed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`timed`, with any words given no time, such as one not heard between two heard back
    to back, sharing the time of the word before them, or of the word after them at the
    start of the line, so their caption is seen."""
    shared: list[dict[str, Any]] = []
    at = 0
    while at < len(timed):
        past = at
        while past < len(timed) and timed[past]["start"] == timed[past]["end"]:
            past += 1
        if past == at:
            shared.append(timed[at])
            at += 1
            continue
        if shared:
            together = [shared.pop(), *timed[at:past]]
        elif past < len(timed):
            together = [*timed[at:past], timed[past]]
            past += 1
        else:
            # Not one word of the line has any time: there is none to share.
            together = timed[at:past]
        shared += _spread(
            [word["text"] for word in together],
            min(word["start"] for word in together),
            max(word["end"] for word in together),
        )
        at = past
    return shared


def _plain(word: str) -> str:
    """A word as it is compared: lowercased, without punctuation."""
    return "".join(character for character in word.lower() if character.isalnum())


def _spread(words: Sequence[str], start: float, end: float) -> list[dict[str, Any]]:
    """`words` timed one after another from `start` to `end`, each given a share of the time
    as long as the word."""
    lengths = [max(1, len(_plain(word))) for word in words]
    total = sum(lengths)
    timed = []
    for number, word in enumerate(words):
        timed.append(
            {
                "text": word,
                "start": round(start + (end - start) * sum(lengths[:number]) / total, 3),
                "end": round(start + (end - start) * sum(lengths[: number + 1]) / total, 3),
            }
        )
    return timed


def captions(cuts: Sequence[Cut], words: Sequence[list[dict[str, Any]]]) -> list[Caption]:
    """The ad's captions, from the timed words of each cut's clip: up to CAPTION_WORDS at a
    time, split as evenly as that allows, never running from one scene into the next, and
    timed from where the cut's voice plays in the ad rather than from the start of its clip:
    captions follow the voice, not the picture."""
    drawn: list[Caption] = []
    for cut, heard in zip(cuts, words, strict=True):
        if not cut.sounded or not heard:
            continue
        # A word's time is measured from the start of its clip; the ad's clock differs from
        # that by however much of the clip's voice was cut away, and by when the voice plays.
        shift = cut.voice_start - cut.voice_clip_start
        groups = math.ceil(len(heard) / CAPTION_WORDS)
        size, extra = divmod(len(heard), groups)
        at = 0
        for group in range(groups):
            said = heard[at : at + size + (1 if group < extra else 0)]
            at += len(said)
            drawn.append(
                Caption(
                    text=" ".join(word["text"] for word in said),
                    start=round(max(cut.voice_start, said[0]["start"] + shift), 3),
                    end=round(min(cut.voice_end, said[-1]["end"] + shift), 3),
                )
            )
    return drawn


# How far captions sit above the bottom of the frame and the overlay below its top: inside
# the safe area, with a little room to spare.
CAPTION_MARGIN = FRAME_HEIGHT - SAFE_BOTTOM + 20
OVERLAY_MARGIN = SAFE_TOP + 20

# How the text on the ad is drawn, in the ASS format ffmpeg draws with libass. Captions and
# overlays are white and bold so they read over any picture. A caption is outlined (border
# style 1) and centred along the bottom (alignment 2) above a margin; an overlay sits in a
# half-dark box (border style 3, whose box takes the outline colour) centred along the top
# (alignment 8) below one. The end card's words are drawn in Inter, each row centred
# (alignment 5) where end_card_layout puts it, in its own font, size and colour. Sizes are
# for a FRAME_WIDTH by FRAME_HEIGHT frame.
TEXT_STYLES = f"""\
[Script Info]
ScriptType: v4.00+
PlayResX: {FRAME_WIDTH}
PlayResY: {FRAME_HEIGHT}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, \
BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, \
BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,DejaVu Sans,84,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,\
100,100,0,0,1,5,0,2,60,60,{CAPTION_MARGIN},1
Style: Overlay,DejaVu Sans,72,&H00FFFFFF,&H00FFFFFF,&H80000000,&H80000000,-1,0,0,0,\
100,100,0,0,3,18,0,8,60,60,{OVERLAY_MARGIN},1
Style: EndCard,Inter Medium,50,&H00202020,&H00202020,&H00FFFFFF,&H00FFFFFF,0,0,0,0,\
100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def write_text_to_draw(
    drawn: Sequence[Caption], parts: Sequence[Cut], into: Path, end_card: EndCard | None = None
) -> None:
    """Write the text on the ad as an ASS file for ffmpeg to draw, at `into`: the captions,
    each part's overlay for as long as its picture plays, or, for a part whose picture
    plays not at all, while its line is said, and the end card's words while it shows,
    each part of them popping in after the one before."""
    lines = [TEXT_STYLES]
    lines += [_shown("Caption", caption.text, caption.start, caption.end) for caption in drawn]
    lines += [
        _shown("Overlay", part.overlay, part.start, part.end)
        if part.end > part.start
        else _shown("Overlay", part.overlay, part.voice_start, part.voice_end)
        for part in parts
        if part.overlay
    ]
    if end_card is not None:
        for words in end_card_layout(end_card.card).words:
            lines += _end_card_words(words, end_card.start, end_card.end)
    into.write_text("".join(lines), encoding="utf-8")


# How a row of words pops in (spec #783): from POP_FROM of its size and see-through, it grows
# to POP_OVER and fully solid by POP_PEAK of its POP_MS, then settles at its size. The first
# part of words starts FIRST_POP_MS after the card does, each next one POP_APART_MS later.
POP_FROM = 70
POP_OVER = 107
POP_PEAK = 0.6
POP_MS = 420
FIRST_POP_MS = 120
POP_APART_MS = 110


def pop_in(order: int) -> str:
    """The ASS tags that pop in the part of words drawn `order`th, counted from 0, timed from
    the start of the card."""
    starts = FIRST_POP_MS + POP_APART_MS * order
    peak = starts + round(POP_MS * POP_PEAK)
    return (
        f"\\fscx{POP_FROM}\\fscy{POP_FROM}\\alpha&HFF&"
        f"\\t({starts},{peak},\\fscx{POP_OVER}\\fscy{POP_OVER}\\alpha&H00&)"
        f"\\t({peak},{starts + POP_MS},\\fscx100\\fscy100)"
    )


def _end_card_words(words: Words, start: float, end: float) -> list[str]:
    """A row of the end card's words as the ASS format lists it, crossed out if it is, over
    its pill, if it has one, drawn behind it at the same place so the two pop in as one."""
    placed = f"\\an5\\pos({words.middle_x:.1f},{words.middle_y:.1f})"
    drawn = []
    if words.pill:
        width = round(words.width + 2 * BADGE_PADDING[1] * words.size / BADGE_LOOK.size)
        height = round(words.height)
        drawn.append(
            _shown(
                "EndCard",
                _pill(width, height),
                start,
                end,
                styled=f"{placed}\\p1\\1c{_ass_colour(words.pill)}{pop_in(words.order)}",
            )
        )
    drawn.append(
        _shown(
            "EndCard",
            words.text,
            start,
            end,
            styled=f"{placed}\\fn{words.font}\\fs{words.size * _em():.1f}"
            f"\\1c{_ass_colour(words.colour)}\\s{int(words.struck)}\\q2{pop_in(words.order)}",
            layer=1,
        )
    )
    return drawn


def _pill(width: int, height: int) -> str:
    """An ASS drawing of a fully rounded pill `width` by `height`."""
    r = height / 2
    k = r * 0.5523  # a quarter circle's Bezier handle
    w, h = width, height
    return (
        f"m {r:g} 0 l {w - r:g} 0 b {w - r + k:g} 0 {w:g} {r - k:g} {w:g} {r:g} "
        f"b {w:g} {r + k:g} {w - r + k:g} {h:g} {w - r:g} {h:g} l {r:g} {h:g} "
        f"b {r - k:g} {h:g} 0 {r + k:g} 0 {r:g} b 0 {r - k:g} {r - k:g} 0 {r:g} 0"
    )


def _ass_colour(colour: str) -> str:
    """A "#rrggbb" colour as ASS writes one: blue, green, red."""
    red, green, blue = rgb_of(colour)
    return f"&H{blue:02X}{green:02X}{red:02X}&"


def _shown(
    style: str, text: str, start: float, end: float, styled: str = "", layer: int = 0
) -> str:
    """One piece of text as the ASS format lists it: in `style`, from `start` to `end`, with
    any `styled` override tags first, on `layer` (higher layers are drawn over lower)."""
    # Braces and backslashes would be read as styling, not shown.
    shown = text.replace("\\", "").replace("{", "(").replace("}", ")")
    tags = f"{{{styled}}}" if styled else ""
    return (
        f"Dialogue: {layer},{_timestamp(start)},{_timestamp(end)},{style},,0,0,0,,{tags}{shown}\n"
    )


def _timestamp(seconds: float) -> str:
    """Seconds as the ASS format writes a time: hours, minutes, seconds and centiseconds,
    counted in whole centiseconds so a time never rounds up to 60 seconds."""
    hours, rest = divmod(round(seconds * 100), 360_000)
    minutes, rest = divmod(rest, 6_000)
    whole, centi = divmod(rest, 100)
    return f"{hours}:{minutes:02d}:{whole:02d}.{centi:02d}"


def seconds_of(media: Path) -> float:
    """How long an audio or video file lasts, as ffprobe reads it."""
    probed = _probe("-show_entries", "format=duration", "-of", "json", str(media))
    return float(json.loads(probed)["format"]["duration"])


def first_frame_at_or_after(media: Path, start: float) -> float | None:
    """The first video frame at or after `start`, on the same clock as ffmpeg's trim."""
    probed = json.loads(
        _probe(
            "-select_streams",
            "v:0",
            "-show_frames",
            "-show_entries",
            "format=start_time:frame=best_effort_timestamp_time",
            "-of",
            "json",
            str(media),
        )
    )
    # Without -copyts ffmpeg starts its inputs at zero, using the format's start time.
    origin = float(probed["format"].get("start_time", "0"))
    for frame in probed.get("frames", []):
        timestamp = frame.get("best_effort_timestamp_time")
        if timestamp is not None and (at := round(float(timestamp) - origin, 6)) >= start:
            return at
    return None


def output_frames(start: float, end: float, *, text_on_timeline: bool = False) -> int:
    """The number of frames from start to end on the ad's frame grid."""
    if text_on_timeline:
        # The backdrop and overlay both change at the first frame at or after a cut.
        # Nearest-frame rounding can drop a one-frame text cut at a half-frame tie.
        return frames_before(end) - frames_before(start)
    return round(end * FRAME_RATE) - round(start * FRAME_RATE)


def _probe(*arguments: str) -> str:
    """What ffprobe says about a file, run with `arguments`. Raises AssemblyFailed, saying
    what ffprobe said, if it fails or takes over a minute."""
    try:
        probed = subprocess.run(
            [settings.FFPROBE, "-v", "error", *arguments],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired as late:
        raise AssemblyTimedOut(f"ffprobe took over {late.timeout:g} seconds") from late
    if probed.returncode != 0:
        raise AssemblyFailed(probed.stderr.strip()[-2000:])
    return probed.stdout


def has_sound(media: Path) -> bool:
    """Whether a video has a sound track, as ffprobe reads it."""
    probed = _probe(
        "-select_streams", "a", "-show_entries", "stream=index", "-of", "json", str(media)
    )
    return bool(json.loads(probed)["streams"])


def speech_times(
    cuts: Sequence[Cut],
    drawn: Sequence[Caption],
    *,
    sounded: Sequence[bool],
    heard: Sequence[Sequence[Mapping[str, Any]]] = (),
) -> list[tuple[float, float]]:
    """When someone talks in the ad, in seconds, in order. In each cut: while each word
    `heard` in its clip is said (one list for each cut, timed from the clip's start), as a
    clip's voice may say words its script lacks, and its sound is kept to the last of them;
    while each of its captions is said when none was heard with a time; and all through the
    voice of a cut that has sound (`sounded`, one for each cut) but neither, as its words
    weren't timed. Two times with a pause shorter than MUSIC_RISES_AFTER_SECONDS between
    them are one."""
    times: list[tuple[float, float]] = []
    for number, (cut, sound) in enumerate(zip(cuts, sounded, strict=True)):
        if not cut.sounded or not sound:
            continue
        # A word's time is measured from the start of its clip, as captions() shifts it.
        shift = cut.voice_start - cut.voice_clip_start
        words = [
            (
                round(max(cut.voice_start, start + shift), 3),
                round(min(cut.voice_end, end + shift), 3),
            )
            for word in (heard[number] if number < len(heard) else [])
            for start, end in [(word.get("start"), word.get("end"))]
            if isinstance(start, (int, float)) and isinstance(end, (int, float))
        ]
        words = [(start, end) for start, end in words if start < end]
        captioned = [
            (caption.start, caption.end)
            for caption in drawn
            if caption.start < cut.voice_end and caption.end > cut.voice_start
        ]
        if words:
            times += words
        elif captioned:
            times += captioned
        else:
            times.append((cut.voice_start, cut.voice_end))
    times.sort()
    joined: list[tuple[float, float]] = []
    for start, end in times:
        if joined and start - joined[-1][1] < MUSIC_RISES_AFTER_SECONDS:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((start, end))
    return joined


def music_level(speech: Sequence[tuple[float, float]], mix: MusicMix = DEFAULT_MUSIC_MIX) -> str:
    """How loud the music plays at each moment `t` of the ad, as an ffmpeg expression:
    the chosen levels during and between speech, with the same ramps at the edges. A
    moment overrides the speech mix from its start until its end."""
    level = str(mix.alone)
    if speech and mix.under_voice != mix.alone:
        # The amount of speech at `t`: 1 during speech, 0 well outside it, with ramps.
        down = [
            f"clip(min((t-{start:.3f})/{MUSIC_DIP_SECONDS}+1,"
            f"({end:.3f}-t)/{MUSIC_SWELL_SECONDS}+1),0,1)"
            for start, end in speech
        ]
        deepest = down[0]
        for more in down[1:]:
            deepest = f"max({deepest},{more})"
        change = Decimal(str(mix.under_voice)) - Decimal(str(mix.alone))
        level = f"{mix.alone}{change:+}*{deepest}"
    for moment in mix.moments:
        level = f"if(gte(t,{moment.start})*lt(t,{moment.end}),{moment.level},{level})"
    return level


def music_filters(
    music_seconds: float,
    ad_seconds: float,
    speech: Sequence[tuple[float, float]],
    mix: MusicMix = DEFAULT_MUSIC_MIX,
    ending: MusicJoin | None = None,
) -> str:
    """How the music is fitted under the ad: turned down under the voice and up where no one
    talks, as music_level says. Music that ends on its song's own final hit (`ending`) fades
    only a ring-out still sounding at the ad's end, over its last second. Otherwise a longer
    track (`music_seconds`, counting its repeats) fades to the end of the ad, and a track
    that runs out during the ad fades over its own ending."""
    # The level is worked out for each 256 samples, a few milliseconds, so it changes
    # smoothly rather than in steps as long as ffmpeg's usual blocks of sound.
    fitted = ["asetnsamples=n=256", f"volume='{music_level(speech, mix)}':eval=frame"]
    if ending is not None:
        if ending.fade_tail:
            fade = min(ad_seconds, music_ending.TAIL_FADE_SECONDS)
            fitted.append(f"afade=t=out:st={round(ad_seconds - fade, 3)}:d={fade}")
    elif music_seconds > ad_seconds:
        fade = min(ad_seconds, MUSIC_END_FADE_SECONDS)
        fade_from = round(ad_seconds - fade, 3)
        fitted.append(f"afade=t=out:st={fade_from}:d={fade}")
    elif music_seconds < ad_seconds:
        fade_from = round(max(0.0, music_seconds - MUSIC_FADE_SECONDS), 3)
        fitted.append(f"afade=t=out:st={fade_from}:d={MUSIC_FADE_SECONDS}")
    return ",".join(fitted)


def music_can_repeat(*, has_words_layer: bool, has_speech: bool) -> bool:
    """Whether this ad loops the track if it runs out."""
    return has_words_layer or not has_speech


def _music_playback(timing: MusicTiming, repeats: int) -> str:
    """Trim the inaudible lead-in before the mix or any repeats use the track's clock."""
    start = round(timing.start * MUSIC_PLAYBACK_RATE)
    playback = f"aresample={MUSIC_PLAYBACK_RATE},atrim=start_sample={start},asetpts=N/SR/TB"
    if repeats:
        samples = round(timing.seconds * MUSIC_PLAYBACK_RATE)
        playback += f",aloop=loop={repeats}:size={samples}"
    return playback


def music_graph(
    source: str,
    timing: MusicTiming,
    repeats: int,
    fitted: str,
    ending: MusicJoin | None = None,
) -> str:
    """The filters that make the ad's music from the track at `source`, labelled [music]:
    the track from its first sound, repeated `repeats` times, or its opening up to the seam
    and then its ending (music_ending.MusicJoin), crossfaded on the seam; then `fitted`."""
    if ending is None:
        return f"{source}{_music_playback(timing, repeats)},{fitted}[music]"
    rate = MUSIC_PLAYBACK_RATE
    half = ending.crossfade / 2
    opening_from = round(ending.lead * rate)
    opening_to = round((ending.lead + ending.seam + half) * rate)
    ending_from = round((ending.ending_from - half) * rate)
    return (
        f"{source}aresample={rate},asplit=2[opening][ending];"
        f"[opening]atrim=start_sample={opening_from}:end_sample={opening_to},"
        "asetpts=N/SR/TB[opened];"
        f"[ending]atrim=start_sample={ending_from},asetpts=N/SR/TB[ended];"
        f"[opened][ended]acrossfade=ns={round(ending.crossfade * rate)}:c1=tri:c2=tri,"
        f"{fitted}[music]"
    )


@dataclass(frozen=True)
class WordsLayer:
    path: Path
    end: float


def _voice_window(cut: Cut) -> str:
    return f"atrim=start={cut.voice_clip_start}:end={cut.voice_clip_end}"


def _voice_gains(
    parts: Sequence[tuple[Path | None, Cut]],
    sounded: Sequence[bool],
    loudness_problem: Callable[[str], None] | None,
) -> list[float]:
    if sum(sounded) < 2:
        return [0.0] * len(parts)
    levels: list[float | None] = []
    for (clip, cut), sound in zip(parts, sounded, strict=True):
        if clip is None or not sound:
            levels.append(None)
            continue
        try:
            measured = audio_loudness.measure(clip, audio_filter=_voice_window(cut))
        except audio_loudness.MeasurementFailed as failed:
            if loudness_problem is not None:
                loudness_problem(
                    f"Kept the clips' original voice levels: scene {cut.scene} could not be "
                    f"measured. {failed}."
                )
            return [0.0] * len(parts)
        if not measured.audible and not measured.silent and loudness_problem is not None:
            loudness_problem(
                f"Kept scene {cut.scene}'s original voice level because its audio fell below "
                "the loudness meter's gate."
            )
        levels.append(measured.integrated if measured.audible else None)
    return audio_loudness.matching_voice_gains(levels)


def join(
    parts: Sequence[tuple[Path | None, Cut]],
    into: Path,
    *,
    music: Path,
    drawn: Sequence[Caption],
    heard: Sequence[Sequence[Mapping[str, Any]]] = (),
    end_card: EndCard | None = None,
    card_picture: Path | None = None,
    words_layer: WordsLayer | None = None,
    music_mix: MusicMix = DEFAULT_MUSIC_MIX,
    music_timing: MusicTiming | None = None,
    music_ending: MusicJoin | None = None,
    loudness_problem: Callable[[str], None] | None = None,
) -> float | None:
    """Cut each clip file to its part's picture and voice, join the pictures, in order, and
    the voices, in order, apart, as each plays at its own time, and put them together with
    the music under the voice, risen where no one talks (see speech_times: the words `heard`
    in each part's clip, one list for each part), the captions drawn along the bottom and
    each part's overlay along the top, into the finished ad at `into`, ending on the
    `end_card`, if given, its words drawn over its `card_picture` (end_card_picture), over
    the music alone. The ad lasts as long as its picture. If a music-only timeline runs
    longer than its track, repeat the track and return its original duration. A words
    layer goes above the clips, plain text-only stretches and the plain end-card stretch,
    below the captions. With a words layer, the music repeats even when some clips speak.
    Given a `music_ending`, the music is the song's opening joined to its own ending."""
    align_with_words = words_layer is not None or any(clip is None for clip, _ in parts)

    inputs: list[str] = []
    filters: list[str] = []
    pictures: list[str] = []
    voices: list[str] = []
    sounded = [clip is not None and cut.sounded and has_sound(clip) for clip, cut in parts]
    gains = _voice_gains(parts, sounded, loudness_problem)
    input_number = 0
    for number, ((clip, cut), sound, gain) in enumerate(zip(parts, sounded, gains, strict=True)):
        if clip is not None:
            inputs += ["-i", str(clip)]
        # Each part's clock starts again from 0, so the parts play one after another, at the
        # one size and rate the ad is made at. Each is cut to the frames between where it
        # starts and ends in the ad, counted from the ad's start, so the pictures never drift
        # from the voices, which are joined apart: its last frame is held for any it lacks.
        frames = output_frames(cut.start, cut.end, text_on_timeline=align_with_words)
        if frames > 0:
            if clip is None:
                filters.append(_plain_frames(frames, f"v{number}"))
            else:
                filters.append(f"[{input_number}:v]{_retained_picture(cut, frames)}[v{number}]")
            pictures.append(f"[v{number}]")
        # A voice whose clip's sound runs out early is made up with silence, so the voices
        # after it still start on time; a clip with no sound at all plays silence for its
        # voice's time.
        voice_seconds = round(cut.voice_end - cut.voice_start, 3)
        if sound:
            volume = f"volume={gain:.3f}dB," if gain else ""
            filters.append(
                f"[{input_number}:a]{_voice_window(cut)},asetpts=PTS-STARTPTS,"
                f"{volume}apad=whole_dur={voice_seconds}[a{number}]"
            )
        else:
            filters.append(
                f"anullsrc=channel_layout=stereo:sample_rate=48000,"
                f"atrim=end={voice_seconds}[a{number}]"
            )
        voices.append(f"[a{number}]")
        if clip is not None:
            input_number += 1
    ad_seconds = parts[-1][1].end
    if words_layer is not None:
        ad_seconds = words_layer.end
        frames = output_frames(parts[-1][1].end, ad_seconds, text_on_timeline=align_with_words)
        if frames > 0:
            filters.append(_plain_frames(frames, "card"))
            pictures.append("[card]")
        inputs += ["-i", str(words_layer.path)]
    elif end_card is not None:
        ad_seconds = end_card.end
        assert card_picture is not None, "an end card is drawn over its picture"
        pictures.append("[card]")
        filters.append(
            _end_card_picture(
                input_number,
                output_frames(end_card.start, end_card.end, text_on_timeline=align_with_words),
            )
        )
        inputs += ["-loop", "1", "-framerate", str(FRAME_RATE), "-i", str(card_picture)]
    # A one-frame concat input has no second timestamp to indicate its duration.
    # Every input already has the ad's frame rate, so number the joined frames in order.
    filters.append(
        f"{''.join(pictures)}concat=n={len(pictures)}:v=1:a=0,setpts=N/({FRAME_RATE}*TB)[joined]"
    )
    filters.append(f"{''.join(voices)}concat=n={len(voices)}:v=0:a=1[said]")
    # ffmpeg reads the text to draw from a file beside the ad, whose path has nothing to
    # escape.
    text = into.parent / "text.ass"
    cuts = [cut for _, cut in parts]
    video = "joined"
    if words_layer is not None:
        cuts = [replace(cut, overlay="") for cut in cuts]
        filters.append(f"[joined][{input_number}:v]overlay=eof_action=pass:alpha=straight[words]")
        video = "words"
    write_text_to_draw(drawn, cuts, text, end_card if words_layer is None else None)
    # The end card's fonts are read from the repo's folder of them, not the machine's.
    filters.append(f"[{video}]subtitles=filename={text}:fontsdir={FONTS}[v]")
    music_input = input_number + (1 if end_card is not None or words_layer is not None else 0)
    if music_timing is None:
        try:
            _, music_timing = read_music(music)
        except subprocess.TimeoutExpired as late:
            raise AssemblyTimedOut(
                f"ffmpeg took over {late.timeout:g} seconds reading music"
            ) from late
        except subprocess.CalledProcessError as failed:
            raise AssemblyFailed(failed.stderr.decode(errors="replace").strip()[-2000:]) from failed
    music_seconds = music_timing.seconds
    repeats = 0
    repeat_music = music_can_repeat(
        has_words_layer=words_layer is not None, has_speech=any(cut.sounded for cut in cuts)
    )
    if music_ending is None and 0 < music_seconds < ad_seconds and repeat_music:
        repeats = math.ceil(ad_seconds / music_seconds) - 1
    inputs += ["-i", str(music)]
    speech = speech_times([cut for _, cut in parts], drawn, sounded=sounded, heard=heard)
    played = music_seconds
    if repeats:
        # A repeated track fades to the ad's end rather than stop with its intro starting
        # again under the end card; only a sliver of a repeat plays on unfaded.
        last_play = ad_seconds - music_seconds * repeats
        played = ad_seconds + 1.0 if last_play > REPEAT_SLIVER_SECONDS else ad_seconds
    music_for_ad = music_filters(played, ad_seconds, speech, music_mix, music_ending)
    filters.append(
        music_graph(f"[{music_input}:a]", music_timing, repeats, music_for_ad, music_ending)
    )
    # A picture that plays on past the last line plays over the music only. The voice is
    # padded without end and the mix cut at the ad's end: amix drops the voice it still holds
    # when the voice, its first input, ends while the longer music lags behind, which cut the
    # last line off about 1.2 s early in every graded test ad (08 Oct).
    filters.append("[said]apad[voice]")
    # Keep the relative mix and hold peaks under MIX_PEAK before the loudness measurement.
    filters.append(
        f"[voice][music]amix=inputs=2:duration=first:normalize=0,"
        f"alimiter=limit={MIX_PEAK}:level=0:latency=1,atrim=end={ad_seconds}[a]"
    )
    with tempfile.TemporaryDirectory(dir=into.parent) as folder:
        raw = Path(folder) / "mix.mov"
        _ffmpeg(
            *inputs,
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[v]",
            "-map",
            "[a]",
            *VIDEO_ENCODING,
            "-c:a",
            "pcm_f32le",
            str(raw),
        )
        _finish_sound(raw, into, loudness_problem)
    return music_seconds if repeats else None


def _finish_sound(raw: Path, into: Path, loudness_problem: Callable[[str], None] | None) -> None:
    mastered = None
    try:
        levels = audio_loudness.measure(raw)
    except audio_loudness.MeasurementFailed as failed:
        problem = str(failed)
    else:
        if levels.audible:
            mastered, problem = _verified_master(raw, levels.normalization())
        else:
            problem = "" if levels.silent else "its audio fell below the loudness meter's gate"
    if mastered is None:
        _mux(raw, into, "")
        kept = "Kept the ad's mix at its original level"
    else:
        mastered.replace(into)
        kept = "Kept the closest measured mix within the peak ceiling"
    if problem and loudness_problem is not None:
        loudness_problem(f"{kept}: {problem.rstrip('.')}.")


def _verified_master(raw: Path, normalization: str) -> tuple[Path | None, str]:
    """Encode from the original PCM each time, and measure what a player will hear."""
    best, best_error = None, math.inf
    gain = 0.0
    ceiling = float(audio_loudness.ENCODING_PEAK_DBTP)
    filters = normalization
    # Allow three corrections after the first encode. Lowering the peak ceiling can
    # pull loudness down, and the AAC encoder can overshoot after either correction.
    for attempt in range(4):
        candidate = raw.with_name(f"master-{attempt}.mp4")
        try:
            _mux(raw, candidate, filters)
            measured = audio_loudness.measure(candidate)
        except (AssemblyFailed, audio_loudness.MeasurementFailed) as failed:
            return best, f"FFmpeg could not verify a mastered audio encode. {failed}"
        if not measured.audible:
            return best, "the encoded audio fell below the loudness meter's gate"
        difference = audio_loudness.TARGET_LUFS - measured.integrated
        peak_excess = measured.true_peak - audio_loudness.FINAL_PEAK_DBTP
        if peak_excess <= 0:
            if abs(difference) <= audio_loudness.LOUDNESS_TOLERANCE_LU:
                return candidate, ""
            if abs(difference) < best_error:
                best, best_error = candidate, abs(difference)
        gain += difference
        if peak_excess > 0:
            ceiling -= peak_excess + audio_loudness.AAC_HEADROOM_DB
        limits = audio_loudness.peak_limited_gain(gain, ceiling)
        filters = f"{normalization},{limits}"
    return (
        best,
        f"the encoded mix missed the loudness or peak target after correction "
        f"({measured.integrated:g} LUFS, {measured.true_peak:g} dBTP)",
    )


def _mux(raw: Path, into: Path, normalization: str) -> None:
    _ffmpeg(
        "-i",
        str(raw),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
        "-c:v",
        "copy",
        *(["-af", normalization] if normalization else []),
        "-c:a",
        "aac",
        # Let the browser start playing before the whole ad has arrived.
        "-movflags",
        "+faststart",
        str(into),
    )


def frames_before(seconds: float, frame_rate: int = FRAME_RATE) -> int:
    """Count the frame starts strictly before a time on the ad's clock."""
    return int((Decimal(str(seconds)) * frame_rate).to_integral_value(rounding=ROUND_CEILING))


def _retained_picture(cut: Cut, frames: int) -> str:
    """Trim the source, normalize its shape and rate and hold a sparse clip's last frame."""
    return (
        f"trim=start={cut.clip_start}:end={cut.clip_end},setpts=PTS-STARTPTS,"
        f"scale={FRAME_WIDTH}:{FRAME_HEIGHT},setsar=1,fps={FRAME_RATE}:eof_action=pass,"
        f"tpad=stop_mode=clone:stop={frames - 1},trim=end_frame={frames}"
    )


def picture_at_words_time(media: Path, cut: Cut, second: float, output: Path) -> bytes:
    """Draw the same retained source frame the join plays under this words-layer frame."""
    length = output_frames(cut.start, cut.end, text_on_timeline=True)
    number = frames_before(second) - frames_before(cut.start)
    if not 0 <= number < length:
        raise ValueError("The words preview is outside its kept cut.")
    _ffmpeg(
        "-nostdin",
        "-y",
        "-i",
        str(media),
        "-an",
        "-vf",
        f"{_retained_picture(cut, length)},select=eq(n\\,{number})",
        "-frames:v",
        "1",
        "-threads",
        "1",
        str(output),
    )
    return output.read_bytes()


def _plain_frames(frames: int, label: str) -> str:
    return (
        f"color=c=black:s={FRAME_WIDTH}x{FRAME_HEIGHT}:r={FRAME_RATE},"
        f"setsar=1,trim=end_frame={frames}[{label}]"
    )


def _end_card_picture(input_number: int, frames: int) -> str:
    """The filter that plays the end card's picture, ffmpeg's input `input_number`, for as
    long as the card shows, as [card]. Its words are drawn over it with the rest of the
    ad's text."""
    return (
        f"[{input_number}:v]scale={FRAME_WIDTH}:{FRAME_HEIGHT},setsar=1,fps={FRAME_RATE},"
        f"format=yuv420p,trim=end_frame={frames}[card]"
    )


def _ffmpeg(*arguments: str) -> None:
    """Run ffmpeg with `arguments`. Raises AssemblyFailed, saying what ffmpeg said, if it
    fails or takes over TIMEOUT_SECONDS."""
    try:
        ffmpeg = subprocess.run(
            [settings.FFMPEG, "-hide_banner", "-loglevel", "error", *arguments],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as late:
        raise AssemblyTimedOut(f"ffmpeg took over {late.timeout:g} seconds") from late
    if ffmpeg.returncode != 0:
        raise AssemblyFailed(ffmpeg.stderr.strip()[-2000:])
