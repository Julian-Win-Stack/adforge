"""A filmed scene the words page hides under something that does not move is told as a still."""

from collections.abc import Sequence
from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from jobs import ad_words, assembly
from jobs.still_cover import SAMPLE_EVERY, CoverWatch
from jobs.words_page import inspect_words_page

SCENE_1 = (1, 0.0, 2.0)
SCENE_2 = (2, 2.0, 3.6)


def _frame(*, cover: float = 1.0, shift: int = 0, words: bool = False) -> bytes:
    """A drawn frame: a striped picture over the top `cover` share of the frame, moved
    `shift` pixels to the right, and optionally a caption block near the bottom."""
    frame = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    draw = ImageDraw.Draw(frame)
    height = round(1920 * cover)
    draw.rectangle((0, 0, 1079, height - 1), fill=(30, 40, 50, 255))
    for left in range(-200 + shift, 1080, 120):
        draw.rectangle((left, 0, left + 59, height - 1), fill=(220, 200, 180, 255))
    if words:
        draw.rectangle((100, 1500, 980, 1640), fill=(255, 255, 255, 255))
    with BytesIO() as stream:
        frame.save(stream, format="PNG")
        return stream.getvalue()


def _watched(frames: list[bytes], *, words: Sequence[Sequence[float]] = ()) -> tuple[str, ...]:
    """Note each frame at the sampled seconds of scene 1 and return the findings."""
    watch = CoverWatch([SCENE_1, SCENE_2])
    for index, frame in enumerate(frames):
        second = index * SAMPLE_EVERY / 25
        assert watch.wants(index * SAMPLE_EVERY, second)
        watch.note(second, frame, words)
    return watch.findings()


def test_a_scene_covered_by_a_picture_that_does_not_move_is_a_still_with_its_seconds() -> None:
    still = _frame()
    (finding,) = _watched([still] * 10)
    assert finding.startswith("Scene 1 will play as a still picture from 0 to 2 seconds")
    assert "Make it move before joining" in finding
    assert "film it again, or keep only its clean seconds" in finding
    assert "fix its starting picture" in finding
    assert "owner's own words asked for a still" in finding


def test_words_arriving_over_a_still_cover_do_not_make_it_move() -> None:
    frames = [_frame()] * 3 + [_frame(words=True)] * 7
    (finding,) = _watched(frames, words=[[100, 1500, 980, 1640]])
    assert finding.startswith("Scene 1 ")


@pytest.mark.parametrize(
    "frames",
    [
        [_frame(shift=6 * index) for index in range(10)],
        [_frame(cover=0.5)] * 10,
        [_frame()] * 8 + [_frame(cover=0.5)] * 2,
        [],
    ],
    ids=["moving cover", "partial cover", "covered for less of the cut", "not drawn"],
)
def test_no_still_finding_without_a_whole_frame_cover_that_stays_the_same(
    frames: list[bytes],
) -> None:
    assert _watched(frames) == ()


def test_only_filmed_cuts_are_watched() -> None:
    watch = CoverWatch([SCENE_1])
    assert not watch.wants(SAMPLE_EVERY * 11, SAMPLE_EVERY * 11 / 25)
    assert not watch.wants(1, 1 / 25)


def test_still_findings_are_told_with_the_other_words_page_findings() -> None:
    finding = "Scene 2 will play as a still picture from 2 to 3.6 seconds."
    review: dict[str, object] = {
        "product_picture": True,
        "card_text": [],
        "scenes_without_text": [],
        "text_without_entrance": [],
        "card_findings": [],
        "layout_findings": [],
        "still_findings": [finding],
    }
    assert ad_words.findings_for(None, review, card_by_app=True) == [finding]  # type: ignore[arg-type]


COVER = (
    '<div data-start="cut:1:start" data-end="cut:1:end" '
    'style="position:absolute;inset:0;background:#000">{inside}</div>'
    "<style>@keyframes zoom {{to {{transform:scale(1.06)}}}}"
    "@keyframes show {{from {{opacity:0}} to {{opacity:1}}}}</style>"
    '<p data-start="cut:1:start" data-end="cut:1:end" style="position:absolute;left:0;'
    "right:0;top:1500px;margin:0;text-align:center;color:#fff;font:700 80px Inter;"
    'animation:show .2s both">Ready for the long road</p>'
)
PICTURE = (
    '<img src="picture-1.png" style="position:absolute;left:0;top:420px;width:1080px;'
    'height:1080px{animation}">'
)


def _photo() -> bytes:
    picture = Image.new("RGB", (400, 400), "#3a5070")
    draw = ImageDraw.Draw(picture)
    for left in range(0, 400, 40):
        draw.rectangle((left, 0, left + 19, 399), fill="#d8c8a0")
    with BytesIO() as stream:
        picture.save(stream, format="PNG")
        return stream.getvalue()


@pytest.mark.real_words_page
@pytest.mark.parametrize(
    ("inside", "clip", "still"),
    [
        (PICTURE.format(animation=""), 1, True),
        (PICTURE.format(animation=";animation:zoom 1s linear both"), 1, False),
        (PICTURE.format(animation=""), None, False),
        ("", None, False),
    ],
    ids=["still graphic on black", "graphic zooming", "text-only cut", "words alone"],
)
def test_the_drawn_page_is_measured_for_a_still_scene(
    inside: str, clip: int | None, still: bool
) -> None:
    html = (
        COVER.format(inside=inside)
        if inside
        else COVER.format(inside="").replace("background:#000", "background:transparent")
    )
    cuts = assembly.planned_cuts([(1, clip, 1.0, "")], last_words=[None])
    drawn = inspect_words_page(html, seconds=1.4, cuts=cuts, files={"picture-1.png": _photo()})
    assert drawn.value is not None, drawn.problems
    findings = drawn.value.record()["still_findings"]
    assert [finding[:46] for finding in findings] == (
        ["Scene 1 will play as a still picture from 0 to"] if still else []
    )
