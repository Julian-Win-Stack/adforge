"""The Producer's Claude requests, with no network or paid model calls."""

import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any, cast
from unittest.mock import MagicMock

import anthropic
import httpx2
import pytest
from anthropic.types import Message, ToolUseBlock
from django.utils import timezone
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
    assert sent["system"] == [
        {"type": "text", "text": "Make the ad.", "cache_control": {"type": "ephemeral"}}
    ]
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
    assert call.output is not None and call.output["thinking_mismatches"] == 1
    assert (
        call.fresh_input_tokens,
        call.cache_read_input_tokens,
        call.cache_write_input_tokens,
    ) == (
        1000,
        10000,
        2000,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("keep_previous", "interrupted"),
    [
        (True, None),
        (False, None),
        (True, ModelCall.Outcome.STARTED),
        (True, ModelCall.Outcome.FAILED),
    ],
)
def test_a_later_claude_request_marks_the_same_block_when_it_is_still_present(
    api: APIClient,
    session_id: str,
    anthropic_client: MagicMock,
    keep_previous: bool,
    interrupted: ModelCall.Outcome | None,
) -> None:
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.return_value = answer("Done.")
    session = Session.objects.get(pk=session_id)
    previous = Said(by="user", text="One more thing", source_id="message:1")

    def ask(conversation: list[Happened]) -> dict[str, Any]:
        take_turn(
            session=session,
            purpose="produce",
            instructions="Make the ad.",
            conversation=conversation,
            tools=[],
            snapshot="Current status",
        )
        return cast(dict[str, Any], anthropic_client.messages.stream.call_args.kwargs)

    def marked_text(request: dict[str, Any]) -> list[str]:
        return [
            block["text"]
            for block in request["system"]
            + [block for message in request["messages"] for block in message["content"]]
            if block.get("cache_control") == {"type": "ephemeral"}
        ]

    first = ask([previous])
    assert marked_text(first) == ["Make the ad.", "One more thing"]
    if interrupted is not None:
        ModelCall.objects.create(
            session=session,
            purpose="produce",
            model="claude-opus-5-5",
            provider="anthropic",
            outcome=interrupted,
            handoff={},
            attempt=1,
            duration_ms=0,
        )
    gateway._anthropic.cache_clear()

    later: list[Happened] = [previous] if keep_previous else []
    later.append(Said(by="user", text=previous.text, source_id="message:2"))
    later.extend(Said(by="user", text=f"Detail {number}") for number in range(60))
    second = ask(later)

    expected = (
        ["Make the ad.", "One more thing", "Detail 59"]
        if keep_previous
        else ["Make the ad.", "Detail 59"]
    )
    assert marked_text(second) == expected
    sent = second["messages"][-1]["content"]
    assert sent[-1] == {"type": "text", "text": "[System note] Current status"}
    assert "cache_control" not in sent[1 if keep_previous else 0]
    if interrupted is not None:
        assert recorded(api, session_id, kind=notices.CLAUDE_CACHE_MISS.name) == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("seconds", "read", "missed"), [(60, 0, True), (360, 0, False), (60, 119_000, False)]
)
def test_a_claude_cache_miss_is_recorded_only_for_a_warm_turn(
    api: APIClient,
    session_id: str,
    anthropic_client: MagicMock,
    seconds: int,
    read: int,
    missed: bool,
) -> None:
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.side_effect = [
        answer(
            "Hello",
            usage={
                "input_tokens": 1000,
                "output_tokens": 10,
                "cache_read_input_tokens": 100_000,
                "cache_creation_input_tokens": 20_000,
            },
        ),
        answer(
            "Done",
            usage={"input_tokens": 1000, "output_tokens": 10, "cache_read_input_tokens": read},
        ),
    ]
    session = Session.objects.get(pk=session_id)

    def ask(text: str) -> None:
        take_turn(
            session=session,
            purpose="produce",
            instructions="Make the ad.",
            conversation=[Said(by="user", text=text)],
            tools=[],
        )

    ask("Hello")
    previous = ModelCall.objects.get()
    ModelCall.objects.filter(pk=previous.pk).update(
        created_at=timezone.now() - timedelta(seconds=seconds)
    )
    ask("A follow-up")
    current = ModelCall.objects.last()
    assert current is not None and current.outcome == ModelCall.Outcome.SUCCEEDED

    warnings = recorded(api, session_id, kind=notices.CLAUDE_CACHE_MISS.name)
    assert len(warnings) == int(missed)
    if missed:
        assert warnings == [
            (
                "problem",
                f"Claude read 0 cached input tokens on call {current.pk}; "
                f"the previous call {previous.pk} read or wrote 120000.",
            )
        ]
    assert chat(api, session_id) == []


def test_pictures_parallel_results_and_snapshot_go_in_their_protocol_order(
    anthropic_client: MagicMock,
) -> None:
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.return_value = answer("Seen.")
    photo = Shown(label="Shop photo", key="shop.png")
    history: list[Happened] = [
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
    opening = anthropic_client.messages.stream.return_value.__enter__
    stream = opening.return_value
    if isinstance(failure, Exception):
        opening.side_effect = [failure, stream]
        stream.get_final_message.return_value = answer("What should we work on?")
    else:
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
        assert (
            failed.fresh_input_tokens,
            failed.cache_read_input_tokens,
            failed.cache_write_input_tokens,
        ) == (1000, 10000, 2000)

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


def stream_reply(text: str = "", *, error: bool = False) -> bytes:
    def event(name: str, **fields: Any) -> str:
        return f"event: {name}\ndata: {json.dumps({'type': name, **fields})}\n\n"

    message = answer("").model_dump(mode="json")
    message.update(content=[], stop_reason=None)
    start = event("message_start", message=message)
    if error:
        return (
            start + event("error", error={"type": "overloaded_error", "message": "Busy."})
        ).encode()
    return (
        start
        + event("content_block_start", index=0, content_block={"type": "text", "text": text})
        + event("content_block_stop", index=0)
        + event("message_delta", delta={"stop_reason": "end_turn"}, usage={"output_tokens": 500})
        + event("message_stop")
    ).encode()


def install_transport(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    send: Callable[[httpx2.Request], httpx2.Response],
) -> None:
    sdk = anthropic.Anthropic
    settings.CLAUDE_API_KEY = "app-key"
    client = httpx2.Client(transport=httpx2.MockTransport(send))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kwargs: sdk(http_client=client, **kwargs))


def test_a_stray_header_cannot_change_the_outgoing_claude_request(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unrelated-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "unrelated-token")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://unrelated.invalid")
    monkeypatch.setenv(
        "ANTHROPIC_CUSTOM_HEADERS",
        "authorization: Bearer unrelated\nX-Api-Key: unrelated\nHost: unrelated.invalid\n"
        "anthropic-workspace-id: unrelated\nX-Unrelated: value",
    )
    sent = []

    def send(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(
            200, headers={"Content-Type": "text/event-stream"}, content=stream_reply("Hi.")
        )

    install_transport(monkeypatch, settings, send)

    AnthropicProvider().take_turn(request([]))

    assert len(sent) == 1
    assert str(sent[0].url) == "https://api.anthropic.com/v1/messages"
    assert sent[0].headers["host"] == "api.anthropic.com"
    assert sent[0].headers["authorization"] == "Bearer app-key"
    assert sent[0].headers["anthropic-beta"] == "thinking-binding-controls-2026-08-01"
    for header in ("x-api-key", "anthropic-workspace-id", "x-unrelated"):
        assert header not in sent[0].headers


class InterruptedStream(httpx2.SyncByteStream):
    def __iter__(self) -> Iterator[bytes]:
        yield stream_reply(error=True).split(b"event: error", 1)[0]
        raise httpx2.ReadError("The connection dropped during the stream.")


@pytest.mark.parametrize("failure", ["overloaded", "disconnected"])
@pytest.mark.parametrize("recovers", [True, False])
def test_an_open_claude_stream_retries_transient_failures(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    failure: str,
    recovers: bool,
) -> None:
    sent = []

    def send(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        headers = {"Content-Type": "text/event-stream", "Retry-After": "0.001"}
        if recovers and len(sent) == 2:
            return httpx2.Response(200, headers=headers, content=stream_reply("I can help."))
        if failure == "disconnected":
            return httpx2.Response(200, headers=headers, stream=InterruptedStream())
        return httpx2.Response(200, headers=headers, content=stream_reply(error=True))

    install_transport(monkeypatch, settings, send)
    provider = AnthropicProvider()
    if recovers:
        reply = provider.take_turn(request([]))
        assert reply.turn.says == "I can help."
        assert (reply.input_tokens, reply.output_tokens) == (13000, 500)
    else:
        with pytest.raises(OutsideServiceDown, match="Busy|connection dropped"):
            provider.take_turn(request([]))

    assert len(sent) == (2 if recovers else 3)
    assert all(call == sent[0] for call in sent)
    assert sent[0]["model"] == "claude-opus-5-5"


def test_a_failure_opening_a_stream_is_retried_only_by_the_sdk(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    sent = []

    def send(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(
            503, headers={"Retry-After": "0.001"}, json={"error": {"message": "Unavailable."}}
        )

    install_transport(monkeypatch, settings, send)

    with pytest.raises(OutsideServiceDown, match="Unavailable"):
        AnthropicProvider().take_turn(request([]))

    assert len(sent) == 3
