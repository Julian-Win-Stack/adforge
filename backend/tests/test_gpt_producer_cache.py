from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from pytest_django import Settings
from pytest_httpserver import HTTPServer

from chat.models import Session
from gateway import gateway
from gateway.models import ModelCall
from gateway.openai_adapter import OpenAIProvider
from gateway.types import (
    Happened,
    Said,
    StepFinished,
    ToolUse,
    TurnHandoff,
    TurnRequest,
    UnusableReply,
)

from .conftest import openai_turn


def _request() -> TurnRequest:
    return TurnRequest(
        purpose="produce",
        model="gpt-6.3-astra",
        instructions="Make the ad.",
        handoff=TurnHandoff(conversation=[Said(by="user", text="Make an ad.")], tools=[]),
        tools=(),
    )


def _sent(httpserver: HTTPServer) -> list[dict[str, Any]]:
    return [request.get_json() for request, _ in httpserver.log]


def test_gpt_marks_the_previous_and_current_ends_without_rewriting_earlier_items(
    settings: Settings, httpserver: HTTPServer, openai_server: Callable[..., None]
) -> None:
    settings.GPT_PRODUCER_CACHE_MARKS = True
    openai_server(openai_turn("First."), openai_turn("Second."), openai_turn("Third."))
    provider = OpenAIProvider()
    request = _request()
    first = provider.take_turn(request)
    tool = ToolUse(call_id="call_1", tool="work", arguments={}, result="Started.")
    request.handoff.conversation.append(tool)
    second = provider.take_turn(replace(request, previous_cache_end=first.cache_end))
    request.handoff.conversation.append(StepFinished(text="The ad is ready."))
    third = provider.take_turn(replace(request, previous_cache_end=second.cache_end))

    first_sent, second_sent, third_sent = _sent(httpserver)
    breakpoint = {"mode": "explicit"}
    first_items, second_items, third_items = (
        sent["input"] for sent in (first_sent, second_sent, third_sent)
    )
    assert first_items == second_items[:1]
    assert first_items[0]["content"][-1]["prompt_cache_breakpoint"] == breakpoint
    assert second_items[-1]["output"][-1]["prompt_cache_breakpoint"] == breakpoint
    assert third_items[1:3] == second_items[1:3]
    assert third_items[0]["content"] == [{"type": "input_text", "text": "Make an ad."}]
    assert third_items[-1]["content"][-1]["prompt_cache_breakpoint"] == breakpoint
    assert third_items[-1]["role"] == "developer"
    assert all("prompt_cache_options" not in sent for sent in _sent(httpserver))
    assert len({first.cache_end, second.cache_end, third.cache_end, ""}) == 4


@pytest.mark.parametrize("earlier_copies", [0, 2])
def test_gpt_skips_a_previous_end_if_it_is_missing_or_ambiguous(
    settings: Settings,
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    earlier_copies: int,
) -> None:
    settings.GPT_PRODUCER_CACHE_MARKS = True
    openai_server(openai_turn("First."), openai_turn("Next."))
    provider = OpenAIProvider()
    request = _request()
    first = provider.take_turn(request)
    later = StepFinished(text="New rendering after a picture step.")
    request.handoff.conversation[:] = [*request.handoff.conversation * earlier_copies, later]
    provider.take_turn(replace(request, previous_cache_end=first.cache_end))

    sent = _sent(httpserver)[-1]["input"]
    assert (
        sent[:-1]
        == [{"role": "user", "content": [{"type": "input_text", "text": "Make an ad."}]}]
        * earlier_copies
    )
    assert sent[-1]["content"][-1]["prompt_cache_breakpoint"] == {"mode": "explicit"}


@pytest.mark.parametrize(("enabled", "purpose"), [(False, "produce"), (True, "scene_agent")])
def test_gpt_keeps_its_original_wire_format_when_marks_do_not_apply(
    settings: Settings,
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    enabled: bool,
    purpose: str,
) -> None:
    settings.GPT_PRODUCER_CACHE_MARKS = enabled
    openai_server(openai_turn("First."))
    request = replace(_request(), purpose=purpose)
    request.handoff.conversation.extend(
        [
            ToolUse(call_id="call_1", tool="work", arguments={}, result="Started."),
            StepFinished(text="The ad is ready."),
        ]
    )
    reply = OpenAIProvider().take_turn(request)

    sent = _sent(httpserver)[0]
    assert sent["input"] == [
        {"role": "user", "content": "Make an ad."},
        {"type": "function_call", "call_id": "call_1", "name": "work", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_1", "output": "Started."},
        {"role": "developer", "content": "The ad is ready."},
    ]
    assert "prompt_cache_options" not in sent
    assert reply.cache_end == ""


@pytest.mark.django_db
def test_gpt_keeps_the_settings_from_a_filtered_response_on_its_retry(
    settings: Settings, httpserver: HTTPServer, openai_server: Callable[..., None]
) -> None:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    settings.OPENAI_TEXT_ON_AZURE = False
    settings.OPENAI_REASONING_SUMMARY = "auto"
    settings.GPT_PRODUCER_CACHE_MARKS = True
    chat = Session.objects.create()
    blocked = {
        **openai_turn(),
        "status": "incomplete",
        "incomplete_details": {"reason": "content_filter"},
        "reasoning": {"effort": "high"},
        "image": {"context_compression": "enabled"},
    }
    openai_server(blocked, openai_turn("I'll make the ad."))

    reply = gateway.take_turn(
        session=chat,
        purpose="produce",
        instructions="Make the ad.",
        conversation=[Said(by="user", text="Make an ad.")],
        tools=[],
    )

    assert reply.says == "I'll make the ad."
    opening, retry = _sent(httpserver)
    assert opening["reasoning"] == {"summary": "auto"}
    assert "image" not in opening
    assert retry["reasoning"] == {"summary": "auto", "effort": "high"}
    assert retry["image"] == {"context_compression": "enabled"}
    chat.refresh_from_db()
    assert chat.gpt_producer_settings == {
        "reasoning_effort": "high",
        "context_compression": "enabled",
    }
    first_call, second_call = ModelCall.objects.filter(session=chat, purpose="produce")
    assert first_call.outcome == ModelCall.Outcome.FAILED
    assert first_call.cache_end and first_call.cache_end == second_call.cache_end


@pytest.mark.django_db
def test_gpt_marks_the_most_recent_billed_request_even_if_its_reply_was_unusable(
    settings: Settings, httpserver: HTTPServer, openai_server: Callable[..., None]
) -> None:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    settings.GPT_PRODUCER_CACHE_MARKS = True
    chat = Session.objects.create()
    incomplete = {
        **openai_turn(),
        "status": "incomplete",
        "incomplete_details": {"reason": "max_output_tokens"},
    }
    openai_server(openai_turn("First."), incomplete, openai_turn("Third."))
    history: list[Happened] = [Said(by="user", text="Make an ad.", source_id="message:1")]
    gateway.take_turn(
        session=chat, purpose="produce", instructions="", conversation=history, tools=[]
    )
    history.append(StepFinished(text="The product photos are ready.", source_id="note:1"))
    with pytest.raises(UnusableReply, match="max_output_tokens"):
        gateway.take_turn(
            session=chat, purpose="produce", instructions="", conversation=history, tools=[]
        )
    history.append(Said(by="user", text="Make it bright.", source_id="message:2"))
    gateway.take_turn(
        session=chat, purpose="produce", instructions="", conversation=history, tools=[]
    )

    sent = _sent(httpserver)[-1]["input"]
    assert "prompt_cache_breakpoint" not in sent[-3]["content"][-1]
    assert sent[-2]["content"][-1]["prompt_cache_breakpoint"] == {"mode": "explicit"}
    assert sent[-1]["content"][-1]["prompt_cache_breakpoint"] == {"mode": "explicit"}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("reported", "reasoning", "image"),
    [
        (
            {"reasoning": {"effort": "high"}, "image": {"context_compression": "enabled"}},
            "high",
            "enabled",
        ),
        ({"reasoning": {"effort": "high"}}, "high", None),
        ({}, None, None),
    ],
)
def test_gpt_producer_uses_what_its_first_response_reported_on_later_turns(
    settings: Settings,
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    reported: dict[str, Any],
    reasoning: str | None,
    image: str | None,
) -> None:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    settings.OPENAI_REASONING_SUMMARY = "auto"
    settings.GPT_PRODUCER_CACHE_MARKS = True
    chat = Session.objects.create()
    first = {**openai_turn("First."), **reported}
    later = {
        **openai_turn("Later."),
        "reasoning": {"effort": "medium"},
        "image": {"context_compression": "disabled"},
    }
    openai_server(first, later, later)

    history = []
    for index in range(3):
        history.append(Said(by="user", text=f"Owner's note {index}", source_id=f"message:{index}"))
        gateway.take_turn(
            session=Session.objects.get(pk=chat.pk),
            purpose="produce",
            instructions="Make the ad.",
            conversation=history,
            tools=[],
        )

    first_sent, *later_sent = _sent(httpserver)
    assert first_sent["reasoning"] == {"summary": "auto"}
    assert "image" not in first_sent
    for sent in later_sent:
        assert sent["reasoning"] == (
            {"summary": "auto", "effort": reasoning} if reasoning else {"summary": "auto"}
        )
        if image:
            assert sent["image"] == {"context_compression": image}
        else:
            assert "image" not in sent
        assert sent["input"][-2]["content"][-1]["prompt_cache_breakpoint"] == {"mode": "explicit"}
    cache_ends = ModelCall.objects.filter(session=chat, purpose="produce").values_list(
        "cache_end", flat=True
    )
    assert len(set(cache_ends) | {""}) == 4
