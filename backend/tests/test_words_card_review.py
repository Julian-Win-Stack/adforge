"""Review what the browser actually drew on the end card."""

import subprocess
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any, cast

import pytest
from django.conf import settings
from PIL import Image, ImageDraw

from adforge import file_store
from agents.models import ToolCall
from gateway.fake import FakeModel
from jobs import ad_words, assembly, end_card_example, page_text, still_cover
from jobs.ad_words import MEASURED_AT_JOIN
from jobs.end_card_example import CARD_HEADING
from jobs.models import Job, ProducedItem, Product
from jobs.words_page import Cut, inspect_words_page

from .conftest import ScriptedProducer, results_of
from .test_ad_words import typed_card_ad
from .test_assembly import clip, music
from .test_free_scene_plan import free_plan, free_scene
from .test_mixed_assembly import _finished_clip
from .test_write_plan import write_through_chat


def product_picture(colour: str, size: int = 500) -> bytes:
    with BytesIO() as stream:
        Image.new("RGB", (size, size), colour).save(stream, format="PNG")
        return stream.getvalue()


@pytest.mark.parametrize(
    ("option", "expected"), [("Small", "18.00 USD"), ("Large", ""), ("", "From 12.00 USD")]
)
def test_example_price_uses_the_exact_option_or_a_multi_option_starting_price(
    option: str, expected: str
) -> None:
    facts = page_text.PRICES_HEADING + "12.00 USD: Small Bundle\n18.00 USD: Small"
    product = Product(page_text=facts, product_options=["Small", "Small Bundle", "Large"])
    assert ad_words.display_card_price(Job(product=product, product_option=option)) == expected


@pytest.mark.real_ffmpeg
def test_scene_preview_selects_the_first_retained_frame_of_a_nonaligned_cut(tmp_path: Path) -> None:
    for number, colour in enumerate(("red", "blue", "green")):
        (tmp_path / f"frame-{number}.png").write_bytes(product_picture(colour, 32))
    source = tmp_path / "source.mkv"
    subprocess.run(
        [
            settings.FFMPEG,
            "-v",
            "error",
            "-framerate",
            "10",
            "-i",
            str(tmp_path / "frame-%d.png"),
            "-threads",
            "1",
            "-c:v",
            "ffv1",
            str(source),
        ],
        check=True,
        capture_output=True,
        timeout=25,
    )
    (base,) = assembly.planned_cuts([(1, 7, 0.16, "")], last_words=[None])
    cut = replace(base, clip_start=0.04, clip_end=0.20)
    preview = assembly.picture_at_words_time(source, cut, 0, tmp_path / "first.png")
    with Image.open(BytesIO(preview)) as image:
        r, g, b = cast(tuple[int, int, int], image.convert("RGB").getpixel((40, 40)))
    assert b > 200 and max(r, g) < 20


CARD = """<style>
@keyframes arrive {{from {{opacity:0;transform:translateY(35px)}}to {{opacity:1;transform:none}}}}
@keyframes held {{from {{opacity:0;transform:translateY(35px)}}
50%,to {{opacity:1;transform:none}}}}
#card {{position:absolute;inset:0;background:{ground};color:#29252a;font:700 66px Inter;}}
#parts {{animation:{group};}}
img {{position:absolute;left:280px;top:460px;width:440px;height:440px;{edge}animation:{photo};}}
p {{position:absolute;top:940px;left:150px;margin:0;animation:{name};}}
</style>
<div id="card" data-start="end-card:start{ground_delay}" data-end="end-card:end">
<div id="parts" data-start="end-card:start{content_delay}">
<img src="picture-1.png"><p>Everyday case</p></div>
</div>"""


@pytest.mark.real_words_page
@pytest.mark.parametrize(
    "problem, finding",
    [
        ("", ""),
        ("together", "same frame"),
        ("visually together", "same frame"),
        ("white ground", "pure white"),
        ("black ground", "pure black"),
        ("low contrast", "main colour"),
        ("no edge", "no measured shadow or edge"),
        ("transparent edge", "no measured shadow or edge"),
        ("upscaled", "larger than its source pixels"),
        ("upscaled background", "larger than its source pixels"),
        ("empty opening", "more than 0.2 seconds"),
        ("missing ground", "no full-frame ground"),
        ("ground gap", "no full-frame ground"),
    ],
)
def test_end_card_findings_follow_what_was_drawn(problem: str, finding: str) -> None:
    together = problem == "together"
    same_visual_time = problem == "visually together"
    ground = {
        "white ground": "#fff",
        "black ground": "#000",
        "low contrast": "#f4f1ea",
        "missing ground": "transparent",
        "ground gap": "radial-gradient(circle 90px,transparent 89px,#f4f1ea 90px)",
    }.get(problem, "#f4f1ea")
    edge = {
        "no edge": "",
        "transparent edge": "box-shadow:0 10px 25px transparent;border:4px solid transparent;",
    }.get(problem, "box-shadow:0 10px 25px #0006;")
    html = CARD.format(
        ground=ground,
        group="arrive .15s both" if together else "none",
        photo="held .30s both" if same_visual_time else "none" if together else "arrive .12s both",
        name="arrive .15s both"
        if same_visual_time
        else "none"
        if together
        else "arrive .13s .1s both",
        edge=edge,
        ground_delay="",
        content_delay="+0.32" if problem == "empty opening" else "",
    )
    if problem == "upscaled background":
        html = html.replace("img {", ".product-photo {").replace(
            '<img src="picture-1.png">',
            '<div class="product-photo" style="background:url(picture-1.png) center/cover"></div>',
        )
    colour = "#ffffff" if problem == "low contrast" else "#151923"
    drawn = inspect_words_page(
        html,
        seconds=0.76,
        cuts=(Cut(0, 0.04),),
        files={"picture-1.png": product_picture(colour, 200 if "upscaled" in problem else 500)},
    )
    assert drawn.value is not None, drawn.problems
    findings = drawn.value.record()["card_findings"]
    if finding:
        assert any(finding in line for line in findings), findings
    else:
        assert findings == ()


def _case_photo() -> bytes:
    """A made-up product photo with an opaque studio background and an obvious shape."""
    surface = Image.new("RGB", (960, 840), "#dfe7e5")
    draw = ImageDraw.Draw(surface)
    draw.rounded_rectangle(
        (122, 125, 838, 718), radius=120, fill="#ebe1f7", outline="#5d4d77", width=16
    )
    draw.rounded_rectangle((388, 224, 574, 303), radius=24, fill="#a7c6bc")
    draw.line((153, 630, 801, 630), fill="#5d4d77", width=14)
    with BytesIO() as data:
        surface.save(data, format="PNG")
        return data.getvalue()


def _case_logo() -> bytes:
    logo = Image.new("RGB", (180, 180), "white")
    mark = ImageDraw.Draw(logo)
    mark.line(((42, 145), (90, 32), (138, 145)), fill="#282545", width=19, joint="curve")
    mark.line(((67, 105), (113, 105)), fill="#282545", width=15)
    with BytesIO() as data:
        logo.save(data, format="PNG")
        return data.getvalue()


def _case_ad(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> tuple[Job, str]:
    """A one-scene ad ready for its words page, and the working end card handed over for it."""
    write_through_chat(producer, fake_model, product_page_url, free_plan(free_scene(seconds=0.84)))
    job = Job.objects.get()
    product = job.product
    product.product_url = "https://everyday-case.example/product"
    product.product_name = "Aster Carry Case"
    product.selling_facts = {"rating": "4.7/5; 23 reviews"}
    product.shop_logo = file_store.save("aster-logo.png", _case_logo())
    product.save(update_fields=["product_url", "product_name", "selling_facts", "shop_logo"])
    for number, photo in ((1, product_picture("#c48d5d", 220)), (2, _case_photo())):
        key = file_store.save(f"case-{number}.png", photo)
        product.photos.filter(position=number).update(file=key, alone="yes", has_face=False)
        product.library.filter(number=number).update(file=key)
    job.end_card_price = "$32.00"
    job.end_card_line = "Water-resistant shell"
    job.colour_photo_positions = []
    job.save(update_fields=["end_card_price", "end_card_line", "colour_photo_positions"])
    source = clip(tmp_path, "carried-case", seconds=0.84, colour="blue")
    _finished_clip(job.scenes.get(), source, 0.84, last_word=0.72)
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file=file_store.save("test-soundtrack.wav", music(tmp_path, seconds=3.5).read_bytes()),
        seconds=3.5,
    )
    producer.told(
        "Prepare the final edit.", ("edit_scene", {"scene": 1, "overlay": "For the daily trip"})
    )
    [answer] = results_of("edit_scene")
    assert CARD_HEADING in answer and "<section" not in answer
    assert (
        all(
            text in answer
            for text in (
                "picture-2.png",
                "shop-logo.png",
                "Aster Carry Case",
                "$32.00",
                "everyday-case.example",
                "23 reviews",
            )
        )
        and "picture-1.png" not in answer
    )
    example = end_card_example.working_card(job)
    assert job.words_page is None
    return job, example


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
@pytest.mark.real_words_page
def test_the_editing_answer_supplies_a_drawable_card_and_words_previews(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    job, example = _case_ad(producer, fake_model, product_page_url, tmp_path)
    html = (
        example
        + """
    <style>
    @keyframes show {from { opacity:0 } to { opacity:1 }}
    .scene-text {position:absolute;left:110px;top:335px;background:#f7ecaf;color:#182330;
    font:700 70px Inter;padding:12px 26px;animation:show .12s both; margin:0}
    </style>
    <p class="scene-text" data-start="cut:1:start" data-end="cut:1:start+0.34">Ready to go</p>
    <p class="scene-text" data-start="cut:1:start+0.34" data-end="cut:1:end">Made to carry</p>
    """
    )
    producer.told(
        "Save those words and the card.",
        ("write_words_page", {"end_card_line": "Made to last.", "html": html}),
    )
    call = ToolCall.objects.get(tool="write_words_page")
    assert call.answer == "made", call.result
    job.refresh_from_db()
    assert job.words_page is not None and job.words_page["review"] is not None
    assert not ad_words.findings_for(job, job.words_page["review"], card_by_app=False)

    previews = {picture["label"]: file_store.read(picture["key"]) for picture in call.pictures}
    for label, path in (
        ("End card held", "held.png"),
        ("End card first second, left to right", "first-second.png"),
        ("End card product close-up", "product-close-up.png"),
    ):
        (tmp_path / path).write_bytes(previews[label])
    with Image.open(BytesIO(previews["End card held"])) as held:
        rgb = held.convert("RGB")
        assert held.size == (720, 1280)
        assert rgb.getpixel((330, 206)) == rgb.getpixel((10, 10))
    [(label, scene_picture)] = [
        (label, data) for label, data in previews.items() if label.startswith("Scene ")
    ]
    assert label.startswith("Scene 1 words at ") and label.endswith(" seconds, left to right")
    (tmp_path / "scene-text.png").write_bytes(scene_picture)
    with Image.open(BytesIO(scene_picture)) as preview:
        frames = (preview.width + 8) // 408
        assert frames >= 2 and preview.height == 711
        for frame in range(frames):
            # The blue clip under the words, in each frame side by side.
            r, g, b, a = cast(
                tuple[int, int, int, int],
                preview.convert("RGBA").getpixel((frame * 408 + 20, 185)),
            )
            assert b > 200 and max(r, g) < 30 and a == 255


LAYOUT = """<style>
#card {{position:absolute;inset:0;background:#f4f1ea;color:#29252a;font:700 66px Inter;}}
img {{position:absolute;left:320px;top:{photo_top}px;width:440px;height:440px;
box-shadow:0 10px 25px #0006;}}
.row {{position:absolute;margin:0;{row}}}
.over {{position:absolute;top:400px;margin:0;font:700 60px Inter;color:#fff;{over}}}
</style>
<p class="over" data-start="cut:1:start" data-end="cut:1:end">{over_words}</p>
<div id="card" data-start="end-card:start" data-end="end-card:end">
<img src="picture-1.png">
<p class="row" style="top:{first}px">Aster Carry <b>Case</b></p>
<p class="row" style="top:{second}px">$32.00</p>
</div>"""


WORD_BY_WORD = (
    " ".join(
        f'<span style="animation:show .05s {0.06 * number:.2f}s both">{word}</span>'
        for number, word in enumerate("Made to carry every day".split())
    )
    + "<style>@keyframes show {from {opacity:0} to {opacity:1}}</style>"
)


def _layout_review(
    *,
    row: str = "left:0;right:0;text-align:center;",
    over: str = "left:0;right:0;text-align:center;",
    photo_top: int = 680,
    first: int = 1140,
    second: int = 1215,
    over_words: str = "Made to carry every day",
) -> list[str]:
    html = LAYOUT.format(
        row=row, over=over, photo_top=photo_top, first=first, second=second, over_words=over_words
    )
    cuts = assembly.planned_cuts([(1, None, 0.4, "")], last_words=[None])
    drawn = inspect_words_page(
        html, seconds=0.76, cuts=cuts, files={"picture-1.png": product_picture("#151923")}
    )
    assert drawn.value is not None, drawn.problems
    return list(drawn.value.record()["layout_findings"])


@pytest.mark.real_words_page
def test_centered_words_off_the_frames_middle_are_measured_with_their_numbers() -> None:
    findings = _layout_review(
        row="left:60px;right:168px;text-align:center;",
        over="left:80px;right:188px;text-align:center;",
    )
    card, scene = findings
    assert "end card" in card and "“Aster Carry Case” and “$32.00”" in card
    assert "centered at 486 across" in card and "from 60 to 912" in card
    assert "54 left of the frame's middle (540)" in card
    assert scene.startswith("Scene 1") and "“Made to carry every day”" in scene
    assert "centered at 486 across" in scene and "from 80 to 892" in scene


@pytest.mark.real_words_page
def test_a_card_sitting_high_is_measured_top_to_bottom() -> None:
    (finding,) = _layout_review(photo_top=320, first=1260, second=1345)
    assert "from 320 to" in finding and "above the frame's middle (960)" in finding
    assert "across" not in finding


@pytest.mark.real_words_page
@pytest.mark.parametrize(
    "layout",
    [
        {},
        {"row": "left:60px;right:168px;text-align:left;", "over": "left:80px;right:188px;"},
        {"photo_top": 200, "first": 1650, "second": 1730},
        {"over_words": WORD_BY_WORD},
    ],
    ids=["centered", "left-aligned", "too tall to center", "centered word by word"],
)
def test_centered_cards_deliberate_layouts_and_tall_cards_have_no_layout_finding(
    layout: dict[str, Any],
) -> None:
    assert _layout_review(**layout) == []


OFF_MIDDLE = """
<style>
@keyframes show {from { opacity:0 } to { opacity:1 }}
#example-card .card-stack {left:60px; right:168px}
.scene-text {position:absolute;left:80px;right:188px;top:400px;text-align:center;margin:0;
color:#fff;font:700 60px Inter;animation:show .12s both}
</style>
<div data-start="cut:1:start" data-end="cut:1:end"
     style="position:absolute;inset:0;background:#1d2733"></div>
<p class="scene-text" data-start="cut:1:start" data-end="cut:1:end">Made to carry</p>
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
@pytest.mark.real_words_page
def test_off_middle_words_are_told_when_written_and_once_at_an_old_pages_next_join(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    job, example = _case_ad(producer, fake_model, product_page_url, tmp_path)
    # The card's own findings are told for a card the Producer typed.
    typed_card_ad(job)
    off = [{"scene": 1, "answer": "the words are off the product"}]
    join = ("assemble_ad", {"words_and_product": off})
    producer.told(
        "Save those words and the card.",
        ("write_words_page", {"end_card_line": "Made to last.", "html": example + OFF_MIDDLE}),
        join,
    )
    written = results_of("write_words_page")[-1]
    job.refresh_from_db()
    assert job.words_page is not None
    [[_, _, cut_end]] = job.words_page["timings"]
    _, _, findings = written.partition("Findings to fix before joining:")
    assert "The end card's lines" in findings and "Scene 1's line “Made to carry”" in findings
    assert findings.count("centered at 486 across") == 2
    assert findings.count("54 left of the frame's middle (540)") == 2
    # A fill that hides the whole filmed clip for its whole time is told as a still.
    assert still_cover.STILL_SCENE.format(scene=1, start=0.0, end=cut_end) in findings
    assert MEASURED_AT_JOIN not in results_of("assemble_ad")[-1]

    def written_before_the_measurement(**changes: Any) -> None:
        job.refresh_from_db()
        assert job.words_page is not None and job.words_page["review"] is not None
        old_review = dict(job.words_page["review"])
        old_review.pop("layout_findings")
        old_review.pop("still_findings")
        job.words_page.pop("layout_told", None)
        job.words_page.pop("still_told", None)
        job.words_page.update(cast(Any, {"review": old_review, **changes}))
        job.save(update_fields=["words_page"])

    # An old page is measured at its next join, even one that reuses the earlier render,
    # and the answer ends by saying so once.
    written_before_the_measurement()
    producer.told("Join the ad again.", join, join)
    first, second = results_of("assemble_ad")[-2:]
    assert "nothing was made again" in first
    assert first.splitlines()[-1].startswith(MEASURED_AT_JOIN), first
    assert "centered at 486 across" in first.splitlines()[-1]
    assert still_cover.STILL_SCENE.format(scene=1, start=0.0, end=cut_end) in first
    assert MEASURED_AT_JOIN not in second

    # An old page drawn again for a moved timeline is measured on the new drawing.
    written_before_the_measurement(timings=[[1, 0.0, 0.5]])
    job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).delete()
    producer.told("Join the ad again.", join)
    redrawn = results_of("assemble_ad")[-1]
    assert redrawn.splitlines()[-1].startswith(MEASURED_AT_JOIN), redrawn
