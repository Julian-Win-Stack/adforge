"""The Producer can compact a large conversation before its next turn."""

from collections.abc import Callable
from io import BytesIO
from unittest.mock import MagicMock

import PIL.Image
import pytest
from django.db.models.signals import post_save
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ProducerSummary, RefusedPicture, SystemNote, ToolCall
from agents.producer_summary import SUMMARIZING_LINE
from agents.tasks import restart_dead_producers
from chat.models import Message, Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, ModelRequestFailed, Said, Summary, ToolUse
from jobs import notices

from .conftest import chat, recorded
from .test_producer_restarts import (
    WorkerStopped,
    the_producer_died,
    the_worker_stops,
)
from .test_producer_summary import _BLOCK, _READ, _summary_reply, _work

pytestmark = pytest.mark.django_db(transaction=True)


def test_the_next_turn_compacts_at_800000_input_tokens(
    fake_model: FakeModel, say: Callable[..., None], anthropic_client: MagicMock
) -> None:
    fake_model.INPUT_TOKENS = 1_000
    _work(fake_model, *([_READ] * 16))
    say("Work through the ad details.")
    before = fake_model.turns_taken[-1].handoff.conversation
    # Build the long conversation first, then make only its final turn large.
    fake_model.INPUT_TOKENS = 800_000
    fake_model.respond("produce", turn(says="The details are ready."))
    say("Tell me where we are.")

    create = anthropic_client.beta.messages.create
    create.return_value = _summary_reply(_BLOCK)
    fake_model.INPUT_TOKENS = 1_000
    fake_model.respond("produce", turn(says="I can make that change."))
    say("Make the headline shorter.")

    create.assert_called_once()
    [attempt] = ProducerSummary.objects.all()
    assert attempt.reason == "safety_line" and attempt.outcome == ProducerSummary.Outcome.SAVED
    assert attempt.input_tokens_before == 800_000
    history = fake_model.turns_taken[-1].handoff.conversation
    assert isinstance(history[0], Summary) and history[0].block == _BLOCK
    kept_calls = [item for item in history if isinstance(item, ToolUse)]
    original_calls = [item for item in before if isinstance(item, ToolUse)]
    # The two replies since the tool calls are also assistant messages in the kept tail.
    assert kept_calls == original_calls[-10:]


def _saved_tool_turns(session: Session, count: int = 14) -> None:
    for number in range(count):
        ToolCall.objects.create(
            session=session,
            agent="producer",
            tool="read_earlier_call",
            call_id=f"call_history_{number}",
            arguments={"call_id": "first_call"},
            reasoning_items=[{"type": "thinking", "thinking": "Checking.", "signature": "signed"}],
            result="The earlier call was checked.",
            finished_at=timezone.now(),
        )


def _pictures(start: int, stop: int) -> list[dict[str, str]]:
    png = BytesIO()
    PIL.Image.new("RGB", (2, 2)).save(png, format="PNG")
    return [
        {
            "label": f"Picture {number}",
            "key": file_store.save(f"reference-{number}.png", png.getvalue()),
        }
        for number in range(start, stop)
    ]


@pytest.mark.parametrize(
    ("previous_tokens", "picture_count", "should_summarize"),
    [(799_999, 500, False), (300_000, 501, True), (None, 501, True)],
)
def test_the_next_turn_compacts_only_when_the_picture_count_exceeds_500(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    anthropic_client: MagicMock,
    previous_tokens: int | None,
    picture_count: int,
    should_summarize: bool,
) -> None:
    session = Session.objects.get(pk=session_id)
    SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.NUDGE,
        text="Photos from before the plans.",
        pictures=_pictures(0, 2),
        read_at=timezone.now(),
    )
    _saved_tool_turns(session, count=12 if previous_tokens is None else 14)
    if previous_tokens is not None:
        fake_model.INPUT_TOKENS = previous_tokens
        fake_model.respond("produce", turn(says="The plans are ready."))
        say("Tell me where we are.")
    SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.NUDGE,
        text="New photos for the next scene.",
        pictures=_pictures(2, picture_count),
    )

    create = anthropic_client.beta.messages.create
    create.return_value = _summary_reply(_BLOCK)
    anthropic_client.files.upload.return_value.id = "file_reference"
    fake_model.INPUT_TOKENS = 1_000
    fake_model.respond("produce", turn(says="I have the new reference photos."))
    say("Use these in the next scene.")

    request = fake_model.turns_taken[-1]
    if should_summarize:
        create.assert_called_once()
        assert isinstance(request.handoff.conversation[0], Summary)
        assert len(request.images) == 499
        attempt = ProducerSummary.objects.get(session=session)
        assert (attempt.after_turn_id is None) == (previous_tokens is None)
    else:
        create.assert_not_called()
        assert len(request.images) == 500


def test_a_failed_safety_summary_keeps_the_history_and_is_asked_once_per_turn_start(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    anthropic_client: MagicMock,
    settings: Settings,
) -> None:
    session = Session.objects.get(pk=session_id)
    _saved_tool_turns(session)
    fake_model.INPUT_TOKENS = 800_000
    fake_model.respond("produce", turn(says="The plans are ready."))
    say("Tell me where we are.")
    original = fake_model.turns_taken[-1].handoff.conversation

    create = anthropic_client.beta.messages.create
    create.return_value = _summary_reply()
    settings.PRODUCER_FILTER_RETRY_SECONDS = [0]
    fake_model.INPUT_TOKENS = 1_000
    fake_model.respond(
        "produce",
        BlockedBySafetyFilter("content_policy_violation"),
        turn(says="I can make that change."),
    )
    say("Make the headline shorter.")

    # The filter's retry starts the turn afresh, so the failed summary is asked for again.
    assert create.call_count == 2
    [attempt] = ProducerSummary.objects.all()
    assert attempt.outcome == ProducerSummary.Outcome.FAILED
    assert len(recorded(api, session_id, kind=notices.CLAUDE_SUMMARY_FAILED.name)) == 2
    for request in fake_model.turns_taken[-2:]:
        assert request.handoff.conversation[: len(original)] == original


def test_a_failed_safety_summary_is_tried_again_on_the_next_turn(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    anthropic_client: MagicMock,
) -> None:
    session = Session.objects.get(pk=session_id)
    _saved_tool_turns(session)
    fake_model.INPUT_TOKENS = 800_000
    fake_model.respond("produce", turn(says="The plans are ready."))
    say("Tell me where we are.")
    create = anthropic_client.beta.messages.create
    create.return_value = _summary_reply()
    # Claude refuses the over-long request, so the chat has no newer successful turn.
    fake_model.respond("produce", ModelRequestFailed("prompt is too long: 1000123 tokens"))
    say("Make the headline shorter.")
    [attempt] = ProducerSummary.objects.all()
    assert attempt.outcome == ProducerSummary.Outcome.FAILED
    failed_call = attempt.model_call

    create.return_value = _summary_reply(_BLOCK)
    fake_model.INPUT_TOKENS = 1_000
    fake_model.respond("produce", turn(says="I can make that change."))
    say("Are you still there?")

    assert create.call_count == 2
    attempt.refresh_from_db()
    assert attempt.outcome == ProducerSummary.Outcome.SAVED
    assert attempt.model_call is not None and attempt.model_call != failed_call
    assert failed_call is not None and failed_call.decision == ProducerSummary.Outcome.FAILED
    history = fake_model.turns_taken[-1].handoff.conversation
    assert isinstance(history[0], Summary) and history[0].block == _BLOCK
    assert chat(api, session_id)[-1] == ("agent", "I can make that change.")


def test_a_safety_summary_notices_when_the_kept_history_still_has_too_many_pictures(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    anthropic_client: MagicMock,
    settings: Settings,
) -> None:
    settings.PRODUCER_SUMMARY_SAFETY_PICTURES = 2
    session = Session.objects.get(pk=session_id)
    _saved_tool_turns(session)
    fake_model.respond("produce", turn(says="The plans are ready."))
    say("Tell me where we are.")
    SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.NUDGE,
        text="New photos for the next scene.",
        pictures=_pictures(0, 3),
    )

    create = anthropic_client.beta.messages.create
    create.return_value = _summary_reply(_BLOCK)
    fake_model.respond("produce", turn(says="I have the new reference photos."))
    say("Use these in the next scene.")

    create.assert_called_once()
    request = fake_model.turns_taken[-1]
    assert isinstance(request.handoff.conversation[0], Summary)
    assert len(request.images) == 3
    [notice] = recorded(api, session_id, kind=notices.CLAUDE_SUMMARY_FAILED.name)
    assert "still has 3 pictures" in notice[1]


def test_a_restart_reuses_a_paid_turn_before_considering_a_safety_summary(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    anthropic_client: MagicMock,
) -> None:
    _saved_tool_turns(Session.objects.get(pk=session_id))
    fake_model.INPUT_TOKENS = 800_000
    fake_model.respond("produce", turn(says="The ready version is red."))
    paid = the_worker_stops(
        post_save,
        ModelCall,
        when=lambda call: call.purpose == "produce" and call.outcome == ModelCall.Outcome.SUCCEEDED,
    )
    with paid, pytest.raises(WorkerStopped):
        say("Tell me which version is ready.")
    the_producer_died(session_id)
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)

    restart_dead_producers()

    anthropic_client.beta.messages.create.assert_not_called()
    assert len(fake_model.turns_taken) == 1
    assert chat(api, session_id)[-1] == ("agent", "The ready version is red.")


def test_a_restart_recovers_a_paid_picture_refusal_retry_before_compacting(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    anthropic_client: MagicMock,
) -> None:
    session = Session.objects.get(pk=session_id)
    _saved_tool_turns(session)
    [first] = _pictures(0, 1)
    SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.NUDGE,
        text="Two references to the same picture.",
        pictures=[first, {**first, "label": "Picture from another reference"}],
    )
    fake_model.INPUT_TOKENS = 800_000
    fake_model.respond(
        "produce",
        BlockedBySafetyFilter("content_policy_violation"),
        turn(says="I can use the text reference."),
    )
    paid = the_worker_stops(
        post_save,
        ModelCall,
        when=lambda call: call.purpose == "produce" and call.outcome == ModelCall.Outcome.SUCCEEDED,
    )
    with paid, pytest.raises(WorkerStopped):
        say("Use these references.")
    assert not RefusedPicture.objects.filter(session=session).exists()
    [refused, retried] = fake_model.turns_taken
    assert len(refused.images) == 1 and not retried.images
    the_producer_died(session_id)
    create = anthropic_client.beta.messages.create
    create.return_value = _summary_reply(_BLOCK)

    restart_dead_producers()

    assert create.call_count == 0
    assert len(fake_model.turns_taken) == 2
    assert RefusedPicture.objects.get(session=session).key == first["key"]
    assert chat(api, session_id)[-1] == ("agent", "I can use the text reference.")


def test_an_oversized_first_request_without_a_cut_records_a_notice_and_continues(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    anthropic_client: MagicMock,
    settings: Settings,
) -> None:
    settings.PRODUCER_SUMMARY_SAFETY_PICTURES = 2
    session = Session.objects.get(pk=session_id)
    SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.NUDGE,
        text="Photos for the first scene.",
        pictures=_pictures(0, 3),
    )
    fake_model.respond("produce", turn(says="I have the reference photos."))

    say("Use these in the first scene.")

    anthropic_client.beta.messages.create.assert_not_called()
    [request] = fake_model.turns_taken
    assert len(request.images) == 3
    attempt = ProducerSummary.objects.get(session=session)
    assert attempt.after_turn_id is None and attempt.outcome == ProducerSummary.Outcome.NO_CUT
    assert len(recorded(api, session_id, kind=notices.CLAUDE_SUMMARY_FAILED.name)) == 1


def test_a_pause_during_a_safety_summary_discards_it_without_starting_the_turn(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    anthropic_client: MagicMock,
    settings: Settings,
) -> None:
    settings.CUT_POLL_SECONDS = 60
    session = Session.objects.get(pk=session_id)
    _saved_tool_turns(session)
    fake_model.INPUT_TOKENS = 800_000
    fake_model.respond("produce", turn(says="The plans are ready."))
    say("Tell me where we are.")
    create = anthropic_client.beta.messages.create

    def summarize(**_: object) -> object:
        response = api.post(f"/api/sessions/{session_id}/pause/", {}, format="json")
        assert response.status_code == 200, response.json()
        return _summary_reply(_BLOCK)

    create.side_effect = summarize
    fake_model.respond("produce", turn(says="I can make that change."))
    say("Make the headline shorter.")

    create.assert_called_once()
    attempt = ProducerSummary.objects.get(session=session)
    assert attempt.outcome == ProducerSummary.Outcome.DISCARDED
    assert len(fake_model.turns_taken) == 1
    assert len(recorded(api, session_id, kind=notices.TURN_CUT.name)) == 1


@pytest.mark.parametrize("send_now", [False, True], ids=["message", "send_now"])
def test_a_safety_summary_that_finishes_after_the_owner_wrote_is_kept(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    anthropic_client: MagicMock,
    settings: Settings,
    send_now: bool,
) -> None:
    settings.CUT_POLL_SECONDS = 60
    session = Session.objects.get(pk=session_id)
    _saved_tool_turns(session)
    fake_model.INPUT_TOKENS = 800_000
    fake_model.respond("produce", turn(says="The plans are ready."))
    say("Tell me where we are.")
    create = anthropic_client.beta.messages.create

    def summarize(**_: object) -> object:
        for text in ("Are you still working on it?", "Hello?"):
            sent = api.post(f"/api/sessions/{session_id}/messages/", {"text": text}, format="json")
            assert sent.status_code == 201, sent.json()
        if send_now:
            seq = sent.json()["message"]["seq"]
            pressed = api.post(
                f"/api/sessions/{session_id}/messages/{seq}/send-now/", {}, format="json"
            )
            assert pressed.status_code == 200, pressed.json()
        return _summary_reply(_BLOCK)

    create.side_effect = summarize
    fake_model.INPUT_TOKENS = 1_000
    fake_model.respond("produce", turn(says="I can make that change."))
    fake_model.respond("produce", turn(says="Yes, I'm on it."))
    say("Make the headline shorter.")

    create.assert_called_once()
    attempt = ProducerSummary.objects.get(session=session)
    assert attempt.outcome == ProducerSummary.Outcome.SAVED
    history = fake_model.turns_taken[-1].handoff.conversation
    assert isinstance(history[0], Summary) and history[0].block == _BLOCK
    said = [item.text for item in history if isinstance(item, Said) and item.by == "user"]
    assert any("Are you still working on it?" in text for text in said)
    assert not recorded(api, session_id, kind=notices.CLAUDE_SUMMARY_FAILED.name)
    # The owner is told once why this reply is slow, after the first message they sent.
    lines = Message.objects.filter(session_id=session_id, text=SUMMARIZING_LINE)
    assert lines.count() == 1
    first_sent = Message.objects.get(session_id=session_id, text="Are you still working on it?")
    assert lines.get().seq > first_sent.seq


def test_a_message_while_no_summary_runs_gets_no_summarizing_line(
    session_id: str, fake_model: FakeModel, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="The plans are ready."))
    say("Tell me where we are.")

    assert not Message.objects.filter(session_id=session_id, text=SUMMARIZING_LINE).exists()


def test_a_replacement_worker_asks_again_for_an_abandoned_safety_summary(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    anthropic_client: MagicMock,
) -> None:
    session = Session.objects.get(pk=session_id)
    _saved_tool_turns(session)
    fake_model.INPUT_TOKENS = 800_000
    fake_model.respond("produce", turn(says="The plans are ready."))
    say("Tell me where we are.")
    create = anthropic_client.beta.messages.create
    create.side_effect = WorkerStopped
    with pytest.raises(WorkerStopped):
        say("Make the headline shorter.")
    attempt = ProducerSummary.objects.get(session=session)
    assert attempt.outcome == ProducerSummary.Outcome.PENDING
    the_producer_died(session_id)

    create.side_effect = None
    create.return_value = _summary_reply(_BLOCK)
    fake_model.INPUT_TOKENS = 1_000
    fake_model.respond("produce", turn(says="I can make that change."))
    restart_dead_producers()

    # The replacement worker asks for the abandoned summary again before its turn.
    assert create.call_count == 2
    attempt.refresh_from_db()
    assert attempt.outcome == ProducerSummary.Outcome.SAVED
    history = fake_model.turns_taken[-1].handoff.conversation
    assert isinstance(history[0], Summary) and history[0].block == _BLOCK
    [notice] = recorded(api, session_id, kind=notices.CLAUDE_SUMMARY_FAILED.name)
    assert "previous worker" in notice[1]


def test_a_safety_summary_notices_when_the_next_turn_is_still_too_large_in_tokens(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    anthropic_client: MagicMock,
) -> None:
    _saved_tool_turns(Session.objects.get(pk=session_id))
    fake_model.INPUT_TOKENS = 800_000
    fake_model.respond("produce", turn(says="The plans are ready."))
    say("Tell me where we are.")
    create = anthropic_client.beta.messages.create
    create.return_value = _summary_reply(_BLOCK)
    fake_model.INPUT_TOKENS = 810_000
    fake_model.respond("produce", turn(says="I can make that change."))

    say("Make the headline shorter.")

    create.assert_called_once()
    assert isinstance(fake_model.turns_taken[-1].handoff.conversation[0], Summary)
    [notice] = recorded(api, session_id, kind=notices.CLAUDE_SUMMARY_FAILED.name)
    assert "still used 810000 input tokens" in notice[1]
