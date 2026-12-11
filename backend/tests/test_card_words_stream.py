"""The Producer's Claude call hands the Ideas card's input to the app as Claude writes it
(spec #1567, ticket #1570). Claude is faked at the HTTP level with a scripted event stream, so
the SDK's own stream reading runs; no network and no paid call."""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import anthropic
import httpx2
import pytest
from pydantic import BaseModel
from pytest_django import Settings

from agents.producer import PRODUCER
from gateway import anthropic_adapter
from gateway.anthropic_adapter import AnthropicProvider
from gateway.types import (
    Said,
    ToolInputSoFar,
    ToolSpec,
    TurnHandoff,
    TurnRequest,
    UnusableReply,
)


class Card(BaseModel):
    opening: str
    ideas: list[dict[str, Any]]


class Look(BaseModel):
    link: str


CARD_TOOL = ToolSpec("show_plan_card", "Show the card", Card, streams_input=True)
LOOK_TOOL = ToolSpec("look", "Read a page", Look)


def _request(**changes: Any) -> TurnRequest:
    return TurnRequest(
        "produce",
        "claude-opus-5-5",
        "Make the ad.",
        TurnHandoff(conversation=[Said(by="user", text="Hi")], tools=["look", "show_plan_card"]),
        (LOOK_TOOL, CARD_TOOL),
        **changes,
    )


def _event(kind: str, data: dict[str, Any]) -> str:
    return f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n"


def _tool_stream(
    fragments: list[str], *, name: str = "show_plan_card", stop_reason: str = "tool_use"
) -> str:
    """Claude's answer as a server-sent event stream: one tool call whose input arrives in
    `fragments`."""
    return "".join(
        [
            _event(
                "message_start",
                {
                    "message": {
                        "id": "msg_1",
                        "type": "message",
                        "role": "assistant",
                        "model": "claude-opus-5-5",
                        "content": [],
                        "stop_reason": None,
                        "usage": {"input_tokens": 1000, "output_tokens": 1},
                    }
                },
            ),
            _event(
                "content_block_start",
                {
                    "index": 0,
                    "content_block": {"type": "tool_use", "id": "use_1", "name": name, "input": {}},
                },
            ),
            *(
                _event(
                    "content_block_delta",
                    {"index": 0, "delta": {"type": "input_json_delta", "partial_json": fragment}},
                )
                for fragment in fragments
            ),
            _event("content_block_stop", {"index": 0}),
            _event(
                "message_delta",
                {"delta": {"stop_reason": stop_reason}, "usage": {"output_tokens": 500}},
            ),
            _event("message_stop", {}),
        ]
    )


@dataclass
class _Script:
    """The event streams Claude answers with, in order, and the requests it was sent."""

    answers: list[str] = field(default_factory=list)
    sent: list[httpx2.Request] = field(default_factory=list)


@pytest.fixture
def claude(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Iterator[_Script]:
    script = _Script()

    def answering(request: httpx2.Request) -> httpx2.Response:
        script.sent.append(request)
        return httpx2.Response(
            200, text=script.answers.pop(0), headers={"content-type": "text/event-stream"}
        )

    settings.CLAUDE_API_KEY = "test-key"
    monkeypatch.setattr(anthropic_adapter, "sleep", lambda _: None)
    sdk = anthropic.Anthropic
    with httpx2.Client(transport=httpx2.MockTransport(answering)) as transport:
        monkeypatch.setattr(
            anthropic, "Anthropic", lambda **options: sdk(http_client=transport, **options)
        )
        yield script


CARD_FRAGMENTS = ['{"opening": "Three wa', 'ys to sell it", "ide', 'as": [{"title": "Gi', 'ft"}]}']


def test_only_the_ideas_card_asks_for_its_input_as_it_is_written(claude: _Script) -> None:
    assert [spec.name for spec in PRODUCER.tool_specs() if spec.streams_input] == ["show_plan_card"]
    claude.answers.append(_tool_stream(CARD_FRAGMENTS))

    AnthropicProvider().take_turn(_request())

    tools = json.loads(claude.sent[0].content)["tools"]
    assert [tool.get("eager_input_streaming") for tool in tools] == [None, True]
    assert "eager_input_streaming" not in tools[0]


def test_the_caller_is_told_the_card_input_as_it_grows(claude: _Script) -> None:
    told: list[ToolInputSoFar] = []
    claude.answers.append(_tool_stream(CARD_FRAGMENTS))

    reply = AnthropicProvider().take_turn(_request(on_tool_input=told.append))

    assert [(each.tool, each.arguments, each.ended) for each in told] == [
        ("show_plan_card", {"opening": "Three wa"}, False),
        ("show_plan_card", {"opening": "Three ways to sell it"}, False),
        ("show_plan_card", {"opening": "Three ways to sell it", "ideas": [{"title": "Gi"}]}, False),
        (
            "show_plan_card",
            {"opening": "Three ways to sell it", "ideas": [{"title": "Gift"}]},
            False,
        ),
        (
            "show_plan_card",
            {"opening": "Three ways to sell it", "ideas": [{"title": "Gift"}]},
            True,
        ),
    ]
    assert reply.turn.calls[0].arguments == {
        "opening": "Three ways to sell it",
        "ideas": [{"title": "Gift"}],
    }


def test_a_failing_listener_leaves_the_turn_whole(claude: _Script) -> None:
    def failing(_: ToolInputSoFar) -> None:
        raise RuntimeError("the database is gone")

    claude.answers.append(_tool_stream(CARD_FRAGMENTS))

    reply = AnthropicProvider().take_turn(_request(on_tool_input=failing))

    assert reply.turn.calls[0].tool == "show_plan_card"
    assert reply.turn.calls[0].arguments["ideas"] == [{"title": "Gift"}]
    assert len(claude.sent) == 1


def test_input_claude_wrote_that_cannot_be_read_is_asked_again_then_is_unusable(
    claude: _Script,
) -> None:
    broken = _tool_stream(['{"opening": "Hi", "ideas": ]'])
    claude.answers.extend([broken, broken, broken])

    with pytest.raises(UnusableReply, match="couldn't be read") as refused:
        AnthropicProvider().take_turn(_request(on_tool_input=lambda _: None))

    # Asked as often as a stream that broke while open: the first time and twice again.
    assert len(claude.sent) == 3
    # Each answer was billed, and the record counts them all.
    assert refused.value.input_tokens == 3000
    # The input Claude wrote, hidden boxes and all, stays out of logs and notices.
    assert '"opening"' not in str(refused.value)


def test_input_that_cannot_be_read_once_is_asked_again(claude: _Script) -> None:
    claude.answers.extend([_tool_stream(['{"opening": ]']), _tool_stream(CARD_FRAGMENTS)])

    reply = AnthropicProvider().take_turn(_request())

    assert reply.turn.calls[0].arguments["opening"] == "Three ways to sell it"
    assert len(claude.sent) == 2


def test_a_card_cut_by_the_output_limit_is_still_refused(claude: _Script) -> None:
    claude.answers.append(_tool_stream(CARD_FRAGMENTS[:2], stop_reason="max_tokens"))

    with pytest.raises(UnusableReply, match="stopped before the end"):
        AnthropicProvider().take_turn(_request(on_tool_input=lambda _: None))


def test_with_live_card_words_off_the_request_is_as_before(
    claude: _Script, settings: Settings
) -> None:
    settings.LIVE_CARD_WORDS = False
    claude.answers.extend([_tool_stream(CARD_FRAGMENTS), _tool_stream(CARD_FRAGMENTS)])
    provider = AnthropicProvider()

    provider.take_turn(_request(on_tool_input=lambda _: None))
    provider.take_turn(
        TurnRequest(
            "produce",
            "claude-opus-5-5",
            "Make the ad.",
            TurnHandoff(
                conversation=[Said(by="user", text="Hi")], tools=["look", "show_plan_card"]
            ),
            (LOOK_TOOL, ToolSpec("show_plan_card", "Show the card", Card)),
        )
    )

    assert claude.sent[0].content == claude.sent[1].content
    assert "eager_input_streaming" not in claude.sent[0].content.decode()
