"""Every filmed scene with words gets its frames at the start, middle and end of its words."""

import io
from pathlib import Path

import pytest
from PIL import Image

from jobs import assembly, words_page
from jobs.words_page import draw_words_draft

pytestmark = pytest.mark.real_words_page

RISE = """<style>
@keyframes rise { from { opacity:0; transform:translateY(100%) } to { opacity:1; transform:none } }
.ov { position:absolute; left:108px; width:864px; text-align:center; overflow:hidden; }
.ov .mid { font:600 62px/1.05 'Cormorant Garamond',serif; color:#fff8ee;
  animation:rise .45s ease-out both; }
.ov .b { animation-delay:.12s; }
</style>
"""


def _cuts(*windows: tuple[float, float], clips: tuple[bool, ...] = ()) -> list[assembly.Cut]:
    return [
        assembly.Cut(
            scene=number,
            clip=number if (clips[number - 1] if clips else True) else None,
            clip_start=0,
            clip_end=end - start,
            start=start,
            end=end,
            overlay="",
            voice_clip_start=0,
            voice_clip_end=end - start,
            voice_start=start,
            voice_end=end,
        )
        for number, (start, end) in enumerate(windows, 1)
    ]


def _draft(tmp_path: Path, html: str, cuts: list[assembly.Cut], seconds: float) -> words_page.Draft:
    drawing = draw_words_draft(
        html, seconds=seconds, output=tmp_path / "words.mov", cuts=cuts, files={}
    )
    assert drawing.value is not None, drawing.problems
    return drawing.value


def _colour_in(frame: bytes, colour: tuple[int, int, int]) -> int:
    """How many fully opaque pixels of the frame are exactly this colour."""
    with Image.open(io.BytesIO(frame)) as picture:
        counted = picture.convert("RGBA").getcolors(1 << 24) or []
    return sum(count for count, value in counted if value == (*colour, 255))


def test_lines_that_rise_inside_a_clipping_box_get_the_scene_its_frames(tmp_path: Path) -> None:
    """The Dec 8 necklace page: two lines rising inside overflow:hidden never "land", yet
    the scene still gets its picture, from after the words arrive to before they go."""
    html = RISE + "".join(
        f'<div class="ov" style="top:{top}px" data-start="cut:{scene}:start+0.4" '
        f'data-end="cut:{scene}:end-0.2"><div class="mid">First line {scene}.</div>'
        f'<div class="mid b">Second line {scene}.</div></div>'
        for scene, top in ((1, 1385), (2, 1385), (3, 1385), (4, 1385))
    )
    cuts = _cuts((0, 2.8), (2.8, 5.691), (5.691, 9.871), (9.871, 13.203))
    draft = _draft(tmp_path, html, cuts, 16.603)

    pictures = dict(draft.scene_previews)
    assert sorted(pictures) == [1, 2, 3, 4]
    times = [second for second, _ in pictures[3]]
    assert len(times) == 3 and times == sorted(times)
    # Arrived (start + 0.4 + the 0.57 s entrance), the middle, the last moment before the end.
    assert 6.6 <= times[0] <= 7.0
    assert 7.6 <= times[1] <= 8.5
    assert 9.2 <= times[2] < 9.671
    for _, frame in pictures[3]:
        with Image.open(io.BytesIO(frame)) as picture:
            assert picture.size == (assembly.FRAME_WIDTH, assembly.FRAME_HEIGHT)
            assert picture.convert("RGBA").getchannel("A").getbbox() is not None


def test_more_than_eight_scenes_with_words_each_get_a_picture(tmp_path: Path) -> None:
    windows = tuple((number * 1.0, number + 1.0) for number in range(10))
    html = "".join(
        f'<p style="position:absolute;top:400px;left:120px;margin:0;color:#fff;font:700 60px Inter"'
        f' data-start="cut:{scene}:start" data-end="cut:{scene}:end">Line {scene}</p>'
        for scene in range(1, 11)
    )
    draft = _draft(tmp_path, html, _cuts(*windows), 13)
    assert [scene for scene, _ in draft.scene_previews] == list(range(1, 11))
    assert all(len(frames) == 3 for _, frames in draft.scene_previews)


def test_each_line_shown_one_after_another_is_whole_in_a_frame(tmp_path: Path) -> None:
    """The green line is on only between the frames at the start, middle and end, so it adds
    a frame of its own."""
    style = "position:absolute;left:120px;margin:0;font:700 60px Inter"
    html = "".join(
        f'<p style="{style};top:{top}px;color:{colour}" data-start="cut:1:start+{start}" '
        f'data-end="cut:1:start+{end}">Line {colour}</p>'
        for top, colour, start, end in (
            (400, "#f00", 0, 0.8),
            (700, "#0f0", 1.0, 1.3),
            (1000, "#00f", 2.0, 3.8),
        )
    )
    draft = _draft(tmp_path, html, _cuts((0, 4)), 6)
    [(scene, frames)] = draft.scene_previews
    assert scene == 1 and len(frames) == 4
    for colour in ((255, 0, 0), (0, 255, 0), (0, 0, 255)):
        assert any(_colour_in(frame, colour) for _, frame in frames), colour


def test_words_shown_twice_in_a_shot_are_in_a_frame_each_time(tmp_path: Path) -> None:
    style = "position:absolute;top:400px;left:120px;margin:0;color:#fff;font:700 60px Inter"
    html = "".join(
        f'<p style="{style}" data-start="cut:1:start+{start}" data-end="cut:1:start+{end}">'
        "Shop now</p>"
        for start, end in ((1, 1.5), (2.5, 3))
    )
    draft = _draft(tmp_path, html, _cuts((0, 4)), 6)
    [(_, frames)] = draft.scene_previews
    assert any(1 <= second < 1.5 for second, _ in frames)
    assert any(2.5 <= second < 3 for second, _ in frames)
    assert all(_colour_in(frame, (255, 255, 255)) for _, frame in frames)


def test_words_on_too_briefly_for_three_frames_still_get_a_picture(tmp_path: Path) -> None:
    html = (
        '<p style="position:absolute;top:400px;margin:0;color:#fff;font:700 60px Inter" '
        'data-start="cut:1:start+0.5" data-end="cut:1:start+0.55">Quick</p>'
    )
    draft = _draft(tmp_path, html, _cuts((0, 2)), 4)
    [(scene, frames)] = draft.scene_previews
    assert scene == 1 and 1 <= len(frames) < 3


def test_a_scene_without_words_and_a_text_only_cut_get_no_picture(tmp_path: Path) -> None:
    style = "position:absolute;top:400px;margin:0;color:#fff;font:700 60px Inter"
    html = (
        f'<p style="{style}" data-start="cut:1:start" data-end="cut:1:end">Filmed</p>'
        f'<p style="{style}" data-start="cut:3:start" data-end="cut:3:end">Only words</p>'
    )
    cuts = _cuts((0, 2), (2, 4), (4, 6), clips=(True, True, False))
    draft = _draft(tmp_path, html, cuts, 8)
    assert [scene for scene, _ in draft.scene_previews] == [1]


def test_the_scenes_keep_their_words_pictures_when_the_card_is_drawn_apart(tmp_path: Path) -> None:
    style = "position:absolute;left:120px;top:400px;margin:0;font:700 60px Inter;color:#f00"
    card = (
        '<section id="example-card" data-start="end-card:start" data-end="end-card:end" '
        'style="position:absolute;inset:0;background:#00f"><img src="picture-1.png">'
        "<b>Shop now</b></section>"
    )
    photo = io.BytesIO()
    Image.new("RGB", (300, 300), (0, 255, 0)).save(photo, "PNG")
    drawing = draw_words_draft(
        f'<p style="{style}" data-start="cut:1:start" data-end="cut:1:end">Red line</p>',
        seconds=2,
        output=tmp_path / "words.mov",
        cuts=_cuts((0, 1)),
        files={"picture-1.png": photo.getvalue()},
        card=card,
    )
    assert drawing.value is not None, drawing.problems
    [(scene, frames)] = drawing.value.scene_previews
    assert scene == 1
    for _, frame in frames:
        assert _colour_in(frame, (255, 0, 0)) and not _colour_in(frame, (0, 0, 255))
    held = dict(drawing.value.card_previews)["End card held"]
    assert _colour_in(held, (0, 0, 255)) and not _colour_in(held, (255, 0, 0))
    review = drawing.value.review
    assert review is not None
    assert review.product_photo_names == ("picture-1.png",)
    assert review.card_text == ("Shop now",) and review.scenes_without_text == ()
