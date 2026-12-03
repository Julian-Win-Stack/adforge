"""A fix's source picture and close-ups, made without a model."""

import io
import subprocess
from pathlib import Path

import pytest
from django.conf import settings
from PIL import Image

from jobs.marked_frames import Box, MarkedFrameError, draw_marks, mark_frame

from .conftest import a_video

GROUND = (24, 112, 151)
ORANGE = (255, 95, 58)
WHITE = (255, 255, 255)


@pytest.mark.parametrize(
    ("size", "first_x", "orange", "white"),
    [((1080, 1920), 425, 6, 4), ((540, 960), 211, 5, 3)],
)
def test_a_box_has_an_orange_line_with_white_inside_and_outside(
    size: tuple[int, int], first_x: int, orange: int, white: int
) -> None:
    picture = Image.new("RGB", size, GROUND)
    whole, _ = draw_marks(picture, [Box(0.4, 0.4, 0.2, 0.2)])

    x, y = first_x, size[1] // 2
    assert whole.size == size
    assert [whole.getpixel((i, y)) for i in range(x - 1, x + orange + 2 * white + 1)] == [
        GROUND,
        *[WHITE] * white,
        *[ORANGE] * orange,
        *[WHITE] * white,
        GROUND,
    ]
    assert picture.getpixel((round(size[0] * 0.4), y)) == GROUND


@pytest.mark.parametrize(
    ("box", "corners", "output_size"),
    [
        (Box(0.45, 0.45, 0.1, 0.1), (360, 768, 720, 1152), (900, 960)),
        (Box(0.03, 0.025, 0.1, 0.1), (0, 0, 360, 384), (900, 960)),
        (Box(0.1, 0.45, 0.8, 0.1), (0, 768, 1080, 1152), (900, 320)),
        (Box(0.9, 0.9, 0.2, 0.2), (720, 1536, 1080, 1920), (900, 960)),
    ],
    ids=["centred", "corner", "wide", "clipped"],
)
def test_close_up_is_centred_and_shifted_inside_the_picture(
    box: Box, corners: tuple[int, int, int, int], output_size: tuple[int, int]
) -> None:
    picture = Image.new("RGB", (1080, 1920), GROUND)
    left, top, right, bottom = corners
    start, end = (195, 42, 65), (26, 169, 83)
    picture.paste(start, (left, top, left + 12, top + 12))
    picture.paste(end, (right - 12, bottom - 12, right, bottom))

    _, (close_up,) = draw_marks(picture, [box])

    assert close_up.size == output_size
    assert close_up.getpixel((3, 3)) == start
    # In the clipped case the inside white border remains visible at the source edge.
    if box.x + box.w <= 1:
        assert close_up.getpixel((close_up.width - 4, close_up.height - 4)) == end
    assert close_up.getbbox() == (0, 0, close_up.width, close_up.height)


def test_the_close_up_contains_the_box_drawn_on_the_whole_picture() -> None:
    picture = Image.new("RGB", (1080, 1920), GROUND)
    _, (close_up,) = draw_marks(picture, [Box(0.45, 0.45, 0.1, 0.1)])

    assert close_up.getpixel((315, 480)) == ORANGE


def test_boxes_reaching_past_an_edge_are_cut_back_before_drawing() -> None:
    picture = Image.new("RGB", (1080, 1920), GROUND)
    box = Box(0.9, 0.9, 0.2, 0.2)
    whole, _ = draw_marks(picture, [box])

    assert box.pixels(*picture.size) == (972, 1728, 108, 192)
    assert whole.getpixel((1078, 1800)) == ORANGE
    assert whole.getpixel((1000, 1918)) == ORANGE
    assert whole.getpixel((1065, 1800)) == GROUND


def test_no_boxes_leave_the_picture_plain() -> None:
    picture = Image.new("RGB", (108, 192), GROUND)
    whole, close_ups = draw_marks(picture, [])

    assert whole.tobytes() == picture.tobytes()
    assert close_ups == ()


def test_three_boxes_give_three_close_ups_in_box_order() -> None:
    picture = Image.new("RGB", (1080, 1920), GROUND)
    upper, middle, lower = (175, 41, 83), (57, 147, 88), (41, 74, 184)
    picture.paste(upper, (0, 0, 1080, 640))
    picture.paste(middle, (0, 640, 1080, 1280))
    picture.paste(lower, (0, 1280, 1080, 1920))
    boxes = [Box(0.45, 0.8, 0.1, 0.1), Box(0.45, 0.1, 0.1, 0.1), Box(0.45, 0.45, 0.1, 0.1)]

    whole, close_ups = draw_marks(picture, boxes)

    assert [whole.getpixel((486, y)) for y in (1632, 288, 960)] == [ORANGE, ORANGE, ORANGE]
    assert [crop.getpixel((450, crop.height // 2)) for crop in close_ups] == [lower, upper, middle]


def test_the_video_helper_returns_its_own_size_and_jpeg_pictures(tmp_path: Path) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(a_video(136, 240, sound=False))
    boxes = [Box(0.4, 0.4, 0.2, 0.2)]

    marked = mark_frame(video, 0.2, boxes)
    assert mark_frame(video, 0.2, boxes) == marked
    assert (marked.width, marked.height) == (136, 240)
    with Image.open(io.BytesIO(marked.whole)) as whole:
        assert whole.format == "JPEG"
        assert whole.size == (136, 240)
    (close_up,) = marked.close_ups
    with Image.open(io.BytesIO(close_up)) as crop:
        assert crop.format == "JPEG"
        assert crop.width == 900


@pytest.mark.parametrize("content", [None, b"this is not a video"], ids=["missing", "broken"])
def test_an_unreadable_video_has_a_clear_error(tmp_path: Path, content: bytes | None) -> None:
    video = tmp_path / "unreadable.mp4"
    if content is not None:
        video.write_bytes(content)

    with pytest.raises(MarkedFrameError, match="read a picture from the marked video"):
        mark_frame(video, 2, [])


@pytest.mark.real_ffmpeg
def test_a_real_video_yields_the_picture_visible_then_or_the_last_picture(tmp_path: Path) -> None:
    video = tmp_path / "three-colours.mp4"
    command = [settings.FFMPEG, "-nostdin", "-v", "error"]
    for colour in ("red", "blue", "lime"):
        command += ["-f", "lavfi", "-i", f"color={colour}:s=48x80:r=2:d=0.5"]
    subprocess.run(
        command + ["-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0", "-r", "2", str(video)],
        check=True,
        capture_output=True,
        timeout=15,
    )

    for at, expected in [(0.25, 0), (0.5, 2), (0.75, 2), (1.0, 1), (1.5, 1), (50.0, 1)]:
        marked = mark_frame(video, at, [])
        assert marked.close_ups == ()
        with Image.open(io.BytesIO(marked.whole)) as whole:
            assert whole.size == (48, 80)
            rgb = whole.getpixel((24, 40))
            assert isinstance(rgb, tuple)
            assert rgb[expected] > 240
            assert sum(rgb) < 275
