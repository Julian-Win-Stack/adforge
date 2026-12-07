"""The Producer reads a plain owner message between a turn's tool calls (spec #1357): the
calls of the turn not started yet are skipped, and the next model call reads the message."""

from collections.abc import Callable
from typing import Any

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from agents import cut
from agents.loop import MID_WORK, SYSTEM_NOTE
from agents.models import ToolCall
from agents.producer import PRODUCER
from chat import messages, waiting_messages
from chat.models import Message, Session
from gateway.fake import FakeModel, meanwhile, turn
from jobs.models import SceneStep

from .conftest import HeldSteps, chat, given_to_the_producer, producer_turns, results_of
from .test_pause import scene_call
from .test_producer_messages import what_the_user_said
from .test_send_now import lines_before, send_now, write

pytestmark = [pytest.mark.django_db(transaction=True)]

WHY = "Scene 1 opens the ad."
READ = ("read_ad", {"scene": None, "why": WHY})


def written_on_read(
    monkeypatch: pytest.MonkeyPatch, on: int, happens: Callable[[], object]
) -> None:
    """While the `on`th read_ad call (from 1) runs, `happens` happens."""
    read_ad = next(tool for tool in PRODUCER.tools if tool.name == "read_ad")
    reading = read_ad.run
    count = 0

    def reading_and_writing(self: Any, call: ToolCall) -> Any:
        nonlocal count
        count += 1
        if count == on:
            happens()
        return reading(self, call)

    monkeypatch.setattr(read_ad, "run", reading_and_writing)


def test_an_owner_message_during_the_second_of_three_calls_skips_the_third_and_is_read_next(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written_on_read(monkeypatch, 2, lambda: write(api, session_id, "Make it calmer."))
    fake_model.respond(
        "produce",
        turn(says="Reading, then drawing.", calls=[READ, READ, scene_call(1, WHY)]),
        turn(says="Calmer it is."),
    )

    say("Read the ad and make scene 1")

    # The call running as the owner wrote finished and kept its result.
    read = results_of("read_ad")
    assert len(read) == 2
    assert not any(each.startswith(("Refused", "Not run")) for each in read)
    # The call not started yet was answered as not run, and started nothing.
    assert results_of("draw_scene_picture") == [cut.OWNER_WROTE_NOT_RUN]
    assert not SceneStep.objects.exists()
    # The next model call read the message, with the mid-work line before it.
    assert ("agent", "Reading, then drawing.") in chat(api, session_id)
    assert chat(api, session_id)[-1] == ("agent", "Calmer it is.")
    given = given_to_the_producer(producer_turns())
    assert what_the_user_said(given)[-1] == "Make it calmer."
    assert lines_before(given, "Make it calmer.") == [f"{SYSTEM_NOTE} {MID_WORK}"]
    # Not a cut: no Pause or Send now wording.
    assert cut.NOT_RUN not in results_of("draw_scene_picture")
    assert cut.SEND_NOW_NOT_RUN not in results_of("draw_scene_picture")


def test_an_owner_message_while_the_model_call_is_out_runs_none_of_its_calls(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        meanwhile(
            lambda: write(api, session_id, "Wait, use the blue mug."),
            turn(says="Reading, then drawing.", calls=[READ, scene_call(1, WHY)]),
        ),
        turn(says="The blue mug, then."),
    )
    turns = producer_turns()

    say("Read the ad and make scene 1")

    assert results_of("read_ad") == [cut.OWNER_WROTE_NOT_RUN]
    assert results_of("draw_scene_picture") == [cut.OWNER_WROTE_NOT_RUN]
    assert not SceneStep.objects.exists()
    # That turn's reply was already shown, and stays.
    assert ("agent", "Reading, then drawing.") in chat(api, session_id)
    assert chat(api, session_id)[-1] == ("agent", "The blue mug, then.")
    assert producer_turns() == turns + 2
    given = given_to_the_producer(producer_turns())
    assert what_the_user_said(given)[-1] == "Wait, use the blue mug."
    assert lines_before(given, "Wait, use the blue mug.") == [f"{SYSTEM_NOTE} {MID_WORK}"]


def test_with_no_owner_message_every_call_of_the_turn_runs_in_order(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        turn(says="Reading, then drawing.", calls=[READ, READ, scene_call(1, WHY)]),
        turn(says="Drawing."),
    )

    say("Read the ad and make scene 1")

    asked = list(ToolCall.objects.filter(agent="producer").order_by("id"))[-3:]
    assert [call.tool for call in asked] == ["read_ad", "read_ad", "draw_scene_picture"]
    started = [call.started_at for call in asked]
    assert None not in started
    assert started == sorted(at for at in started if at is not None)
    assert cut.OWNER_WROTE_NOT_RUN not in [call.result for call in asked]
    assert SceneStep.objects.filter(tool_call=asked[-1]).exists()


def test_send_now_during_a_batch_keeps_its_own_not_run_and_line(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written_on_read(
        monkeypatch, 1, lambda: send_now(api, session_id, write(api, session_id, "Calmer."))
    )
    fake_model.respond(
        "produce",
        turn(says="Reading, then drawing.", calls=[READ, scene_call(1, WHY)]),
        turn(says="Calmer, then."),
    )

    say("Read the ad and make scene 1")

    assert results_of("draw_scene_picture") == [cut.SEND_NOW_NOT_RUN]
    assert not SceneStep.objects.exists()
    given = given_to_the_producer(producer_turns())
    lines = lines_before(given, "Calmer.")
    assert len(lines) == 1
    assert "draw_scene_picture for scene 1" in lines[0]


def test_a_pasted_page_sent_during_a_batch_does_not_stop_it(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def pasted() -> None:
        page = messages.add(
            Session.objects.get(pk=session_id), role=Message.Role.USER, text="A page. " * 20
        )
        Message.objects.filter(pk=page.pk).update(pasted_page=True)

    written_on_read(monkeypatch, 1, pasted)
    fake_model.respond(
        "produce",
        turn(says="Reading, then drawing.", calls=[READ, scene_call(1, WHY)]),
        turn(says="Drawing."),
    )

    say("Read the ad and make scene 1")

    [drawn] = ToolCall.objects.filter(tool="draw_scene_picture")
    assert drawn.result != cut.OWNER_WROTE_NOT_RUN
    assert SceneStep.objects.filter(tool_call=drawn).exists()


@override_settings(MAX_TOOL_CALLS_PER_MESSAGE=2)
def test_a_skipped_call_asked_for_again_after_the_message_runs(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written_on_read(monkeypatch, 2, lambda: write(api, session_id, "Go on with scene 1."))
    fake_model.respond(
        "produce",
        turn(says="Reading, then drawing.", calls=[READ, READ, scene_call(1, WHY)]),
        turn(says="Drawing scene 1.", calls=[READ, scene_call(1, WHY)]),
        turn(says="Drawing."),
    )

    say("Read the ad and make scene 1")

    first, again = ToolCall.objects.filter(tool="draw_scene_picture").order_by("id")
    assert first.result == cut.OWNER_WROTE_NOT_RUN
    assert not again.result.startswith(("Refused", "Not run"))
    assert SceneStep.objects.filter(tool_call=again).exists()


def test_an_owner_message_a_check_also_took_still_stops_the_batch(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def written_and_taken() -> None:
        write(api, session_id, "Make it calmer.")
        waiting_messages.read_for_check(Session.objects.get(pk=session_id), owner_only=True)

    written_on_read(monkeypatch, 1, written_and_taken)
    fake_model.respond(
        "produce",
        turn(says="Reading, then drawing.", calls=[READ, scene_call(1, WHY)]),
        turn(says="Calmer it is."),
    )

    say("Read the ad and make scene 1")

    assert results_of("draw_scene_picture") == [cut.OWNER_WROTE_NOT_RUN]
    assert not SceneStep.objects.exists()
    assert what_the_user_said(given_to_the_producer(producer_turns()))[-1] == "Make it calmer."
