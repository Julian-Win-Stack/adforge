"""Find a filmed scene the words page hides under something that does not move.

The words page is drawn over the filmed clips. When it covers a filmed cut's whole frame for the
cut's whole time with a picture that stays the same, the clip underneath never shows and the
scene plays as a still picture. This is measured on the drawn frames, not read from the HTML.
"""

import io
from collections.abc import Sequence
from dataclasses import dataclass, field

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from .assembly import FRAME_HEIGHT, FRAME_RATE, FRAME_WIDTH

# Frames between two measured frames of a filmed cut: 5 a second.
SAMPLE_EVERY = FRAME_RATE // 5
# A measured frame covers the clip when at least this share of it is opaque.
COVERED_SHARE = 0.95
# A scene is covered when at least this share of its measured frames cover it.
COVERED_FRAMES = 0.9
# The cover moves when more than this share of its detail changes from its first covered frame.
# Where words were drawn is left out, so words animating over a still picture do not count as
# moving. A soft photo zoomed only 1.005 times over 3.5 seconds changes over half its detail.
MOVED_SHARE = 0.05
# The frames are compared this small: words and a moving picture both still show.
_SMALL = (FRAME_WIDTH // 10, FRAME_HEIGHT // 10)
# Grey levels a small pixel must change by to count as changed. The page draws the same frame
# the same way every time, so a cover that does not move changes no pixel at all.
_CHANGED_LEVELS = 4
# A small pixel is detail when its 3 x 3 neighbourhood spans at least this many grey levels.
_DETAIL_LEVELS = 16
# A cover with less detail than this share of the frame is a flat fill: nothing shows it move.
_LEAST_DETAIL = 0.01
# Alpha at or above this is opaque (small pixels average the frame's alpha).
_OPAQUE_ALPHA = 250
# Small pixels left out around each word box, for its antialiasing, outline and glow.
_WORDS_MARGIN = 2

# Where the page's words are drawn, as [left, top, right, bottom] in frame pixels.
WORD_BOXES = r"""
() => {
    const boxes = [];
    const range = document.createRange();
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) {
        if (!walk.currentNode.textContent.trim()) continue;
        range.selectNodeContents(walk.currentNode);
        for (const rect of range.getClientRects()) {
            if (rect.width && rect.height) {
                boxes.push([rect.left, rect.top, rect.right, rect.bottom]);
            }
        }
    }
    return boxes;
}
"""

type Box = Sequence[float]

STILL_SCENE = (
    "Scene {scene} will play as a still picture from {start:g} to {end:g} seconds: the words "
    "page covers its whole frame for its whole time with something that does not move, so its "
    "filmed clip never shows. Make it move before joining: take the cover off and fix the clip "
    "underneath (film it again, or keep only its clean seconds), or fix its starting picture "
    "and film it again. Leave it only if the owner's own words asked for a still picture here."
)


@dataclass(frozen=True)
class _Measure:
    opaque: float
    grey: Image.Image


def measure(frame: bytes) -> _Measure:
    """The share of a drawn frame that is opaque, and the frame small and grey to compare."""
    with Image.open(io.BytesIO(frame)) as picture:
        small = picture.convert("RGBA").resize(_SMALL, Image.Resampling.BOX)
    alpha = small.getchannel("A").histogram()
    opaque = sum(alpha[_OPAQUE_ALPHA:]) / (_SMALL[0] * _SMALL[1])
    return _Measure(opaque, small.convert("L"))


def _without_words(boxes: Sequence[Box]) -> Image.Image:
    """The small frame's pixels away from every word box (255) and near one (0)."""
    mask = Image.new("L", _SMALL, 255)
    draw = ImageDraw.Draw(mask)
    across, down = _SMALL[0] / FRAME_WIDTH, _SMALL[1] / FRAME_HEIGHT
    for left, top, right, bottom in boxes:
        draw.rectangle(
            (
                left * across - _WORDS_MARGIN,
                top * down - _WORDS_MARGIN,
                right * across + _WORDS_MARGIN,
                bottom * down + _WORDS_MARGIN,
            ),
            fill=0,
        )
    return mask


def _changed_share(first: Image.Image, other: Image.Image, mask: Image.Image) -> float:
    """The share of the first frame's detail (its edges and texture, away from words) that
    changed in the other frame. Flat ground, such as bars around a picture, never shows a
    move, so it is left out; a flat fill with no detail counts as not moving."""
    spread = ImageChops.subtract(
        first.filter(ImageFilter.MaxFilter(3)), first.filter(ImageFilter.MinFilter(3))
    )
    detail = ImageChops.multiply(
        spread.point(lambda level: 255 if level >= _DETAIL_LEVELS else 0), mask
    )
    kept = detail.histogram()[255]
    if kept < _LEAST_DETAIL * _SMALL[0] * _SMALL[1]:
        return 0.0
    changed = ImageChops.difference(first, other).point(
        lambda level: 255 if level >= _CHANGED_LEVELS else 0
    )
    return ImageChops.multiply(changed, detail).histogram()[255] / kept


@dataclass
class CoverWatch:
    """The measured frames of each filmed cut, and the scenes they show as still pictures."""

    # Each filmed cut: its scene's number, start and end.
    filmed_cuts: Sequence[tuple[int, float, float]]
    _frames: dict[int, list[_Measure]] = field(default_factory=dict)
    _words: dict[int, list[Box]] = field(default_factory=dict)
    _last: tuple[bytes, _Measure] | None = None

    def wants(self, number: int, second: float) -> bool:
        return number % SAMPLE_EVERY == 0 and self._scene(second) is not None

    def note(self, second: float, frame: bytes, word_boxes: Sequence[Box]) -> None:
        scene = self._scene(second)
        if scene is None:
            return
        self._words.setdefault(scene, []).extend(word_boxes)
        # An unchanged page hands back the same frame: measure it once.
        if self._last is not None and self._last[0] is frame:
            measured = self._last[1]
        else:
            measured = measure(frame)
            self._last = frame, measured
        self._frames.setdefault(scene, []).append(measured)

    def findings(self) -> tuple[str, ...]:
        return tuple(
            STILL_SCENE.format(scene=scene, start=start, end=end)
            for scene, start, end in self.filmed_cuts
            if _still(self._frames.get(scene, []), _without_words(self._words.get(scene, [])))
        )

    def _scene(self, second: float) -> int | None:
        return next(
            (scene for scene, start, end in self.filmed_cuts if start <= second < end), None
        )


def _still(frames: Sequence[_Measure], mask: Image.Image) -> bool:
    covered = [frame for frame in frames if frame.opaque >= COVERED_SHARE]
    if not frames or len(covered) < COVERED_FRAMES * len(frames):
        return False
    first = covered[0].grey
    return all(_changed_share(first, frame.grey, mask) <= MOVED_SHARE for frame in covered[1:])
