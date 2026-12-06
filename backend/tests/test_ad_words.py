"""The Producer writes and joins the words page over saved clips."""

from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any

import PIL.Image
import pytest
from django.db import connection
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from gateway.fake import FakeModel
from jobs import assembly, page_text, words_page
from jobs.checks import FactCheckHandoff
from jobs.models import Job, ProducedItem
from jobs.notices import warnings_for_ad

from .conftest import (
    MUG_FRONT,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    handoffs,
    loudness,
    paid_for,
    recorded,
    results_of,
)
from .test_assembly import clip, music
from .test_free_scene_plan import free_from_checked, free_plan, free_scene
from .test_mixed_assembly import _finished_clip
from .test_one_agent_film import product_plan
from .test_scene_step_lines import _line, _step
from .test_write_plan import MIXED_SCENES, plan, write_through_chat

pytestmark = pytest.mark.django_db(transaction=True)


def _stub_join(monkeypatch: pytest.MonkeyPatch, composite: Callable[..., None]) -> None:
    """Observe the words and picture composite, then save its placeholder as the final ad."""

    def finish(raw: Path, into: Path, _notice: Callable[[str], None] | None) -> None:
        raw.replace(into)

    monkeypatch.setattr(assembly, "_ffmpeg", composite)
    monkeypatch.setattr(assembly, "_finish_sound", finish)


def _sent_captions(arguments: tuple[str, ...]) -> str:
    filters = arguments[arguments.index("-filter_complex") + 1]
    _, marker, input_file = filters.partition("subtitles=filename=")
    assert marker
    path, _, _ = input_file.partition(":fontsdir=")
    return Path(path).read_text()


def _direct_plan(**changes: Any) -> dict[str, Any]:
    # The words-page cases use silent product shots, with no speaker snapshot to seed.
    checked = product_plan() | changes
    return checked | {
        "idea": "Show the product in a familiar moment.",
        "key_moment": 1,
        "scenes": [free_from_checked(scene) for scene in checked["scenes"]],
    }


def _ready_ad(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    *,
    ad_plan: dict[str, Any] | None = None,
) -> Job:
    write_through_chat(producer, fake_model, product_page_url, ad_plan or plan())
    job = Job.objects.get()
    source = clip(tmp_path, "saved-scene", seconds=4)
    for scene in job.scenes.order_by("number"):
        _finished_clip(scene, source, 4, last_word=1.8)
    job.scenes.update(overlay="Old on-screen text")
    job.end_card_line = "Old end card"
    job.save(update_fields=["end_card_line"])
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file=file_store.save("words-music.wav", music(tmp_path, seconds=18).read_bytes()),
        seconds=18,
    )
    return job


@pytest.mark.parametrize(
    ("planned", "default", "valid", "invalid"),
    [
        (None, 2.4, (2, 2.5), (1.9, 2.6)),
        (20, 2.4, (2, 2.5), (1.9, 2.6)),
        (21, 3, (2, 4), (1.9, 4.1)),
    ],
)
def test_the_producer_can_choose_end_card_lengths_for_the_planned_ad(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    planned: int | None,
    default: float,
    valid: tuple[float, float],
    invalid: tuple[float, float],
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    job.target_seconds = planned
    job.save(update_fields=["target_seconds"])
    lengths: list[float] = []

    def draw(
        html: str, *, output: Path, seconds: float, cuts: list[assembly.Cut], **options: Any
    ) -> words_page.Drawing[words_page.Draft]:
        lengths.append(seconds - cuts[-1].end)
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {}, ("The end card",)))

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    page = ("write_words_page", {"ad": 1, "html": "<p>The end card</p>"})
    producer.told(
        "Adjust the length of the end card.",
        page,
        *(
            (page[0], page[1] | {"end_card_seconds": length})
            for length in (*valid, *map(str, invalid))
        ),
        "The end card is saved.",
    )

    assert lengths == pytest.approx([default, *valid, *valid])
    answers = results_of("write_words_page")
    assert all(answer.startswith("Stored") for answer in answers)
    assert all("nearest allowed length" not in answer for answer in answers[:3])
    for answer, fitted, asked in zip(answers[3:], valid, invalid, strict=True):
        assert f"The end card is {fitted:g} seconds, the nearest allowed length to {asked:g}" in (
            answer
        )
    job.refresh_from_db()
    assert job.words_page is not None
    assert job.words_page["end_card_seconds"] == valid[-1]


@pytest.mark.parametrize(
    "real_browser", [False, pytest.param(True, marks=pytest.mark.real_words_page)]
)
def test_words_page_findings_are_visible_before_join_and_recorded_only_if_still_present(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
    session_id: str,
    real_browser: bool,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)

    def ffmpeg(*arguments: str) -> None:
        Path(arguments[-1]).write_bytes(b"the finished ad")

    job.product.page_text = "The product listing." + page_text.PRICES_HEADING + "24.00"
    job.product.save(update_fields=["page_text"])
    job.produced.filter(kind=ProducedItem.Kind.TRANSCRIPT, scene__number=2).update(words=[])
    monkeypatch.setattr(assembly, "_ffmpeg", ffmpeg)
    styles = """
    <style>
    @keyframes enter { from { opacity: 0; transform: translateY(20px) } to { opacity: 1 } }
    @keyframes leave { to { opacity: 0 } }
    @keyframes slideAway { from { transform: translateY(0) } to { transform: translateY(-15px) } }
    .entry { animation: enter .3s both }
    .late { animation: leave .25s 1s both; position:relative; z-index:11 }
    .exit { animation: slideAway .25s both; position:relative; z-index:11 }
    .cover { position:fixed; inset:0; background:white; z-index:10; pointer-events:none }
    </style>
    <p class="entry" data-end="cut:1:end">The opening words</p>
    """
    unfinished = (
        styles
        + """
    <div data-start="end-card:start">
      <img src="picture-2.png" width="100" height="100">
      <p>$24.00</p>
      <p class="late">Shop now</p>
      <p class="exit">Limited offer</p>
      <div class="cover"></div>
    </div>
    """
    )
    fixed = (
        styles
        + """
    <p class="entry" data-start="cut:2:start" data-end="cut:2:end">Find your new favourite</p>
    <p class="entry" data-start="cut:3:start" data-end="cut:3:end">Made for the everyday</p>
    <div data-start="end-card:start"
         style="position:absolute;inset:0;background:#42455a;color:white">
      <div style="background:url(picture-2.png) center/contain no-repeat;width:100px;
                  height:100px;box-shadow:0 7px 12px #0008"></div>
      <p class="entry" style="animation-delay:.08s">Shop now</p>
      <p class="entry" style="animation-delay:.16s"><span>From</span> <span>24.00</span></p>
    </div>
    """
    )

    unfinished_review = words_page.Review(
        False, ("Shop now",), (2, 3), ("Shop now", "Limited offer")
    )
    if not real_browser:

        def draw(
            html: str, *, output: Path, **options: Any
        ) -> words_page.Drawing[words_page.Draft]:
            output.write_bytes(b"the words layer")
            review = (
                unfinished_review
                if html == unfinished
                else words_page.Review(True, ("Shop now From 24.00",), (), ())
            )
            return words_page.Drawing(words_page.Draft(output, {}, (), review))

        monkeypatch.setattr(words_page, "draw_words_draft", draw)
        monkeypatch.setattr(
            words_page,
            "inspect_words_page",
            lambda *args, **kwargs: words_page.Drawing(unfinished_review),
        )

    def notices_of_findings() -> list[str]:
        return [
            text for _, text in recorded(api, session_id) if text.startswith("Words page findings")
        ]

    producer.told(
        "Put the words over the video.",
        ("write_words_page", {"ad": 1, "html": unfinished}),
        "The first page is ready.",
    )
    answer = results_of("write_words_page")[-1]
    findings = (
        "end card has no product picture",
        "end card has no price",
        "“Shop now” has no entrance animation",
        "“Limited offer” has no entrance animation",
    )
    assert all(finding in answer for finding in findings)
    assert "has no text over its filmed shot" not in answer
    assert notices_of_findings() == []

    # A layer saved with a prior review format is inspected once for its next join.
    job.refresh_from_db()
    assert job.words_page is not None and "$24.00" not in job.words_page["text"]
    original = job.words_page.copy()
    saved_review = job.words_page["review"]
    assert saved_review is not None
    legacy_review = saved_review.copy()
    legacy_review.pop("card_findings")
    job.words_page["review"] = legacy_review
    job.save(update_fields=["words_page"])

    producer.told("Join the video.", ("assemble_ad", {"ad": 1}), "Here it is.")
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1
    (notice,) = notices_of_findings()
    assert all(finding in notice for finding in findings)
    assert "has no text over its filmed shot" not in notice
    job.refresh_from_db()
    assert job.words_page == original
    assert any(
        warning["kind"] == "words_page_findings" and warning["text"] == notice
        for warning in warnings_for_ad(job)
    )

    producer.told(
        "Use the corrected design.",
        ("write_words_page", {"ad": 1, "html": fixed}),
        ("assemble_ad", {"ad": 1}),
        "Here is the revised video.",
    )
    assert "Findings" not in results_of("write_words_page")[-1]
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 2
    assert notices_of_findings() == [notice]


def test_words_page_refuses_a_source_clip_swap_with_unchanged_cut_times(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path, ad_plan=_direct_plan())

    def draw(html: str, *, output: Path, **options: Any) -> words_page.Drawing[words_page.Draft]:
        clip = job.produced.get(kind=ProducedItem.Kind.CLIP, scene__number=1)
        job.produced.create(
            kind=clip.kind,
            scene=clip.scene,
            step=clip.step,
            file=clip.file,
            sent=clip.sent,
            seconds=clip.seconds,
            version=clip.version + 1,
        )
        output.write_bytes(b"the outdated words layer")
        return words_page.Drawing(words_page.Draft(output, {}, ()))

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    producer.told("Save these words.", ("write_words_page", {"html": "<p>New text</p>"}))
    assert "ad changed while the words page was drawing" in results_of("write_words_page")[-1]
    job.refresh_from_db()
    assert job.words_page is None


@pytest.mark.parametrize(
    ("plan_price", "card_text", "warn"),
    [
        ("", "Shop now", False),
        ("$24.00", "Free shipping over $50", True),
        ("$24.00", "Free shipping on orders over $24.00", True),
        ("$24.00", "Free shipping on orders over $24.00. Now $24.00", False),
    ],
)
def test_shipping_offers_do_not_count_as_the_product_price(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    plan_price: str,
    card_text: str,
    warn: bool,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    job.product.page_text = "Free shipping on orders over $50."
    job.product.save(update_fields=["page_text"])
    job.end_card_price = plan_price
    job.save(update_fields=["end_card_price"])

    def draft(html: str, *, output: Path, **_: Any) -> words_page.Drawing[words_page.Draft]:
        output.write_bytes(b"the words layer")
        review = words_page.Review(True, (card_text,), (), ())
        return words_page.Drawing(words_page.Draft(output, {}, (card_text,), review))

    monkeypatch.setattr(words_page, "draw_words_draft", draft)
    producer.told(
        "Check the price on the end card.",
        ("write_words_page", {"ad": 1, "html": f"<p>{card_text}</p>"}),
        "The page is ready.",
    )

    assert ("end card has no price" in results_of("write_words_page")[-1]) is warn


def test_the_words_page_reports_timed_text_and_planned_words_it_leaves_out(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _ready_ad(
        producer,
        fake_model,
        product_page_url,
        tmp_path,
        ad_plan=free_plan(
            free_scene() | {"words_on_screen": "For early mornings."},
            free_scene(),
            free_scene() | {"words_on_screen": "Make the moment yours."},
        ),
    )

    def draw(_html: str, *, output: Path, **_options: Any) -> words_page.Drawing[words_page.Draft]:
        output.write_bytes(b"the transparent words-video layer")
        return words_page.Drawing(words_page.Draft(output, {}, ()))

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    page = (
        '<p data-end="cut:1:end">FOR EARLY, <em>MORNINGS</em>!</p>'
        '<p data-start="cut:2:start" data-end="cut:2:end">Two<br>lines</p>'
        '<p hidden data-start="cut:3:start">Make the moment yours.</p>'
        '<p data-start="end-card:start">Find your mug</p>'
    )
    producer.told(
        "Save the first words page.",
        ("write_words_page", {"html": page, "end_card_seconds": 2.5}),
        "The page is ready.",
    )
    job.refresh_from_db()
    assert job.words_page is not None and job.words_page["html"] == page
    first_end = job.words_page["timings"][0][2]
    card_start = job.words_page["timings"][-1][2]
    answer = results_of("write_words_page")[-1]
    headed = answer.index("On-screen words by scene:")
    assert answer.index("End card starts at") < headed
    assert f"plays from 0 to {first_end:g} seconds, over scene 1." in answer
    assert '"Two lines" plays from' in answer
    assert '"Make the moment yours." plays from' not in answer
    assert (
        f'"Find your mug" plays from {card_start:g} to {card_start + 2.5:g} seconds, '
        "over the end card." in answer
    )
    missing = 'Scene 3 planned "Make the moment yours."; the page does not show it.'
    assert answer.index(missing) > headed
    assert 'Scene 1 planned "' not in answer

    updated = (
        page + '<p data-start="cut:2:start" data-end="cut:2:end">'
        "MAKE the moment, y<strong>ours</strong>!</p>"
    )
    producer.told(
        "Add the words to the middle shot.",
        ("write_words_page", {"html": updated, "end_card_seconds": 2.5}),
        "The revised page is ready.",
    )
    job.refresh_from_db()
    assert job.words_page is not None and job.words_page["html"] == updated
    assert "the page does not show it" not in results_of("write_words_page")[-1]
    assert "over scene 2." in results_of("write_words_page")[-1]


def test_the_producer_stores_words_and_joins_them_above_saved_clips(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    drawn: list[tuple[str, Any]] = []
    commands: list[tuple[str, ...]] = []
    captions: list[str] = []

    def draw(html: str, *, output: Path, **options: Any) -> Any:
        drawn.append((html, options))
        output.write_bytes(b"the transparent words-video layer")
        return words_page.Drawing(words_page.Draft(output, {0.0: MUG_FRONT}, ("A new line",)))

    def ffmpeg(*arguments: str) -> None:
        commands.append(arguments)
        target = Path(arguments[-1])
        captions.append(_sent_captions(arguments))
        target.write_bytes(b"the ad")

    monkeypatch.setattr(words_page, "draw_words_draft", draw, raising=False)
    _stub_join(monkeypatch, ffmpeg)
    paid = paid_for()
    html = "<strong>A new line</strong>"
    producer.told(
        "Put the new line on the video and show it to me.",
        ("write_words_page", {"ad": 1, "html": html, "end_card_seconds": 2.5}),
        ("assemble_ad", {"ad": 1}),
        "Here's the new video.",
    )

    answer = results_of("write_words_page")[-1]
    assert answer.startswith("Stored the words page")
    assert "End card starts at 8.1" in answer
    assert "The ad is 10.6 seconds long" in answer
    assert ToolCall.objects.get(tool="write_words_page").pictures
    [(given, options)] = drawn
    assert given == html and options["seconds"] == 10.6
    [args] = commands
    assert any("overlay=" in arg and "subtitles=" in arg for arg in args)
    assert not any(arg.endswith("end-card.png") for arg in args)
    assert "Old on-screen text" not in captions[0]
    assert "Old end card" not in captions[0]
    assert "Dialogue:" in captions[0]
    made = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert made.seconds == 10.6
    assert made.end_card is not None
    assert made.end_card["end"] - made.end_card["start"] == pytest.approx(2.5)
    assert paid_for() == paid


@pytest.mark.parametrize("photo", ["readable", "unselected", "unreadable"])
@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_direct_words_page_shows_its_saved_idea_look_and_product_photo_colours(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
    photo: str,
) -> None:
    look = "Soft side light and unhurried movement."
    chosen_plan = _direct_plan(look=look, product_photos=[2])
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path, ad_plan=chosen_plan)
    assert job.product_photos == [2]
    website_colour = "#164524"
    job.product.brand_colours = [website_colour]
    job.product.save(update_fields=["brand_colours"])

    # The studio background covers most of the chosen photo. A different library photo
    # has its own strong colour, but the ad chose picture 2.
    actual = PIL.Image.new("RGB", (120, 120), "#faf9f8")
    actual.paste("#3463a2", (20, 40, 64, 84))
    actual.paste("#9f542b", (64, 40, 100, 84))
    saved = BytesIO()
    actual.save(saved, format="PNG")
    other = BytesIO()
    PIL.Image.new("RGB", (120, 120), "#fc00b0").save(other, format="PNG")
    job.product.library.filter(number=1).update(file=file_store.save("other.png", other.getvalue()))
    if photo == "unselected":
        job.product_photos = []
        job.save(update_fields=["product_photos"])
    else:
        picture = saved.getvalue() if photo == "readable" else b"an unreadable saved photo"
        job.product.library.filter(number=2).update(file=file_store.save("selected.png", picture))

    def draw(html: str, *, output: Path, **options: Any) -> words_page.Drawing[words_page.Draft]:
        assert options["brand_colours"] == [website_colour]
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {}, ("Make room for the moment",)))

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    paid = paid_for()
    producer.told(
        "Write the words for this ad.",
        ("write_words_page", {"ad": 1, "html": "<p>Make room for the moment</p>"}),
        "The page is ready.",
    )

    answer = results_of("write_words_page")[-1]
    assert answer.startswith("Stored the words page")
    assert any(chosen_plan["idea"] in line and look in line for line in answer.splitlines())
    assert "Shop website colours: --brand-1: #164524" in answer
    assert "#fc00b0" not in answer.lower()
    assert paid_for() == paid
    if photo == "readable":
        assert answer.index("Product photo colours:") < answer.index("Shop website colours:")
        assert "#3463a2" in answer.lower() and "#9f542b" in answer.lower()
        assert "#faf9f8" not in answer.lower() and "#ffffff" not in answer.lower()
        assert not [
            text for _, text in recorded(api, producer.session_id) if "photo colours" in text
        ]
    else:
        assert "No colours could be read from the product photos" in answer
        [notice] = [
            text for _, text in recorded(api, producer.session_id) if "photo colours" in text
        ]
        job.refresh_from_db()
        assert notice in [
            warning["text"]
            for warning in warnings_for_ad(job)
            if warning["kind"] == "words_page_product_colours_unavailable"
        ]


@pytest.mark.usefixtures("producer_starts_page_read")
@pytest.mark.real_words_page
def test_the_direct_words_page_prefers_the_product_photo_visible_on_its_end_card(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ad_plan = _direct_plan(product_photos=[1])
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path, ad_plan=ad_plan)
    for number, colour in ((1, "#bc3471"), (2, "#2256a0")):
        stored = BytesIO()
        PIL.Image.new("RGB", (100, 100), colour).save(stored, format="PNG")
        key = file_store.save(f"option-{number}.png", stored.getvalue())
        job.product.library.filter(number=number).update(file=key)

    def draw(html: str, *, output: Path, **options: Any) -> words_page.Drawing[words_page.Draft]:
        # Use the real visible-content inspection without writing a whole movie for this test.
        inspected = words_page.inspect_words_page(
            html, cuts=options["cuts"], seconds=options["seconds"], files=options["files"]
        )
        assert inspected.value is not None, inspected.problems
        assert inspected.value.product_picture
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {}, (), inspected.value))

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    html = """
    <img style="display:none" src="picture-1.png">
    <div data-start="end-card:start"
         style="width:120px;height:120px;background-image:url(picture-2.png)"></div>
    """
    producer.told(
        "Use the other product photo on the end card.",
        ("write_words_page", {"ad": 1, "html": html}),
        "Here is the page.",
    )

    answer = results_of("write_words_page")[-1]
    assert "Product photo colours: #2256a0" in answer
    assert "#bc3471" not in answer


@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_direct_producer_joins_three_silent_shots_with_words_on_only_one(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
) -> None:
    shot = {
        **MIXED_SCENES[1],
        "line": None,
        "sound": "music",
        "seconds": 5,
    }
    ad_plan = _direct_plan(
        person=None,
        voice=None,
        scenes=[
            {**shot, "shows": f"View {number} of the product in the afternoon light."}
            for number in range(1, 4)
        ],
    )
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path, ad_plan=ad_plan)
    line = "Make time for the everyday"

    def draw(html: str, *, output: Path, **options: Any) -> words_page.Drawing[words_page.Draft]:
        assert [cut.scene for cut in options["cuts"]] == [1, 2, 3]
        review = words_page.Review(True, ("$24.00",), (2, 3), ())
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {}, (line,), review))

    def join(*arguments: str) -> None:
        Path(arguments[-1]).write_bytes(b"the joined ad")

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    _stub_join(monkeypatch, join)
    paid = paid_for()
    html = (
        f'<p data-end="cut:1:end">{line}</p><img data-start="end-card:start" src="picture-2.png">'
    )
    producer.told(
        "Make the ad with just the first line.",
        ("write_words_page", {"ad": 1, "html": html}),
        ("assemble_ad", {"ad": 1}),
        "Here is the ad.",
    )

    assert "has no text over its filmed shot" not in results_of("write_words_page")[-1]
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad")
    assert job.produced.filter(kind=ProducedItem.Kind.CLIP).count() == 3
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1
    assert not any(
        "has no text over its filmed shot" in text for _, text in recorded(api, producer.session_id)
    )
    assert paid_for() == paid


def test_a_missing_picture_still_refuses_a_page_with_other_fixable_slips(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    producer.told(
        "Put these words on the ad.",
        (
            "write_words_page",
            {
                "ad": 1,
                "html": '<script>alert(1)</script><img src="picture-999.png">'
                '<div data-start="100">Too late</div>',
            },
        ),
        "The page has problems.",
    )

    answer = results_of("write_words_page")[-1]
    assert answer.startswith("Refused: ")
    assert "contains a script" not in answer
    assert '"picture-999.png"' in answer
    assert "start and end must be in order" not in answer
    job.refresh_from_db()
    assert job.words_page is None
    assert not ToolCall.objects.get(tool="write_words_page").pictures


def test_moved_cuts_and_new_words_need_new_joins_without_more_filming(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    assert job.session_id is not None
    session_id = str(job.session_id)
    drawn: list[tuple[str, Any]] = []
    step_lines: list[dict[str, str] | None] = []

    def draft(html: str, *, output: Path, **options: Any) -> words_page.Drawing[words_page.Draft]:
        assert not connection.in_atomic_block
        step_lines.append(_line(api, session_id))
        drawn.append((html, options))
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {0.0: MUG_FRONT}, ("A line",)))

    def ffmpeg(*arguments: str) -> None:
        step_lines.append(_line(api, session_id))
        Path(arguments[-1]).write_bytes(b"the edited ad")

    monkeypatch.setattr(words_page, "draw_words_draft", draft)
    _stub_join(monkeypatch, ffmpeg)
    paid = paid_for()
    first = '<p data-start="cut:2:start">A line</p>'
    next_page = '<p data-start="cut:2:start">New line</p>'
    producer.told(
        "Show me a first edit, then move the cut and change the words.",
        ("write_words_page", {"ad": 1, "html": first}),
        ("assemble_ad", {"ad": 1}),
        ("set_cut_windows", {"ad": 1, "windows": [{"scene": 1, "start": 0, "length": 1.6}]}),
        ("assemble_ad", {"ad": 1}),
        ("write_words_page", {"ad": 1, "html": next_page}),
        ("set_cut_windows", {"ad": 1}),
        ("assemble_ad", {"ad": 1}),
        ("assemble_ad", {"ad": 1}),
        "Here are the edits.",
    )

    assert "timeline moved" in results_of("set_cut_windows")[0]
    assert "timeline moved" in results_of("write_words_page")[-1]
    assert "needs a new join" in results_of("set_cut_windows")[-1]
    assert "already assembled" in results_of("assemble_ad")[-1]
    assert [html for html, _ in drawn] == [first, first, next_page]
    assert drawn[0][1]["cuts"][1].start != drawn[1][1]["cuts"][1].start
    assert drawn[1][1]["cuts"][1].start == drawn[2][1]["cuts"][1].start
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 3
    assert step_lines == [_step("Drawing the words"), _step("Joining the ad")] * 3
    assert _line(api, session_id) is None
    assert paid_for() == paid


@pytest.mark.real_words_page
@pytest.mark.real_ffmpeg
def test_real_browser_and_join_change_words_within_and_across_cuts(tmp_path: Path) -> None:
    from .conftest import _rgb, loudness, picture_at

    red = clip(tmp_path, "first", seconds=1.6)
    blue = clip(tmp_path, "second", seconds=0.7, colour="blue")
    cuts = assembly.planned_cuts(
        [(1, 1, 1.6, "Old overlay"), (2, 2, 0.7, "")],
        last_words=[None, None],
        sounded=[True, False],
    )
    html = """
    <style>
    p, div { position:absolute; margin:0 }
    p { top:300px;left:200px;font:bold 70px Inter;color:white }
    .panel { top:620px;left:100px;width:200px;height:130px;background:lime }
    .card { inset:0;background:yellow }
    </style>
    <p data-end=".48">First</p>
    <p data-start=".48" data-end=".96">Second larger</p>
    <p data-start=".96" data-end="cut:1:end">Third</p>
    <div class="panel" data-start=".65" data-end="cut:2:end"></div>
    <div class="card" data-start="end-card:start">End card</div>
    <p style="visibility:hidden">$600.00 unseen</p>
    """
    end = 3.3
    drawn = words_page.draw_words_draft(
        html,
        seconds=end,
        cuts=cuts,
        output=tmp_path / "words.mov",
        files={},
    )
    assert drawn.value is not None, drawn.problems
    assert set(drawn.value.text) == {"First", "Second larger", "Third", "End card"}
    assert len(drawn.value.frames) == 4
    joined = tmp_path / "finished.mp4"
    assert assembly.join(
        list(zip((red, blue), cuts, strict=True)),
        joined,
        music=music(tmp_path, seconds=1.2),
        drawn=[],
        words_layer=assembly.WordsLayer(drawn.value.path, end),
    ) == pytest.approx(1.2, abs=0.05)
    data = joined.read_bytes()
    first, second, third, over_second, card = (
        picture_at(data, s) for s in (0.2, 0.7, 1.2, 1.9, 2.9)
    )

    def white_words(frame: PIL.Image.Image) -> int:
        return sum(
            isinstance(pixel, tuple) and min(pixel) > 180
            for pixel in frame.crop((180, 290, 850, 390)).convert("RGB").get_flattened_data()
        )

    assert 0 < white_words(first) < white_words(second) > white_words(third) > 0
    assert white_words(over_second) == 0
    assert _rgb(first, 120, 660)[1] < 25
    assert all(_rgb(frame, 120, 660)[1] > 230 for frame in (second, third, over_second))
    assert _rgb(over_second, 400, 660)[2] > 200
    assert min(_rgb(card, 400, 660)[:2]) > 230
    assert loudness(data, "music", between=(2.7, 2.95)) > -45


@pytest.mark.real_words_page
def test_the_words_page_uses_named_assets_and_reports_its_facts(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from .test_producer_checks import failing

    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    logo = file_store.save("shop-logo.png", MUG_FRONT)
    job.product.shop_logo = logo
    job.product.brand_colours = ["#64C480"]
    job.product.save(update_fields=["shop_logo", "brand_colours"])
    original_draw = words_page.draw_words_draft

    def short_draw(
        html: str, *, output: Path, **options: Any
    ) -> words_page.Drawing[words_page.Draft]:
        # The same page paints throughout. Keep this fact and asset test's local layer short.
        return original_draw(html, **(options | {"output": output, "seconds": 0.3}))

    monkeypatch.setattr(words_page, "draw_words_draft", short_draw)
    html = """
    <div style="background:var(--brand-1);width:100px;height:100px">$900.00</div>
    <img src="picture-1.png" width="100" alt="Text in an image is not a claim">
    <img src="shop-logo.png" width="100">
    <p hidden>$200.00</p>
    """
    fake_model.respond("fact_check", failing(0, "The page says $900.00."))
    producer.told(
        "Check this new price on the ad.",
        ("write_words_page", {"ad": 1, "html": html}),
        ("run_planning_checks", {"ad": 1, "words_page": True}),
        "The shop page says $24.00.",
    )

    written = ToolCall.objects.get(tool="write_words_page")
    assert all(asset in written.result for asset in ("picture-1.png", "shop-logo.png", "#64C480"))
    with PIL.Image.open(BytesIO(file_store.read(written.pictures[0]["key"]))) as frame:
        assert frame.convert("RGB").getpixel((90, 90)) == (100, 196, 128)
    checked = [ask for ask in fake_model.asked if ask.purpose == "fact_check"][-1]
    assert isinstance(checked.handoff, FactCheckHandoff)
    assert checked.handoff.lines[0].overlay == "$900.00"
    assert not checked.images
    assert "$24.00" in results_of("run_planning_checks")[-1]
    job.refresh_from_db()
    assert job.words_page is not None
    assert job.words_page["html"] == html
    assert job.words_page["text"] == ["$900.00"]


def test_each_ad_has_its_own_words_page_and_legacy_join(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jobs import notices
    from jobs.models import Scene

    first = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    second = Job.objects.create(
        session=first.session, product=first.product, number=2, target_seconds=30
    )
    source = clip(tmp_path, "other-scene", seconds=4)
    shot = Scene.objects.create(
        job=second, number=1, line="It holds 350 ml.", overlay="Legacy overlay", on_screen="talking"
    )
    _finished_clip(shot, source, 4, last_word=1.8)
    second.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file=first.produced.get(kind=ProducedItem.Kind.MUSIC).file,
        seconds=18,
    )
    commands: list[tuple[str, ...]] = []
    captions: list[str] = []
    step_lines: list[dict[str, str] | None] = []

    def draft(html: str, *, output: Path, **_: Any) -> words_page.Drawing[words_page.Draft]:
        step_lines.append(_line(api, session_id))
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {0.0: MUG_FRONT}, (html,)))

    def ffmpeg(*arguments: str) -> None:
        step_lines.append(_line(api, session_id))
        commands.append(arguments)
        target = Path(arguments[-1])
        captions.append(_sent_captions(arguments))
        target.write_bytes(b"the finished ad")

    monkeypatch.setattr(words_page, "draw_words_draft", draft)
    _stub_join(monkeypatch, ffmpeg)
    producer.told(
        "Give these ads different words. Show me ad two as it stands, too.",
        ("write_words_page", {"ad": 1, "html": "<p>Ad one</p>"}),
        ("assemble_ad", {"ad": 2}),
        ("write_words_page", {"ad": 2, "html": "<p>Ad two</p>", "end_card_seconds": 4}),
        "The ads have separate words.",
    )

    first.refresh_from_db()
    second.refresh_from_db()
    assert first.words_page is not None and second.words_page is not None
    assert first.words_page["html"] == "<p>Ad one</p>"
    assert second.words_page["html"] == "<p>Ad two</p>"
    assert first.words_page["end_card_seconds"] == 2.4
    assert second.words_page["end_card_seconds"] == 4
    assert second.words_page["layer"] != first.words_page["layer"]
    snapshot = handoffs("produce")[-1]["snapshot"]
    one, _, two = snapshot.partition("\n\nAd 2\n")
    assert "Words on screen: saved. Joined ad: none." in one
    assert "Words on screen: saved. Joined ad: version 1." in two
    joined = second.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert joined.end_card is not None and "words_page" not in joined.end_card
    [legacy] = commands
    assert any(arg.endswith("end-card.png") for arg in legacy)
    assert all("overlay=" not in arg for arg in legacy)
    assert "Legacy overlay" in captions[0]
    assert step_lines == [
        _step("Drawing the words", "Ad 1"),
        _step("Joining ad 2"),
        _step("Drawing the words", "Ad 2"),
    ]
    assert _line(api, session_id) is None
    assert any(
        warning["kind"] == notices.WORDS_PAGE_MISSING.name for warning in warnings_for_ad(second)
    )
    assert all(
        warning["kind"] != notices.WORDS_PAGE_MISSING.name for warning in warnings_for_ad(first)
    )


def test_a_short_track_repeats_through_the_words_page_end_card(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    api: APIClient,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    track = fake_model.compose(model="fake", prompt="Quiet strings", seconds=3)
    saved = job.produced.get(kind=ProducedItem.Kind.MUSIC)
    saved.file = file_store.save("short-track.wav", track)
    saved.seconds = 3
    saved.save(update_fields=["file", "seconds"])
    producer.told(
        "Keep these words on the end card.",
        ("write_words_page", {"html": "<p>See the mug</p>"}),
    )
    assert results_of("write_words_page")[-1].startswith("Stored the words page")
    producer.told("Join the ad.", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here is the ad.")

    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert ad.made_from_id == saved.pk
    assert ad.end_card is not None and ad.end_card["words_page"]
    card = float(ad.end_card["start"])
    assert card > 3
    rendered = file_store.read(ad.file)
    assert loudness(rendered, "music", between=(card - 0.4, card - 0.1)) > -40
    assert recorded(api, producer.session_id, kind="music_repeated_for_ad")


def test_words_page_geometry_instructions_use_the_frame_constants() -> None:
    from agents.producer_words import WORDS_PAGE_RULES

    assert f"{assembly.FRAME_WIDTH} by {assembly.FRAME_HEIGHT}" in WORDS_PAGE_RULES
    assert f"{assembly.FRAME_RATE} frames per second" in WORDS_PAGE_RULES
    assert words_page.SAFE_TOP == 285
    assert str(words_page.SAFE_TOP) in WORDS_PAGE_RULES
    assert assembly.SAFE_TOP == 220
    assert f"bottom {assembly.FRAME_HEIGHT - assembly.SAFE_BOTTOM}" in WORDS_PAGE_RULES
    assert assembly.SAFE_RIGHT == assembly.FRAME_WIDTH // 10
    assert f"right {assembly.SAFE_RIGHT} pixels" in WORDS_PAGE_RULES
    assert "cut:2:end-0.2" in WORDS_PAGE_RULES


def test_fact_check_redraws_a_moved_page_before_join_and_reuses_it(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from .test_producer_checks import failing

    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    renders: list[tuple[float, bool]] = []

    def draft(
        html: str, *, output: Path, sample_frames: bool = True, **options: Any
    ) -> words_page.Drawing[words_page.Draft]:
        assert not connection.in_atomic_block
        second_cut = options["cuts"][1].start
        renders.append((second_cut, sample_frames))
        output.write_bytes(b"the current words layer")
        texts = ("$900.00",) if second_cut < 2.0 else ()
        frames = {0.0: MUG_FRONT} if sample_frames else {}
        return words_page.Drawing(words_page.Draft(output, frames, texts))

    def ffmpeg(*arguments: str) -> None:
        Path(arguments[-1]).write_bytes(b"the finished ad")

    monkeypatch.setattr(words_page, "draw_words_draft", draft)
    monkeypatch.setattr(assembly, "_ffmpeg", ffmpeg)
    html = '<div data-end="2.0"><span data-start="cut:2:start">$900.00</span></div>'
    fake_model.respond("fact_check", failing(0, "The ad shows $900.00."))
    producer.told(
        "Move the cut and check the page which plays there now.",
        ("write_words_page", {"ad": 1, "html": html, "end_card_seconds": 2.5}),
        ("run_planning_checks", {"ad": 1, "words_page": True}),
        ("set_cut_windows", {"ad": 1, "windows": [{"scene": 1, "start": 0, "length": 1.6}]}),
        ("run_planning_checks", {"ad": 1, "words_page": True}),
        ("run_planning_checks", {"ad": 1, "words_page": True}),
        ("assemble_ad", {"ad": 1}),
        ("run_planning_checks", {"ad": 1, "words_page": True}),
        "The new timing shows that price.",
    )

    first, checked, checked_again, joined = results_of("run_planning_checks")[-4:]
    assert "no readable text" in first
    assert "$24.00" in checked and checked_again == joined == checked
    assert len([ask for ask in fake_model.asked if ask.purpose == "fact_check"]) == 1
    [(old_cut, drafted), (new_cut, redrawn)] = renders
    assert old_cut > 2.0 > new_cut and drafted and not redrawn
    job.refresh_from_db()
    assert job.words_page is not None
    assert job.words_page["html"] == html and job.words_page["text"] == []
    assert job.words_page["redrawn"]["text"] == ["$900.00"]
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()

    original = job.scenes.get(number=1).line
    fake_model.respond(
        "fact_check", failing(1, "The hook has an unsupported claim.", passing=(2, 3))
    )
    producer.told(
        "Check the spoken script too.",
        ("run_planning_checks", {"ad": 1}),
        "The check found a claim the shop page does not back.",
    )
    checked_scene = [ask for ask in fake_model.asked if ask.purpose == "fact_check"][-1]
    assert isinstance(checked_scene.handoff, FactCheckHandoff)
    assert checked_scene.handoff.lines[0].line == original
    assert all(
        line.overlay is None and line.end_card_line is None and line.end_card_price is None
        for line in checked_scene.handoff.lines
    )
    assert "Scene 1: The hook has an unsupported claim." in results_of("run_planning_checks")[-1]
    assert "Planned length with the end card: 17 seconds." in results_of("run_planning_checks")[-1]
    assert job.scenes.get(number=1).line == original
    assert "rewrite_line" not in paid_for()


def test_drawing_failures_and_recovered_media_are_reported_to_developers(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.core.files.storage import default_storage

    from jobs import notices

    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    renders: list[bool] = []

    def draft(
        html: str, *, output: Path, sample_frames: bool = True, **options: Any
    ) -> words_page.Drawing[words_page.Draft]:
        renders.append(sample_frames)
        if len(renders) == 1:
            return words_page.Drawing(None, ("Chromium stopped.",), technical_failure=True)
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {}, ("A line",)))

    def ffmpeg(*arguments: str) -> None:
        Path(arguments[-1]).write_bytes(b"the finished ad")

    monkeypatch.setattr(words_page, "draw_words_draft", draft)
    monkeypatch.setattr(assembly, "_ffmpeg", ffmpeg)
    html = "<p>A line</p>"
    producer.told(
        "Put that line in the edit, and try again if the drawing fails.",
        ("write_words_page", {"ad": 1, "html": html}),
        ("write_words_page", {"ad": 1, "html": html}),
        "The line is ready to join.",
    )
    assert results_of("write_words_page")[0].startswith("Failed: Chromium stopped.")
    job.refresh_from_db()
    assert job.words_page is not None
    default_storage.delete(job.words_page["layer"])
    producer.told(
        "Show me this edit.",
        ("assemble_ad", {"ad": 1}),
        ("assemble_ad", {"ad": 1}),
        "Here's the edit.",
    )
    job.refresh_from_db()
    assert job.words_page is not None
    assert renders == [True, True, False]
    assert file_store.exists(job.words_page["redrawn"]["layer"])
    kinds = [warning["kind"] for warning in warnings_for_ad(job)]
    assert kinds.count(notices.WORDS_PAGE_DRAW_FAILED.name) == 1
    assert kinds.count(notices.WORDS_PAGE_LAYER_MISSING.name) == 1
