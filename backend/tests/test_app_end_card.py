"""The app puts its own end card on every ad; a part changes only with the owner's words."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from rest_framework.test import APIClient

from agents.end_card_tool import CardChange, ChangeEndCard, _check
from agents.loop import Refused
from agents.models import ToolCall
from agents.producer_words import NO_FACT_LINE, OWN_CARD_KEPT, TYPED_CARD_LEFT_OUT, WriteWordsPage
from chat.models import Message
from gateway.fake import FakeModel
from jobs import ad_words, end_card_example, words_page
from jobs.end_card_example import CARD_HEADING, without_typed_card
from jobs.models import Job

from .conftest import ScriptedProducer, recorded
from .test_ad_words import _ready_ad

TYPED_CARD = (
    '<section data-start="end-card:start" data-end="end-card:end">'
    "<p>Typed card</p><p>Buy it</p></section>"
)


def test_everything_timed_to_the_end_card_is_left_out_and_the_rest_kept() -> None:
    html = (
        '<p data-start="cut:1:start">Over the shot</p>'
        '<p data-start="end-card:start+0.2">Late card line</p>' + TYPED_CARD
    )
    kept, typed = without_typed_card(html)
    assert typed
    assert "Over the shot" in kept
    assert "Typed card" not in kept and "Late card line" not in kept
    # Words that last to the card's end keep their time over the scenes and end as it starts.
    wrapped, typed = without_typed_card('<div data-end="end-card:end"><p>All along</p></div>')
    assert typed and wrapped == '<div data-end="end-card:start"><p>All along</p></div>'
    assert without_typed_card("<p>Only words</p>") == ("<p>Only words</p>", False)


def test_end_card_findings_are_left_out_when_the_app_drew_the_card() -> None:
    review: words_page.ReviewRecord = {
        "product_picture": False,
        "card_text": ("Shop now",),
        "scenes_without_text": (),
        "text_without_entrance": ("Shop now", "Over the shot"),
        "card_findings": ("The end card's ground is too close to the product.",),
        "layout_findings": (
            "The end card's words and pictures run from 300 to 1400 down.",
            "Scene 2's line “Over the shot” is centered at 600 across.",
        ),
    }
    assert ad_words.findings_for(Job(), review, card_by_app=True) == [
        "“Over the shot” has no entrance animation.",
        "Scene 2's line “Over the shot” is centered at 600 across.",
    ]


@pytest.fixture
def drawn(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    pages: list[str] = []

    def draw(html: str, *, output: Path, **_: Any) -> words_page.Drawing[words_page.Draft]:
        pages.append(html)
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {}, ("Over the shot",)))

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    return pages


@pytest.fixture
def ready(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> Job:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    job.end_card_line = ""
    job.save(update_fields=["end_card_line"])
    return job


def _write(job: Job, html: str, line: str = "", name: str = "page") -> str:
    tool = WriteWordsPage(ad=job.number, html=html, end_card_line=line)
    assert job.session is not None
    call = ToolCall.objects.create(
        session=job.session,
        job=job,
        agent="producer",
        tool=tool.name,
        call_id=f"{name}-{ToolCall.objects.count()}",
        arguments=tool.model_dump(),
    )
    return tool.run(call).text


def _change(job: Job, owner_words: str, *changes: dict[str, str]) -> str:
    tool = ChangeEndCard.model_validate(
        {"ad": job.number, "changes": list(changes), "owner_words": owner_words}
    )
    assert job.session is not None
    call = ToolCall.objects.create(
        session=job.session,
        job=job,
        agent="producer",
        tool=tool.name,
        call_id=f"card-{ToolCall.objects.count()}",
        arguments=tool.model_dump(),
    )
    result = tool.run(call)
    assert isinstance(result, str)
    return result


@pytest.mark.django_db(transaction=True)
def test_the_app_puts_its_card_after_the_words_and_a_typed_card_is_left_out(
    ready: Job, drawn: list[str]
) -> None:
    with pytest.raises(Refused, match=NO_FACT_LINE):
        _write(ready, "<p>Over the shot</p>")

    answer = _write(ready, "<p>Over the shot</p>" + TYPED_CARD, "Hand-poured in small batches.")

    ready.refresh_from_db()
    page = ready.words_page
    assert page is not None and page["app_card"]
    assert page["words_html"].strip() == "<p>Over the shot</p>"
    assert 'id="example-card"' in page["html"] and "Typed card" not in page["html"]
    assert drawn[-1] == page["html"]
    assert ready.end_card_line == "Hand-poured in small batches."
    assert "Hand-poured in small batches." in page["html"]
    assert TYPED_CARD_LEFT_OUT in answer and CARD_HEADING in answer

    # A blank line keeps the line the card has.
    _write(ready, "<p>Over the shot</p>")
    ready.refresh_from_db()
    assert ready.words_page is not None
    assert "Hand-poured in small batches." in ready.words_page["html"]


@pytest.mark.django_db(transaction=True)
def test_a_card_change_needs_the_owners_words_and_stays_through_later_pages(
    ready: Job, drawn: list[str], api: APIClient
) -> None:
    assert ready.session is not None
    Message.objects.create(
        session=ready.session,
        role=Message.Role.USER,
        text="Love it. Can the button say Buy today instead?",
        seq=1000,
    )
    _write(ready, "<p>Over the shot</p>", "Hand-poured in small batches.")

    with pytest.raises(Refused):
        _change(ready, "make the button say Buy today", {"part": "button", "do": "set", "to": "x"})
    ready.refresh_from_db()
    assert ready.end_card_changes is None

    _change(
        ready,
        "can the button say buy today instead",
        {"part": "button", "do": "set", "to": "Buy today"},
    )
    ready.refresh_from_db()
    assert ready.end_card_changes == {"button": "Buy today"}
    page = ready.words_page
    assert page is not None and page.get("card_changed")
    assert "Buy today" in page["html"] and "Shop now" not in page["html"]
    (notice,) = recorded(api, str(ready.session_id), kind="end_card_changed")
    assert "can the button say buy today instead" in notice[1]

    _write(ready, "<p>New words</p>")
    ready.refresh_from_db()
    assert ready.words_page is not None
    assert "Buy today" in ready.words_page["html"] and "Shop now" not in drawn[-1]

    _change(ready, "can the button say buy today instead", {"part": "button", "do": "put_back"})
    ready.refresh_from_db()
    assert ready.end_card_changes == {}
    assert ready.words_page is not None and "Shop now" in ready.words_page["html"]


@pytest.mark.django_db(transaction=True)
def test_a_missing_photo_is_filled_without_the_owners_words_and_nothing_else_is(
    ready: Job, drawn: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    picture = next(
        name for name in ad_words.assets_for(ready).pictures if name.startswith("picture-")
    )
    with pytest.raises(Refused):
        _change(ready, "", {"part": "photo", "do": "set", "to": picture})

    # The page was written before the picture was made.
    _write(ready, "<p>Over the shot</p>", "Hand-poured in small batches.")
    ready.refresh_from_db()
    assert ready.words_page is not None
    ready.words_page["pictures"].pop(picture)
    ready.save(update_fields=["words_page"])
    monkeypatch.setattr(end_card_example, "_photo", lambda *_: None)
    assert not end_card_example.app_card(ready).has_photo
    with pytest.raises(Refused):
        _change(
            ready,
            "",
            {"part": "photo", "do": "set", "to": picture},
            {"part": "price", "do": "hide"},
        )
    _change(ready, "", {"part": "photo", "do": "set", "to": picture})
    ready.refresh_from_db()
    assert ready.end_card_changes == {"photo": picture}
    assert ready.words_page is not None
    assert f'src="{picture}"' in ready.words_page["html"]
    # The join's redraw can load the new picture.
    assert picture in ready.words_page["pictures"]


@pytest.mark.django_db(transaction=True)
def test_an_ad_with_a_page_from_before_keeps_its_typed_card_until_the_owner_changes_it(
    ready: Job, drawn: list[str]
) -> None:
    _write(ready, "<p>Over the shot</p>", "Hand-poured in small batches.")
    ready.refresh_from_db()
    assert ready.words_page is not None
    old = {
        key: value
        for key, value in ready.words_page.items()
        if key not in ("app_card", "words_html")
    }
    Job.objects.filter(pk=ready.pk).update(words_page=old)
    ready.refresh_from_db()

    answer = _write(ready, "<p>Over the shot</p>" + TYPED_CARD)

    ready.refresh_from_db()
    assert ready.words_page is not None and not ready.words_page["app_card"]
    assert "Typed card" in ready.words_page["html"]
    assert 'id="example-card"' not in ready.words_page["html"]
    assert OWN_CARD_KEPT in answer and CARD_HEADING not in answer

    # A card change without the owner's words can't move it, even to fill a photo.
    monkeypatch_photo = next(
        name for name in ad_words.assets_for(ready).pictures if name.startswith("picture-")
    )
    with pytest.raises(Refused):
        _change(ready, "", {"part": "photo", "do": "set", "to": monkeypatch_photo})

    # With the owner's words, the page loses its typed card and the join draws the app's.
    assert ready.session is not None
    Message.objects.create(
        session=ready.session, role=Message.Role.USER, text="Hide the price please.", seq=1000
    )
    _change(ready, "hide the price", {"part": "price", "do": "hide"})
    ready.refresh_from_db()
    page = ready.words_page
    assert page is not None and page["app_card"] and page.get("card_changed")
    assert "Typed card" not in page["html"] and 'id="example-card"' in page["html"]
    assert ad_words.card_drawn_by_app(ready)


@pytest.mark.django_db(transaction=True)
def test_an_older_ad_whose_new_page_types_no_card_gets_the_apps(
    ready: Job, drawn: list[str]
) -> None:
    _write(ready, "<p>Over the shot</p>", "Hand-poured in small batches.")
    ready.refresh_from_db()
    assert ready.words_page is not None
    old = {k: v for k, v in ready.words_page.items() if k not in ("app_card", "words_html")}
    Job.objects.filter(pk=ready.pk).update(words_page=old)

    _write(ready, "<p>Only words</p>")

    ready.refresh_from_db()
    assert ready.words_page is not None and ready.words_page["app_card"]
    assert 'id="example-card"' in ready.words_page["html"]


ASSETS = ad_words.Assets({"picture-1.png": "one.png", "picture-2.png": "two.png"}, [])
CUSTOMER = {"picture-2.png": 2}


@pytest.mark.parametrize(
    "change",
    [
        {"part": "name", "do": "hide"},
        {"part": "website", "do": "set", "to": "shop.example"},
        {"part": "button", "do": "set", "to": " "},
        {"part": "ground_colour", "do": "set", "to": "navy"},
        {"part": "photo", "do": "set", "to": "picture-2.png"},
        {"part": "photo", "do": "set", "to": "picture-9.png"},
        {"part": "photo", "do": "set", "to": "shop-logo.png"},
    ],
    ids=["hide-name", "set-website", "blank", "colour", "customer", "unknown", "not-a-picture"],
)
def test_a_card_change_the_card_cannot_take_is_refused(change: dict[str, str]) -> None:
    with pytest.raises(Refused):
        _check(CardChange.model_validate(change), ASSETS, CUSTOMER)


@pytest.mark.parametrize(
    "change",
    [
        {"part": "price", "do": "hide"},
        {"part": "button_colour", "do": "set", "to": "#2a2f3a"},
        {"part": "photo", "do": "set", "to": "picture-1.png"},
        {"part": "whole_card", "do": "set", "to": "<p>20% off</p>"},
        {"part": "logo", "do": "put_back"},
    ],
)
def test_a_card_change_the_card_can_take_passes(change: dict[str, str]) -> None:
    _check(CardChange.model_validate(change), ASSETS, CUSTOMER)


def test_a_whole_card_is_the_producers_html_timed_to_the_end_card() -> None:
    card = end_card_example.app_card(Job(end_card_changes={"whole_card": "<p>20% off</p>"}))
    assert "<p>20% off</p>" in card.html
    assert 'data-start="end-card:start"' in card.html and card.has_photo


def test_a_saved_page_whose_card_changed_is_drawn_again() -> None:
    timeline = cast(Any, SimpleNamespace(cuts=[]))
    page = cast(ad_words.Page, {"timings": [], "layer": "words.mov", "text": []})
    assert ad_words._rendered_for(page, timeline) is page
    page["card_changed"] = True
    assert ad_words._rendered_for(page, timeline) is None
    page["redrawn"] = {"timings": [], "layer": "again.mov", "text": []}
    assert ad_words._rendered_for(page, timeline) is page["redrawn"]
