"""The Producer sees the verdict on a picture used for the words page or a scene start."""

from pathlib import Path
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents import one_agent_scenes
from agents.models import ToolCall
from agents.on_screen_gate import note_failed_start
from agents.producer_words import CUSTOMER_PHOTO_LEFT_OUT, WORDS_PAGE_RULES, WriteWordsPage
from agents.shop_photo_detail import owner_asked_for_shot
from chat.models import Message, Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import ModelRequestFailed, RefusedForMoney
from jobs import (
    ad_words,
    end_card_example,
    library,
    library_items,
    on_screen_check,
    photo_polish,
    product_look,
    words_page,
)
from jobs.models import Job, LibraryItem, ProducedItem, Scene
from jobs.notices import (
    ON_SCREEN_CHECK_FAILED,
    ON_SCREEN_FAILED_SHOWN,
    ON_SCREEN_FAILED_STARTS_SHOT,
    POLISH_TOO_FEW_PIXELS_REFUSED,
)
from jobs.work import end_card_photo

from .conftest import ScriptedProducer, picture, recorded, results_of
from .test_ad_words import _ready_ad, _stub_join
from .test_assembly import music
from .test_draw_product_shots import customer_photo, six_scenes  # noqa: F401
from .test_one_agent_scene_media import write_shop_photo_plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("background_on_screen_checks"),
]

BUYER_REASON = "A buyer's dim phone snapshot with the chin cut off."


def _buyer_photo(job: Job, *, option: str = "") -> library.LibraryEntry:
    """A customer's review photo, kept off the page as the shop's photos are."""
    file = file_store.save("review.jpg", picture(600, 600, (120, 100, 90)))
    position = job.product.photos.count() + 1
    job.product.photos.create(position=position, file=file, option=option)
    label = library.PictureLabel(
        kind="side",
        side="front",
        alone="no",
        colour="green",
        label="A customer wears the product at home.",
        option=option,
    )
    return library.add_to_library(job, file, label, library.PagePhoto(photo=position))


def _answered(job: Job, number: int, on_screen: str, reason: str = "") -> None:
    job.product.library.filter(number=number).update(on_screen=on_screen, on_screen_note=reason)


def _name(job: Job, number: int) -> str:
    [name] = [
        name
        for name, file in ad_words.assets_for(job).pictures.items()
        if name.startswith(f"picture-{number}.")
        and file == job.product.library.get(number=number).file
    ]
    return name


def _drawn(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    drawn: list[str] = []

    def draw_page(html: str, *, output: Path, **_: Any) -> Any:
        drawn.append(html)
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {}, ("Shop now",)))

    monkeypatch.setattr(words_page, "draw_words_draft", draw_page)

    def join(*arguments: str) -> None:
        Path(arguments[-1]).write_bytes(b"the ad")

    _stub_join(monkeypatch, join)
    return drawn


def _card(name: str) -> tuple[str, dict[str, Any]]:
    return "write_words_page", {
        "end_card_line": "Made to last.",
        "ad": 1,
        "html": f'<p>Shop now</p><img src="{name}">',
    }


@pytest.mark.usefixtures("six_scenes")
def test_the_words_tool_omits_customer_assets_in_html_and_css(
    api: APIClient, session_id: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    job = Job.objects.get()
    photo = customer_photo(job)
    job.scenes.update(kind=Scene.Kind.TEXT, status=Scene.Status.FINISHED)
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file=file_store.save("customer-words.wav", music(tmp_path, seconds=4).read_bytes()),
        seconds=4,
    )
    job.scenes.filter(number=1).update(photo_this_way=str(photo.number))
    job.product_photos = [photo.number]
    job.save(update_fields=["product_photos"])
    name = f"picture-{photo.number}.png"
    other = _name(job, 1)
    for number in (1, 2):
        _answered(job, number, "yes", "A clean shop photo.")
    assert f"{name} ({library.CUSTOMER_PHOTO_ON_SCREEN_NOTE})" in ad_words.screen_pictures(
        job.product
    )
    end = end_card_photo(job, say=False)
    assert end is not None and end.file != photo.file
    assert ad_words.product_photo_colours(job, card_pictures=[photo.file]) == []

    def draw(html: str, *, output: Path, **options: Any) -> words_page.Drawing[words_page.Draft]:
        assert name not in html and name not in options["files"]
        assert other in html and other in options["files"]
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {}, ("Shop now",)))

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    html = (
        f'<style>@import "{name}"; p {{ background-image: url("/{name}"); }}</style>'
        f'<p>Shop now</p><img src="{name}" srcset="{name} 1x, {other} 2x">'
    )
    tool = WriteWordsPage(html=html, end_card_line="Made to last.")
    call = ToolCall.objects.create(
        session_id=session_id,
        job=job,
        agent="producer",
        tool=tool.name,
        call_id="customer-words",
        arguments={"html": html},
    )

    result = tool.run(call)

    assert CUSTOMER_PHOTO_LEFT_OUT.format(photo=photo.number) in result.text
    assert recorded(api, session_id, kind="customer_photo_left_off_page")
    job.refresh_from_db()
    assert job.words_page is not None and name not in job.words_page["html"]
    assert not ModelCall.objects.filter(
        purpose="check_on_screen", images__contains=[{"key": photo.file}]
    ).exists()


def test_a_failing_picture_is_drawn_and_reported_before_a_passing_one_joins(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    buyer = _buyer_photo(job)
    for item in job.product.library.exclude(number=buyer.number):
        _answered(job, item.number, "yes", "A clean shop photo.")
    _answered(job, buyer.number, "no", BUYER_REASON)
    drawn = _drawn(monkeypatch)
    failing, passing = _name(job, buyer.number), _name(job, 1)

    producer.told(
        "Make the end card and show me the finished ad.",
        _card(failing),
        _card(passing),
        ("assemble_ad", {"ad": 1}),
        "Here's the ad.",
    )

    warned, stored = results_of("write_words_page")
    assert warned.startswith("Stored the words page")
    assert (
        f"Drawn, though these pictures failed the on-screen check: {failing}: {BUYER_REASON}"
        in warned
    )
    assert stored.startswith("Stored the words page")
    assert len(drawn) == 2 and failing in drawn[0] and passing in drawn[1]
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()
    assert not recorded(api, producer.session_id, kind=ON_SCREEN_FAILED_STARTS_SHOT.name)
    ((_, text),) = recorded(api, producer.session_id, kind=ON_SCREEN_FAILED_SHOWN.name)
    assert text.startswith("write_words_page: Drawn") and failing in text


def test_when_every_photo_fails_the_producer_may_show_one_or_make_a_clean_picture(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    for item in job.product.library.all():
        _answered(job, item.number, "no", "Covered by text.")
    _drawn(monkeypatch)
    producer.told("Make the end card.", _card(_name(job, 1)), "The page is drawn.")
    answer = results_of("write_words_page")[-1]
    assert answer.startswith("Stored the words page")
    assert f"{_name(job, 1)}: Covered by text." in answer

    label = library.PictureLabel(
        kind="side", side="front", alone="yes", colour="green", label="The product, made clean."
    )
    made = library.add_to_library(
        job,
        file_store.save("made.png", picture(1080, 1080, (90, 140, 100))),
        label,
        library.Made(references=[1]),
    )
    producer.told("Show it.", _card(_name(job, made.number)), "The end card is saved.")

    stored = results_of("write_words_page")[-1]
    # The made picture was checked in the background when it entered the library.
    assert LibraryItem.objects.get(product=job.product, number=made.number).on_screen == "yes"
    assert stored.startswith("Stored the words page")


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_failing_shop_photo_can_start_a_scene_without_an_owner_override(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    write_shop_photo_plan(producer, fake_model, product_page_url, item=2)
    job = Job.objects.get()
    _answered(job, 2, "no", BUYER_REASON)
    fake_model.respond(
        product_look.BOX_PURPOSE,
        {
            "box": {"left": 0.05, "top": 0.05, "right": 0.95, "bottom": 0.95},
        },
    )
    fake_model.respond(photo_polish.SIDE_PURPOSE, {"numbers": [1]})
    fake_model.draws(photo_polish.PURPOSE, lambda _pictures: picture(1080, 1920, (190, 140, 110)))

    producer.told(
        "Start the scene from the photo.",
        ("use_shop_photo", {"scene": 1, "library_item": 2, "method": "extend"}),
        "Fitting it.",
    )

    answer = results_of("use_shop_photo")[-1]
    assert not answer.startswith("Refused:")
    assert job.scenes.get(number=1).steps.exists()
    ((_, text),) = recorded(api, producer.session_id, kind=ON_SCREEN_FAILED_STARTS_SHOT.name)
    assert BUYER_REASON in text

    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.steps.run_next()
    scene = job.scenes.get(number=1)
    made = scene.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert made.sent is not None
    form = made.sent["form"]
    assert form["polished_from"] == 2
    assert form["polish_reason"] == BUYER_REASON.rstrip(".")
    assert form["unpolished_file"] != made.file
    assert file_store.read(form["unpolished_file"]) != file_store.read(made.file)
    assert ModelCall.objects.filter(job=job, purpose=photo_polish.PURPOSE).count() == 1
    job.refresh_from_db()
    assert (
        ModelCall.objects.filter(
            job=job, purpose=product_look.BOX_PURPOSE, handoff__searching=photo_polish.SEARCHING
        ).count()
        == 1
    ), job.ad_warnings
    step = scene.steps.get()
    told = one_agent_scenes.finished(step, made)
    assert photo_polish.POLISHED.format(number=2, reason=BUYER_REASON.rstrip(".")) in told
    assert photo_polish.SCENE_POLISHED.format(scene=1, number=2) in told


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_photo_whose_product_is_absent_needs_the_owners_exact_ask_to_keep_it(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    write_shop_photo_plan(producer, fake_model, product_page_url, item=2)
    job = Job.objects.get()
    _answered(job, 2, "no", BUYER_REASON)
    fake_model.respond(
        product_look.BOX_PURPOSE,
        {"box": {"left": 0, "right": 0, "top": 0, "bottom": 0}},
    )
    fit = {"scene": 1, "library_item": 2, "method": "extend"}

    producer.told("Try keeping the photo.", ("use_shop_photo", fit), "I'll pick another.")

    scene = job.scenes.get(number=1)
    assert (
        photo_polish.REFUSED_TOO_SMALL.format(number=2, reason=BUYER_REASON.rstrip("."), other="")
        in results_of("use_shop_photo")[-1]
    )
    assert not scene.steps.exists()
    assert recorded(api, producer.session_id, kind=POLISH_TOO_FEW_PIXELS_REFUSED.name)

    quote = "Use library photo 2 as the first frame of scene 1."
    producer.told(quote, ("use_shop_photo", fit | {"owner_photo_quote": quote}), "Keeping it.")

    fake_model.answer_unscripted("produce", lambda _: turn())
    if scene.steps.exists():
        producer.steps.run_next()
    made = scene.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert made.sent is not None
    assert "polished_from" not in made.sent["form"]
    assert not ModelCall.objects.filter(job=job, purpose=photo_polish.PURPOSE).exists()
    assert (
        ModelCall.objects.filter(
            job=job, purpose=product_look.BOX_PURPOSE, handoff__searching=photo_polish.SEARCHING
        ).count()
        == 1
    )


def test_the_owners_exact_ask_for_a_small_photo_can_come_from_an_earlier_message(
    session_id: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session)
    scene = job.scenes.create(number=1)
    ask = "Use library photo 2 as the first frame of scene 1."
    session.messages.create(seq=1, role=Message.Role.USER, text=ask)
    session.messages.create(seq=2, role=Message.Role.USER, text="Carry on.")
    unread = "Make library photo 2 the first frame for scene 1."
    session.messages.create(seq=3, role=Message.Role.USER, text=unread)
    call = ToolCall(session=session, job=job, read_up_to=2)

    assert owner_asked_for_shot(call, scene, 2, ask)
    assert not owner_asked_for_shot(call, scene, 2, unread)


@pytest.mark.parametrize("available", [True, False], ids=["failed-verdict", "provider-refusal"])
def test_an_unchecked_start_records_the_outcome_of_its_screen_check(
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
    available: bool,
) -> None:
    monkeypatch.setattr(on_screen_check.check_unchecked, "apply_async", lambda *_, **__: None)
    job = Job.start(Session.objects.get(pk=session_id))
    scene = job.scenes.create(number=1)
    photo = _buyer_photo(job)
    assert photo.on_screen == ""

    def answer(**_: Any) -> on_screen_check.OnScreenAnswer:
        if not available:
            raise RefusedForMoney("The account reached its limit.")
        return on_screen_check.OnScreenAnswer(
            taken_by="buyer", problems=[], on_screen="no", reason=BUYER_REASON
        )

    monkeypatch.setattr(on_screen_check, "call_model", answer)
    note_failed_start(scene, photo)

    saved = job.product.library.get(number=photo.number)
    starts = recorded(api, session_id, kind=ON_SCREEN_FAILED_STARTS_SHOT.name)
    failures = recorded(api, session_id, kind=ON_SCREEN_CHECK_FAILED.name)
    if available:
        assert saved.on_screen == on_screen_check.FAILS
        ((_, text),) = starts
        assert BUYER_REASON in text
        assert not failures
    else:
        assert saved.on_screen == ""
        assert not starts
        assert len(failures) == 1


@pytest.mark.real_words_page
def test_words_page_reports_a_script_font_and_failed_picture_in_the_same_answer(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    api: APIClient,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    job.target_seconds = 20
    job.save(update_fields=["target_seconds"])
    buyer = _buyer_photo(job)
    _answered(job, buyer.number, "no", BUYER_REASON)
    failing = _name(job, buyer.number)
    producer.told(
        "Make the end card.",
        (
            "write_words_page",
            {
                "end_card_line": "Made to last.",
                "ad": 1,
                "html": "<script>document.body.replaceChildren()</script>"
                f'<p style="font-family: Missing">Shop now</p><img src="{failing}">',
                "end_card_seconds": 6,
            },
        ),
        "The end card is drawn.",
    )
    answer = results_of("write_words_page")[-1]
    assert answer.startswith("Stored the words page")
    assert "A script was removed: the page runs no script." in answer
    assert 'The font "Missing" was not given, so the fallback font is drawn.' in answer
    assert (
        f"Drawn, though these pictures failed the on-screen check: {failing}: {BUYER_REASON}"
        in answer
    )
    assert (
        "The end card is 4 seconds, the nearest allowed length to 6 (2.5 to 4 for this ad)."
        in answer
    )
    job.refresh_from_db()
    assert job.words_page is not None
    assert job.words_page["end_card_seconds"] == 4
    assert "Shop now" in job.words_page["text"]
    assert not recorded(api, producer.session_id, kind=ON_SCREEN_FAILED_STARTS_SHOT.name)


def test_the_page_reports_every_failing_picture_without_a_quote(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    buyer = _buyer_photo(job)
    _answered(job, 1, "no", "Covered by text.")
    _answered(job, buyer.number, "no", BUYER_REASON)
    drawn = _drawn(monkeypatch)
    first, second = _name(job, 1), _name(job, buyer.number)
    producer.told(
        "Use both photos on the end card.",
        (
            "write_words_page",
            {
                "end_card_line": "Made to last.",
                "ad": 1,
                "html": f'<img src="{first}"><img src="{second}">',
            },
        ),
        "The end card is drawn.",
    )
    answer = results_of("write_words_page")[-1]
    assert answer.startswith("Stored the words page")
    assert f"{first}: Covered by text." in answer and f"{second}: {BUYER_REASON}" in answer
    assert len(drawn) == 1
    tools = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    tool = tools["write_words_page"]
    assert "owner_picture_quote" not in tool.arguments.model_fields
    assert " ".join(WORDS_PAGE_RULES.split()) in " ".join(tool.description.split())


def test_discarded_picture_references_do_not_warn_that_the_picture_was_drawn(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    buyer = _buyer_photo(job)
    _answered(job, buyer.number, "no", BUYER_REASON)
    failing = _name(job, buyer.number)
    _drawn(monkeypatch)
    producer.told(
        "Render only the words on the end card.",
        (
            "write_words_page",
            {
                "ad": 1,
                "html": f"""
            <!-- {failing} -->
            <object><img src="{failing}"></object>
            <p data-start="100"><img src="{failing}"></p>
            <p>Shop now</p>
        """,
            },
        ),
        "The end card is drawn.",
    )
    answer = results_of("write_words_page")[-1]
    assert answer.startswith("Stored the words page")
    assert "Drawn, though these pictures failed the on-screen check" not in answer
    assert not recorded(api, producer.session_id, kind=ON_SCREEN_FAILED_SHOWN.name)


def test_neither_end_card_picks_a_failing_photo_and_the_producer_reads_why(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    first = job.product.library.get(number=1)
    job.product.photos.update(has_face=False)
    _answered(job, 1, "yes")
    assert end_card_photo(job, say=False).file == first.file  # type: ignore[union-attr]

    _answered(job, 1, "no", BUYER_REASON)
    job.product.library.exclude(number=1).update(on_screen="yes")

    chosen = end_card_photo(job, say=False)
    assert chosen is not None and chosen.file != first.file
    card = end_card_example.working_card(job)
    assert _name(job, 1) not in card and 'class="card-photo"' in card
    entries = {item.number: item for item in library.library_of(job)}
    assert BUYER_REASON in library_items.library_line(entries[1])
    assert BUYER_REASON not in library_items.library_line(entries[2])
    described = ad_words.assets_for(job).describe()
    assert f"{_name(job, 1)}: " in described and BUYER_REASON in described
    assert f"{_name(job, 2)}: " not in described

    job.product.library.update(on_screen="no", on_screen_note=BUYER_REASON)
    assert any("make_picture" in line for line in end_card_example.app_card(job).shows)


def test_a_page_photo_that_never_entered_the_library_is_not_the_end_card_photo(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    job.product.photos.update(has_face=False)
    job.product.library.update(on_screen="yes")
    # A photo whose label failed, so it has no library item and was never checked.
    unchecked = file_store.save("unlabelled.jpg", picture(1200, 1200, (200, 60, 60)))
    job.product.photos.create(
        position=job.product.photos.count() + 1,
        file=unchecked,
        has_face=False,
        alone="yes",
    )
    job.product.photos.exclude(file=unchecked).update(alone="no")

    chosen = end_card_photo(job, say=False)
    assert chosen is not None and chosen.file != unchecked


def test_a_failed_check_keeps_no_answer_and_reports_that_the_page_drew_it_unchecked(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    job.product.library.update(on_screen="", on_screen_note="")
    _drawn(monkeypatch)

    def fails(**_: Any) -> Any:
        raise ModelRequestFailed("the service refused the request")

    monkeypatch.setattr(on_screen_check, "call_model", fails)
    producer.told("Make the end card.", _card(_name(job, 1)), "I'll try again later.")

    answer = results_of("write_words_page")[-1]
    assert answer.startswith("Stored the words page") and on_screen_check.COULD_NOT_CHECK in answer
    assert job.product.library.get(number=1).on_screen == ""
    assert recorded(api, producer.session_id, kind=ON_SCREEN_CHECK_FAILED.name)
    assert recorded(api, producer.session_id, kind=ON_SCREEN_FAILED_SHOWN.name)


@pytest.mark.usefixtures("producer_starts_page_read")
def test_page_photos_are_checked_in_the_background_after_the_page_read(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queued: list[tuple[str, ...]] = []
    page_words: list[str] = []

    def queue(args: tuple[str, ...], **_: Any) -> None:
        queued.append(args)
        page_words.append(Job.objects.get(pk=args[0]).product.page_text)

    monkeypatch.setattr(on_screen_check.check_unchecked, "apply_async", queue)
    write_shop_photo_plan(producer, fake_model, product_page_url, item=2)
    job = Job.objects.get()

    # The page read and the plan didn't wait for a check.
    assert queued and set(queued) == {(str(job.pk),)}
    # A check started at once already knows what the page sells.
    assert set(page_words) == {job.product.page_text} != {""}
    assert not ModelCall.objects.filter(purpose="check_on_screen").exists()
    assert set(job.product.library.values_list("on_screen", flat=True)) == {""}

    on_screen_check.check_unchecked(str(job.pk))
    assert set(job.product.library.values_list("on_screen", flat=True)) == {"yes"}
    calls = ModelCall.objects.filter(purpose="check_on_screen").count()
    assert calls == job.product.library.count()


@pytest.mark.usefixtures("producer_starts_page_read")
def test_words_over_a_product_photo_and_a_tight_crop_are_not_asked_about(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(on_screen_check.check_unchecked, "apply_async", lambda *_, **__: None)
    write_shop_photo_plan(producer, fake_model, product_page_url, item=2)
    job = Job.objects.get()
    asked: list[dict[str, Any]] = []

    def answer(**request: Any) -> on_screen_check.OnScreenAnswer:
        asked.append(request)
        return on_screen_check.OnScreenAnswer(
            taken_by="shop", problems=[], on_screen="yes", reason="A clean shop photo."
        )

    monkeypatch.setattr(on_screen_check, "call_model", answer)
    on_screen_check.check_unchecked(str(job.pk))

    [request, *_] = asked
    told = " ".join(request["instructions"].split())
    assert (
        "Words, a logo, a title or marks printed over a photo of the product, and a tight or "
        "awkward crop, are not problems here" in told
    )
    assert "A picture that is not a photo of the product" in told and "is no." in told
    assert "covered by text, badges or a chart" not in told
    # The buyer-photo rule is unchanged.
    assert "A buyer's casual photo is no" in told

    schema = request["output"].model_json_schema()
    problems = set(schema["properties"]["problems"]["items"]["enum"])
    assert problems == {
        "dim or harsh light",
        "blurry or grainy",
        "product small or hard to see",
        "messy or distracting background",
        "screenshot, chart or text card",
    }
    assert set(job.product.library.values_list("on_screen", flat=True)) == {"yes"}


def test_an_answer_saved_with_a_retired_problem_still_loads() -> None:
    answer = on_screen_check.OnScreenAnswer.model_validate(
        {
            "taken_by": "shop",
            "problems": [
                "awkward crop",
                "text, stickers or marks over the photo",
                "blurry or grainy",
            ],
            "on_screen": "no",
            "reason": "Saved before the change.",
        }
    )
    assert answer.problems == ["blurry or grainy"]
