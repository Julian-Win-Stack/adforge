"""Fitting a shop's own photo to the tall frame by cropping keeps its pixels (#772)."""

import io
import random
from typing import Any

import PIL.ExifTags
import PIL.Image
import PIL.ImageChops
import PIL.ImageDraw
import PIL.ImageFilter
import pytest

from adforge import file_store
from jobs import real_photo
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH


def saved(picture: PIL.Image.Image) -> str:
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return file_store.save("photo.png", out.getvalue())


def opened(key: str) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as picture:
        return picture.convert("RGB")


def striped(width: int, height: int) -> PIL.Image.Image:
    """A photo whose every column has its own colour, so a crop shows where it was taken."""
    picture = PIL.Image.new("RGB", (width, height))
    for x in range(width):
        picture.paste((x % 256, (x * 7) % 256, 90), (x, 0, x + 1, height))
    return picture


@pytest.mark.parametrize(
    ("width", "height", "focus_x", "box"),
    [
        # Taller than the frame: the whole width, the middle of the height.
        (900, 2000, 50, (0, 200, 900, 1800)),
        (300, 600, 50, (0, 34, 300, 567)),
        (900, 4000, 50, (0, 1200, 900, 2800)),
        # A little wider: the whole height, the width around the focus.
        (1200, 1800, 100, (188, 0, 1200, 1800)),
    ],
)
def test_a_photo_is_cropped_to_the_tall_frame_with_its_own_pixels(
    width: int, height: int, focus_x: int, box: tuple[int, int, int, int]
) -> None:
    photo = striped(width, height)

    fitted = real_photo.fit(None, saved(photo), focus_x=focus_x)  # type: ignore[arg-type]

    assert fitted.how == "cropped"
    expected = photo.crop(box).resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS)
    assert PIL.ImageChops.difference(opened(fitted.file), expected).getbbox() is None


def test_a_close_crop_keeps_the_original_photo_fitting_offset() -> None:
    photo = striped(1400, 2400)
    key = saved(photo)
    fitted = real_photo.fit(None, key, focus_x=100)  # type: ignore[arg-type]
    source = real_photo.detail_source(key, fitted.how, 100, 50)
    assert source is not None
    crop_box = (108, 768, 540, 1536)
    frame_size = (FRAME_WIDTH, FRAME_HEIGHT)
    frame = opened(fitted.file)
    fitted_crop = frame.crop(crop_box).resize(frame_size, PIL.Image.Resampling.LANCZOS)

    close = real_photo.sharpen_detail(fitted_crop, crop_box, source)

    # Fitting starts 50 native pixels from the left, at 1.25 native pixels per frame pixel.
    expected = photo.crop((185, 960, 725, 1920)).resize(frame_size, PIL.Image.Resampling.LANCZOS)
    assert PIL.ImageChops.difference(close, expected).getbbox() is None


def test_the_pasted_photo_fades_softly_into_each_band_over_four_percent() -> None:
    height = 1_000
    mask = real_photo._feathered(height)
    alpha = list(mask.crop((0, 0, 1, height)).tobytes())

    assert alpha == alpha[::-1]
    assert alpha[0] == 0
    assert alpha[30] < 255
    assert alpha[40 : height - 40] == [255] * (height - 80)
    assert alpha[4] - alpha[0] < alpha[22] - alpha[18]


def test_an_extension_preserves_the_edge_with_no_band(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo = saved(PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT - 1), "red"))
    drawn = saved(PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), "blue"))
    monkeypatch.setattr(real_photo, "edit_picture", lambda **_: drawn)

    fitted = real_photo.fit(None, photo, method="extend")  # type: ignore[arg-type]

    assert real_photo.extension_edges(photo) == ("bottom",)
    assert fitted.how == "extended"
    result = opened(fitted.file)
    assert result.getpixel((FRAME_WIDTH // 2, 0)) == (255, 0, 0)
    assert result.getpixel((FRAME_WIDTH // 2, FRAME_HEIGHT - 1)) == (0, 0, 255)


def test_close_frames_respect_the_feather_used_when_a_photo_was_saved() -> None:
    photo = PIL.Image.new("RGB", (1800, 1800), "red")
    old = real_photo.DetailSource(photo, "extended", 50, 50)
    current = real_photo.DetailSource(photo, "extended", 50, 50, feather=43)
    close = PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), "blue")
    box = (100, 450, 500, 530)

    assert real_photo.sharpen_detail(close.copy(), box, old).getpixel((0, 0)) == (255, 0, 0)
    sharp = real_photo.sharpen_detail(close, box, current)
    assert sharp.getpixel((0, 0)) == (0, 0, 255)
    assert sharp.getpixel((0, FRAME_HEIGHT - 1)) == (255, 0, 0)


def test_an_unreadable_photo_cannot_be_fitted() -> None:
    photo = file_store.save("unreadable.png", b"not a photo")
    with pytest.raises(real_photo.PhotoNotFitted, match="photo file could not be opened"):
        real_photo.fit(None, photo)  # type: ignore[arg-type]


def test_a_phone_photo_is_fitted_upright() -> None:
    # Stored sideways, 2,000 x 900, with a note to turn it a quarter: upright it is tall.
    photo = striped(900, 2000).rotate(90, expand=True)
    exif = PIL.Image.Exif()
    exif[PIL.ExifTags.Base.Orientation] = 6
    out = io.BytesIO()
    photo.save(out, format="JPEG", exif=exif)

    fitted = real_photo.fit(None, file_store.save("phone.jpg", out.getvalue()))  # type: ignore[arg-type]

    assert fitted.how == "cropped"


def test_a_see_through_background_is_laid_on_white() -> None:
    photo = PIL.Image.new("RGBA", (900, 1600), (0, 0, 0, 0))
    photo.paste((200, 30, 30, 255), (300, 600, 600, 1000))

    fitted = real_photo.fit(None, saved(photo))  # type: ignore[arg-type]

    assert opened(fitted.file).getpixel((5, 5)) == (255, 255, 255)


def test_an_extended_picture_of_the_wrong_shape_has_no_pixels_pasted_on_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    square = saved(PIL.Image.new("RGB", (1024, 1024), "grey"))
    monkeypatch.setattr(real_photo, "edit_picture", lambda **_: square)

    with pytest.raises(real_photo.PixelsNotPasted, match="1024x1024"):
        real_photo.fit(None, saved(striped(1600, 1200)))  # type: ignore[arg-type]


# A tall scene a little bigger than the frame: soft blobs of many greys, crossed by two dark
# chain lines running down into the middle, like a necklace hanging in front of a view.
SCENE_MARGIN = 120


def scene() -> PIL.Image.Image:
    return scene_seeded(7)


def scene_seeded(seed: int) -> PIL.Image.Image:
    rng = random.Random(seed)
    width, height = FRAME_WIDTH + 2 * SCENE_MARGIN, FRAME_HEIGHT + 2 * SCENE_MARGIN
    picture = PIL.Image.new("L", (width, height), 160)
    draw = PIL.ImageDraw.Draw(picture)
    for _ in range(1500):
        x, y, r = rng.randrange(width), rng.randrange(height), rng.randrange(8, 40)
        draw.ellipse((x - r, y - r, x + r, y + r), fill=rng.randrange(90, 230))
    picture = picture.filter(PIL.ImageFilter.GaussianBlur(3))
    draw = PIL.ImageDraw.Draw(picture)
    draw.line((SCENE_MARGIN + 300, 0, SCENE_MARGIN + 520, height), fill=0, width=7)
    draw.line((SCENE_MARGIN + 800, 0, SCENE_MARGIN + 560, height), fill=0, width=7)
    return picture.convert("RGB")


def frame_of(picture: PIL.Image.Image, shift: tuple[int, int] = (0, 0)) -> PIL.Image.Image:
    """The frame-sized window of `picture`, moved by `shift`."""
    x, y = SCENE_MARGIN + shift[0], SCENE_MARGIN + shift[1]
    return picture.crop((x, y, x + FRAME_WIDTH, y + FRAME_HEIGHT))


def zoomed(picture: PIL.Image.Image, scale: float) -> PIL.Image.Image:
    """`picture` drawn `scale` times as big about its middle, still frame-sized."""
    width, height = round(picture.width * scale), round(picture.height * scale)
    big = picture.resize((width, height), PIL.Image.Resampling.LANCZOS)
    left, top = (width - FRAME_WIDTH) // 2, (height - FRAME_HEIGHT) // 2
    return big.crop((left, top, left + FRAME_WIDTH, top + FRAME_HEIGHT))


def chain_x(picture: PIL.Image.Image, y: int, columns: tuple[int, int]) -> int:
    """Where along row `y` the darkest pixel between `columns` is: the chain."""
    row = picture.convert("L").crop((columns[0], y, columns[1], y + 1))
    values = list(row.tobytes())
    return columns[0] + values.index(min(values))


def biggest_step(picture: PIL.Image.Image, rows: range, columns: tuple[int, int]) -> int:
    """The farthest the chain jumps sideways from one row to the next over `rows`."""
    xs = [chain_x(picture, y, columns) for y in rows]
    return max(abs(after - before) for before, after in zip(xs, xs[1:], strict=False))


# A square photo across the tall frame is 1,080 rows tall from row 420.
PHOTO_TOP, PHOTO_BOTTOM = 420, 1500
LEFT_CHAIN, RIGHT_CHAIN = (330, 600), (560, 880)


@pytest.mark.parametrize(
    "drift",
    [
        pytest.param(lambda truth: frame_of(truth, (-6, 48)), id="drawn a little higher"),
        pytest.param(lambda truth: zoomed(frame_of(truth), 0.97), id="drawn a little smaller"),
        pytest.param(lambda truth: zoomed(frame_of(truth, (4, -30)), 1.03), id="both"),
    ],
)
def test_an_extended_photo_shows_no_seam_where_the_model_drew_its_copy_off_place(
    monkeypatch: pytest.MonkeyPatch, drift: Any
) -> None:
    # The picture model redraws the whole frame, its copy of the photo a little off where
    # the photo sits; the chain it drew in the bands must still run on into the photo's own.
    truth = scene()
    photo = frame_of(truth).crop((0, PHOTO_TOP, FRAME_WIDTH, PHOTO_BOTTOM))
    drawn = saved(drift(truth))
    monkeypatch.setattr(real_photo, "edit_picture", lambda **_: drawn)

    fitted = real_photo.fit(None, saved(photo))  # type: ignore[arg-type]

    assert fitted.how == "extended"
    start = opened(fitted.file)
    # Off by a pixel or so where the drawing was resampled; a break is 9 to 11 pixels.
    for edge in (PHOTO_TOP, PHOTO_BOTTOM):
        for chain in (LEFT_CHAIN, RIGHT_CHAIN):
            assert biggest_step(start, range(edge - 60, edge + 60), chain) <= 3
    # Beyond the 4% feather at each edge, the photo's own pixels are kept.
    middle = (0, PHOTO_TOP + 50, FRAME_WIDTH, PHOTO_BOTTOM - 50)
    assert (
        PIL.ImageChops.difference(start.crop(middle), frame_of(truth).crop(middle)).getbbox()
        is None
    )


def test_a_drawing_whose_copy_is_on_place_is_left_as_drawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    truth = scene()
    photo = frame_of(truth).crop((0, PHOTO_TOP, FRAME_WIDTH, PHOTO_BOTTOM))
    drawn = frame_of(scene_drawn_over(truth))
    monkeypatch.setattr(real_photo, "edit_picture", lambda **_: saved(drawn))

    fitted = real_photo.fit(None, saved(photo))  # type: ignore[arg-type]

    assert fitted.unaligned == ()
    start = opened(fitted.file)
    for band in ((0, 0, FRAME_WIDTH, PHOTO_TOP), (0, PHOTO_BOTTOM, FRAME_WIDTH, FRAME_HEIGHT)):
        assert PIL.ImageChops.difference(start.crop(band), drawn.crop(band)).getbbox() is None


def scene_drawn_over(truth: PIL.Image.Image) -> PIL.Image.Image:
    """`truth` as the picture model might draw it on place: the same, a touch brighter."""
    return truth.point(lambda value: min(255, value + 6))


@pytest.mark.parametrize(
    "drawn",
    [
        # The model drew something else entirely: nothing of the photo to line up by, though
        # some piece of it may match some piece of the photo by chance.
        *(
            pytest.param(lambda seed=seed: frame_of(scene_seeded(seed)), id=f"scene {seed}")
            for seed in (8, 11, 13, 17, 25)
        ),
        # A plain grey: the photo's detail is nowhere in it.
        pytest.param(lambda: PIL.Image.new("RGB", (72, 128), "grey"), id="plain"),
    ],
)
def test_a_drawing_with_no_copy_of_the_photo_is_left_as_drawn_and_said(
    monkeypatch: pytest.MonkeyPatch, drawn: Any
) -> None:
    photo = frame_of(scene()).crop((0, PHOTO_TOP, FRAME_WIDTH, PHOTO_BOTTOM))
    picture = drawn()
    monkeypatch.setattr(real_photo, "edit_picture", lambda **_: saved(picture))

    fitted = real_photo.fit(None, saved(photo))  # type: ignore[arg-type]

    assert fitted.unaligned == ("top", "bottom")
    start = opened(fitted.file)
    as_drawn = picture.resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS)
    for band in ((0, 0, FRAME_WIDTH, PHOTO_TOP), (0, PHOTO_BOTTOM, FRAME_WIDTH, FRAME_HEIGHT)):
        assert PIL.ImageChops.difference(start.crop(band), as_drawn.crop(band)).getbbox() is None


def test_detail_in_colour_alone_is_still_looked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    # Red and green stripes of the same grey: a plain drawing has no copy of them.
    photo = PIL.Image.new("RGB", (1200, 1200), (255, 0, 0))
    draw = PIL.ImageDraw.Draw(photo)
    for x in range(0, 1200, 60):
        draw.rectangle((x, 0, x + 29, 1200), fill=(0, 130, 0))
    plain = saved(PIL.Image.new("RGB", (72, 128), (76, 76, 76)))
    monkeypatch.setattr(real_photo, "edit_picture", lambda **_: plain)

    fitted = real_photo.fit(None, saved(photo))  # type: ignore[arg-type]

    assert fitted.unaligned == ("top", "bottom")


def test_a_photo_too_thin_to_line_up_by_is_pasted_on_the_drawing_as_drawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 72 rows tall across the frame: too few for an edge strip at each edge and the middle.
    photo = frame_of(scene()).crop((0, 900, FRAME_WIDTH, 972)).resize((1500, 100))
    drawn = frame_of(scene_seeded(8))
    monkeypatch.setattr(real_photo, "edit_picture", lambda **_: saved(drawn))

    fitted = real_photo.fit(None, saved(photo))  # type: ignore[arg-type]

    assert fitted.unaligned == ()
    band = (0, 0, FRAME_WIDTH, 900)
    assert (
        PIL.ImageChops.difference(opened(fitted.file).crop(band), drawn.crop(band)).getbbox()
        is None
    )


def test_a_bend_farther_than_the_reach_keeps_every_pixel_drawn() -> None:
    # Offsets past how far a piece is looked for are held at it, so no pixel is taken from
    # beyond the drawing's mirrored margin.
    drawn = PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (120, 130, 140))
    far = [(5.0 * real_photo.REACH, 0.0), (-5.0 * real_photo.REACH, 0.0)]

    bent = real_photo._bent(drawn, 420, 1500, [0, FRAME_WIDTH], far, far)

    assert bent.getcolors() == [(FRAME_WIDTH * FRAME_HEIGHT, (120, 130, 140))]


def test_a_plain_photo_has_nothing_to_line_up_and_is_not_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawn = saved(frame_of(scene()))
    monkeypatch.setattr(real_photo, "edit_picture", lambda **_: drawn)

    fitted = real_photo.fit(None, saved(PIL.Image.new("RGB", (1200, 1200), (236, 229, 206))))  # type: ignore[arg-type]

    assert fitted.how == "extended" and fitted.unaligned == ()


def _on_white(product: tuple[int, int, int, int], size: int = 600) -> PIL.Image.Image:
    """A product drawn as a dark box at `product` on a plain white photo."""
    photo = PIL.Image.new("RGB", (size, size), (250, 250, 250))
    PIL.ImageDraw.Draw(photo).rectangle(product, fill=(60, 40, 30))
    return photo


@pytest.mark.parametrize(
    ("product", "touches"),
    [
        # Clear of every edge.
        ((150, 150, 450, 450), False),
        # Reaches only the left and right edges: extending still draws only background.
        ((0, 200, 599, 400), False),
        # Reaches the top, or the bottom.
        ((250, 0, 350, 300), True),
        ((250, 300, 350, 599), True),
        # A thin strand under 3% of the band's width is not the product reaching the edge.
        ((298, 0, 300, 300), False),
    ],
)
def test_a_plain_photo_tells_whether_its_product_reaches_the_top_or_bottom(
    product: tuple[int, int, int, int], touches: bool
) -> None:
    assert real_photo.touches_top_or_bottom(saved(_on_white(product))) is touches


def test_a_photo_without_a_plain_background_counts_as_reaching_its_edges() -> None:
    photo = _on_white((150, 150, 450, 450))
    PIL.ImageDraw.Draw(photo).rectangle((0, 0, 40, 40), fill=(20, 120, 40))

    assert real_photo.touches_top_or_bottom(saved(photo)) is True


@pytest.mark.parametrize(
    ("product", "touches"),
    [
        ((150, 150, 450, 450), False),
        # Reaches only the top and bottom edges.
        ((250, 0, 350, 599), False),
        # Reaches the left, or the right.
        ((0, 250, 300, 350), True),
        ((300, 250, 599, 350), True),
    ],
)
def test_a_plain_photo_tells_whether_its_product_reaches_the_left_or_right(
    product: tuple[int, int, int, int], touches: bool
) -> None:
    assert real_photo.touches_left_or_right(saved(_on_white(product))) is touches
