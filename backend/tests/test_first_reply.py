"""The first reply and Ideas card, through the chat and real Producer worker."""

import json
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Event
from time import monotonic, sleep
from typing import Any
from urllib.parse import unquote

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections, connection
from django.db.models import Q
from django.db.models.signals import post_save
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge.retry import OutsideServiceDown
from agents import page_customer_photos, tasks
from chat import messages
from chat.models import Message, Session
from evals.regression.budget import SpendLedger
from evals.regression.database import url_for_database
from evals.regression.runner import run_scenario
from evals.regression.scenarios import Scenario
from evals.regression.store import Store
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.openai_adapter import OpenAIProvider
from gateway.types import BlockedBySafetyFilter, ModelRequest, Turn, TurnRequest
from jobs.models import Job, PageCustomerPhotoRun

from .conftest import (
    READABLE,
    SHAMPOO_PICKED,
    FakeFirecrawl,
    given_to_the_producer,
    handoffs,
    photo,
    producer_turns,
    shots_for,
    signed_in_client,
)
from .test_plan_card import CARD, _answer, _the_card
from .test_producer_page_media import hidden_picture, mark, marks_of
from .test_producer_restarts import (
    WorkerStopped,
    the_producer_died,
    the_worker_stops,
    times_paid_for,
)
from .test_regression_runner import CARD as REGRESSION_CARD
from .test_regression_runner import eval_plan, saved_scenario  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)

PURPOSE = "write_first_reply"
FIRST_REPLY = "This is an insulated mug. Three ideas are on the way."
USUAL_QUESTION = {
    "asks": "Which price is live?",
    "choices": ["Regular price", "Sale price"],
    "pick": 2,
    "product_options": None,
}


@pytest.mark.parametrize("empty_draft", [False, True])
@pytest.mark.parametrize(
    ("message", "seconds"),
    [
        ("Make me a 22-second ad for {link}. Could it open over breakfast?", 22),
        ("Make it 30 seconds for {link}. Could it open over breakfast?", 30),
        ("Please make a short ad using our 30-second video. {link}", None),
    ],
)
def test_one_link_starts_the_read_before_the_producer_and_keeps_the_whole_message(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
    message: str,
    seconds: int | None,
    empty_draft: bool,
) -> None:
    if empty_draft:
        Job.start(Session.objects.get(pk=session_id))
    owner_words = message.format(link=product_page_url)

    def check(_: ModelRequest[Any]) -> dict[str, str]:
        assert producer_turns() == 0
        return READABLE

    fake_model.answer_unscripted("check_page", check)
    fake_model.respond(PURPOSE, {"text": FIRST_REPLY})
    # Each idea's shots fill the owner's length, as the card requires.
    timed_card = {
        **CARD,
        "ideas": [{**idea, "shots": shots_for(seconds or 15)} for idea in CARD["ideas"]],
    }
    fake_model.respond("produce", turn(calls=[("show_plan_card", timed_card)]))

    say(owner_words)

    first = given_to_the_producer(1)
    assert first[0] == {"kind": "said", "by": "user", "text": owner_words}
    assert first[1]["kind"] == "tool_use"
    assert first[1]["tool"] == "read_page"
    assert first[1]["arguments"]["link"] == product_page_url
    assert first[1]["arguments"]["target_seconds"] == seconds
    assert "Kept 2 product photos" in first[1]["result"]
    assert first[2]["by"] == "agent" and first[2]["text"] == FIRST_REPLY
    card = _the_card(api, session_id)
    assert card["opening"] == CARD["opening"]
    assert [question["key"] for question in card["questions"]] == (
        ["plan", "length"] if seconds is None else ["plan"]
    )
    assert all(idea["seconds"] == (seconds or 15) for idea in card["questions"][0]["choices"])
    [handoff] = handoffs(PURPOSE)
    assert handoff["product_url"] == product_page_url
    assert handoff["owner_messages"] == [owner_words]
    assert "mug" in handoff["page_words"].lower()
    assert "mug" in handoff["declared_product_data"].lower()
    [request] = [request for request in fake_model.asked if request.purpose == PURPOSE]
    assert request.model == "gpt-6-luna"
    assert not request.images
    # The model is told what really happens next: nothing is made until the owner chooses.
    assert "nothing is made until" in request.instructions
    assert not re.search(r"\bstands?\b", request.instructions)

    fake_model.respond("produce", turn(says="I’ll plan your 15-second ad."))
    chosen = _answer(api, session_id, card["id"], ideas=[0])
    assert chosen.status_code == 201, chosen.json()
    assert Job.objects.get().target_seconds == (seconds or 15)


def test_early_reply_is_visible_before_the_screenshot_and_the_owner_can_answer_in_time(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_reply = (
        "This is a clarifying shampoo. Which price is live? I’d use the sale price. "
        "Three ideas are next, and nothing is made until you choose."
    )
    owner_answer = "The sale is over. Use the regular price."
    late_answer = "Open on a quick rinse, please."
    revised_opening = "Here are three ideas using the regular price and a quick rinse."
    url = f"/api/sessions/{session_id}/messages/"
    marked_started, release_marked = Event(), Event()
    first_reply_posted, producer_started, release_producer = Event(), Event(), Event()
    picker_started = Event()
    publish_started, release_publish = Event(), Event()
    reviews = [
        "https://cdn.airreviews.io/cdn/image/submitReview/one.webp?width=200",
        f"{firecrawl.shop}/review-two.png",
        f"{firecrawl.shop}/review-three.png",
    ]
    marks = marks_of(firecrawl)
    marks["imgs"] += [
        hidden_picture(firecrawl, num, src=src, shown=True, vis=1)
        for num, src in enumerate(reviews, 40)
    ]
    mark(firecrawl, marks)
    queued: list[int] = []

    def hold_publish(*, args: tuple[int], retry: bool) -> None:
        assert not retry
        queued.extend(args)
        publish_started.set()
        release_publish.wait(30)

    monkeypatch.setattr(tasks.run_page_customer_photos, "apply_async", hold_publish)

    def hold_marked() -> None:
        marked_started.set()
        assert release_marked.wait(15), "The first reply waited on the marked screenshot."

    def mark_reply(instance: Message, **_: Any) -> None:
        if instance.first_reply:
            first_reply_posted.set()

    def ideas(request: TurnRequest) -> Turn:
        heard = [getattr(item, "text", None) for item in request.handoff.conversation]
        assert owner_answer in heard
        assert first_reply in heard
        if late_answer in heard:
            return turn(calls=[("show_plan_card", {**CARD, "opening": revised_opening})])
        producer_started.set()
        assert release_producer.wait(15)
        return turn(calls=[("show_plan_card", CARD)])

    def post_link() -> None:
        try:
            sent = signed_in_client().post(url, {"text": shampoo_page_url}, format="json")
            assert sent.status_code == 201
        finally:
            close_old_connections()

    firecrawl.before_answer["marked"] = hold_marked
    fake_model.respond("check_page", READABLE)
    fake_model.respond(PURPOSE, {"text": first_reply})
    fake_model.answer_unscripted("produce", ideas)

    def picker(_: ModelRequest[Any]) -> dict[str, Any]:
        picker_started.set()
        return {**SHAMPOO_PICKED, "customer_images": [42, 40, 41]}

    fake_model.answer_unscripted("pick_photos", picker)
    with (
        ThreadPoolExecutor(max_workers=1) as workers,
        ThreadPoolExecutor(max_workers=1) as publisher,
    ):
        monkeypatch.setattr(page_customer_photos, "_publishing", publisher)
        post_save.connect(mark_reply, sender=Message)
        sent = workers.submit(post_link)
        try:
            assert marked_started.wait(15)
            assert first_reply_posted.wait(12)
            assert not picker_started.is_set()
            # The signal runs inside the message transaction. Poll until the commit arrives.
            shown, line = _wait_for_first_reply(api, url)
            assert shown[-1]["text"] == first_reply
            assert line == json.dumps("Writing the ideas")
            structured = api.get(url, headers={"X-Step-Line-Format": "parts"})
            assert json.loads(structured.headers["X-Step-Line"]) == {
                "place": "",
                "action": "Writing the ideas",
            }
            assert producer_turns() == 0
            tasks.run_producer(session_id)
            assert times_paid_for(PURPOSE) == 1
            assert producer_turns() == 0
            assert api.post(url, {"text": owner_answer}, format="json").status_code == 201
            release_marked.set()
            # The answer is read at once, whether or not the page's photos are picked by then.
            assert producer_started.wait(15)
            assert json.loads(api.get(url).headers["X-Step-Line"]) == "Writing the ideas"
            assert api.post(url, {"text": late_answer}, format="json").status_code == 201
        finally:
            post_save.disconnect(mark_reply, sender=Message)
            release_marked.set()
            release_producer.set()
        try:
            sent.result(timeout=15)
            assert publish_started.wait(15)
            assert _the_card(api, session_id)["opening"] == revised_opening
            assert PageCustomerPhotoRun.objects.get(pk=queued[0]).status == (
                PageCustomerPhotoRun.Status.QUEUED
            )
        finally:
            release_publish.set()

    assert "X-Step-Line" not in api.get(url).headers
    assert "X-Step-Line" not in api.get(url, headers={"X-Step-Line-Format": "parts"}).headers
    assert _the_card(api, session_id)["opening"] == revised_opening
    (run_id,) = queued
    run = PageCustomerPhotoRun.objects.get(pk=run_id)
    assert run.status == PageCustomerPhotoRun.Status.QUEUED
    assert run.urls == reviews
    assert not run.product.photos.filter(source_url__in=reviews).exists()
    assert _the_card(api, session_id)["questions"][0]["key"] == "plan"
    assert [question["key"] for question in _the_card(api, session_id)["questions"]] == [
        "plan",
        "length",
    ]
    assert Message.objects.filter(session_id=session_id, first_reply=True).count() == 1


def _wait_for_first_reply(api: APIClient, url: str) -> tuple[list[dict[str, Any]], str | None]:
    until = monotonic() + 5
    while monotonic() < until:
        got = api.get(url)
        shown: list[dict[str, Any]] = got.json()
        if any(message.get("first_reply") for message in shown):
            return shown, got.headers.get("X-Step-Line")
        sleep(0.01)
    raise AssertionError("The first reply was not visible through the poll.")


@pytest.mark.parametrize(
    "answer",
    [OutsideServiceDown("down"), BlockedBySafetyFilter("refused"), {"text": "   "}],
    ids=["failed", "filtered", "unusable"],
)
def test_a_failed_optional_reply_leaves_the_questions_on_the_ideas_card(
    answer: dict[str, str] | Exception,
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(PURPOSE, answer)
    fake_model.respond(
        "produce", turn(calls=[("show_plan_card", {**CARD, "questions": [USUAL_QUESTION]})])
    )

    say(product_page_url)

    shown = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert not any(message.get("first_reply") for message in shown)
    assert _the_card(api, session_id)["questions"][2]["asks"] == USUAL_QUESTION["asks"]
    warnings = api.get(f"/api/sessions/{session_id}/warnings/").json()
    assert [warning["kind"] for warning in warnings].count("first_reply_failed") == 1
    assert len([request for request in fake_model.asked if request.purpose == PURPOSE]) == 1
    assert _chat_name(api, session_id) == messages.name_from(product_page_url)


def test_an_unusable_page_has_no_first_reply(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
) -> None:
    fake_model.respond("check_page", {"decision": "unreadable", "reason": "It is a login form."})
    fake_model.respond("produce", turn(says="Send the product page."))

    say(product_page_url)

    shown = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert [message for message in shown if message.get("wants_pasted_page")]
    assert not any(message.get("first_reply") for message in shown)
    assert not any(request.purpose == PURPOSE for request in fake_model.asked)


def test_a_provider_status_error_does_not_stop_the_ideas_card(
    fake_model: FakeModel,
    settings: Settings,
    httpserver: HTTPServer,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
) -> None:
    settings.OPENAI_BASE_URL = httpserver.url_for("/v1")
    httpserver.expect_oneshot_request("/v1/responses", method="POST").respond_with_json(
        {"error": {"message": "The selected model rejected the request", "code": "bad_request"}},
        status=400,
    )
    provider = OpenAIProvider()
    fake_model.answer_unscripted(
        PURPOSE, lambda request: provider.complete(request).output.model_dump()
    )
    fake_model.respond("check_page", READABLE)
    fake_model.respond("produce", turn(calls=[("show_plan_card", CARD)]))

    say(product_page_url)

    assert _the_card(api, session_id)["opening"] == CARD["opening"]
    warnings = api.get(f"/api/sessions/{session_id}/warnings/").json()
    assert [warning["kind"] for warning in warnings].count("first_reply_failed") == 1


def test_an_internal_first_reply_error_is_not_reported_as_a_provider_fallback(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(PURPOSE, RuntimeError("reply code stopped unexpectedly"))
    fake_model.respond("produce", turn(says="The read hit an error. Ask me to try again."))

    say(product_page_url)

    assert producer_turns() == 1
    warnings = api.get(f"/api/sessions/{session_id}/warnings/").json()
    [failure] = [warning for warning in warnings if warning["kind"] == "tool_failed"]
    assert "RuntimeError" in failure["text"]
    assert not any(warning["kind"] == "first_reply_failed" for warning in warnings)


@pytest.mark.parametrize(
    "owner_text",
    [
        "Hello",
        "Compare {} and https://example.com/other",
        "{},https://example.com/other",
        "[one]({})[two](https://example.com/other)",
    ],
)
def test_no_link_or_several_links_go_to_the_producer_first(
    owner_text: str, fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="Tell me which product you want to advertise."))

    say(owner_text.format(product_page_url))

    assert fake_model.turns_taken[0].purpose == "produce"
    assert not fake_model.asked
    assert not Job.objects.exists()


def test_an_existing_product_leaves_the_next_link_to_the_producer(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], session_id: str
) -> None:
    Job.start(Session.objects.get(pk=session_id), product_url="https://example.com/first")
    fake_model.respond("produce", turn(says="Please open a new chat for that product."))

    say(product_page_url)

    assert fake_model.turns_taken[0].purpose == "produce"
    assert not fake_model.asked
    assert Job.objects.get().product.product_url == "https://example.com/first"


def test_page_photo_work_finishes_while_the_first_reply_is_held(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    started, release = Event(), Event()
    url = f"/api/sessions/{session_id}/messages/"

    def held_reply() -> dict[str, str]:
        started.set()
        assert release.wait(25), "The page work stalled behind the first reply."
        return {"text": FIRST_REPLY}

    def send_link() -> None:
        try:
            sent = signed_in_client().post(url, {"text": shampoo_page_url}, format="json")
            assert sent.status_code == 201
        finally:
            connection.close()

    fake_model.respond("check_page", READABLE)
    fake_model.respond(PURPOSE, held_reply)
    fake_model.respond("produce", turn(calls=[("show_plan_card", CARD)]))
    with ThreadPoolExecutor(max_workers=1) as worker:
        sent = worker.submit(send_link)
        try:
            assert started.wait(15)
            until = monotonic() + 15
            while monotonic() < until:
                product = Job.objects.get(session_id=session_id).product
                if product.page_html_key:
                    break
                sleep(0.02)
            else:
                pytest.fail("The page and photos waited for the first reply.")
            assert {"marked", "product"} <= product.firecrawl["files"].keys()
            assert product.photos.exists()
            assert len(firecrawl.asked("marked")) == len(firecrawl.asked("product")) == 1
            assert producer_turns() == 0
            assert not any(message.get("first_reply") for message in api.get(url).json())
        finally:
            release.set()
        sent.result(timeout=15)

    assert _the_card(api, session_id)["opening"] == CARD["opening"]


def test_a_bad_big_read_keeps_finished_firecrawl_siblings_for_the_next_read(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    metadata = firecrawl.page_read["data"]["metadata"]
    original_status = metadata.get("statusCode", 200)
    metadata["statusCode"] = 404
    firecrawl.before_answer["marked"] = lambda: sleep(0.35)
    fake_model.respond("produce", turn(says="Send another link or paste the page."))

    say(shampoo_page_url)

    product = Job.objects.get(session_id=session_id).product
    assert not product.page_html_key
    assert {"marked", "product"} <= product.firecrawl["files"].keys()
    assert not any(request.purpose == PURPOSE for request in fake_model.asked)

    metadata["statusCode"] = original_status
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": shampoo_page_url, "target_seconds": None})]),
        turn(calls=[("show_plan_card", CARD)]),
    )
    say(shampoo_page_url)

    assert len(firecrawl.asked("page")) == 2
    assert len(firecrawl.asked("marked")) == len(firecrawl.asked("product")) == 1


def test_a_pasted_page_never_starts_a_link_read(
    fake_model: FakeModel, product_page_url: str, api: APIClient, session_id: str
) -> None:
    session = Session.objects.get(pk=session_id)
    Job.start(session, product_url=product_page_url)
    messages.add(
        session,
        role=Message.Role.NOTICE,
        text="Paste the page.",
        wants_pasted_page=True,
    )
    fake_model.respond("check_page", READABLE)
    fake_model.respond("produce", turn(says="I can use the pasted page."))

    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {
            "text": f"A stoneware mug. Holds 350 ml. Details: {product_page_url}",
            "photos": [SimpleUploadedFile("mug.png", photo(14), content_type="image/png")],
            "pasted_page": "true",
        },
        format="multipart",
    )

    assert sent.status_code == 201
    assert not any(request.purpose == PURPOSE for request in fake_model.asked)
    first = given_to_the_producer(1)
    assert not any(item.get("tool") == "read_page" for item in first)


@pytest.mark.parametrize("crash_on", [ModelCall, Message], ids=["receipt", "posted_reply"])
def test_a_restarted_read_keeps_one_first_reply_and_one_paid_call(
    crash_on: type[ModelCall] | type[Message],
    fake_model: FakeModel,
    shampoo_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
) -> None:
    fake_model.respond("check_page", READABLE)

    def reply_after_the_page_is_kept() -> dict[str, str]:
        until = monotonic() + 15
        while monotonic() < until:
            if Job.objects.get(session_id=session_id).product.page_html_key:
                return {"text": FIRST_REPLY}
            sleep(0.02)
        pytest.fail("The page must be kept before the simulated worker restart.")

    fake_model.respond(PURPOSE, reply_after_the_page_is_kept)
    fake_model.respond("produce", turn(calls=[("show_plan_card", CARD)]))

    def is_first_reply(instance: ModelCall | Message) -> bool:
        return (
            instance.purpose == PURPOSE if isinstance(instance, ModelCall) else instance.first_reply
        )

    with (
        the_worker_stops(post_save, crash_on, when=is_first_reply, after_commit=True),
        pytest.raises(WorkerStopped),
    ):
        say(shampoo_page_url)

    the_producer_died(session_id)
    tasks.restart_dead_producers()

    url = f"/api/sessions/{session_id}/messages/"
    shown = api.get(url).json()
    assert [message["text"] for message in shown if message.get("first_reply")] == [FIRST_REPLY]
    assert times_paid_for(PURPOSE) == 1
    assert _the_card(api, session_id)["opening"] == CARD["opening"]
    fake_model.respond("produce", turn(says="I already read that page."))
    say(shampoo_page_url)
    assert len([message for message in api.get(url).json() if message.get("first_reply")]) == 1
    assert times_paid_for(PURPOSE) == 1


@pytest.mark.parametrize(
    ("answered", "named"),
    [
        ("Insulated travel mug", "Insulated travel mug"),
        (
            '  "Insulated stainless steel travel mug\nwith leak-proof lid"  ',
            "Insulated stainless steel travel mug",
        ),
        ("\u201cTravel mug\u201d", "Travel mug"),
        ("'Travel mug'", "Travel mug"),
        ("\u2018Travel mug\u2019", "Travel mug"),
        ("\"'Travel mug'\"", "Travel mug"),
        ("Bob's travel mug", "Bob's travel mug"),
    ],
    ids=[
        "plain",
        "long_quoted_two_lines",
        "curly_quotes",
        "single_quotes",
        "curly_single_quotes",
        "single_inside_double",
        "apostrophe_kept",
    ],
)
def test_the_first_reply_names_the_chat_after_its_product(
    answered: str,
    named: str,
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(PURPOSE, {"text": FIRST_REPLY, "name": answered})
    fake_model.respond("produce", turn(calls=[("show_plan_card", CARD)]))

    say(product_page_url)

    assert _chat_name(api, session_id) == named
    shown = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert [message["text"] for message in shown if message.get("first_reply")] == [FIRST_REPLY]


@pytest.mark.parametrize("answer", [{"text": FIRST_REPLY}, {"text": FIRST_REPLY, "name": " \n "}])
def test_a_first_reply_without_a_name_keeps_the_chat_name_from_the_first_words(
    answer: dict[str, str],
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(PURPOSE, answer)
    fake_model.respond("produce", turn(calls=[("show_plan_card", CARD)]))

    say(product_page_url)

    assert _chat_name(api, session_id) == messages.name_from(product_page_url)
    shown = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert [message["text"] for message in shown if message.get("first_reply")] == [FIRST_REPLY]


@pytest.mark.parametrize(
    ("idea_title", "picks", "suffix"),
    [
        ("Fits the cup holder", [1], "Fits the cup holder"),
        ("Fits the cup holder", [2, 0, 1], "Ten-year guarantee + 2 more"),
        (
            "A mug that fits in every cup holder on the drive",
            [1],
            "A mug that fits in every cup holder on",
        ),
    ],
)
def test_the_first_idea_adds_its_title_to_the_product_name(
    idea_title: str,
    picks: list[int],
    suffix: str,
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(PURPOSE, {"text": FIRST_REPLY, "name": "Insulated travel mug"})
    first, second, third = CARD["ideas"]
    card = {**CARD, "ideas": [first, {**second, "title": idea_title}, third]}
    fake_model.respond("produce", turn(calls=[("show_plan_card", card)]))
    say(product_page_url)
    assert _chat_name(api, session_id) == "Insulated travel mug"

    fake_model.respond("produce", turn(says="I’ll plan the ad."))
    picked = _answer(api, session_id, _the_card(api, session_id)["id"], ideas=picks)

    assert picked.status_code == 201, picked.json()
    assert picked.json()["session"]["name"] == f"Insulated travel mug · {suffix}"
    assert _chat_name(api, session_id) == f"Insulated travel mug · {suffix}"


@pytest.mark.parametrize("rename_before_first_reply", [True, False])
def test_a_name_the_owner_typed_is_kept_over_automatic_names(
    rename_before_first_reply: bool,
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
) -> None:
    # Even an explicit rename to the exact automatic name is the owner's choice.
    name = (
        messages.name_from(product_page_url)
        if rename_before_first_reply
        else "Insulated travel mug"
    )
    if rename_before_first_reply:
        renamed = api.patch(f"/api/sessions/{session_id}/", {"name": name}, format="json")
        assert renamed.status_code == 200
    fake_model.respond("check_page", READABLE)
    fake_model.respond(PURPOSE, {"text": FIRST_REPLY, "name": "Insulated travel mug"})
    fake_model.respond("produce", turn(calls=[("show_plan_card", CARD)]))

    say(product_page_url)
    if not rename_before_first_reply:
        renamed = api.patch(f"/api/sessions/{session_id}/", {"name": name}, format="json")
        assert renamed.status_code == 200

    assert _chat_name(api, session_id) == name
    fake_model.respond("produce", turn(says="I’ll plan the ad."))
    assert _answer(api, session_id, _the_card(api, session_id)["id"], ideas=[1]).status_code == 201
    assert _chat_name(api, session_id) == name


def test_a_copied_chat_keeps_its_copy_name_over_the_first_reply_name(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
) -> None:
    fake_model.respond("produce", turn(says="Send me the product link."))
    say("Hello")
    copied = api.post(f"/api/sessions/{session_id}/copy/")
    assert copied.status_code == 201, copied.json()
    copy_id = copied.json()["id"]
    fake_model.respond("check_page", READABLE)
    fake_model.respond(PURPOSE, {"text": FIRST_REPLY, "name": "Insulated travel mug"})
    fake_model.respond("produce", turn(calls=[("show_plan_card", CARD)]))

    sent = api.post(f"/api/sessions/{copy_id}/messages/", {"text": product_page_url}, format="json")

    assert sent.status_code == 201, sent.json()
    assert Message.objects.filter(session_id=copy_id, first_reply=True).exists()
    assert _chat_name(api, copy_id) == "Copy of Hello"
    fake_model.respond("produce", turn(says="I’ll plan the ad."))
    assert _answer(api, copy_id, _the_card(api, copy_id)["id"], ideas=[1]).status_code == 201
    assert _chat_name(api, copy_id) == "Copy of Hello"


def _chat_name(api: APIClient, session_id: str) -> str:
    """The name the next poll's header carries, as the session list reads it."""
    return unquote(api.get(f"/api/sessions/{session_id}/messages/").headers["X-Session-Name"])


def test_the_regression_runner_waits_for_the_ideas_card_before_choosing(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
) -> None:
    store, scenario = saved_scenario
    fake_model.respond("check_page", READABLE)
    fake_model.respond(PURPOSE, {"text": "This is a shampoo. Three ideas are on the way."})
    fake_model.respond(
        "produce",
        turn(calls=[("show_plan_card", REGRESSION_CARD)]),
        turn(calls=[("write_plan", eval_plan()), ("create_person", {})]),
    )
    ledger = SpendLedger(store.run_dir("first-reply") / "spend.json", Decimal("5"), pacing=False)

    result = run_scenario(
        store,
        "first-reply",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="test-database",
    )

    assert result.status == "done", result.reason
    assert result.job_id is not None
    job = Job.objects.get(pk=result.job_id)
    assert job.session is not None
    [first_reply, card, choice, receipt] = job.session.messages.filter(
        Q(first_reply=True) | Q(plan_card__isnull=False) | Q(answers_plan_card__isnull=False)
    )
    assert first_reply.first_reply and card.plan_card_id == choice.answers_plan_card_id
    assert receipt.role == Message.Role.AGENT and receipt.answers_plan_card_id == card.plan_card_id
