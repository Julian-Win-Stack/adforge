"""After delivery, Claude can replace the old part of a Producer chat with a summary."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import pytest
from anthropic.types.beta import BetaMessage
from celery.app.task import Task
from django.utils import timezone
from rest_framework.test import APIClient

from agents import producer_summary
from agents.loop import SHOWN_EARLIER
from agents.models import ProducerSummary, ToolCall
from chat import messages, session_copy
from chat.models import Message, Session
from gateway import catalog, gateway
from gateway.anthropic_adapter import AnthropicProvider
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import Said, Summary, ToolUse
from jobs import notices
from jobs.models import Job, SceneStep

from .conftest import recorded
from .test_anthropic_provider import answer
from .test_producer_see import _library_picture, _see

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_finished_producer_run_schedules_the_idle_check(
    fake_model: FakeModel, say: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    checks: list[float] = []
    apply = Task.apply_async

    def capture(task: Task[Any, Any], *args: Any, **kwargs: Any) -> Any:
        if task.name == "agents.producer_summary.summarize_when_idle":
            checks.append(kwargs["countdown"])
            return None
        return apply(task, *args, **kwargs)

    monkeypatch.setattr(Task, "apply_async", capture)
    fake_model.INPUT_TOKENS = 300_000
    fake_model.respond("produce", turn(says="Your ad is ready."))
    say("Show me the result.")

    assert checks == [240]


def _summary_reply(block: dict[str, Any] | None = None) -> BetaMessage:
    return BetaMessage.model_validate(
        {
            "id": "msg_compacted",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": [block] if block else [],
            "stop_reason": "compaction" if block else "max_tokens",
            "usage": {
                "input_tokens": 0,
                "output_tokens": 0,
                "iterations": [
                    {
                        "type": "compaction",
                        "input_tokens": 345,
                        "cache_read_input_tokens": 535_455,
                        "cache_creation_input_tokens": 0,
                        "output_tokens": 500,
                    }
                ],
            },
        }
    )


def _work(fake_model: FakeModel, *tools: tuple[str, dict[str, Any]]) -> None:
    for number, tool in enumerate(tools):
        fake_model.respond(
            "produce",
            replace(
                turn(calls=[tool]),
                reasoning_items=(
                    {"type": "thinking", "thinking": f"Step {number}", "signature": "signed"},
                ),
            ),
        )
    fake_model.respond("produce", turn(says="Your ad is ready."))


_READ = ("read_earlier_call", {"call_id": "not-a-real-call"})
_BLOCK = {
    "type": "compaction",
    "content": "The shop owner asked for a red ad.",
    "signature": "fake-signature",
    "encrypted_content": "opaque metadata",
}


@pytest.fixture
def advance(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    original_now = timezone.now
    elapsed = timedelta()

    def move(seconds: int) -> None:
        nonlocal elapsed
        elapsed += timedelta(seconds=seconds)
        monkeypatch.setattr(timezone, "now", lambda: original_now() + elapsed)

    return move


def _last_turn(session: Session) -> ModelCall:
    last = session.model_calls.filter(purpose="produce", outcome=ModelCall.Outcome.SUCCEEDED).last()
    assert last is not None
    return last


def _check(session: Session) -> None:
    producer_summary.summarize_when_idle(str(session.pk), _last_turn(session).pk)


def _send(api: APIClient, session: Session, words: str) -> None:
    response = api.post(f"/api/sessions/{session.pk}/messages/", {"text": words}, format="json")
    assert response.status_code == 201, response.json()


def _cost(session: Session) -> Decimal:
    return sum(
        (cost or Decimal(0) for cost in session.model_calls.values_list("cost_usd", flat=True)),
        Decimal(0),
    )


def test_a_summary_replaces_the_prefix_and_keeps_the_recent_turns(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
    api: APIClient,
) -> None:
    session = Session.objects.get(pk=session_id)
    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, _READ, _READ, _READ, _READ)
    say("I want the ad to be red.")
    before = fake_model.turns_taken[-1]
    old_cost = _cost(session)
    create = anthropic_client.beta.messages.create
    create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)
    _check(session)
    create.assert_called_once()
    saved = ProducerSummary.objects.get(session=session)
    assert saved.block == _BLOCK
    assert saved.reason == ProducerSummary.Reason.AFTER_DELIVERY
    assert saved.input_tokens_before == 300_000
    assert saved.model_call is not None and saved.model_call.decision == "saved"
    assert saved.model_call.input_tokens == 535_800
    assert saved.model_call.fresh_input_tokens == 345
    assert saved.model_call.cache_read_input_tokens == 535_455
    assert saved.model_call.cost_usd == catalog.cost_usd(
        "claude-opus-5-5", 535_800, 500, cached_tokens=535_455
    )
    assert _cost(session) == old_cost + saved.model_call.cost_usd

    kwargs = create.call_args.kwargs
    users = [block for message in kwargs["messages"] for block in message["content"]]
    calls = {block["id"] for block in users if block["type"] == "tool_use"}
    results = {block["tool_use_id"] for block in users if block["type"] == "tool_result"}
    original_calls = [item for item in before.handoff.conversation if isinstance(item, ToolUse)]
    assert calls == results == {call.call_id for call in original_calls[:2]}
    assert kwargs["max_tokens"] == 32_000
    assert kwargs["system"] == [
        {"type": "text", "text": before.instructions, "cache_control": {"type": "ephemeral"}}
    ]
    assert [tool["name"] for tool in kwargs["tools"]] == [tool.name for tool in before.tools]
    assert kwargs["thinking"] == {"type": "adaptive"}
    assert kwargs["output_config"] == {"effort": "medium"}
    assert kwargs["compaction"] == {
        "type": "summarize",
        "instructions": producer_summary.SUMMARY_INSTRUCTIONS,
    }
    assert set(kwargs["betas"]) == {"thinking-binding-controls-2026-08-01", "compact-2026-09-04"}
    assert users[-1]["cache_control"] == {"type": "ephemeral"}

    fake_model.respond("produce", turn(says="I'll make that change."))
    say("Add the price at the end.")
    after = fake_model.turns_taken[-1]
    compacted = after.handoff.conversation
    assert isinstance(compacted[0], Summary) and compacted[0].block == _BLOCK
    kept = [item for item in before.handoff.conversation if isinstance(item, ToolUse)][-2:]
    assert compacted[1 : 1 + len(kept)] == kept
    assert isinstance(compacted[-2], Said) and compacted[-2].text == "Your ad is ready."
    assert isinstance(compacted[-1], Said) and compacted[-1].text == "Add the price at the end."
    assert _last_turn(session).handoff["conversation"][0]["kind"] == "summary"

    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.return_value = answer("Done.")
    AnthropicProvider().take_turn(after)
    sent = anthropic_client.messages.stream.call_args.kwargs
    assert sent["messages"][0] == {"role": "assistant", "content": [_BLOCK]}
    assert sent["messages"][1]["role"] == "assistant"
    assert sent["system"] == kwargs["system"] and sent["tools"] == kwargs["tools"]
    assert "compact-2026-09-04" in sent["extra_headers"]["anthropic-beta"]

    copied = session_copy.copy(session)
    copied_saved = ProducerSummary.objects.get(session=copied)
    assert copied_saved.pk != saved.pk and copied_saved.block == saved.block
    assert (
        copied_saved.cut_source != saved.cut_source and copied_saved.end_source != saved.end_source
    )
    fake_model.respond("produce", turn(says="I'll change the text in the copy."))
    _send(api, copied, "Use another size.")
    with_copy = fake_model.turns_taken[-1].handoff.conversation
    assert isinstance(with_copy[0], Summary) and with_copy[0].summary_id == copied_saved.pk
    assert with_copy[0].block == _BLOCK

    _work(fake_model, _READ, _READ, _READ, _READ)
    say("Use a dark background.")
    new_turn = fake_model.turns_taken[-5]
    assert new_turn.handoff.conversation[: len(compacted)] == compacted
    advance(240)
    _check(session)
    assert create.call_count == 2
    assert create.call_args.kwargs["messages"][0] == {"role": "assistant", "content": [_BLOCK]}
    assert session.producer_summaries.filter(outcome="saved").count() == 2


@pytest.mark.parametrize("why", ["early", "small", "busy", "owner", "scene", "deleted"])
def test_idle_checks_leave_ineligible_conversations_alone(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
    why: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    fake_model.INPUT_TOKENS = 199_999 if why == "small" else 300_000
    _work(fake_model, _READ, _READ, _READ, _READ)
    say("I want the ad to be red.")
    advance(239 if why == "early" else 240)
    if why == "owner":
        messages.add(session, role=Message.Role.USER, text="One more thing.")
    if why == "busy":
        Session.objects.filter(pk=session.pk).update(producer_running=True)
    if why == "deleted":
        Session.objects.filter(pk=session.pk).update(deleted_at=timezone.now())
    if why == "scene":
        job = Job.start(session)
        scene = job.scenes.create(number=1, line="Hello.")
        call = ToolCall.objects.filter(session=session).first()
        assert call is not None
        SceneStep.objects.create(scene=scene, tool_call=call, kind=SceneStep.Kind.STARTING_PICTURE)

    _check(session)

    anthropic_client.beta.messages.create.assert_not_called()
    assert not session.producer_summaries.exists()


@pytest.mark.parametrize("changed", ["owner", "failure"])
def test_a_discarded_or_failed_summary_never_replaces_the_conversation(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
    api: APIClient,
    changed: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, _READ, _READ, _READ, _READ)
    say("I want the ad to be red.")
    complete = fake_model.turns_taken[-1].handoff.conversation
    advance(240)
    create = anthropic_client.beta.messages.create

    def summarize(**kwargs: Any) -> BetaMessage:
        if changed == "owner":
            fake_model.respond("produce", turn(says="I can change the colour."))
            say("Make it blue instead.")
            return _summary_reply(_BLOCK)
        return _summary_reply()

    create.side_effect = summarize
    _check(session)
    result = session.producer_summaries.get()
    assert result.block is None
    assert result.outcome == ("discarded" if changed == "owner" else "failed")
    assert result.model_call is not None and result.model_call.cost_usd is not None
    assert result.model_call.cost_usd > 0
    assert result.model_call.decision == result.outcome
    assert result.model_call.cache_read_input_tokens == 535_455
    if changed == "failure":
        assert recorded(api, session_id, kind=notices.CLAUDE_SUMMARY_FAILED.name)
        _check(session)
        create.assert_called_once()
        fake_model.respond("produce", turn(says="I can change the colour."))
        say("Make it blue instead.")
    after = fake_model.turns_taken[-1].handoff.conversation
    assert after[: len(complete)] == complete
    assert all(not isinstance(item, Summary) for item in after)


def test_a_new_answer_can_show_a_picture_only_the_summary_replaced(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session)
    picture = _library_picture(job, 1)
    see = _see("library_item", number=1)
    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, see, _READ, see, _READ)
    say("Look at the product detail.")
    before = fake_model.turns_taken[-1].handoff.conversation
    first, repeat = [item for item in before if isinstance(item, ToolUse) and item.tool == "see"]
    assert first.pictures[0].key == picture
    assert not repeat.pictures and SHOWN_EARLIER in repeat.result
    anthropic_client.files.upload.return_value.id = "file_library_picture"
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)

    _work(fake_model, see)
    say("Look at the detail again.")

    after = fake_model.turns_taken[-1].handoff.conversation
    assert isinstance(after[0], Summary)
    kept_repeat, seen_again = [
        item for item in after if isinstance(item, ToolUse) and item.tool == "see"
    ]
    assert kept_repeat == repeat
    assert seen_again.pictures[0].key == picture


def test_the_first_turn_after_a_summary_does_not_raise_a_warm_cache_miss(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
) -> None:
    session = Session.objects.get(pk=session_id)
    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, _READ, _READ, _READ, _READ)
    say("Please finish the ad.")
    last = _last_turn(session)
    ModelCall.objects.filter(pk=last.pk).update(
        cache_read_input_tokens=250_000, cache_write_input_tokens=0
    )
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)
    saved = session.producer_summaries.get()
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.side_effect = [
        answer(
            "Done",
            usage={"input_tokens": 100, "output_tokens": 10, "cache_creation_input_tokens": 10_000},
        ),
        answer("Done", usage={"input_tokens": 100, "output_tokens": 10}),
    ]

    def take(words: str) -> None:
        gateway.take_turn(
            session=session,
            purpose="produce",
            instructions="Make the ad.",
            conversation=[Summary(summary_id=saved.pk, block=_BLOCK), Said(by="user", text=words)],
            tools=[],
        )

    with gateway.use_model(None):
        take("A change after the summary.")
        assert not recorded(api, session_id, kind=notices.CLAUDE_CACHE_MISS.name)
        take("One more change.")
    assert len(recorded(api, session_id, kind=notices.CLAUDE_CACHE_MISS.name)) == 1
