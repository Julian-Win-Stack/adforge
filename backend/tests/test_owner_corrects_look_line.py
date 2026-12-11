"""The shop owner sees the look line with the first plan card, once per chat, and the Producer
corrects the parts the owner says are wrong (jobs.product_look, #1558). Outside calls faked."""

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.models import ToolCall
from chat.models import Message, Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import ModelRequest, UnusableReply
from jobs import notices, product_card, product_look
from jobs.models import Job, Product

from .conftest import LOOK_WRITTEN, HeldSteps, ScriptedProducer, handoffs, results_of
from .test_one_agent_scene_pictures import draw, saved_plan  # noqa: F401
from .test_plan_card import CARD, _card_shown
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

LOOK = product_look.joined(product_look.LookParts.model_validate(LOOK_WRITTEN))
SHOWN_START = "How I read your product from its photos"


def owner_look_messages(session_id: str) -> list[Message]:
    return list(
        Message.objects.filter(
            session_id=session_id, role=Message.Role.NOTICE, text__startswith=SHOWN_START
        )
    )


def seen_by_the_owner(api: APIClient, session_id: str) -> list[str]:
    shown = api.get(f"/api/sessions/{session_id}/messages/").json()
    return [m["text"] for m in shown if m["role"] == "notice" and m["text"].startswith(SHOWN_START)]


def eventually(check: Callable[[], bool], seconds: float = 15) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.02)
    pytest.fail("It never happened")


def look_settled() -> Product:
    eventually(
        lambda: Product.objects.filter(
            product_look_status__in=(product_look.READY, product_look.FAILED)
        ).exists()
    )
    return Product.objects.get()


@pytest.fixture
def showing_waited_for(
    fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ThreadPoolExecutor]:
    """The background showing runs in a real pool, joined before the test database goes (set
    after the fake model's fixture, which runs it at once)."""
    pool = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(product_look, "_showing", pool)
    yield pool
    pool.shutdown(wait=True)


# --- Seeing it ---------------------------------------------------------------------------------


@pytest.mark.usefixtures("producer_starts_page_read", "showing_waited_for")
def test_the_owner_sees_the_look_line_once_with_the_first_plan_card(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    showing_waited_for: ThreadPoolExecutor,
) -> None:
    _card_shown(producer, product_page_url)
    look_settled()
    eventually(lambda: len(owner_look_messages(session_id)) == 1)

    [shown] = seen_by_the_owner(api, session_id)
    assert shown == product_look.OWNER_LINE.format(look=LOOK)
    assert shown.startswith(
        "How I read your product from its photos (I add this to every picture I draw of it; "
        "tell me if anything is wrong and I'll fix it):\n"
    )
    [message] = owner_look_messages(session_id)
    assert message.level == Message.Level.INFO

    # A second card, and a second ad in the chat, post no second message.
    producer.told(
        "Show me other ideas.",
        turn(calls=[("show_plan_card", {**CARD, "why": "New ideas."})]),
    )
    Job.start(Session.objects.get(pk=session_id))
    product_look.show_with_the_plan(Job.objects.order_by("-number").first())  # type: ignore[arg-type]
    showing_waited_for.shutdown(wait=True)
    assert len(owner_look_messages(session_id)) == 1


@pytest.mark.usefixtures("producer_starts_page_read", "showing_waited_for")
def test_the_plan_card_does_not_wait_for_the_look_line_and_the_message_follows_it(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writing = threading.Event()
    release = threading.Event()

    def slow_writer(_: ModelRequest[Any]) -> dict[str, Any]:
        writing.set()
        assert release.wait(30)
        return LOOK_WRITTEN

    producer.fake_model.answer_unscripted(product_look.PURPOSE, slow_writer)
    writer = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(product_look, "_writing", writer)
    try:
        _card_shown(producer, product_page_url)
        assert writing.wait(10)
        # The card is shown while the look line is still being written.
        assert ToolCall.objects.get(tool="show_plan_card").answer != "refused"
        assert api.get(f"/api/sessions/{session_id}/messages/").json()[-1]["plan_card"]
        assert Product.objects.get().product_look_status == product_look.PENDING
        assert not owner_look_messages(session_id)
    finally:
        release.set()
        writer.shutdown(wait=True)

    eventually(lambda: len(owner_look_messages(session_id)) == 1)
    assert seen_by_the_owner(api, session_id) == [product_look.OWNER_LINE.format(look=LOOK)]
    assert ModelCall.objects.filter(purpose=product_look.PURPOSE).count() == 1


@pytest.mark.usefixtures("producer_starts_page_read", "showing_waited_for")
def test_a_look_line_that_failed_posts_no_message(
    producer: ScriptedProducer,
    product_page_url: str,
    session_id: str,
    showing_waited_for: ThreadPoolExecutor,
) -> None:
    def refuse(_: Any) -> dict[str, Any]:
        raise UnusableReply("The writer couldn't answer.", input_tokens=1, output_tokens=1)

    producer.fake_model.answer_unscripted(product_look.PURPOSE, refuse)
    _card_shown(producer, product_page_url)
    assert look_settled().product_look_status == product_look.FAILED
    showing_waited_for.shutdown(wait=True)
    assert not owner_look_messages(session_id)
    assert not Message.objects.filter(session_id=session_id, text__contains=SHOWN_START).exists()


# --- Correcting it -----------------------------------------------------------------------------


def corrected(
    fake_model: FakeModel, say: Callable[..., None], message: str, *changes: dict[str, str]
) -> str:
    fake_model.respond(
        "produce",
        turn(calls=[("correct_product_card", {"line": "look", "look_parts": list(changes)})]),
        turn(says="Fixed."),
    )
    say(message)
    return results_of("correct_product_card")[-1]


def saved() -> dict[str, Any]:
    parts = product_look.saved_parts(Product.objects.get())
    assert parts is not None
    return parts.model_dump()


WRITTEN = {name: LOOK_WRITTEN[name] for name in product_look.LookParts.model_fields}


@pytest.mark.usefixtures("saved_plan")
def test_correcting_one_part_changes_only_it_and_the_next_drawing_carries_it(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    product_look.ensure(Job.objects.get())
    new_join = "the handle joins the side at one point only, at the top"
    result = corrected(
        fake_model,
        say,
        "No, the handle is only attached at the top.",
        {"part": "joins", "text": new_join},
    )

    assert not result.startswith("Refused")
    assert saved() == {**WRITTEN, "joins": new_join}
    product = Product.objects.get()
    assert product.product_look_status == product_look.READY
    assert product.product_look == product_look.joined(
        product_look.LookParts.model_validate({**WRITTEN, "joins": new_join})
    )
    assert product_card.look_for_producer(product) in result
    assert f"How the parts join: {new_join}." in result

    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")
    steps.run_held()
    prompt = str(handoffs("draw_scene_picture")[-1]["prompt"])
    assert product_look.DRAWING_LINE.format(look=product.product_look) in prompt


@pytest.mark.usefixtures("saved_plan")
def test_two_parts_change_together_and_anything_else_can_be_filled_then_emptied(
    fake_model: FakeModel, say: Callable[..., None]
) -> None:
    product_look.ensure(Job.objects.get())
    corrected(
        fake_model,
        say,
        "It's matte, and it has a small chip mark on the rim on purpose.",
        {"part": "edges_and_surface", "text": "a rounded rim and a matte glaze, not glossy"},
        {"part": "Anything else", "text": "a small chip mark on the rim, made on purpose"},
    )
    assert saved() == {
        **WRITTEN,
        "edges_and_surface": "a rounded rim and a matte glaze, not glossy",
        "anything_else": "a small chip mark on the rim, made on purpose",
    }
    assert "Anything else: a small chip mark on the rim, made on purpose." in (
        Product.objects.get().product_look
    )

    corrected(fake_model, say, "Forget the chip.", {"part": "anything_else", "text": ""})
    assert saved()["anything_else"] == ""
    assert "Anything else:" not in Product.objects.get().product_look


@pytest.mark.usefixtures("saved_plan")
def test_no_part_an_unknown_part_or_a_blank_part_is_refused_with_a_plain_line(
    fake_model: FakeModel, say: Callable[..., None]
) -> None:
    product_look.ensure(Job.objects.get())
    tool = "correct_product_card"
    fake_model.respond(
        "produce",
        turn(calls=[(tool, {"line": "look", "look_parts": []})]),
        turn(calls=[(tool, {"line": "look", "look_parts": [{"part": "shine", "text": "x"}]})]),
        turn(calls=[(tool, {"line": "look", "look_parts": [{"part": "joins", "text": "  "}]})]),
        turn(says="Sorry."),
    )
    say("The handle looks wrong.")

    empty, unknown, blank = results_of(tool)
    assert all(result.startswith("Refused:") for result in (empty, unknown, blank))
    assert "no part" in empty
    assert "'shine' is not a part of the look line" in unknown and "joins" in unknown
    assert "new words" in blank and "Anything else" in blank
    assert saved() == WRITTEN


@pytest.mark.usefixtures("saved_plan")
def test_a_correction_made_while_the_look_line_is_written_is_kept_after_the_write(
    fake_model: FakeModel, say: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    writing = threading.Event()
    release = threading.Event()

    def slow_writer(_: ModelRequest[Any]) -> dict[str, Any]:
        writing.set()
        assert release.wait(30)
        return LOOK_WRITTEN

    fake_model.answer_unscripted(product_look.PURPOSE, slow_writer)
    writer = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(product_look, "_writing", writer)
    product_look.start(Job.objects.get())
    assert writing.wait(10)
    assert Product.objects.get().product_look_status == product_look.PENDING

    asked = threading.Event()
    ensure = product_look.ensure

    def asked_while_writing(job: Job) -> str:
        asked.set()
        return ensure(job)

    monkeypatch.setattr(product_look, "ensure", asked_while_writing)

    def release_once_asked() -> None:
        if asked.wait(20):
            release.set()

    releaser = threading.Thread(target=release_once_asked)
    releaser.start()
    try:
        corrected(fake_model, say, "It's blue.", {"part": "colour_and_material", "text": "blue"})
    finally:
        release.set()
        releaser.join()
        writer.shutdown(wait=True)

    assert asked.is_set()
    assert saved() == {**WRITTEN, "colour_and_material": "blue"}
    assert Product.objects.get().product_look_status == product_look.READY
    assert ModelCall.objects.filter(purpose=product_look.PURPOSE).count() == 1


@pytest.mark.usefixtures("saved_plan")
def test_a_product_with_no_look_line_says_so_plainly(
    fake_model: FakeModel, say: Callable[..., None]
) -> None:
    Product.objects.update(product_look_status=product_look.FAILED)
    result = corrected(fake_model, say, "It's blue.", {"part": "colour_and_material", "text": "b"})
    assert result.startswith("Refused:") and "no look line" in result


def test_the_owner_kind_is_shown_and_is_not_a_failure() -> None:
    kind = notices.PRODUCT_LOOK_SHOWN
    assert kind.for_owner and not kind.failure and not kind.asks and kind.product_wide
