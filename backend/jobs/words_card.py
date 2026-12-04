"""Measurements and pictures from the rendered end card."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from io import BytesIO
from math import dist
from statistics import median_low
from typing import TypedDict, cast

from PIL import Image, ImageChops, ImageOps

type Colour = tuple[int, int, int]


class Photo(TypedDict):
    name: str
    box: tuple[float, float, float, float]
    width: float
    height: float
    naturalWidth: int
    naturalHeight: int
    decorations: list[int]


def main_colour(data: bytes) -> Colour:
    """Find the dominant opaque colour in the middle of the product photograph."""
    with Image.open(BytesIO(data)) as source:
        photo = ImageOps.exif_transpose(source).convert("RGBA")
        w, h = photo.size
        photo = photo.crop((w // 5, h // 5, max(1, w - w // 5), max(1, h - h // 5)))
        photo.thumbnail((96, 96), Image.Resampling.BOX)
        pixels = cast(tuple[tuple[int, int, int, int], ...], photo.get_flattened_data())
        colours = [(r, g, b) for r, g, b, a in pixels if a >= 128]
    if not colours:
        raise ValueError("the product photograph has no opaque pixels in the middle")
    sample = Image.new("RGB", (len(colours), 1))
    sample.putdata(colours)
    swatches = sample.quantize(colors=5).convert("RGB").getcolors() or []
    return cast(Colour, max(swatches)[1])


def png(picture: Image.Image) -> bytes:
    with BytesIO() as stream:
        picture.save(stream, format="PNG", compress_level=1)
        return stream.getvalue()


def largest(photos: Sequence[Photo]) -> Photo | None:
    return max(photos, key=lambda photo: photo["width"] * photo["height"], default=None)


@dataclass(frozen=True)
class _Ground:
    colour: Colour
    uniform: bool


def _ground(frame: bytes) -> _Ground | None:
    """Check coverage over the whole frame and sample its ground away from the content."""
    with Image.open(BytesIO(frame)) as source:
        image = source.convert("RGBA")
        low, _ = cast(tuple[int, int], image.getchannel("A").getextrema())
        if low < 250:
            return None
        ys = [
            round((image.height - 1) * fraction) for fraction in (0, 0.08, 0.28, 0.5, 0.72, 0.92, 1)
        ]
        xs = [round((image.width - 1) * fraction) for fraction in (0.08, 0.28, 0.5, 0.72, 0.92)]
        points = [
            *((x, y) for x in (2, image.width - 3) for y in ys),
            *((x, y) for x in xs for y in (2, image.height - 3)),
        ]
        pixels = [cast(tuple[int, int, int, int], image.getpixel(point)) for point in points]
    red, green, blue, _ = zip(*pixels, strict=True)
    return _Ground(
        (median_low(red), median_low(green), median_low(blue)),
        len({pixel[:3] for pixel in pixels}) == 1,
    )


def visible_edge(held: bytes, undecorated: bytes, photo: Photo) -> bool:
    """Look for a painted separation near the photo in two renders of the same frame."""
    with Image.open(BytesIO(held)) as before, Image.open(BytesIO(undecorated)) as after:
        delta = ImageChops.difference(before.convert("RGB"), after.convert("RGB"))
    left, top, right, bottom = photo["box"]
    for margin in (-5, -3, -1, 0, 1, 3, 6, 12, 24):
        for horizontal in (True, False):
            x1, y1, x2, y2 = (
                (left, top, right, bottom) if horizontal else (top, left, bottom, right)
            )
            for row in (y1 - margin, y2 + margin):
                samples = [
                    (round(x1 + (x2 - x1) * index / 12), round(row)) for index in range(2, 11)
                ]
                if not horizontal:
                    samples = [(y, x) for x, y in samples]
                same_line = sum(
                    max(cast(Colour, delta.getpixel((x, y)))) >= 10
                    for x, y in samples
                    if 0 <= x < delta.width and 0 <= y < delta.height
                )
                if same_line >= 3:
                    return True
    return False


@dataclass
class CardReview:
    """Timing, the held card and the product as actually measured by the renderer."""

    start: float
    first_ground: _Ground | None = None
    saw_first_frame: bool = False
    held_ground: _Ground | None = None
    first_content: float | None = None
    last_at: float = 0
    parts: dict[str, float] = field(default_factory=dict)
    photo: Photo | None = None
    colour: Colour | None = None
    edge_visible: bool = False

    def note(
        self, second: float, visible: bool, landed: Sequence[str], photos: Sequence[Photo]
    ) -> None:
        self.last_at = second
        if visible and self.first_content is None:
            self.first_content = second
        for part in landed:
            self.parts.setdefault(part, second)
        if chosen := largest(photos):
            self.photo = chosen

    def set_ground(self, frame: bytes, *, first: bool) -> None:
        if first:
            self.saw_first_frame = True
            self.first_ground = _ground(frame)
        else:
            self.held_ground = _ground(frame)

    def findings(self) -> tuple[str, ...]:
        if not self.saw_first_frame:
            return ()
        found = []
        if len(self.parts) > 1 and len(set(self.parts.values())) == 1:
            found.append("All measured end-card parts became fully visible on the same frame.")
        if ground := self.held_ground:
            if ground.uniform and ground.colour in ((255, 255, 255), (0, 0, 0)):
                colour = "white" if ground.colour == (255, 255, 255) else "black"
                found.append(f"The end card's ground is pure {colour}.")
            if self.colour is not None and dist(ground.colour, self.colour) < 48:
                found.append("The end card's ground is close to the product photo's main colour.")
        if self.photo is not None:
            photo = self.photo
            if not self.edge_visible:
                found.append("The end card's product picture has no measured shadow or edge.")
            if photo["naturalWidth"] and (
                photo["width"] > photo["naturalWidth"] + 1
                or photo["height"] > photo["naturalHeight"] + 1
            ):
                found.append(
                    "The end card's product picture is drawn larger than its source pixels."
                )
        if self.first_ground is None:
            found.append("The end card's first frame has no full-frame ground.")
        elif (
            self.first_content if self.first_content is not None else self.last_at
        ) - self.start > 0.2:
            found.append(
                "The end card opens on a ground without visible text or a product picture "
                "for more than 0.2 seconds."
            )
        return tuple(found)


def strip(frames: Sequence[bytes]) -> bytes:
    """Keep the first-second storyboard readable as one picture."""
    sheet = Image.new("RGB", (216 * len(frames), 384), "#222222")
    for index, frame in enumerate(frames):
        with Image.open(BytesIO(frame)) as image:
            tile = image.convert("RGBA").resize((216, 384), Image.Resampling.LANCZOS)
            sheet.paste(tile, (index * 216, 0), tile)
    return png(sheet)


def close_up(frame: bytes, photo: Photo) -> bytes:
    with Image.open(BytesIO(frame)) as source:
        left, top, right, bottom = photo["box"]
        margin = 32
        return png(
            source.crop(
                (
                    max(0, round(left) - margin),
                    max(0, round(top) - margin),
                    min(source.width, round(right) + margin),
                    min(source.height, round(bottom) + margin),
                )
            )
        )
