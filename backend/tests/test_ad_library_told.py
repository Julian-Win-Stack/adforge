"""The Producer is told this ad's library and which pictures may be shown on screen before it
draws, edits or writes the words page (#1232): a system note names them, so its first call is
right, and the refusals that stay as the last net say why."""

import re
from collections.abc import Callable
from pathlib import Path

import pytest
from django.db.models import Max

from adforge import file_store
from agents.models import ToolCall
from chat.models import Session
from gateway.fake import FakeModel, turn
from jobs import cast, library, library_items, on_screen_check
from jobs.library import PagePhoto, PictureLabel, add_to_library
from jobs.models import Job, Scene

from .conftest import (
    MUG_FRONT,
    MUG_SIDE,
    ScriptedProducer,
    handoffs,
    picture,
    results_of,
    told_text,
)
from .test_ad_words import _ready_ad
from .test_on_screen_check import BUYER_REASON, _answered, _buyer_photo, _card, _drawn, _name
from .test_one_agent_scene_pictures import draw

pytestmark = pytest.mark.django_db(transaction=True)


def _optioned_ad(session_id: str, *, chosen: str, options: tuple[str, str, str]) -> Job:
    """A planned ad whose library has three shop photos labelled with `options`."""
    job = Job.start(Session.objects.get(pk=session_id))
    job.product.product_name = "Stoneware mug"
    job.product.product_options = ["Gold", "Silver"]
    job.product.save(update_fields=["product_name", "product_options"])
    for number, option in enumerate(options, 1):
        file = file_store.save(f"mug-{number}.png", (MUG_FRONT, MUG_SIDE, MUG_FRONT)[number - 1])
        job.product.photos.create(position=number, file=file, option=option)
        label = PictureLabel(
            kind="side",
            side="front",
            alone="yes",
            colour="green",
            label=f"Shop photo {number} of the mug.",
            option=option,
        )
        add_to_library(job, file, label, PagePhoto(photo=number))
    job.status = Job.Status.PLANNED
    job.product_option = chosen
    job.product_photos = [1]
    job.save(update_fields=["status", "product_option", "product_photos"])
    job.scenes.create(
        number=1,
        kind=Scene.Kind.BROLL,
        shows="The mug and its gift box on a table.",
        line="Look at the details.",
        on_screen="product",
        starts_from="drawn",
        sound="voice_over",
        seconds=5,
        saved_person_in_shot=False,
    )
    return job


def test_a_note_names_this_ads_library_and_the_drawing_refusal_says_why(
    session_id: str, fake_model: FakeModel, say: Callable[..., None]
) -> None:
    _optioned_ad(session_id, chosen="Gold", options=("Gold", "Silver", ""))
    fake_model.respond(
        "produce",
        turn(
            calls=[
                draw(picks=[{"library_item": 2, "take": "Use the gift box."}]),
                draw(picks=[{"library_item": 999, "take": "Use its angle."}]),
            ]
        ),
        turn(),
    )

    say("Make the ad.")

    told = told_text(handoffs("produce")[0])
    assert re.search(r"\b1, 3\b.*\b2 \(shows Silver\)", told)
    other_option, missing = results_of("draw_scene_picture")
    assert other_option.startswith("Refused:")
    assert all(word in other_option for word in ("Silver", "Gold", "1, 3"))
    assert missing.startswith("Refused:") and "999" in missing and "1, 3" in missing
    assert "Silver" not in missing


def test_a_shop_photo_of_another_option_is_refused_with_the_option_and_the_ads_shop_photos(
    session_id: str, fake_model: FakeModel, say: Callable[..., None]
) -> None:
    _optioned_ad(session_id, chosen="Gold", options=("Gold", "Silver", ""))
    fake_model.respond(
        "produce",
        turn(calls=[("use_shop_photo", {"scene": 1, "library_item": 2, "method": "crop"})]),
        turn(),
    )

    say("Start the first scene from a shop photo.")

    [refused] = results_of("use_shop_photo")
    assert refused.startswith("Refused:")
    assert all(word in refused for word in ("Silver", "Gold", "1, 3"))


@pytest.mark.parametrize(
    ("chosen", "options"),
    [("", ("Gold", "Silver", "")), ("Gold", ("Gold", "", ""))],
    ids=["no option chosen", "nothing left out"],
)
def test_the_library_line_is_absent_when_nothing_is_left_out(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    chosen: str,
    options: tuple[str, str, str],
) -> None:
    _optioned_ad(session_id, chosen=chosen, options=options)
    fake_model.respond("produce", turn(says="Ready."))

    say("Make the ad.")

    told = told_text(handoffs("produce")[0])
    assert "Left out" not in told


@pytest.mark.usefixtures("background_on_screen_checks")
def test_before_any_words_page_a_note_names_what_may_be_shown(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    for item in job.product.library.all():
        _answered(job, item.number, "yes", "A clean shop photo.")
    buyer = _buyer_photo(job)
    _answered(job, buyer.number, "no", BUYER_REASON)
    # Nothing queued is run here, so the newest pictures stay unchecked.
    monkeypatch.setattr("jobs.on_screen_check.check_soon", lambda job: None)
    unchecked = library.add_to_library(
        job,
        file_store.save("made.png", picture(600, 600, (90, 140, 100))),
        PictureLabel(kind="side", side="front", alone="yes", colour="green", label="Made clean."),
        library.Made(references=[1]),
    )
    portrait = library.add_to_library(
        job,
        file_store.save("mia.png", picture(600, 600, (200, 170, 150))),
        PictureLabel(
            kind="side", side="none", alone="no", colour="none", label=cast.portrait_label("Mia")
        ),
        library.Made(references=[]),
    )
    assert job.product.library.aggregate(last=Max("number"))["last"] == portrait.number

    producer.told("Make the end card.", "I'll write it next.")

    told = told_text(handoffs("produce")[-1])
    passed = _name(job, 1)
    failed = _name(job, buyer.number)
    shown, failing, waiting = (
        told.index(name) for name in (passed, failed, _name(job, unchecked.number))
    )
    # In that order: passed, failed with its reason, not checked yet.
    assert shown < failing < told.index("dim phone snapshot") < waiting
    assert f"Failed the on-screen check: {failed}" in told
    assert "references only" not in told
    assert f"picture-{portrait.number}." not in told
    assert not results_of("write_words_page")

    _drawn(monkeypatch)
    producer.told(
        "Check the listing again and make the end card.",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        _card(passed),
        "The words page is ready.",
    )
    page = ToolCall.objects.filter(tool="read_page").latest("pk").result
    (words,) = results_of("write_words_page")
    assert library_items.not_for_on_screen_use(on_screen_check.FAILS, BUYER_REASON) in page
    assert f"{failed}: {on_screen_check.not_for_on_screen_use(BUYER_REASON)}" in words
    for text in (told, page, words):
        assert "references only" not in text and "reference only" not in text
        assert "Use it only as a reference" not in text
