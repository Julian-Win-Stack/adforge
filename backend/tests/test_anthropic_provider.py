"""The Producer's Claude requests, with no network or paid model calls."""

from collections.abc import Callable, Iterator
from dataclasses import replace
from decimal import Decimal
from typing import Any, cast
from unittest.mock import MagicMock

import anthropic
import httpx2
import pytest
from anthropic.types import Message, ToolUseBlock
from pydantic import BaseModel
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge.retry import OutsideServiceDown
from agents import loop
from chat.models import Session
from gateway import catalog, gateway
from gateway.anthropic_adapter import AnthropicProvider
from gateway.gateway import take_turn
from gateway.models import ModelCall
from gateway.types import (
    Happened,
    LoadedImage,
    ModelRequestFailed,
    Said,
    Shown,
    StepFinished,
    ToolRequest,
    ToolSpec,
    ToolUse,
    TurnHandoff,
    TurnRequest,
    UnusableReply,
)
from jobs import notices

from .conftest import chat, recorded, shop_owner


class Look(BaseModel):
    link: str


def request(conversation: list[Happened]) -> TurnRequest:
    return TurnRequest(
        "produce",
        "claude-opus-5-5",
        "Make the ad.",
        TurnHandoff(conversation=conversation, tools=["look"]),
        (ToolSpec("look", "Read a page", Look),),
    )


def answer(text: str, *blocks: dict[str, Any], **changes: Any) -> Message:
    return Message.model_validate(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": [*blocks, {"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "usage": {
                "input_tokens": 1000,
                "output_tokens": 500,
                "cache_read_input_tokens": 10000,
                "cache_creation_input_tokens": 2000,
            },
            **changes,
        }
    )


@pytest.fixture
def anthropic_client(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Iterator[MagicMock]:
    client = MagicMock()
    settings.CLAUDE_API_KEY = "test-key"
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kwargs: client)
    gateway._anthropic.cache_clear()
    yield client
    gateway._anthropic.cache_clear()


def test_the_producer_uses_opus_with_room_for_its_output_and_known_prices() -> None:
    model = catalog.MODEL_FOR_PURPOSE["produce"]
    assert model == "claude-opus-5-5"
    assert catalog.CONTEXT_WINDOW[model].context == 1_000_000
    assert catalog.max_input_tokens(model) == 936_000
    assert catalog.cost_usd(model, 1000, 500) == Decimal("0.014")


def test_opus_streams_a_turn_with_tools_and_keeps_its_thinking(
    anthropic_client: MagicMock,
) -> None:
    thinking = {"type": "thinking", "thinking": "read the page", "signature": "signed"}
    redacted = {"type": "redacted_thinking", "data": "opaque"}
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.side_effect = [
        answer(
            "I'll read it.",
            thinking,
            redacted,
            {"type": "tool_use", "id": "use_1", "name": "look", "input": {"link": "shop"}},
        ),
        answer("Read."),
    ]
    provider = AnthropicProvider()

    reply = provider.take_turn(request([Said(by="user", text="Hi")]))

    assert reply.turn.says == "I'll read it."
    assert reply.turn.calls == (ToolRequest("use_1", "look", {"link": "shop"}),)
    assert reply.turn.reasoning_items == (thinking, redacted)
    sent = anthropic_client.messages.stream.call_args.kwargs
    assert sent["model"] == "claude-opus-5-5"
    assert sent["max_tokens"] == 64000
    assert sent["system"] == "Make the ad."
    assert sent["output_config"] == {"effort": "medium"}
    assert sent.get("thinking", {"type": "adaptive"}) == {"type": "adaptive"}
    assert sent["extra_headers"] == {"anthropic-beta": "thinking-binding-controls-2026-08-01"}
    assert "fallbacks" not in sent and "fallbacks" not in sent.get("extra_body", {})
    assert set(sent["tools"][0]) == {"name", "description", "input_schema"}
    assert sent["tools"][0]["input_schema"]["required"] == ["link"]

    result = ToolUse(
        call_id="use_1",
        tool="look",
        arguments={"link": "shop"},
        result="Page read.",
        reasoning=list(reply.turn.reasoning_items),
    )
    provider.take_turn(
        request([Said(by="user", text="Hi"), Said(by="agent", text=reply.turn.says), result])
    )

    replay = anthropic_client.messages.stream.call_args.kwargs["messages"][1]
    assert replay["role"] == "assistant"
    assert replay["content"][:2] == [thinking, redacted]


@pytest.mark.django_db
def test_a_producer_turn_records_opus_usage_and_mismatches(
    anthropic_client: MagicMock, settings: Settings
) -> None:
    settings.OPENAI_TEXT_ON_AZURE = True
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.return_value = answer(
        "Hello!",
        input_transformations=[
            {"type": "thinking_mismatch_allowed", "reason": "prefix_binding_mismatch"},
            {"type": "unrecognised", "reason": "prefix_binding_mismatch"},
        ],
    )

    result = take_turn(
        session=Session.objects.create(owner=shop_owner()),
        purpose="produce",
        instructions="Make the ad.",
        conversation=[Said(by="user", text="Hi")],
        tools=[],
    )

    assert result.says == "Hello!"
    call = ModelCall.objects.get()
    assert (call.provider, call.model) == ("anthropic", "claude-opus-5-5")
    assert (call.input_tokens, call.output_tokens) == (13000, 500)
    assert call.cost_usd == Decimal("0.026")
    assert call.output["thinking_mismatches"] == 1


def test_pictures_parallel_results_and_snapshot_go_in_their_protocol_order(
    anthropic_client: MagicMock,
) -> None:
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.return_value = answer("Seen.")
    photo = Shown(label="Shop photo", key="shop.png")
    history = [
        Said(by="agent", text="I'll check both."),
        ToolUse(
            tool="look",
            call_id="use_1",
            arguments={},
            result="One.",
            pictures=[photo],
            reasoning=[{"type": "claude_turn"}],
        ),
        ToolUse(tool="look", call_id="use_2", arguments={}, result="Two."),
        StepFinished(text="The drawings are ready."),
        ToolUse(
            tool="look",
            call_id="use_3",
            arguments={},
            result="Three.",
            reasoning=[{"type": "claude_turn"}],
        ),
    ]
    handoff = TurnHandoff(conversation=history, tools=["look"], snapshot="Three drawings.")
    turn_request = replace(
        request(history),
        handoff=handoff,
        images=(
            LoadedImage(label=photo.label, key=photo.key, media_type="image/png", data=b"pic"),
        ),
    )

    AnthropicProvider().take_turn(turn_request)

    messages = anthropic_client.messages.stream.call_args.kwargs["messages"]
    assert [message["role"] for message in messages] == [
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assistant, results = messages[1]["content"], messages[2]["content"]
    assert [block["type"] for block in assistant] == ["text", "tool_use", "tool_use"]
    assert [block["id"] for block in assistant[1:]] == ["use_1", "use_2"]
    assert [block["tool_use_id"] for block in results[:2]] == ["use_1", "use_2"]
    assert results[0]["content"] == [
        {"type": "text", "text": "One."},
        {"type": "text", "text": "Shop photo"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "cGlj"}},
    ]
    assert results[2] == {"type": "text", "text": "[System note] The drawings are ready."}
    assert messages[-1]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert messages[-1]["content"][-1] == {"type": "text", "text": "[System note] Three drawings."}


def status_error(
    code: int, error_type: type[anthropic.APIStatusError], detail: str
) -> anthropic.APIStatusError:
    response = httpx2.Response(
        code, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    )
    return error_type(detail, response=response, body={"error": {"message": detail}})


@pytest.mark.parametrize(
    ("failure", "expected", "kind", "detail"),
    [
        pytest.param(
            anthropic.APIConnectionError(
                request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
            ),
            OutsideServiceDown,
            "claude_service_down",
            "Connection error",
            id="connection",
        ),
        pytest.param(
            status_error(429, anthropic.RateLimitError, "Rate limited."),
            OutsideServiceDown,
            "claude_service_down",
            "Rate limited.",
            id="429",
        ),
        pytest.param(
            status_error(529, anthropic.InternalServerError, "Overloaded."),
            OutsideServiceDown,
            "claude_service_down",
            "Overloaded.",
            id="529",
        ),
        pytest.param(
            status_error(400, anthropic.BadRequestError, "Bad input."),
            ModelRequestFailed,
            "claude_request_failed",
            "Bad input.",
            id="400",
        ),
        pytest.param(
            answer(
                "",
                stop_reason="refusal",
                stop_details={"type": "refusal", "category": "general_harms"},
            ),
            UnusableReply,
            "claude_reply_unusable",
            "general_harms",
            id="refusal",
        ),
        pytest.param(
            answer("I started", stop_reason="max_tokens"),
            UnusableReply,
            "claude_reply_unusable",
            "max_tokens",
            id="max-tokens",
        ),
        pytest.param(
            answer("", stop_reason="tool_use").model_copy(
                update={
                    "content": [
                        ToolUseBlock.model_construct(
                            type="tool_use",
                            id="use_1",
                            name="look",
                            # The streaming SDK accumulates tool JSON without validating it.
                            input=cast(dict[str, Any], ["wrong"]),
                        )
                    ]
                }
            ),
            UnusableReply,
            "claude_reply_unusable",
            "aren't a JSON object",
            id="tool-input",
        ),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_a_failed_opus_turn_stops_the_producer_and_the_next_message_carries_on(
    api: APIClient,
    session_id: str,
    say: Callable[..., None],
    anthropic_client: MagicMock,
    failure: Exception | Message,
    expected: type[Exception],
    kind: str,
    detail: str,
) -> None:
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.side_effect = [failure, answer("What should we work on?")]

    say("Make me an ad")

    assert chat(api, session_id) == [("user", "Make me an ad"), ("notice", loop.STOPPED)]
    warnings = recorded(api, session_id, kind=kind)
    assert len(warnings) == 1 and detail in warnings[0][1]
    assert recorded(api, session_id, kind=notices.PRODUCER_STOPPED.name) == [
        ("problem", loop.STOPPED)
    ]
    failed = ModelCall.objects.get()
    assert failed.outcome == ModelCall.Outcome.FAILED
    assert failed.error.startswith(f"{expected.__name__}: ")
    if expected is UnusableReply:
        assert failed.cost_usd == Decimal("0.026")

    say("Carry on")

    assert chat(api, session_id)[-1] == ("agent", "What should we work on?")
    assert anthropic_client.messages.stream.call_count == 2
    assert set(ModelCall.objects.values_list("provider", flat=True)) == {"anthropic"}


@pytest.mark.django_db
def test_a_replayed_thinking_rejection_retries_without_it_and_records_the_drop(
    api: APIClient,
    session_id: str,
    anthropic_client: MagicMock,
) -> None:
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.side_effect = [
        status_error(
            400,
            anthropic.BadRequestError,
            "messages.1.content.0: Invalid signature in thinking block.",
        ),
        answer("Read."),
    ]
    tool = ToolUse(
        call_id="use_1",
        tool="look",
        arguments={},
        result="Page.",
        reasoning=[{"type": "thinking", "thinking": "", "signature": "signed"}],
    )

    result = take_turn(
        session=Session.objects.get(pk=session_id),
        purpose="produce",
        instructions="Make the ad.",
        conversation=[Said(by="user", text="Hi"), tool],
        tools=[],
    )

    assert result.says == "Read."
    calls = anthropic_client.messages.stream.call_args_list
    assert len(calls) == 2
    assert [block["type"] for block in calls[0].kwargs["messages"][1]["content"]] == [
        "thinking",
        "tool_use",
    ]
    assert [block["type"] for block in calls[1].kwargs["messages"][1]["content"]] == ["tool_use"]
    assert len(recorded(api, session_id, kind=notices.REASONING_DROPPED.name)) == 1


def test_the_claude_client_uses_its_own_key_and_address(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "another-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://another.invalid")
    actual = anthropic.Anthropic
    built: list[anthropic.Anthropic] = []

    def client(**kwargs: Any) -> MagicMock:
        built.append(actual(**kwargs))
        client = MagicMock()
        stream = client.messages.stream.return_value.__enter__.return_value
        stream.get_final_message.return_value = answer("Hello!")
        return client

    settings.CLAUDE_API_KEY = "app-key"
    monkeypatch.setattr(anthropic, "Anthropic", client)
    AnthropicProvider().take_turn(request([]))

    assert len(built) == 1
    assert built[0].api_key == "app-key"
    assert str(built[0].base_url).rstrip("/") == "https://api.anthropic.com"
    assert built[0].max_retries == 2


def test_a_missing_app_key_fails_before_a_client_is_built(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    settings.CLAUDE_API_KEY = ""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "another-key")
    client = MagicMock()
    monkeypatch.setattr(anthropic, "Anthropic", client)

    with pytest.raises(ModelRequestFailed, match="CLAUDE_API_KEY"):
        AnthropicProvider().take_turn(request([]))

    client.assert_not_called()
