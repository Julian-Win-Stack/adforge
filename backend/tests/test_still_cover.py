"""A filmed scene the words page hides under something that does not move is told as a still."""

from collections.abc import Sequence
from io import BytesIO
from typing import cast

import pytest
from PIL import Image, ImageDraw, ImageFilter

from jobs import ad_words, assembly
from jobs.ad_words import Page
from jobs.still_cover import SAMPLE_EVERY, STILL_SCENE, CoverWatch
from jobs.words_page import ReviewRecord, inspect_words_page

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
    assert _watched([_frame()] * 10) == (STILL_SCENE.format(scene=1, start=0.0, end=2.0),)


def test_words_arriving_over_a_still_cover_do_not_make_it_move() -> None:
    frames = [_frame()] * 3 + [_frame(words=True)] * 7
    assert _watched(frames, words=[[100, 1500, 980, 1640]]) == (
        STILL_SCENE.format(scene=1, start=0.0, end=2.0),
    )


def _soft_photo_zoomed(scale: float) -> bytes:
    """A soft product photo, square on black, zoomed `scale` times about its middle."""
    photo = Image.new("RGB", (1080, 1080), (226, 226, 228))
    draw = ImageDraw.Draw(photo)
    draw.rounded_rectangle((300, 200, 780, 900), 60, fill=(40, 42, 48))
    draw.rectangle((420, 300, 660, 360), fill=(200, 60, 40))
    for top in range(400, 860, 30):
        draw.line((330, top, 750, top), fill=(55, 57, 63), width=2)
    photo = photo.filter(ImageFilter.GaussianBlur(1.5))
    size = round(1080 * scale)
    offset = (size - 1080) // 2
    zoomed = photo.resize((size, size), Image.Resampling.BICUBIC)
    frame = Image.new("RGBA", (1080, 1920), (0, 0, 0, 255))
    frame.paste(zoomed.crop((offset, offset, offset + 1080, offset + 1080)), (0, 420))
    with BytesIO() as stream:
        frame.save(stream, format="PNG")
        return stream.getvalue()


def test_a_slow_zoom_on_a_soft_photo_over_black_bars_is_moving() -> None:
    # Over 2 seconds to 1.01 times: the bars never change, the photo's detail does.
    assert _watched([_soft_photo_zoomed(1 + 0.001 * index) for index in range(10)]) == ()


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


def test_a_page_measured_for_layout_but_not_for_stills_is_told_only_its_still_findings() -> None:
    review = {"card_findings": [], "layout_findings": ["Scene 1 is off middle."]}
    page = cast(Page, {"review": review, "layout_told": True})
    updated = page.copy()
    ad_words._note_untold_measures(page, updated)
    assert updated == {**page, "still_told": False}


def test_a_page_that_cannot_be_inspected_again_keeps_its_earlier_findings() -> None:
    earlier = cast(ReviewRecord, {"card_findings": ["The ground is pure white."]})
    kept = ad_words._kept_review(earlier)
    assert kept is not None
    assert kept["card_findings"] == ["The ground is pure white."]
    assert kept["layout_findings"] == kept["still_findings"] == ()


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


CARD_COVER = (
    '<div data-start="end-card:start" data-end="end-card:end" '
    'style="position:absolute;inset:0;background:#fff"><img src="picture-1.png" '
    'style="position:absolute;left:240px;top:660px;width:600px;height:600px"></div>'
)


@pytest.mark.real_words_page
@pytest.mark.parametrize(
    ("html", "clip", "still"),
    [
        (COVER.format(inside=PICTURE.format(animation="")), 1, True),
        (COVER.format(inside=PICTURE.format(animation=";animation:zoom 1s linear both")), 1, False),
        (COVER.format(inside=PICTURE.format(animation="")), None, False),
        (CARD_COVER, 1, False),
    ],
    ids=["still graphic on black", "graphic zooming", "text-only cut", "still end card"],
)
def test_the_drawn_page_is_measured_for_a_still_scene(
    html: str, clip: int | None, still: bool
) -> None:
    cuts = assembly.planned_cuts([(1, clip, 1.0, "")], last_words=[None])
    drawn = inspect_words_page(html, seconds=1.4, cuts=cuts, files={"picture-1.png": _photo()})
    assert drawn.value is not None, drawn.problems
    assert drawn.value.record()["still_findings"] == (
        (STILL_SCENE.format(scene=1, start=0.0, end=1.0),) if still else ()
    )
