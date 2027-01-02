"""The app puts its own end card on every ad; a part changes only with the owner's words."""

from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.apps import apps
from rest_framework.test import APIClient

from adforge import file_store
from agents.end_card_tool import CardChange, ChangeEndCard, _check
from agents.loop import Refused
from agents.models import ToolCall
from agents.producer_words import (
    NO_FACT_LINE,
    OWN_CARD_KEPT,
    OWNERS_PHOTO_KEPT,
    TYPED_CARD_LEFT_OUT,
    WriteWordsPage,
)
from chat.models import Message, Session
from gateway.fake import FakeModel
from jobs import ad_words, end_card_example, words_page
from jobs.end_card_example import CARD_HEADING, without_typed_card
from jobs.models import Job, ProductPhoto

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
def drawn(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """The words and the card of each page drawn."""
    pages: list[tuple[str, str]] = []

    def draw(
        html: str, *, output: Path, card: str = "", **_: Any
    ) -> words_page.Drawing[words_page.Draft]:
        pages.append((html, card))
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


def _write(job: Job, html: str, line: str = "", name: str = "page", photo: str = "") -> str:
    tool = WriteWordsPage(ad=job.number, html=html, end_card_line=line, end_card_photo=photo)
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
    ready: Job, drawn: list[tuple[str, str]]
) -> None:
    with pytest.raises(Refused, match=NO_FACT_LINE):
        _write(ready, "<p>Over the shot</p>")

    answer = _write(ready, "<p>Over the shot</p>" + TYPED_CARD, "Hand-poured in small batches.")

    ready.refresh_from_db()
    page = ready.words_page
    assert page is not None and page["app_card"]
    assert page["words_html"].strip() == "<p>Over the shot</p>"
    assert 'id="example-card"' in page["html"] and "Typed card" not in page["html"]
    assert drawn[-1] == ad_words.words_and_card(page)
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
    ready: Job, drawn: list[tuple[str, str]], api: APIClient
) -> None:
    assert ready.session is not None
    Message.objects.create(
        session=ready.session,
        role=Message.Role.USER,
        text="Love it. Can the button say Buy today instead? And show our rating.",
        seq=1000,
    )
    ready.product.selling_facts["rating"] = "1.5/5; 2 reviews"
    ready.product.save(update_fields=["selling_facts"])
    answer = _write(ready, "<p>Over the shot</p>", "Hand-poured in small batches.")
    assert "2 reviews" not in answer and "2 reviews" not in drawn[-1][1]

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
    assert "Buy today" in ready.words_page["html"] and "Shop now" not in drawn[-1][1]

    _change(ready, "can the button say buy today instead", {"part": "button", "do": "put_back"})
    ready.refresh_from_db()
    assert ready.end_card_changes == {}
    assert ready.words_page is not None and "Shop now" in ready.words_page["html"]

    # The owner's words show a rating the app left off.
    answer = _change(ready, "show our rating", {"part": "rating", "do": "put_back"})
    ready.refresh_from_db()
    assert ready.words_page is not None and "1.5/5 · 2 reviews" in ready.words_page["html"]
    assert "the rating “1.5/5 · 2 reviews”" in answer

    ready.product.selling_facts["rating"] = ""
    ready.product.save(update_fields=["selling_facts"])
    answer = _change(ready, "show our rating", {"part": "rating", "do": "put_back"})
    assert "no rating: the product page gives none" in answer


@pytest.mark.django_db(transaction=True)
def test_the_producer_chooses_the_photo_without_the_owners_words_and_nothing_else(
    ready: Job, drawn: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    picture = next(
        name for name in ad_words.assets_for(ready).pictures if name.startswith("picture-")
    )
    # The page was written before the picture was made.
    _write(ready, "<p>Over the shot</p>", "Hand-poured in small batches.")
    ready.refresh_from_db()
    assert ready.words_page is not None
    ready.words_page["pictures"].pop(picture)
    ready.save(update_fields=["words_page"])
    monkeypatch.setattr(end_card_example, "_photo", lambda *_: None)
    assert 'class="card-photo"' not in end_card_example.app_card(ready).html
    with pytest.raises(Refused):
        _change(
            ready,
            "",
            {"part": "photo", "do": "set", "to": picture},
            {"part": "price", "do": "hide"},
        )
    _change(ready, "", {"part": "photo", "do": "set", "to": picture})
    ready.refresh_from_db()
    assert ready.end_card_photo == picture and ready.end_card_changes is None
    assert ready.words_page is not None
    assert f'src="{picture}"' in ready.words_page["html"]
    # The join's redraw can load the new picture.
    assert picture in ready.words_page["pictures"]


@pytest.mark.django_db(transaction=True)
def test_the_photo_named_with_the_words_page_stays_until_the_owner_asks_for_another(
    ready: Job, drawn: list[tuple[str, str]]
) -> None:
    pictures = ad_words.assets_for(ready).pictures
    first = next(name for name in pictures if name.startswith("picture-"))
    item = ready.product.library.get(number=int(first[8:].partition(".")[0]))
    item.pk, item.number = None, 90
    item.label, item.side = "The mug from behind", "back"
    item.file = file_store.save(f"behind{Path(first).suffix}", file_store.read(item.file))
    item.save()
    named = f"picture-90{Path(first).suffix}"

    with pytest.raises(Refused):
        _write(ready, "<p>Hi</p>", "Hand-poured in small batches.", photo="picture-99.png")
    answer = _write(ready, "<p>Hi</p>", "Hand-poured in small batches.", photo=named)
    # The answer says which photo is on the card and what it shows.
    assert named in answer and "The mug from behind" in answer
    ready.refresh_from_db()
    assert ready.end_card_photo == named and ready.end_card_changes is None

    # A later page that names none keeps it.
    _write(ready, "<p>Hello</p>")
    ready.refresh_from_db()
    assert ready.words_page is not None
    assert f'src="{named}"' in ad_words.words_and_card(ready.words_page)[1]

    # The owner's photo wins over a later choice, and only their words change it again.
    assert ready.session is not None
    Message.objects.create(
        session=ready.session, role=Message.Role.USER, text="Use the first photo.", seq=1000
    )
    _change(ready, "Use the first photo", {"part": "photo", "do": "set", "to": first})
    ready.refresh_from_db()
    assert OWNERS_PHOTO_KEPT in _write(ready, "<p>Hi</p>", photo=named)
    ready.refresh_from_db()
    assert ready.words_page is not None
    assert f'src="{first}"' in ad_words.words_and_card(ready.words_page)[1]
    with pytest.raises(Refused):
        _change(ready, "", {"part": "photo", "do": "set", "to": named})

    # When they ask for one the shop doesn't have, the Producer can draw it and set it.
    item.pk, item.number, item.source = None, 91, {"came_from": "made", "references": [1]}
    item.save()
    made = f"picture-91{Path(first).suffix}"
    _change(ready, "Use the first photo", {"part": "photo", "do": "set", "to": made})
    ready.refresh_from_db()
    assert ready.words_page is not None
    assert f'src="{made}"' in ad_words.words_and_card(ready.words_page)[1]

    # Put back, the Producer's own choice shows again.
    _change(ready, "Use the first photo", {"part": "photo", "do": "put_back"})
    ready.refresh_from_db()
    assert ready.words_page is not None
    assert f'src="{named}"' in ad_words.words_and_card(ready.words_page)[1]

    # A choice that shows another product option leaves the card to the app's pick.
    ready.product.product_options = ["Red", "Blue"]
    ready.product.save(update_fields=["product_options"])
    ready.product.library.filter(number=90).update(option="Red")
    ready.product_option = "Blue"
    ready.product.refresh_from_db()
    assert f'src="{named}"' not in end_card_example.app_card(ready).html


@pytest.mark.django_db(transaction=True)
def test_the_apps_pick_stays_on_the_card_until_it_is_put_back(
    ready: Job, drawn: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    kept: list[str] = []
    real = end_card_example._photo

    def pick(job: Job, assets: ad_words.Assets, on_card: str) -> Any:
        kept.append(on_card)
        return real(job, assets, on_card)

    monkeypatch.setattr(end_card_example, "_photo", pick)
    _write(ready, "<p>Hi</p>", "Hand-poured in small batches.")
    ready.refresh_from_db()
    assert ready.session is not None
    Message.objects.create(
        session=ready.session, role=Message.Role.USER, text="Hide the price please.", seq=1000
    )
    _change(ready, "Hide the price", {"part": "price", "do": "hide"})
    _change(ready, "Hide the price", {"part": "photo", "do": "put_back"})
    first, on_the_card, put_back = kept
    assert first == put_back == ""
    assert on_the_card.startswith("picture-")
    assert f'src="{on_the_card}"' in drawn[-1][1]


@pytest.mark.django_db(transaction=True)
def test_a_photo_changed_while_the_page_draws_is_not_written_over(
    ready: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    def draw(html: str, *, output: Path, **_: Any) -> words_page.Drawing[words_page.Draft]:
        Job.objects.filter(pk=ready.pk).update(end_card_photo="picture-1.png")
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {}, ()))

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    with pytest.raises(Refused):
        _write(ready, "<p>Hi</p>", "Hand-poured in small batches.")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("last", "changes", "photo"),
    [
        ("A picture for a card without one.", {"price": ""}, "picture-3.png"),
        ("Owner's words: “use the red one”.", {"price": "", "photo": "picture-3.png"}, ""),
    ],
    ids=["the-producers", "the-owners"],
)
def test_a_photo_the_producer_filled_in_before_becomes_its_own_choice(
    last: str, changes: dict[str, str], photo: str
) -> None:
    def notice(said: str) -> dict[str, str]:
        return {
            "kind": "end_card_changed",
            "text": f"change_end_card: photo set to “picture-3.png”. {said}",
        }

    job = Job.start(Session.objects.create())
    job.end_card_changes = {"price": "", "photo": "picture-3.png"}
    job.ad_warnings = [notice("A picture for a card without one."), notice(last)]
    job.save()
    import_module("jobs.migrations.0184_end_card_photo_from_producer").move_producer_photos(
        apps, None
    )
    job.refresh_from_db()
    assert (job.end_card_changes, job.end_card_photo) == (changes, photo)


def _photo(position: int = 1, *, colour: bool = False, **fields: str) -> Any:
    photo = cast(Any, ProductPhoto(position=position, **fields))
    photo.shows_product_colour = colour
    return photo


def test_the_apps_own_pick_shows_the_product_from_the_front() -> None:
    small, large = (500, 500), (2000, 2000)
    best_first = [
        # Whatever is on the card already stays.
        (_photo(kind="chart", side="none"), small, True),
        (_photo(kind="side", side="front", alone="yes", colour=True), large, False),
        (_photo(kind="side", side="front", alone="yes", colour=True, position=2), large, False),
        (_photo(kind="side", side="front", alone="yes", colour=True), small, False),
        (_photo(kind="side", side="front", alone="yes"), large, False),
        (_photo(kind="in-use", side="front", alone="no", colour=True), large, False),
        # A photo the picker never labelled is taken to show the product.
        (_photo(), large, False),
        (_photo(kind="side", side="back", alone="yes", colour=True), large, False),
        (_photo(kind="how-to", side="front", alone="yes", colour=True), large, False),
        (_photo(kind="line-up", side="none", alone="yes"), large, False),
    ]
    ranks = [
        end_card_example._rank(photo, size, on_card=on_card) for photo, size, on_card in best_first
    ]
    assert ranks == sorted(ranks, reverse=True)


CARD = '<section id="example-card" data-start="end-card:start"><b>Shop now</b></section>'


@pytest.mark.parametrize(
    ("html", "words", "card"),
    [
        (ad_words.with_card("<p>Hi</p>", CARD), "<p>Hi</p>", CARD),
        # Pages saved before the mark: with the app's styles, and an owner's whole card.
        (
            f"<style>p{{}}</style><p>Hi</p>\n<style>#example-card {{}}</style>\n{CARD}",
            "<style>p{}</style><p>Hi</p>\n",
            f"<style>#example-card {{}}</style>\n{CARD}",
        ),
        (f"<style>p{{}}</style>\n{CARD}", "<style>p{}</style>\n", CARD),
    ],
    ids=["marked", "older", "older-whole-card"],
)
def test_a_saved_page_splits_into_the_words_and_the_card(html: str, words: str, card: str) -> None:
    page = cast(ad_words.Page, {"html": html, "app_card": True})
    assert ad_words.words_and_card(page) == (words, card)
    page["app_card"] = False
    assert ad_words.words_and_card(page) == (html, "")


def test_a_caption_added_after_a_copied_card_mark_stays_with_the_words() -> None:
    copied = ad_words.with_card("<p>Hi</p>", "") + "<p>New</p>"
    page = cast(ad_words.Page, {"html": ad_words.with_card(copied, CARD), "app_card": True})
    words, card = ad_words.words_and_card(page)
    assert "<p>Hi</p>" in words and "<p>New</p>" in words and card == CARD


def test_a_page_drawn_while_captions_could_restyle_the_card_is_drawn_again() -> None:
    timeline = cast(Any, SimpleNamespace(cuts=[]))
    page = cast(ad_words.Page, {"timings": [], "layer": "words.mov", "app_card": True})
    page["redrawn"] = {"timings": [], "layer": "older.mov", "text": []}
    assert ad_words._rendered_for(page, timeline) is None
    # A join that would keep the ad as it is draws the page first, and the new drawing no longer
    # matches the ad made from the old one.
    assert ad_words.layer_of(page) == "words.mov"
    with pytest.raises(ad_words._RedrawNeeded):
        ad_words.measure_saved(Job(words_page=page), timeline)
    page["redrawn"] = {"timings": [], "layer": "again.mov", "text": [], "card_apart": True}
    assert ad_words._rendered_for(page, timeline) is page["redrawn"]
    assert ad_words.layer_of(page) == "again.mov"


@pytest.mark.django_db(transaction=True)
def test_an_ad_with_a_page_from_before_keeps_its_typed_card_until_the_owner_changes_it(
    ready: Job, drawn: list[tuple[str, str]]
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
    ready: Job, drawn: list[tuple[str, str]]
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


@pytest.mark.parametrize(
    ("rating", "on_card"),
    [
        ("4/5; 5 reviews", "4/5 · 5 reviews"),
        ("4.8; 1200 reviews", "4.8 · 1200 reviews"),
        ("8/10; 5 reviews", "8/10 · 5 reviews"),
        ("3.9/5; 900 reviews", ""),
        ("5/5; 4 reviews", ""),
        ("5/5; 1 review", ""),
        ("7.9/10; 50 reviews", ""),
        ("9.2; 50 reviews", ""),
        ("0/0; 50 reviews", ""),
        ("4.8/5; review count not on the page", ""),
        ("not on the page; 12 reviews", ""),
        ("", ""),
        (None, ""),
    ],
)
def test_the_card_shows_the_rating_only_at_four_of_five_with_five_reviews(
    rating: str | None, on_card: str
) -> None:
    assert end_card_example._card_rating(rating, {}) == on_card


@pytest.mark.parametrize(
    ("rating", "saved", "on_card"),
    [
        ("4.8/5; 1200 reviews", "", ""),
        ("1.5; 2 reviews", end_card_example.SHOWN, "1.5 · 2 reviews"),
        ("4.8/5; review count not on the page", end_card_example.SHOWN, "4.8/5"),
        ("not on the page; 12 reviews", end_card_example.SHOWN, "12 reviews"),
        ("", end_card_example.SHOWN, ""),
    ],
)
def test_the_owners_words_win_over_the_rating_rule(rating: str, saved: str, on_card: str) -> None:
    assert end_card_example._card_rating(rating, {"rating": saved}) == on_card


def test_a_whole_card_is_the_producers_html_timed_to_the_end_card() -> None:
    card = end_card_example.app_card(Job(end_card_changes={"whole_card": "<p>20% off</p>"}))
    assert "<p>20% off</p>" in card.html
    assert 'data-start="end-card:start"' in card.html


def test_a_saved_page_whose_card_changed_is_drawn_again() -> None:
    timeline = cast(Any, SimpleNamespace(cuts=[]))
    page = cast(ad_words.Page, {"timings": [], "layer": "words.mov", "text": []})
    assert ad_words._rendered_for(page, timeline) is page
    page["card_changed"] = True
    assert ad_words._rendered_for(page, timeline) is None
    page["redrawn"] = {"timings": [], "layer": "again.mov", "text": []}
    assert ad_words._rendered_for(page, timeline) is page["redrawn"]
