"""A scripted Responses API stream, read through the pinned SDK without network calls."""

import json
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Any

import httpx2
import openai  # noqa: TID251 - inject the stand-in HTTP transport
import pytest
from pydantic import BaseModel
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from werkzeug import Response

from adforge.retry import OutsideServiceDown
from agents.card_words import CardWords
from chat.models import Session
from gateway import catalog
from gateway.fake import FakeModel, turn, written_in_parts
from gateway.openai_adapter import OpenAIProvider
from gateway.types import (
    BlockedBySafetyFilter,
    RefusedForMoney,
    Said,
    ToolInputSoFar,
    ToolSpec,
    ToolUse,
    TurnHandoff,
    TurnRequest,
    UnusableReply,
)

from .conftest import openai_reply, openai_turn


class Card(BaseModel):
    opening: str


CARD_TOOL = ToolSpec("show_plan_card", "Show the card", Card, streams_input=True)
CARD_FRAGMENTS = ['{"opening": "Three wa', 'ys to sell it"}']
CARD_ARGUMENTS = {"opening": "Three ways to sell it"}
CARD_ANSWER = openai_turn(
    "Here are the ideas.",
    ("call_1", "show_plan_card", CARD_ARGUMENTS),
    reasoning=["Find three approaches."],
    encrypted_content="encrypted-reasoning",
)


def _request(purpose: str = "produce", **changes: Any) -> TurnRequest:
    return TurnRequest(
        purpose,
        "gpt-6.2-sol",
        "Make the ad.",
        TurnHandoff(conversation=[Said(by="user", text="Hi")], tools=["show_plan_card"]),
        (CARD_TOOL,),
        **changes,
    )


def _event(kind: str, **fields: Any) -> bytes:
    data = json.dumps({"type": kind, "sequence_number": 0, **fields})
    return f"event: {kind}\ndata: {data}\n\n".encode()


def _card_stream() -> bytes:
    item = CARD_ANSWER["output"][-1]
    index = len(CARD_ANSWER["output"]) - 1
    call = {"item_id": item["id"], "output_index": index}
    return b"".join(
        [
            _event(
                "response.output_item.added",
                output_index=index,
                item={**item, "arguments": "", "status": "in_progress"},
            ),
            *(
                _event("response.function_call_arguments.delta", **call, delta=fragment)
                for fragment in CARD_FRAGMENTS
            ),
            _event("response.function_call_arguments.done", **call, arguments=item["arguments"]),
            _event("response.completed", response=CARD_ANSWER),
        ]
    )


@dataclass
class _Responses:
    replies: list[httpx2.Response] = field(default_factory=list)
    sent: list[httpx2.Request] = field(default_factory=list)

    def stream(self, content: bytes) -> None:
        self.replies.append(
            httpx2.Response(200, content=content, headers={"content-type": "text/event-stream"})
        )


@pytest.fixture
def responses(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Responses]:
    responses = _Responses()

    def answer(request: httpx2.Request) -> httpx2.Response:
        responses.sent.append(request)
        return responses.replies.pop(0)

    sdk = openai.OpenAI
    with httpx2.Client(transport=httpx2.MockTransport(answer)) as transport:
        monkeypatch.setattr(
            openai,
            "OpenAI",
            lambda **options: sdk(http_client=transport, **options),
        )
        yield responses


def test_a_gpt_producer_tells_the_callers_card_words_as_written(responses: _Responses) -> None:
    responses.stream(_card_stream())
    told: list[ToolInputSoFar] = []

    reply = OpenAIProvider().take_turn(_request(on_tool_input=told.append))

    assert json.loads(responses.sent[0].content)["stream"] is True
    assert told == [
        ToolInputSoFar("show_plan_card", {"opening": "Three wa"}, ended=False),
        ToolInputSoFar("show_plan_card", CARD_ARGUMENTS, ended=False),
        ToolInputSoFar("show_plan_card", CARD_ARGUMENTS, ended=True),
    ]
    assert reply.turn.calls[0].arguments == CARD_ARGUMENTS


@pytest.mark.django_db
@pytest.mark.parametrize("fake", [False, True])
def test_the_card_saver_accepts_a_gpt_producers_words(responses: _Responses, fake: bool) -> None:
    session = Session.objects.create()
    save = CardWords(session.pk)
    seen: list[dict[str, Any]] = []

    def saving(progress: ToolInputSoFar) -> None:
        save(progress)
        session.refresh_from_db()
        card = session.ideas_card_words
        assert isinstance(card, dict)
        seen.append(card)

    if fake:
        model = FakeModel()
        model.respond(
            "produce",
            written_in_parts(
                "show_plan_card",
                [{"opening": "Three wa"}, CARD_ARGUMENTS],
                then=turn(calls=[("show_plan_card", CARD_ARGUMENTS)]),
            ),
        )
        model.take_turn(_request(on_tool_input=saving))
    else:
        responses.stream(_card_stream())
        OpenAIProvider().take_turn(_request(on_tool_input=saving))

    assert seen[0]["opening"] == "Three wa"
    assert seen[-1]["opening"] == CARD_ARGUMENTS["opening"]


def test_turn_result_is_the_same_with_live_words_off(
    responses: _Responses, settings: Settings
) -> None:
    provider = OpenAIProvider()
    responses.stream(_card_stream())
    responses.stream(_card_stream())
    told: list[ToolInputSoFar] = []
    streamed = provider.take_turn(_request())

    settings.LIVE_CARD_WORDS = False
    assert provider.take_turn(_request(on_tool_input=told.append)) == streamed
    assert told == []
    assert streamed.turn.says == "Here are the ideas."
    assert streamed.turn.calls[0].arguments == CARD_ARGUMENTS
    assert streamed.reasoning == "Find three approaches."
    assert streamed.turn.reasoning_items[0]["encrypted_content"] == "encrypted-reasoning"
    assert (streamed.input_tokens, streamed.output_tokens) == (1200, 300)


def test_a_scene_agent_turn_still_waits_for_its_whole_response(responses: _Responses) -> None:
    responses.replies.append(httpx2.Response(200, json=CARD_ANSWER))

    reply = OpenAIProvider().take_turn(_request("scene_agent"))

    asked = json.loads(responses.sent[0].content)
    assert "stream" not in asked
    assert reply.turn.calls[0].arguments == CARD_ARGUMENTS
    assert reply.turn.says == "Here are the ideas."
    assert reply.reasoning == "Find three approaches."
    assert (reply.input_tokens, reply.output_tokens) == (1200, 300)


def test_a_failing_listener_does_not_break_the_turn(responses: _Responses) -> None:
    responses.stream(_card_stream())

    def failing(_: ToolInputSoFar) -> None:
        raise RuntimeError("The card saver stopped")

    reply = OpenAIProvider().take_turn(_request(on_tool_input=failing))

    assert reply.turn.calls[0].arguments == CARD_ARGUMENTS


@pytest.mark.parametrize(
    "trailing",
    [
        b"",
        b"data: {bad event}\n\n",
        b"data: []\n\n",
        _event("response.completed"),
        _event("error", code="server_error", message="Down"),
    ],
)
def test_a_stream_that_breaks_is_retryable(responses: _Responses, trailing: bytes) -> None:
    responses.stream(_event("response.in_progress", response=CARD_ANSWER) + trailing)

    with pytest.raises(OutsideServiceDown):
        OpenAIProvider().take_turn(_request())


@pytest.mark.parametrize("nested", [False, True])
def test_encrypted_reasoning_refused_inside_the_stream_is_dropped_once(
    responses: _Responses, nested: bool
) -> None:
    reasoning = CARD_ANSWER["output"][0]
    ciphertext = reasoning["encrypted_content"]
    body = {"code": "invalid_encrypted_content", "message": f"Cannot decrypt {ciphertext}"}
    responses.stream(_event("error", **({"error": body} if nested else body)))
    responses.stream(_card_stream())
    original = _request()
    request = replace(
        original,
        handoff=original.handoff.model_copy(
            update={
                "conversation": [
                    *original.handoff.conversation,
                    ToolUse(
                        call_id="old",
                        tool="show_plan_card",
                        arguments=CARD_ARGUMENTS,
                        result="Saved",
                        reasoning=[reasoning],
                    ),
                ]
            }
        ),
    )
    dropped: list[str] = []

    reply = OpenAIProvider().take_turn(replace(request, on_reasoning_dropped=dropped.append))

    first, retry = [json.loads(each.content) for each in responses.sent]
    assert reasoning in first["input"]
    assert retry == {**first, "input": [item for item in first["input"] if item != reasoning]}
    assert len(dropped) == 1 and ciphertext not in dropped[0]
    assert reply.turn.says == "Here are the ideas."


@pytest.mark.parametrize(
    ("code", "error"),
    [("content_filter", BlockedBySafetyFilter), ("insufficient_quota", RefusedForMoney)],
)
def test_in_band_refusals_keep_their_error_kind(
    responses: _Responses, code: str, error: type[Exception]
) -> None:
    responses.stream(_event("error", code=code, message="Refused"))

    with pytest.raises(error, match="Refused"):
        OpenAIProvider().take_turn(_request())


@pytest.mark.parametrize("silent", [False, True])
def test_the_time_limit_is_for_silence_not_total_turn_time(
    httpserver: HTTPServer,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    silent: bool,
) -> None:
    monkeypatch.setattr(catalog, "ANSWER_SECONDS", 0.5)
    settings.OPENAI_BASE_URL = httpserver.url_for("/v1")

    def chunks() -> Iterator[bytes]:
        if silent:
            yield _event("response.in_progress", response=CARD_ANSWER)
            time.sleep(0.8)
            return
        for _ in range(6):
            yield _event("response.in_progress", response=CARD_ANSWER)
            time.sleep(0.12)
        yield _event("response.completed", response=CARD_ANSWER)

    httpserver.expect_oneshot_request("/v1/responses").respond_with_handler(
        lambda _: Response(chunks(), mimetype="text/event-stream")
    )
    provider = OpenAIProvider()

    if silent:
        with pytest.raises(OutsideServiceDown):
            provider.take_turn(_request())
    else:
        assert provider.take_turn(_request()).turn.says == "Here are the ideas."


@pytest.mark.parametrize(
    ("reason", "error", "match"),
    [
        ("content_filter", BlockedBySafetyFilter, "safety filter stopped"),
        ("max_output_tokens", UnusableReply, "stopped before the end"),
        (None, UnusableReply, "it refused"),
    ],
)
def test_a_filtered_incomplete_or_refused_stream_keeps_its_bill(
    responses: _Responses,
    reason: str | None,
    error: type[BlockedBySafetyFilter] | type[UnusableReply],
    match: str,
) -> None:
    answer = openai_reply({"type": "refusal", "refusal": "Can't answer."})
    status = "completed"
    if reason is not None:
        status = "incomplete"
        answer.update(status=status, incomplete_details={"reason": reason})
    responses.stream(_event(f"response.{status}", response=answer))

    with pytest.raises(error, match=match) as refused:
        OpenAIProvider().take_turn(_request())

    failure = refused.value
    assert isinstance(failure, (BlockedBySafetyFilter, UnusableReply))
    assert (failure.input_tokens, failure.output_tokens) == (1200, 300)
