import io
import subprocess
import sys
from pathlib import Path
from random import Random

import pytest
from django.conf import settings
from PIL import Image
from pytest_django import Settings

from jobs.words_page import (
    DRAW_LIMIT_BYTES,
    DRAW_LIMIT_SECONDS,
    Cut,
    RecoveredCut,
    draw_words_draft,
    draw_words_frame,
    draw_words_page,
    frame_count,
)


def test_frame_count_includes_every_frame_start_before_the_end() -> None:
    assert frame_count(0.28, 25) == 7
    assert frame_count(0.29, 25) == 8
    with pytest.raises(ValueError, match="positive length"):
        frame_count(0, 25)


@pytest.mark.real_words_page
@pytest.mark.parametrize(
    "problem", ["", "missing_photo", "static_words", "wrong_words", "finished_animation"]
)
def test_recovered_cut_has_a_product_photo_throughout_and_animated_owner_words(
    tmp_path: Path, problem: str
) -> None:
    image = io.BytesIO()
    Image.new("RGB", (20, 20), "green").save(image, "PNG")
    asset = "picture-1.png"
    image_end = ' data-end="0.08"' if problem == "missing_photo" else ""
    move = "" if problem == "static_words" else ' style="animation:enter 0.08s both"'
    words = "Made-up slogan" if problem == "wrong_words" else "Bring it along"
    start = 0.12 if problem == "finished_animation" else 0
    html = (
        "<style>@keyframes enter {from {opacity:0} to {opacity:1}}</style>"
        f'<img src="{asset}"{image_end}><p{move}>{words}</p>'
    )
    result = draw_words_draft(
        html,
        seconds=0.24,
        output=tmp_path / "recovered.mov",
        cuts=(Cut(start, 0.24),),
        files={asset: image.getvalue()},
        recoveries=(RecoveredCut(1, start, 0.24, (asset,), ("Bring it along",)),),
    )
    if problem:
        assert result.value is None
        assert not result.technical_failure
        expected = {
            "missing_photo": "product photo throughout",
            "static_words": "animated words",
            "wrong_words": "owner's exact words",
            "finished_animation": "animated words",
        }
        assert any(expected[problem] in issue for issue in result.problems)
    else:
        assert result.value is not None
        assert result.value.text == (words,)


def _frame(video: Path, second: float) -> Image.Image:
    png = subprocess.check_output(
        [
            settings.FFMPEG,
            "-loglevel",
            "error",
            "-ss",
            str(second),
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-c:v",
            "png",
            "pipe:1",
        ],
        timeout=20,
    )
    with Image.open(io.BytesIO(png)) as picture:
        return picture.convert("RGBA")


def _picture(png: bytes | None) -> Image.Image:
    assert png is not None
    with Image.open(io.BytesIO(png)) as picture:
        return picture.convert("RGBA")


def _movie_frames(movie: Path) -> int:
    return int(
        subprocess.check_output(
            [
                settings.FFPROBE,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=nb_frames",
                "-of",
                "csv=p=0",
                str(movie),
            ],
            timeout=20,
        )
    )


@pytest.mark.real_words_page
def test_a_full_screen_gradient_can_move_under_the_disk_limit(tmp_path: Path) -> None:
    # A raster gradient keeps rows identical regardless of browser dithering.
    row = bytes(component for x in range(256) for component in (x, 80, 255 - x))
    with io.BytesIO() as image:
        Image.frombytes("RGB", (256, 1), row).save(image, format="PNG")
        gradient = image.getvalue()
    html = """
      <style>
        @keyframes shift { to { background-position:128px 0 } }
        div { position:absolute; inset:0; background:url('gradient.png') repeat-x;
              background-size:256px 100%; animation:shift 1s linear both; }
      </style>
      <div></div>
    """
    output = tmp_path / "gradient.mov"
    drawing = draw_words_page(
        html,
        seconds=1,
        output=output,
        files={"gradient.png": gradient},
        byte_limit=12 * 1024 * 1024,
    )
    assert drawing.value == output, drawing.problems
    assert _movie_frames(output) == 25
    assert _frame(output, 0).getpixel((540, 960)) != _frame(output, 0.8).getpixel((540, 960))


@pytest.mark.real_words_page
def test_a_short_encoder_output_is_never_published(tmp_path: Path, settings: Settings) -> None:
    partial = tmp_path / "one-frame.mov"
    subprocess.run(
        [
            settings.FFMPEG,
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=black:size=64x32:rate=25",
            "-frames:v",
            "1",
            "-c:v",
            "qtrle",
            str(partial),
        ],
        check=True,
        timeout=20,
    )
    encoder = tmp_path / "short-encoder"
    encoder.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "from shutil import copyfile\n"
        "sys.stdin.buffer.read()\n"
        f"copyfile({str(partial)!r}, sys.argv[-1])\n"
    )
    encoder.chmod(0o700)
    settings.FFMPEG = str(encoder)

    output = tmp_path / "words.mov"
    drawing = draw_words_page("<p>Words</p>", seconds=0.2, output=output)
    assert drawing.value is None
    assert drawing.technical_failure
    assert not output.exists()


@pytest.mark.real_words_page
@pytest.mark.parametrize(
    "stretches", [(3,), (6,), (3, 3)], ids=["three-seconds", "six-seconds", "two-photos"]
)
def test_detailed_full_screen_photos_with_moving_words_fit_the_drawing_budget(
    tmp_path: Path, stretches: tuple[int, ...]
) -> None:
    output = tmp_path / "words.mov"
    css = """
        <style>
          @keyframes slide { to { transform: translateX(420px) } }
          img { position:absolute; inset:0; width:100%; height:100%; object-fit:cover; }
          p { position:absolute; top:560px; left:20px; font:bold 80px Inter; color:white;
              animation:slide var(--length) linear both; }
        </style>
    """
    assets, cuts, sections = {}, [], []
    seconds = sum(stretches)
    # A longer stretch can exceed the old budget with a less detailed photo.
    detail_height = 900 if seconds == 3 else 320
    start = 0
    for number, length in enumerate(stretches, start=1):
        asset = f"picture-{number}.png"
        with io.BytesIO() as image:
            detail = Image.frombytes(
                "RGB", (1080, detail_height), Random(number).randbytes(1080 * detail_height * 3)
            )
            photo = Image.new("RGB", (1080, 1920), (30, 40 * number, 70))
            photo.paste(detail.point([value // 2 for value in range(256)] * 3), (0, 420))
            photo.save(image, format="PNG")
            assets[asset] = image.getvalue()
        end = start + length
        words = f"Bring it along {number}"
        cuts.append(Cut(start, end))
        if seconds == 3:
            captions = f'<p style="--length:{length}s">{words}</p>'
        else:
            # Timed moves keep the words moving through the whole stretch and let the
            # renderer reuse each screenshot during its short hold.
            steps = length * 8
            captions = "".join(
                f'<p data-start="{start + index / 8}" data-end="{start + (index + 1) / 8}" '
                f'style="animation:none;left:{20 + 420 * index / steps}px">{words}</p>'
                for index in range(steps)
            )
        sections.append(
            f'<section data-start="{start}" data-end="{end}">'
            f'<img src="{asset}">{captions}</section>'
        )
        start = end

    drawing = draw_words_page(
        css + "".join(sections),
        seconds=seconds,
        output=output,
        cuts=cuts,
        files=assets,
        # Let the highest-detail disk regression finish on a busy test runner.
        time_limit=360 if seconds == 3 else DRAW_LIMIT_SECONDS,
    )
    assert drawing.value == output, drawing.problems
    assert output.stat().st_size < DRAW_LIMIT_BYTES
    assert _movie_frames(output) == seconds * 25
    for cut, data in zip(cuts, assets.values(), strict=True):
        middle = _frame(output, (cut.start + cut.end) / 2)
        assert middle.size == (1080, 1920)
        assert (
            middle.crop((1040, 1800, 1080, 1920)).tobytes()
            == _picture(data).crop((1040, 1800, 1080, 1920)).tobytes()
        )
        words_area = (20, 580, 950, 800)
        middle_words = middle.crop(words_area)
        assert (255, 255, 255, 255) in middle_words.get_flattened_data()
        early = _frame(output, cut.start + 0.25)
        assert early.crop(words_area).tobytes() != middle_words.tobytes()


@pytest.mark.real_words_page
def test_the_words_only_cover_the_video_during_their_time(tmp_path: Path) -> None:
    output = tmp_path / "words.mov"
    drawing = draw_words_page(
        '<p data-start="1" data-end="3" style="font-size: 90px">Hello</p>',
        seconds=4,
        output=output,
    )
    assert not drawing.problems
    assert drawing.value == output
    assert _movie_frames(output) == 100
    assert _frame(output, 0.5).getbbox() is None
    visible = _frame(output, 2)
    assert visible.size == (1080, 1920)
    text_bounds = visible.getbbox()
    assert text_bounds is not None
    assert _frame(output, 3.5).getbbox() is None

    combined = tmp_path / "ad.mov"
    subprocess.run(
        [
            settings.FFMPEG,
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=lime:size=1080x1920:rate=25",
            "-ss",
            "2",
            "-i",
            str(output),
            "-filter_complex",
            "overlay=format=rgb",
            "-frames:v",
            "1",
            "-c:v",
            "png",
            str(combined),
        ],
        check=True,
        timeout=30,
    )
    movie = _frame(combined, 0)
    assert movie.size == (1080, 1920)
    assert movie.getpixel((1000, 1000)) in {(0, 254, 0, 255), (0, 255, 0, 255)}
    # A fully opaque pixel from the text remains black over the green clip.
    alpha = visible.getchannel("A")
    left, top, right, bottom = text_bounds
    solid = next(
        (x, y)
        for y in range(top, bottom)
        for x in range(left, right)
        if alpha.getpixel((x, y)) == 255
    )
    assert movie.getpixel(solid) == (0, 0, 0, 255)


@pytest.mark.real_words_page
def test_cut_timing_and_css_fades_follow_the_same_clock_in_each_draw(tmp_path: Path) -> None:
    html = """
        <style>
          @keyframes fade { from {opacity:0} to {opacity:1} }
          div { position:absolute; top:10px; width:100px; height:100px; background:red; }
          .animated { left:10px; animation:fade .4s linear; }
          .transitioned { left:120px; opacity:0; transition:opacity .4s linear; }
          .transitioned[data-active] { opacity:1; }
        </style>
        <div class="animated" data-start="cut:2:start" data-end="cut:2:end"></div>
        <div class="transitioned" data-start="cut:2:start" data-end="cut:2:end"></div>
    """
    cuts = (Cut(0, 0.2), Cut(0.2, 0.8), Cut(0.8, 1))
    outputs = [tmp_path / f"draw-{index}.mov" for index in range(2)]
    for output in outputs:
        result = draw_words_page(html, seconds=1, cuts=cuts, frame_rate=5, output=output)
        assert not result.problems
        assert result.value == output
    assert outputs[0].read_bytes() == outputs[1].read_bytes()
    assert _frame(outputs[0], 0).getbbox() is None
    assert _frame(outputs[0], 0.8).getbbox() is None
    partly_in = _frame(outputs[0], 0.4)
    alpha = partly_in.getchannel("A")
    assert alpha.getpixel((15, 15)) in (127, 128)
    assert alpha.getpixel((125, 15)) in (127, 128)
    preview = draw_words_frame(html, seconds=1, cuts=cuts, at=0.4)
    assert not preview.problems
    assert _picture(preview.value).tobytes() == partly_in.tobytes()


def test_scripts_and_requests_for_unlisted_resources_are_reported_together(tmp_path: Path) -> None:
    html = """
        <script>document.body.replaceChildren()</script>
        <img src="missing.png" onerror="alert('error')">
        <div style="width:40px;height:40px;background-image:url(https://shop.invalid/tile.png)"></div>
        <img src="file:///an-unlisted-picture.png">
        <img srcset="hidden-choice.png 3x" src="missing.png">
        <style>
          @font-face { font-family: unused; src: url('missing-font.woff2'); }
          .not-selected { background-image: url(https://unused.invalid/graphic); }
        </style>
    """
    output = tmp_path / "words.mov"
    drawing = draw_words_page(html, seconds=1, output=output)
    problems = " ".join(drawing.problems)
    assert "A script was removed: the page runs no script." in drawing.notes
    assert "An inline script or event handler was removed." in drawing.notes
    assert 'file that was not given ("missing.png")' in problems
    assert "internet address (shop.invalid)" in problems
    assert "resource using file:" in problems
    assert 'file that was not given ("hidden-choice.png")' in problems
    assert "missing-font.woff2" not in problems
    assert "internet address (unused.invalid)" in problems
    assert drawing.value is None
    assert not output.exists()


@pytest.mark.real_words_page
def test_page_draws_with_fixed_markup_fonts_timing_and_animated_picture(tmp_path: Path) -> None:
    animated = tmp_path / "loop.gif"
    first = Image.new("RGB", (16, 16), "red")
    first.save(
        animated,
        save_all=True,
        append_images=[Image.new("RGB", (16, 16), "blue")],
        duration=40,
        loop=0,
    )
    html = """
        <link href="https://example.invalid/styles.css">
        <base href="https://example.invalid/">
        <iframe src="https://example.invalid/embed"></iframe>
        <style>
          @font-face {font-family: example; src:url(missing.woff2)}
          @media screen { @counter-style example { system: cyclic; symbols: x; } }
          @media screen { @supports (display:block) {
              @font-face {font-family: nested; src:url(missing-nested.woff2)}
          } }
        </style>
        <img src="loop.gif" style="position:fixed; top:10px; left:10px">
        <p style="font-family:var(--font)" data-start="0.8" data-end="-3">Moving words</p>
        <p data-start="100">Too late</p>
    """
    output = tmp_path / "fixed.mov"
    result = draw_words_page(
        html, seconds=1, output=output, files={"loop.gif": animated.read_bytes()}
    )

    assert result.value == output
    assert not result.problems
    assert set(result.notes) == {
        "A <link> element was removed: external files are not loaded.",
        "A <base> element was removed: external files are not loaded.",
        "An unsupported <iframe> element was removed.",
        "The page's own @font-face rule was removed.",
        "The page's own @counter-style rule was removed.",
        "A font set through var() could not be checked.",
        "An element timed 0.8 to -3 plays 0 to 0.8, in order within the 1-second ad.",
        "An element timed 100 to 1 never shows in the 1-second ad.",
        'The animated picture "loop.gif" shows its first frame.',
    }
    assert len(result.notes) == len(set(result.notes))
    assert _frame(output, 0.7).getpixel((15, 15)) == (255, 0, 0, 255)


@pytest.mark.parametrize("time", ["NaN", "inf", "-inf"])
def test_nonfinite_timing_is_refused_before_drawing(time: str) -> None:
    result = draw_words_frame(f'<p data-start="{time}">Words</p>', seconds=1, at=0)
    assert result.value is None
    assert result.problems == (
        f'The time "{time}" must be seconds or refer to a cut or the end card.',
    )


@pytest.mark.real_words_page
def test_words_draw_between_cut_anchors_with_offsets() -> None:
    cuts = (Cut(0, 0.4), Cut(0.4, 0.8), Cut(0.8, 1.4))
    html = '<p data-start="cut:2:start+0.25" data-end="cut:3:end-0.2">Words</p>'
    for second, visible in [(0.6, False), (0.7, True), (1.16, True), (1.2, False)]:
        drawing = draw_words_frame(html, seconds=2, cuts=cuts, at=second)
        assert drawing.problems == ()
        assert (_picture(drawing.value).getbbox() is not None) is visible


@pytest.mark.parametrize(
    ("time", "problem"),
    [
        (
            "end-card:start-0.2",
            'The time "end-card:start-0.2" must be seconds or refer to a cut or the end card.',
        ),
        ("cut:2:end-0.2", "There is no cut 2 on the ad's timeline."),
    ],
)
def test_an_invalid_anchor_still_stops_the_draw(time: str, problem: str) -> None:
    drawing = draw_words_frame(
        f'<p data-end="{time}">Words</p>', seconds=2, cuts=(Cut(0, 1),), at=0
    )
    assert drawing.value is None
    assert drawing.problems == (problem,)


@pytest.mark.real_words_page
def test_the_draft_reports_visible_words_with_rendered_line_breaks_and_intervals(
    tmp_path: Path,
) -> None:
    html = """
    <style>
      .hidden { display: none; }
      .generated::before { content: attr(data-label); }
    </style>
    <p hidden data-start="0">Hidden attribute</p>
    <p class="hidden" data-start="0">Hidden in CSS</p>
    <p data-start=".12" data-end=".16">Two<br>lines</p>
    <p data-start=".2" data-end=".32">mor<strong>ning</strong></p>
    <p class="generated" data-label="Made with CSS" data-start=".36" data-end=".48"></p>
    <section data-start=".52" data-end=".76">Parent words
      <p data-start=".64" data-end=".9">Child words</p>
    </section>
    <p>Untimed words</p>
    """
    drawing = draw_words_draft(
        html, seconds=1, cuts=(Cut(0, 0.8),), output=tmp_path / "words.mov", files={}
    )
    assert drawing.value is not None, drawing.problems
    rendered = drawing.value.rendered_text
    assert rendered is not None
    assert {(line.text, line.start, line.end) for line in rendered.timed} == {
        ("Two lines", 0.12, 0.16),
        ("morning", 0.2, 0.32),
        ("Made with CSS", 0.36, 0.48),
        ("Parent words", 0.52, 0.76),
        ("Child words", 0.64, 0.76),
    }
    assert set(rendered.visible) == {
        "Untimed words",
        "Two lines",
        "morning",
        "Made with CSS",
        "Parent words",
        "Child words",
    }


@pytest.mark.real_words_page
def test_an_unshipped_system_font_uses_the_specified_fallback() -> None:
    markup = '<p style="font-size:64px;font-family:{family}">Wide letters</p>'
    supplied = draw_words_frame(markup.format(family="DejaVu Sans Mono, serif"), seconds=1, at=0)
    fallback = draw_words_frame(markup.format(family="serif"), seconds=1, at=0)
    assert supplied.value is not None and fallback.value is not None
    assert _picture(supplied.value).tobytes() == _picture(fallback.value).tobytes()
    assert supplied.notes == (
        'The font "DejaVu Sans Mono" was not given, so the fallback font is drawn.',
    )


@pytest.mark.real_words_page
def test_paint_before_and_after_a_timed_element_stays_transparent() -> None:
    page = """
        <div data-start="1" data-end="2" style="background:red;width:50px;height:50px;
          visibility:visible!important;opacity:1!important;transition:all .4s ease-in">
          <span style="visibility:visible!important">Words</span>
        </div>
    """
    for at, expected in ((0.9, 0), (1.5, 255), (2.1, 0)):
        drawing = draw_words_frame(page, seconds=3, at=at)
        assert not drawing.problems
        assert _picture(drawing.value).getchannel("A").getpixel((15, 24)) == expected


def test_an_unwritable_output_path_returns_a_drawing_problem(tmp_path: Path) -> None:
    drawing = draw_words_page("", seconds=1, output=tmp_path / "missing" / "words.mov")
    assert drawing.value is None
    assert drawing.problems == ("The words page could not be written to its output file.",)
    assert drawing.technical_failure


@pytest.mark.real_words_page
def test_limited_disk_space_aborts_the_drawing_and_cleans_up(tmp_path: Path) -> None:
    output = tmp_path / "words.mov"
    drawing = draw_words_page("<p>Words</p>", seconds=1, output=output, byte_limit=128_000)
    assert drawing.value is None
    assert drawing.problems == ("Drawing the words page would use too much disk space.",)
    assert not list(tmp_path.iterdir())


@pytest.mark.real_words_page
def test_a_frame_can_use_a_named_picture_and_shipped_fonts() -> None:
    with io.BytesIO() as logo:
        Image.new("RGB", (16, 16), (100, 30, 200)).save(logo, "PNG")
        html = """
            <img src="shop logo.png" style="position:absolute;top:10px;left:10px">
            <span style="position:absolute;top:50px;font:100px 'Archivo Black'">AdForge</span>
            <span style="position:absolute;top:190px;font:100px 'Cormorant Garamond'">AdForge</span>
            <span style="position:absolute;top:330px;font:500 100px Inter">AdForge</span>
        """
        drawing = draw_words_frame(
            html, seconds=20, at=7.52, files={"shop logo.png": logo.getvalue()}
        )
    assert not drawing.problems
    frame = _picture(drawing.value)
    assert frame.getpixel((15, 15)) == (100, 30, 200, 255)
    display = frame.crop((0, 50, 600, 190)).getbbox()
    serif = frame.crop((0, 190, 600, 330)).getbbox()
    sans = frame.crop((0, 330, 600, 470)).getbbox()
    assert display and serif and sans
    assert display[2] > sans[2] > serif[2]


@pytest.mark.real_words_page
def test_a_drawing_that_exceeds_its_time_budget_leaves_no_output(tmp_path: Path) -> None:
    output = tmp_path / "words.mov"
    moving = """<style>
      @keyframes move { to {transform:translateX(400px)} }
      p { animation:move 40s linear; }
    </style><p>Words</p>"""
    drawing = draw_words_page(moving, seconds=40, output=output, time_limit=2)
    assert drawing.value is None
    assert drawing.problems == ("Drawing the words page took too long.",)
    assert not list(tmp_path.iterdir())


def test_unlisted_fonts_and_unsupported_generated_text_are_reported_together() -> None:
    from jobs.words_page import draw_words_draft

    html = """
    <style>
        @media screen { p { font: 700 72px/1.2 "Unknown Condensed" } }
        li::marker { content: counter(price) }
        div { font-family: "Inter", serif, "Unknown Fallback" }
    </style>
    <font face="Unknown HTML">Words</font>
    <div style="font-family: Unknown Inline">Words</div>
    """
    drawn = draw_words_draft(html, seconds=1, cuts=(), output=Path("unused.mov"), files={})
    assert drawn.value is None and not drawn.technical_failure
    assert len(drawn.problems) == 1
    assert all(
        any(font in note for note in drawn.notes)
        for font in ("Unknown Condensed", "Unknown Fallback", "Unknown HTML", "Unknown Inline")
    )
    assert any("literal strings" in issue for issue in drawn.problems)


@pytest.mark.real_words_page
def test_moved_cut_changes_visible_dom_words_including_markers(tmp_path: Path) -> None:
    from jobs.words_page import draw_words_draft

    html = """
    <style>
      ol { list-style-position: inside; font: 32px Inter, sans-serif }
      li::marker { content: "$" "900.00" }
      p { font: menu }
      div { font-family: system-ui }
    </style>
    <div data-end=".32">
      <ol data-start="cut:2:start"><li>Special offer</li></ol>
    </div>
    <p>Default</p>
    """
    first = draw_words_draft(
        html,
        seconds=0.7,
        cuts=[Cut(0, 0.4), Cut(0.4, 0.52)],
        output=tmp_path / "first.mov",
        files={},
    )
    assert first.value is not None, first.problems
    assert first.value.text == ("Default",)
    moved = draw_words_draft(
        html,
        seconds=0.7,
        cuts=[Cut(0, 0.2), Cut(0.2, 0.52)],
        output=tmp_path / "moved.mov",
        files={},
        sample_frames=False,
    )
    assert moved.value is not None, moved.problems
    assert set(moved.value.text) == {"Default", "Special offer", "$900.00"}
    assert not moved.value.frames


# Caption rules a Producer wrote for its words, by bare tag, with a stray end that would swallow
# or hide anything after them on the same page.
CAPTIONS = """<style>
section{position:absolute;left:120px;width:840px;color:#f4f6f2;font:800 55px/1.15 Inter;
  animation:up .3s ease-out both}
img,b{display:block;border:5px solid #f4f6f2;width:555px;filter:brightness(1.3)}
body{padding:90px;letter-spacing:9px} *{text-transform:uppercase}
@keyframes up{from{opacity:0} to{opacity:.5}}
</style>
<section data-end="cut:1:end"><b>Hello</b></section>
<p style="position:fixed;inset:0;z-index:9;background:red" data-start="cut:1:end">Over</p>
<div style="opacity:.2;transform:scale(.5)">"""
CARDS = {
    "app-card": """<style>@keyframes up{from{color:red} to{color:blue}}
#example-card{position:absolute;inset:0;background:#dde4ee} p{color:lime;animation:up 1s both}
</style><section id="example-card" data-start="end-card:start" data-end="end-card:end">
<p>Lamp</p><img src="picture-1.png"><b>Shop now</b></section>""",
    "whole-card": """<section id="example-card" data-start="end-card:start"
data-end="end-card:end"><div style="width:1080px;height:1920px;background:#dde4ee">
<b>Sale</b></div></section>""",
}


@pytest.mark.real_words_page
@pytest.mark.parametrize("card", CARDS.values(), ids=CARDS)
def test_the_words_and_the_end_card_cannot_restyle_each_other(card: str) -> None:
    picture = io.BytesIO()
    Image.new("RGB", (300, 300), (200, 30, 30)).save(picture, "PNG")

    def drawn(html: str, card: str, at: float) -> bytes:
        frame = draw_words_frame(
            html,
            seconds=3,
            at=at,
            cuts=(Cut(0, 1),),
            files={"picture-1.png": picture.getvalue()},
            card=card,
        )
        assert frame.value is not None, frame.problems
        return frame.value

    held = drawn(CAPTIONS, card, 2.9)
    assert held == drawn("", card, 2.9)
    with Image.open(io.BytesIO(held)) as shown:
        # The card reaches every edge: no strip is left at its sides.
        corners = [shown.getpixel((x, y)) for x in (0, 1079) for y in (0, 1919)]
    assert corners == [(0xDD, 0xE4, 0xEE, 255)] * 4
    assert drawn(CAPTIONS, card, 0.9) == drawn(CAPTIONS, "", 0.9)
