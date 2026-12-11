"""The ideas wait's steps (spec #1567): while the first Ideas card is on its way after a product
link, GET /api/sessions/<id>/ideas-wait/ tells the page what the read has found so far, each
fact the moment the app has it. Through the chat from the first message, outside services
faked."""

import io
from collections.abc import Callable
from typing import Any

import PIL.Image
import pytest
from django.conf import settings

from adforge import file_store
from agents import read_progress
from agents.models import ToolCall
from chat import messages
from chat.models import Message, Session
from gateway.fake import FakeModel, turn
from gateway.types import ModelRequest, Turn
from jobs import library, library_items
from jobs.models import PlanCard

from .conftest import (
    KEEP_PAGE_TEXT,
    READABLE,
    FakeFirecrawl,
    recorded,
    shampoo_picked,
    signed_in_client,
)
from .test_compare_product_pages import product_links  # noqa: F401
from .test_plan_card import CARD

pytestmark = pytest.mark.django_db(transaction=True)

NAME = "Detox Clarifying Hair Shampoo"
FIRST_REPLY = {"text": "This is a clarifying shampoo. Three ideas are on the way."}
UNREADABLE = {"decision": "unreadable", "reason": "The page shows only a sign-in form."}


def steps(session_id: str) -> Any:
    """The endpoint's answer as the page reads it: its JSON, or the bare status when 204."""
    asked = signed_in_client().get(f"/api/sessions/{session_id}/ideas-wait/")
    assert asked.status_code in (200, 204), asked.status_code
    return asked.json() if asked.status_code == 200 else asked.status_code


def small_side(url: str) -> int:
    """The long side, in pixels, of the picture the page is sent at `url`."""
    key = url.removeprefix(settings.MEDIA_URL)
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as picture:
        return max(picture.size)


def test_each_step_shows_what_the_read_has_found_the_moment_it_has_it(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}
    adding: list[Any] = []
    real_add = library.add_to_library

    def checking(_: ModelRequest[Any]) -> dict[str, str]:
        seen["checking"] = steps(session_id)
        return READABLE

    def replying() -> dict[str, str]:
        seen["replying"] = steps(session_id)
        return FIRST_REPLY

    def picking(_: ModelRequest[Any]) -> dict[str, Any]:
        seen["picking"] = steps(session_id)
        return shampoo_picked({"colours": ["amber", "clear"]})

    def added(*args: Any, **kwargs: Any) -> Any:
        adding.append(steps(session_id))
        return real_add(*args, **kwargs)

    def card_turn() -> Turn:
        seen["writing"] = steps(session_id)
        return turn(calls=[("show_plan_card", CARD)])

    # Two of the page's blocks are buyers' words: the reviews the filter keeps.
    fake_model.answer_unscripted(
        "filter_page_text", lambda _: {**KEEP_PAGE_TEXT, "buyers_words": [3, 4]}
    )
    fake_model.answer_unscripted("check_page", checking)
    fake_model.answer_unscripted("pick_photos", picking)
    fake_model.respond("write_first_reply", replying)
    fake_model.respond("produce", card_turn)
    # Each photo joins the library one by one: the steps are asked just before each joins.
    monkeypatch.setattr(library_items, "add_to_library", added)

    say(shampoo_page_url)

    site = "localhost"
    # The page opens: only its site is known.
    assert seen["checking"] == {
        "page": {"state": "active", "site": site, "name": ""},
        "text": {"state": "waiting", "facts": []},
        "photos": {"state": "waiting", "on_page": None, "picked": None, "shown": []},
        "ideas": {"state": "waiting"},
        "card": None,
    }
    # It passed its check: its name, and the next two steps start side by side.
    assert seen["replying"]["page"] == {"state": "done", "site": site, "name": NAME}
    assert seen["replying"]["text"]["state"] in ("active", "done")
    assert seen["replying"]["photos"]["state"] == "active"
    # The text filter answered before the picker: its chips while photos are still picked.
    assert seen["picking"]["text"] == {"state": "done", "facts": ["2 reviews read"]}
    assert seen["picking"]["photos"] == {
        "state": "active",
        "on_page": 5,
        "picked": None,
        "shown": [],
    }
    # Each kept photo shows before it joins the library, noted once it is in.
    [first_add] = adding
    assert first_add["photos"]["picked"] == 1
    assert [shown["noted"] for shown in first_add["photos"]["shown"]] == [False]
    assert first_add["text"]["facts"] == ["2 reviews read", "2 colours: amber, clear"]
    assert first_add["ideas"] == {"state": "waiting"}
    # Every photo is in: the agent writes the ideas.
    writing = seen["writing"]
    assert writing["photos"]["state"] == "done"
    assert [shown["noted"] for shown in writing["photos"]["shown"]] == [True]
    assert writing["ideas"] == {"state": "active"}
    assert writing["card"] is None
    assert all(small_side(shown["url"]) <= 256 for shown in writing["photos"]["shown"])
    # The card is out: nothing more to tell.
    assert PlanCard.objects.filter(session_id=session_id).exists()
    assert steps(session_id) == 204


def test_chips_are_only_facts_the_app_read(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    session_id: str,
) -> None:
    seen: list[Any] = []

    def card_turn() -> Turn:
        seen.append(steps(session_id))
        return turn(calls=[("show_plan_card", CARD)])

    fake_model.respond("check_page", READABLE)
    fake_model.respond("write_first_reply", FIRST_REPLY)
    fake_model.respond("produce", card_turn)

    say(shampoo_page_url)

    # No rating on the page, no reviews kept, no colours or options named.
    assert seen[0]["text"] == {"state": "done", "facts": []}


def test_the_chips_word_what_the_app_read() -> None:
    from chat.ideas_wait import _chips

    assert _chips(
        {
            read_progress.RATING: "4.7/5 from 212 reviews",
            read_progress.REVIEWS: 1,
            read_progress.COLOURS: ["gold", "silver"],
            read_progress.OPTIONS: ["Small", "Medium", "Large", "XL"],
        }
    ) == ["4.7/5 from 212 reviews", "1 review read", "4 options: Small, Medium, Large, …"]
    assert _chips({read_progress.REVIEWS: 0, read_progress.COLOURS: ["gold"]}) == ["1 colour: gold"]


def test_nothing_is_told_outside_a_single_page_read(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    session_id: str,
    product_links: list[str],  # noqa: F811
) -> None:
    # A new chat waits for nothing.
    assert steps(session_id) == 204
    seen: list[Any] = []

    def answering() -> Turn:
        seen.append(steps(session_id))
        return turn(says="I recommend the shampoo. Which should I use?")

    fake_model.respond("produce", answering)

    say("Which of these should I advertise?\n" + "\n".join(product_links))

    # A product-page comparison is not the single page read the steps show.
    assert seen == [204]


def _a_failed_read(
    fake_model: FakeModel, say: Callable[..., None], link: str, session_id: str
) -> list[Any]:
    """Send `link` to a page that can't be used; give what the steps said meanwhile."""
    seen: list[Any] = []

    def failing() -> Turn:
        seen.append(steps(session_id))
        return turn(says="Paste the page's text in the panel below.")

    fake_model.respond("check_page", UNREADABLE)
    fake_model.respond("produce", failing)
    say(link)
    return seen


def test_a_failed_read_tells_nothing_until_the_next_read(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    session_id: str,
) -> None:
    metadata = firecrawl.page_read["data"]["metadata"]
    metadata["statusCode"] = 404
    seen: list[Any] = []

    def failing() -> Turn:
        seen.append(steps(session_id))
        return turn(says="Send another link or paste the page.")

    fake_model.respond("produce", failing)
    say(shampoo_page_url)
    # The read failed: the page shows its plain working row.
    assert seen == [204]
    metadata["statusCode"] = 200
    del seen[:]

    def checking_again(_: ModelRequest[Any]) -> dict[str, str]:
        seen.append(steps(session_id))
        return READABLE

    # The agent reads the page again: the steps describe the new read.
    fake_model.answer_unscripted("check_page", checking_again)
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": shampoo_page_url, "target_seconds": None})]),
        turn(says="Read it. I'll write the ideas next."),
    )
    say("Try the link again please")
    assert seen[0]["page"] == {"state": "active", "site": "localhost", "name": ""}
    assert steps(session_id)["photos"]["state"] == "done"


def test_a_pasted_page_tells_nothing(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    session_id: str,
) -> None:
    seen: list[Any] = []

    def checking(_: ModelRequest[Any]) -> dict[str, str]:
        # The owner pastes the page in the panel while the link is still read.
        messages.add(
            Session.objects.get(pk=session_id),
            role=Message.Role.USER,
            text="Detox shampoo. Clarifies hair. $32.",
            pasted_page=True,
        )
        seen.append(steps(session_id))
        return READABLE

    fake_model.answer_unscripted("check_page", checking)
    fake_model.respond("write_first_reply", FIRST_REPLY)
    fake_model.respond("produce", turn(calls=[("show_plan_card", CARD)]))

    say(shampoo_page_url)

    # A page pasted in the panel is not a read from the link.
    assert seen == [204]


def test_a_read_run_again_starts_from_nothing_found(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    session_id: str,
) -> None:
    seen: list[Any] = []

    def checking(_: ModelRequest[Any]) -> dict[str, str]:
        call = ToolCall.objects.get(session_id=session_id, tool="read_page")
        # What a read stopped by a worker restart had found.
        read_progress.Progress(call).note(page_done=True, name="Old name", photos_done=True)
        # The read run again starts over.
        read_progress.Progress(call)
        seen.append(steps(session_id))
        return READABLE

    fake_model.answer_unscripted("check_page", checking)
    fake_model.respond("write_first_reply", FIRST_REPLY)
    fake_model.respond("produce", turn(calls=[("show_plan_card", CARD)]))

    say(shampoo_page_url)

    assert seen[0]["page"] == {"state": "active", "site": "localhost", "name": ""}
    assert seen[0]["photos"]["state"] == "waiting"


def test_a_failing_progress_write_never_harms_the_read_or_the_card(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("the database refused the write")

    monkeypatch.setattr(read_progress, "_save", broken)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("write_first_reply", FIRST_REPLY)
    fake_model.respond("produce", turn(calls=[("show_plan_card", CARD)]))

    say(shampoo_page_url)

    assert PlanCard.objects.filter(session_id=session_id).exists()
    told = recorded(signed_in_client(), session_id, kind="read_progress_not_saved")
    assert len(told) == 1
    assert "the database refused the write" in told[0][1]
