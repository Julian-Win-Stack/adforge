"""The Producer's Claude requests, with no network or paid model calls."""

import json
import re
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import anthropic
import httpx2
import pytest
from anthropic.types import Message, ToolUseBlock
from django.db import connection
from django.utils import timezone
from pydantic import BaseModel
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents import loop
from agents.models import PictureLeft
from chat.models import Session
from gateway import catalog, gateway
from gateway.anthropic_adapter import AnthropicProvider, _messages
from gateway.gateway import _load, take_turn
from gateway.models import ClaudeFile, ModelCall
from gateway.types import (
    Happened,
    Image,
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
from jobs.picture_rules import (
    BEFORE_FILM_FACT,
    BEFORE_IDEAS,
    BEFORE_PICTURES_PREFIX,
    DEC24_PEOPLE_BEFORE_FILM,
    DEC24_PEOPLE_BEFORE_PICTURES,
    DEC24_PEOPLE_FILM_FACT,
    OLD_BEFORE_IDEAS,
    PEOPLE_BEFORE_FILM,
    PEOPLE_BEFORE_PICTURES,
    PEOPLE_FILM_FACT,
)

from .conftest import chat, picture, recorded, shop_owner
from .traced import Traces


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


def test_the_producer_uses_opus_with_room_for_its_output_and_known_prices() -> None:
    model = catalog.MODEL_FOR_PURPOSE["produce"]
    assert model == "claude-opus-5-5"
    assert catalog.CONTEXT_WINDOW[model].context == 1_000_000
    assert catalog.max_input_tokens(model) == 936_000
    assert catalog.cost_usd(model, 1000, 500) == Decimal("0.014")


def test_compaction_does_not_send_another_request_on_a_transient_error(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    requests: list[httpx2.Request] = []

    def overloaded(sent: httpx2.Request) -> httpx2.Response:
        requests.append(sent)
        return httpx2.Response(529, json={"error": {"type": "overloaded_error", "message": "Busy"}})

    settings.CLAUDE_API_KEY = "test-key"
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Unrelated: value")
    sdk = anthropic.Anthropic
    with httpx2.Client(transport=httpx2.MockTransport(overloaded)) as transport:
        monkeypatch.setattr(
            anthropic, "Anthropic", lambda **options: sdk(http_client=transport, **options)
        )
        with pytest.raises(OutsideServiceDown):
            AnthropicProvider().summarize(
                request([Said(by="user", text="Keep working.")]), "Summarize"
            )

    assert len(requests) == 1
    assert "x-unrelated" not in requests[0].headers
    assert json.loads(requests[0].content)["compaction"]["type"] == "summarize"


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
    # The conversation ends the request: nothing follows it (#1426).
    assert sent[-1] == {"type": "text", "text": "Detail 59", "cache_control": {"type": "ephemeral"}}
    assert "cache_control" not in sent[1 if keep_previous else 0]
    if interrupted is not None:
        assert recorded(api, session_id, kind=notices.CLAUDE_CACHE_MISS.name) == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("seconds", "read", "pictures_left", "missed"),
    [
        (60, 0, False, True),
        (360, 0, False, False),
        (60, 119_000, False, False),
        # Pictures that left for room change the conversation's start, as a summary does.
        (60, 0, True, False),
    ],
)
def test_a_claude_cache_miss_is_recorded_only_for_a_warm_turn(
    api: APIClient,
    session_id: str,
    anthropic_client: MagicMock,
    seconds: int,
    read: int,
    pictures_left: bool,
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
    if pictures_left:
        PictureLeft.objects.create(session=session, source={}, label="Drawing", key="a.png")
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


@pytest.mark.django_db
def test_pictures_and_parallel_results_go_in_their_protocol_order_with_nothing_after(
    anthropic_client: MagicMock,
) -> None:
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.return_value = answer("Seen.")
    anthropic_client.files.upload.return_value.id = "file_shop"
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
    handoff = TurnHandoff(conversation=history, tools=["look"])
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
        {"type": "image", "source": {"type": "file", "file_id": "file_shop"}},
    ]
    anthropic_client.files.upload.assert_called_once_with(file=("picture.png", b"pic", "image/png"))
    assert results[2] == {"type": "text", "text": "[System note] The drawings are ready."}
    # The conversation's last answer ends the request: no status note follows it (#1426).
    [last] = messages[-1]["content"]
    assert last["tool_use_id"] == "use_3"
    assert last["cache_control"] == {"type": "ephemeral"}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("tool", "closing"),
    [
        ("use_shop_photo", BEFORE_FILM_FACT),
        ("use_shop_photo", PEOPLE_FILM_FACT),
        ("use_shop_photo", PEOPLE_BEFORE_FILM),
        (
            "write_plan",
            f"{BEFORE_PICTURES_PREFIX}Scene 2 shows a person. {PEOPLE_BEFORE_PICTURES}",
        ),
        ("use_shop_photo", DEC24_PEOPLE_FILM_FACT),
        ("use_shop_photo", DEC24_PEOPLE_BEFORE_FILM),
        (
            "write_plan",
            f"{BEFORE_PICTURES_PREFIX}Scene 2 shows a person. {DEC24_PEOPLE_BEFORE_PICTURES}",
        ),
    ],
    ids=[
        "product",
        "product-and-people",
        "people",
        "plan",
        "saved-product-and-people",
        "saved-people",
        "saved-plan",
    ],
)
def test_the_picture_and_its_label_reach_claude_before_the_guidance(
    anthropic_client: MagicMock, tool: str, closing: str
) -> None:
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.return_value = answer("Seen.")
    anthropic_client.files.upload.return_value.id = "file_start"
    photo = Shown(label="Starting picture 1", key="start.png")
    history: list[Happened] = [
        ToolUse(
            tool=tool,
            call_id="use_1",
            arguments={},
            result=f"Photo fitted.\n\n{closing}",
            pictures=[photo],
        ),
        StepFinished(text=f"Drawing ready.\n\n{closing}", pictures=[photo]),
    ]
    image = LoadedImage(label=photo.label, key=photo.key, media_type="image/png", data=b"pic")

    AnthropicProvider().take_turn(replace(request(history), images=(image,)))

    messages = anthropic_client.messages.stream.call_args.kwargs["messages"]
    fitted, *drawn = messages[-1]["content"]
    for blocks in (fitted["content"], drawn):
        assert [block["type"] for block in blocks] == ["text", "text", "image", "text"]
        assert blocks[1]["text"] == photo.label
        assert blocks[-1]["text"] == closing


@pytest.mark.parametrize("closing", [OLD_BEFORE_IDEAS, BEFORE_IDEAS], ids=["saved", "new"])
def test_the_page_picture_reaches_claude_before_ideas_guidance(closing: str) -> None:
    photo = Shown(label="Shop photo", key="shop.png")
    page = ToolUse(
        tool="read_page",
        call_id="read-page",
        arguments={},
        result=f"Read the page.\n\n{closing}",
        pictures=[photo],
    )
    source = {"type": "file", "file_id": "file_shop"}

    messages, _ = _messages([page], {photo.key: source})

    assert messages[-1]["content"][0]["content"] == [
        {"type": "text", "text": "Read the page."},
        {"type": "text", "text": photo.label},
        {"type": "image", "source": source},
        {"type": "text", "text": closing},
    ]


def status_error(
    code: int, error_type: type[anthropic.APIStatusError], detail: str
) -> anthropic.APIStatusError:
    response = httpx2.Response(
        code, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    )
    return error_type(detail, response=response, body={"error": {"message": detail}})


@pytest.mark.django_db
def test_a_second_turn_uploads_only_new_pictures_and_still_records_every_picture(
    anthropic_client: MagicMock, monkeypatch: pytest.MonkeyPatch, traces: Traces
) -> None:
    content = {f"photo-{i}.png": picture(12, 12, (i, 0, 0)) for i in range(3)}
    read = MagicMock(side_effect=content.__getitem__)
    monkeypatch.setattr(file_store, "read", read)
    anthropic_client.files.upload.side_effect = [SimpleNamespace(id=f"file_{i}") for i in range(3)]
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.return_value = answer("Seen.")
    session = Session.objects.create(owner=shop_owner())
    pictures = [Shown(label=f"Photo {i}", key=key) for i, key in enumerate(content)]

    for count in (2, 3, 3):
        take_turn(
            session=session,
            purpose="produce",
            instructions="Make the ad.",
            conversation=[Said(by="user", text="Hi", pictures=pictures[:count])],
            tools=[],
        )

    assert [entry.args[0] for entry in read.call_args_list] == list(content)
    assert [entry.kwargs["file"] for entry in anthropic_client.files.upload.call_args_list] == [
        ("picture.png", data, "image/png") for data in content.values()
    ]
    requests = [entry.kwargs for entry in anthropic_client.messages.stream.call_args_list]
    for count, sent in enumerate(requests, start=2):
        assert "base64" not in json.dumps(sent["messages"])
        blocks = sent["messages"][0]["content"]
        assert [block["text"] for block in blocks[1 : 2 * count + 1 : 2]] == [
            image.label for image in pictures[:count]
        ]
        assert [block["source"] for block in blocks[2 : 2 * count + 1 : 2]] == [
            {"type": "file", "file_id": f"file_{i}"} for i in range(count)
        ]
        assert sent["extra_headers"] == {"anthropic-beta": "thinking-binding-controls-2026-08-01"}
    call = ModelCall.objects.last()
    assert call is not None
    assert call.images == [{"label": image.label, "key": image.key} for image in pictures]
    first, second, replay = traces.all()
    for trace, count in ((first, 2), (second, 3), (replay, 3)):
        given = trace.value("input")
        assert given["handoff"]["conversation"][0]["pictures"] == [
            photo.model_dump() for photo in pictures[:count]
        ]
        assert "shown" not in given


@pytest.mark.django_db(transaction=True)
def test_two_workers_share_an_upload_of_the_same_picture(anthropic_client: MagicMock) -> None:
    photo = Shown(label="Shop photo", key="shop.png")
    turn_request = replace(
        request([Said(by="user", text="Hi", pictures=[photo])]),
        images=(LoadedImage(photo.label, photo.key, "image/png", b"pic"),),
    )
    start = Barrier(2, timeout=10)

    def upload(**kwargs: Any) -> SimpleNamespace:
        # Keep the simulated upload in flight while the other worker begins its turn.
        time.sleep(0.3)
        return SimpleNamespace(id="file_shared")

    anthropic_client.files.upload.side_effect = upload
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.return_value = answer("Seen.")

    def take() -> str:
        try:
            start.wait()
            return AnthropicProvider().take_turn(turn_request).turn.says
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as workers:
        turns = [workers.submit(take) for _ in range(2)]
        assert [turn.result(timeout=15) for turn in turns] == ["Seen.", "Seen."]

    anthropic_client.files.upload.assert_called_once()
    assert list(ClaudeFile.objects.values_list("key", "file_id")) == [(photo.key, "file_shared")]
    sent = anthropic_client.messages.stream.call_args_list
    assert len(sent) == 2
    assert [turn.kwargs["messages"][0]["content"][2]["source"] for turn in sent] == [
        {"type": "file", "file_id": "file_shared"},
        {"type": "file", "file_id": "file_shared"},
    ]


@pytest.mark.django_db
def test_a_missing_file_is_uploaded_again_and_the_turn_is_retried(
    api: APIClient, session_id: str, anthropic_client: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    photo = Shown(label="Shop photo", key="shop.png")
    other = Shown(label="Back of the product", key="back.png")
    ClaudeFile.objects.bulk_create(
        [
            ClaudeFile(key=photo.key, file_id="file_missing"),
            ClaudeFile(key=other.key, file_id="file_back"),
        ]
    )
    read = MagicMock(return_value=picture(12, 12, (0, 255, 0)))
    monkeypatch.setattr(file_store, "read", read)
    mock_upload = anthropic_client.files.upload
    mock_upload.return_value.id = "file_replacement"
    enter_stream = anthropic_client.messages.stream.return_value.__enter__
    enter_stream.return_value.get_final_message.return_value = answer("Seen.")
    enter_stream.side_effect = [
        status_error(404, anthropic.NotFoundError, "File `file_missing` not found."),
        enter_stream.return_value,
    ]

    result = take_turn(
        session=Session.objects.get(pk=session_id),
        purpose="produce",
        instructions="Make the ad.",
        conversation=[Said(by="user", text="Hi", pictures=[photo, other])],
        tools=[],
    )

    assert result.says == "Seen."
    assert len(recorded(api, session_id, kind=notices.CLAUDE_FILE_REJECTED.name)) == 1
    assert chat(api, session_id) == []
    # Claude names one missing file per error, so every id the turn sent is replaced.
    assert sorted(call.args[0] for call in read.call_args_list) == [other.key, photo.key]
    assert mock_upload.call_count == 2
    assert ClaudeFile.objects.get(pk=photo.key).file_id == "file_replacement"
    sent = anthropic_client.messages.stream.call_args_list
    assert len(sent) == 2
    assert [
        [
            block["source"]["file_id"]
            for block in turn.kwargs["messages"][0]["content"]
            if block["type"] == "image"
        ]
        for turn in sent
    ] == [["file_missing", "file_back"], ["file_replacement", "file_replacement"]]


@pytest.mark.parametrize(
    ("upload_error", "raised", "notice"),
    [
        (
            status_error(400, anthropic.BadRequestError, "Upload is invalid."),
            ModelRequestFailed,
            notices.CLAUDE_REQUEST_FAILED,
        ),
        (
            status_error(429, anthropic.RateLimitError, "Upload is rate limited."),
            OutsideServiceDown,
            notices.CLAUDE_SERVICE_DOWN,
        ),
    ],
)
@pytest.mark.django_db
def test_an_upload_failure_records_the_claude_notice_without_requesting_a_turn(
    api: APIClient,
    session_id: str,
    anthropic_client: MagicMock,
    upload_error: Exception,
    raised: type[Exception],
    notice: notices.Kind,
) -> None:
    anthropic_client.files.upload.side_effect = upload_error
    key = file_store.save("photo.png", picture(12, 12, (0, 255, 0)))

    with pytest.raises(raised, match=str(upload_error)):
        take_turn(
            session=Session.objects.get(pk=session_id),
            purpose="produce",
            instructions="Make the ad.",
            conversation=[Said(by="user", text="Hi", pictures=[Shown(label="Photo", key=key)])],
            tools=[],
        )

    assert len(recorded(api, session_id, kind=notice.name)) == 1
    assert not ClaudeFile.objects.exists()
    anthropic_client.messages.stream.assert_not_called()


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


@pytest.mark.django_db(transaction=True)
def test_a_chat_over_claudes_input_limit_tells_the_owner_it_is_full_once_per_stop(
    api: APIClient,
    session_id: str,
    say: Callable[..., None],
    anthropic_client: MagicMock,
    sentry_events: list[dict[str, Any]],
) -> None:
    too_long = status_error(
        400, anthropic.BadRequestError, "prompt is too long: 1012345 tokens > 1000000 maximum"
    )
    opening = anthropic_client.messages.stream.return_value.__enter__
    stream = opening.return_value
    opening.side_effect = [too_long, too_long, stream]
    stream.get_final_message.return_value = answer("What should we work on?")

    say("Make me an ad")

    # The owner reads the truth, under its own kind, not "send me any message".
    assert chat(api, session_id) == [("user", "Make me an ad"), ("notice", loop.CHAT_FULL)]
    assert recorded(api, session_id, kind=notices.CHAT_FULL.name) == [("problem", loop.CHAT_FULL)]
    assert recorded(api, session_id, kind=notices.PRODUCER_STOPPED.name) == []
    # The developer record says it was over the limit, and by how much.
    assert [
        event["extra"]["text"]
        for event in sentry_events
        if event["fingerprint"] == ["notice", "producer_gave_up"]
    ] == [
        "The producer stopped: the chat is over Claude's input limit "
        "(1,012,345 tokens, limit 1,000,000, 12,345 over)."
    ]
    assert ModelCall.objects.get().error.startswith("ChatTooLong: ")

    # A later message starts the Producer again; still over the limit, the same line, once.
    say("Carry on")
    assert chat(api, session_id)[-2:] == [("user", "Carry on"), ("notice", loop.CHAT_FULL)]
    assert len(recorded(api, session_id, kind=notices.CHAT_FULL.name)) == 2

    # Once it fits (a summary made room), the chat carries on.
    say("Carry on")
    assert chat(api, session_id)[-1] == ("agent", "What should we work on?")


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
    settings.CLAUDE_BEDROCK_API_KEY = ""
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


STALE = ("file_old_0", "file_old_1", "file_old_2")


def _stale_pictures(monkeypatch: pytest.MonkeyPatch) -> tuple[list[Shown], MagicMock]:
    """Three pictures whose saved ids belong to an account the key no longer reaches."""
    shown = [Shown(label=f"Photo {i}", key=f"photo-{i}.png") for i in range(3)]
    ClaudeFile.objects.bulk_create(
        [ClaudeFile(key=each.key, file_id=old) for each, old in zip(shown, STALE, strict=True)]
    )
    content = {each.key: picture(12, 12, (i, 0, 0)) for i, each in enumerate(shown)}
    monkeypatch.setattr(file_store, "read", MagicMock(side_effect=content.__getitem__))
    return shown, MagicMock(side_effect=[SimpleNamespace(id=f"file_new_{i}") for i in range(3)])


def _rejects_stale_files(answer_with: Callable[[], object]) -> Callable[..., object]:
    """Answer like Claude after a key switch: a 404 naming the first stale file sent."""

    def request(**kwargs: Any) -> object:
        sent = re.findall(r"\bfile_[\w-]+", json.dumps(kwargs["messages"]))
        stale = [file_id for file_id in sent if file_id in STALE]
        if stale:
            raise status_error(404, anthropic.NotFoundError, f"File `{stale[0]}` not found.")
        return answer_with()

    return request


@pytest.mark.django_db
def test_every_stale_picture_is_uploaded_again_after_a_key_switch(
    api: APIClient, session_id: str, anthropic_client: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown, upload = _stale_pictures(monkeypatch)
    anthropic_client.files.upload = upload
    final = MagicMock()
    final.get_final_message.return_value = answer("Seen.")
    stream = anthropic_client.messages.stream
    stream.side_effect = _rejects_stale_files(lambda: MagicMock(__enter__=lambda _: final))

    result = take_turn(
        session=Session.objects.get(pk=session_id),
        purpose="produce",
        instructions="Make the ad.",
        conversation=[Said(by="user", text="Hi", pictures=shown)],
        tools=[],
    )

    assert result.says == "Seen."
    assert stream.call_count == 2
    assert upload.call_count == 3
    assert sorted(ClaudeFile.objects.values_list("file_id", flat=True)) == [
        "file_new_0",
        "file_new_1",
        "file_new_2",
    ]
    assert len(recorded(api, session_id, kind=notices.CLAUDE_FILE_REJECTED.name)) == 1


@pytest.mark.django_db
def test_a_turn_still_rejected_after_one_replacement_round_stops(
    anthropic_client: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown, upload = _stale_pictures(monkeypatch)
    anthropic_client.files.upload = upload
    stream = anthropic_client.messages.stream
    stream.side_effect = [
        status_error(404, anthropic.NotFoundError, "File `file_old_0` not found."),
        status_error(404, anthropic.NotFoundError, "File `file_new_0` not found."),
    ]
    turn = replace(
        request([Said(by="user", text="Hi", pictures=shown)]),
        images=tuple(Image(each.label, each.key) for each in shown),
        load_image=_load,
    )

    with pytest.raises(ModelRequestFailed, match="file_new_0"):
        AnthropicProvider().take_turn(turn)

    assert stream.call_count == 2
    assert upload.call_count == 3


@pytest.mark.django_db
def test_a_summary_uploads_stale_pictures_again_and_retries_once(
    anthropic_client: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Imported here: test_producer_summary imports this module.
    from .test_producer_summary import _BLOCK, _summary_reply

    shown, upload = _stale_pictures(monkeypatch)
    anthropic_client.files.upload = upload
    create = anthropic_client.beta.messages.create
    create.side_effect = _rejects_stale_files(lambda: _summary_reply(_BLOCK))
    turn = replace(
        request([Said(by="user", text="Hi", pictures=shown)]),
        images=tuple(Image(each.label, each.key) for each in shown),
        load_image=_load,
        on_file_rejected=MagicMock(),
    )

    reply = AnthropicProvider().summarize(turn, "Summarize")

    assert reply.block["content"] == _BLOCK["content"]
    assert create.call_count == 2
    assert upload.call_count == 3
    assert turn.on_file_rejected is not None
    cast(MagicMock, turn.on_file_rejected).assert_called_once_with()


def compaction_stream(block: dict[str, Any]) -> bytes:
    """A summary request's stream: the compaction block arrives whole at its start."""

    def event(name: str, **fields: Any) -> str:
        return f"event: {name}\ndata: {json.dumps({'type': name, **fields})}\n\n"

    message = answer("").model_dump(mode="json")
    message.update(content=[], stop_reason=None)
    iteration = {
        "type": "compaction",
        "input_tokens": 345,
        "cache_read_input_tokens": 535_455,
        "cache_creation_input_tokens": 12,
        "output_tokens": 500,
    }
    return (
        event("message_start", message=message)
        + event("ping")
        + event("content_block_start", index=0, content_block=block)
        + event("content_block_stop", index=0)
        + event(
            "message_delta",
            delta={"stop_reason": "compaction"},
            usage={"output_tokens": 500, "iterations": [iteration]},
        )
        + event("message_stop")
    ).encode()


def test_a_summary_is_streamed_so_a_long_read_keeps_its_connection(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    # Imported here: test_producer_summary imports this module.
    from .test_producer_summary import _BLOCK

    sent: list[dict[str, Any]] = []

    def send(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return httpx2.Response(
            200, headers={"Content-Type": "text/event-stream"}, content=compaction_stream(_BLOCK)
        )

    install_transport(monkeypatch, settings, send)

    reply = AnthropicProvider().summarize(
        request([Said(by="user", text="Keep working.")]), "Summarize"
    )

    [body] = sent
    assert body["stream"] is True
    assert body["compaction"] == {"type": "summarize", "instructions": "Summarize"}
    assert reply.block == _BLOCK
    assert (reply.fresh, reply.read, reply.written, reply.output_tokens) == (
        345,
        535_455,
        12,
        500,
    )


def test_a_summary_stream_that_drops_is_a_passing_outage_and_is_not_sent_again(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    sent = []

    def send(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(
            200, headers={"Content-Type": "text/event-stream"}, stream=InterruptedStream()
        )

    install_transport(monkeypatch, settings, send)

    with pytest.raises(OutsideServiceDown, match="connection dropped"):
        AnthropicProvider().summarize(request([Said(by="user", text="Keep working.")]), "Summarize")

    assert len(sent) == 1


def test_a_summary_stream_that_reports_overload_is_a_passing_outage(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    sent = []

    def send(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(
            200, headers={"Content-Type": "text/event-stream"}, content=stream_reply(error=True)
        )

    install_transport(monkeypatch, settings, send)

    with pytest.raises(OutsideServiceDown, match="Busy"):
        AnthropicProvider().summarize(request([Said(by="user", text="Keep working.")]), "Summarize")

    assert len(sent) == 1


def bedrock_transport(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    send: Callable[[httpx2.Request], httpx2.Response],
) -> None:
    sdk = anthropic.AnthropicBedrockMantle
    settings.CLAUDE_API_KEY = ""
    settings.CLAUDE_BEDROCK_API_KEY = "bedrock-key"
    settings.CLAUDE_BEDROCK_REGION = "us-east-1"
    client = httpx2.Client(transport=httpx2.MockTransport(send))
    monkeypatch.setattr(
        anthropic, "AnthropicBedrockMantle", lambda **kwargs: sdk(http_client=client, **kwargs)
    )


def test_with_a_bedrock_key_a_turn_goes_to_bedrock_with_its_pictures_inline(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    sent: list[httpx2.Request] = []

    def send(sent_request: httpx2.Request) -> httpx2.Response:
        sent.append(sent_request)
        return httpx2.Response(
            200, headers={"Content-Type": "text/event-stream"}, content=stream_reply("Seen.")
        )

    bedrock_transport(monkeypatch, settings, send)
    photo = Shown(label="Shop photo", key="shop.png")
    turn_request = replace(
        request([Said(by="user", text="Look.", pictures=[photo])]),
        images=(LoadedImage("Shop photo", "shop.png", "image/png", picture(40, 30, (0, 0, 255))),),
    )

    AnthropicProvider().take_turn(turn_request)

    [message] = sent
    assert str(message.url) == "https://bedrock-mantle.us-east-1.api.aws/anthropic/v1/messages"
    assert message.headers["authorization"] == "Bearer bedrock-key"
    body = json.loads(message.content)
    assert body["model"] == "anthropic.claude-opus-5-5"
    image = next(
        block
        for block in body["messages"][0]["content"]
        if isinstance(block, dict) and block.get("type") == "image"
    )
    assert image["source"]["type"] == "base64"
    assert image["source"]["media_type"] == "image/jpeg"


def test_with_a_bedrock_key_a_summary_goes_to_bedrock(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    from .test_producer_summary import _BLOCK

    sent: list[httpx2.Request] = []

    def send(sent_request: httpx2.Request) -> httpx2.Response:
        sent.append(sent_request)
        return httpx2.Response(
            200, headers={"Content-Type": "text/event-stream"}, content=compaction_stream(_BLOCK)
        )

    bedrock_transport(monkeypatch, settings, send)

    AnthropicProvider().summarize(request([Said(by="user", text="Keep working.")]), "Summarize")

    [message] = sent
    assert message.url.host == "bedrock-mantle.us-east-1.api.aws"
    assert json.loads(message.content)["model"] == "anthropic.claude-opus-5-5"


def test_on_bedrock_pictures_go_as_jpeg_at_the_same_size_and_the_same_bytes_each_turn() -> None:
    import base64
    import io

    import PIL.Image

    from gateway.anthropic_adapter import _inline_pictures

    png = LoadedImage("Photo 1", "p.png", "image/png", picture(1152, 2048, (200, 10, 10)))
    first = _inline_pictures((png,), None)["p.png"]
    again = _inline_pictures((png,), None)["p.png"]

    assert first == again
    assert first["media_type"] == "image/jpeg"
    sent = PIL.Image.open(io.BytesIO(base64.b64decode(first["data"])))
    assert (sent.format, sent.size) == ("JPEG", (1152, 2048))


def test_on_bedrock_a_jpeg_goes_as_it_is_and_transparency_goes_on_white() -> None:
    import base64
    import io

    import PIL.Image

    from gateway.anthropic_adapter import _inline_pictures

    jpeg = picture(300, 200, (10, 200, 10), format="JPEG")
    clear = io.BytesIO()
    PIL.Image.new("RGBA", (20, 20), (0, 0, 0, 0)).save(clear, format="PNG")
    sources = _inline_pictures(
        (
            LoadedImage("Photo 1", "p.jpg", "image/jpeg", jpeg),
            LoadedImage("Photo 2", "cut.png", "image/png", clear.getvalue()),
        ),
        None,
    )

    assert base64.b64decode(sources["p.jpg"]["data"]) == jpeg
    flat = PIL.Image.open(io.BytesIO(base64.b64decode(sources["cut.png"]["data"])))
    assert flat.convert("RGB").getpixel((10, 10)) == (255, 255, 255)


def both_routes(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    bedrock: Callable[[httpx2.Request], httpx2.Response],
    direct: Callable[[httpx2.Request], httpx2.Response],
) -> None:
    bedrock_transport(monkeypatch, settings, bedrock)
    install_transport(monkeypatch, settings, direct)
    settings.CLAUDE_BEDROCK_API_KEY = "bedrock-key"
    settings.CLAUDE_FALLBACK_TO_DIRECT = True
    # Today's door alone: the global door is checked with every_route.
    settings.CLAUDE_BEDROCK_DOORS = "regional"
    monkeypatch.setattr("gateway.anthropic_adapter.sleep", lambda seconds: None)


_STREAM = {"Content-Type": "text/event-stream", "Retry-After": "0.001"}


def bedrock_overloaded(how: str) -> Callable[[httpx2.Request], httpx2.Response]:
    def send(sent: httpx2.Request) -> httpx2.Response:
        if how == "529":
            return httpx2.Response(
                529,
                headers={"retry-after-ms": "1"},
                json={"type": "error", "error": {"type": "overloaded_error", "message": "Busy"}},
            )
        return httpx2.Response(200, headers=_STREAM, content=stream_reply(error=True))

    return send


@pytest.mark.parametrize("how", ["529", "mid-stream"])
def test_a_turn_bedrock_is_too_busy_for_goes_to_the_direct_api_the_same(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, how: str
) -> None:
    on_bedrock: list[httpx2.Request] = []
    direct: list[httpx2.Request] = []
    busy: list[str] = []

    def to_bedrock(sent: httpx2.Request) -> httpx2.Response:
        on_bedrock.append(sent)
        return bedrock_overloaded(how)(sent)

    def to_direct(sent: httpx2.Request) -> httpx2.Response:
        direct.append(sent)
        return httpx2.Response(200, headers=_STREAM, content=stream_reply("Carrying on."))

    both_routes(monkeypatch, settings, to_bedrock, to_direct)
    photo = Shown(label="Shop photo", key="shop.png")
    turn_request = replace(
        request([Said(by="user", text="Look.", pictures=[photo])]),
        images=(LoadedImage("Shop photo", "shop.png", "image/png", picture(40, 30, (0, 0, 255))),),
        on_bedrock_busy=busy.append,
    )

    reply = AnthropicProvider().take_turn(turn_request)

    assert reply.turn.says == "Carrying on."
    assert on_bedrock and len(direct) == 1
    assert len(busy) == 1 and "Busy" in busy[0]
    assert direct[0].url.host == "api.anthropic.com"
    sent_bedrock = json.loads(on_bedrock[0].content)
    sent_direct = json.loads(direct[0].content)
    assert sent_bedrock["model"] == "anthropic.claude-opus-5-5"
    assert sent_direct["model"] == "claude-opus-5-5"
    # The very same request, pictures inside it, so it fits the direct route as it is.
    assert sent_direct["messages"] == sent_bedrock["messages"]
    assert sent_direct["system"] == sent_bedrock["system"]


def test_a_chat_already_moved_to_the_direct_api_skips_bedrock(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    on_bedrock: list[httpx2.Request] = []
    direct: list[httpx2.Request] = []

    def to_direct(sent: httpx2.Request) -> httpx2.Response:
        direct.append(sent)
        return httpx2.Response(200, headers=_STREAM, content=stream_reply("Direct."))

    both_routes(monkeypatch, settings, on_bedrock.append, to_direct)  # type: ignore[arg-type]

    reply = AnthropicProvider().take_turn(replace(request([]), direct=True))

    assert reply.turn.says == "Direct."
    assert not on_bedrock
    assert json.loads(direct[0].content)["model"] == "claude-opus-5-5"


@pytest.mark.parametrize("why", ["no direct key", "switched off", "the chat keeps to bedrock"])
def test_without_the_direct_route_a_busy_bedrock_stops_the_turn_as_before(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, why: str
) -> None:
    direct: list[httpx2.Request] = []
    busy: list[str] = []
    both_routes(monkeypatch, settings, bedrock_overloaded("529"), direct.append)  # type: ignore[arg-type]
    if why == "no direct key":
        settings.CLAUDE_API_KEY = ""
    elif why == "switched off":
        settings.CLAUDE_FALLBACK_TO_DIRECT = False
    # A chat that keeps to Bedrock (a staff chat) is given no on_bedrock_busy.
    told = None if why == "the chat keeps to bedrock" else busy.append

    with pytest.raises(OutsideServiceDown, match="Busy"):
        AnthropicProvider().take_turn(replace(request([]), on_bedrock_busy=told))

    assert not direct and not busy


def test_when_the_direct_api_fails_too_the_bedrock_overload_stops_the_turn(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    def refused(sent: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            400,
            json={"type": "error", "error": {"type": "invalid_request_error", "message": "Cap"}},
        )

    both_routes(monkeypatch, settings, bedrock_overloaded("529"), refused)
    busy: list[str] = []

    with pytest.raises(OutsideServiceDown, match="Busy"):
        AnthropicProvider().take_turn(replace(request([]), on_bedrock_busy=busy.append))

    # Not moved: its retries try Bedrock again, as if there were no direct route.
    assert not busy


def bedrock_refuses(status: int, message: str) -> Callable[[httpx2.Request], httpx2.Response]:
    def send(sent: httpx2.Request) -> httpx2.Response:
        kind = "request_too_large" if status == 413 else "invalid_request_error"
        return httpx2.Response(
            status, json={"type": "error", "error": {"type": kind, "message": message}}
        )

    return send


def test_a_chat_that_keeps_to_bedrock_does_not_take_another_bedrock_error_direct(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    direct: list[httpx2.Request] = []
    both_routes(monkeypatch, settings, bedrock_refuses(400, "No"), direct.append)  # type: ignore[arg-type]

    # A staff chat is told only of overload, and never given on_bedrock_failed.
    with pytest.raises(ModelRequestFailed, match="No"):
        AnthropicProvider().take_turn(replace(request([]), on_bedrock_busy=print))

    assert not direct


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (400, "Access to Anthropic models is not allowed for this account."),
        (413, "Request size exceeds the limit"),
    ],
)
def test_a_users_turn_bedrock_fails_goes_to_the_direct_api_the_same(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, status: int, message: str
) -> None:
    on_bedrock: list[httpx2.Request] = []
    direct: list[httpx2.Request] = []
    failed: list[str] = []
    busy: list[str] = []

    def to_bedrock(sent: httpx2.Request) -> httpx2.Response:
        on_bedrock.append(sent)
        return bedrock_refuses(status, message)(sent)

    both_routes(monkeypatch, settings, to_bedrock, answered("Direct.", direct))

    reply = AnthropicProvider().take_turn(
        replace(request([]), on_bedrock_busy=busy.append, on_bedrock_failed=failed.append)
    )

    assert reply.turn.says == "Direct."
    assert len(on_bedrock) == 1 and len(direct) == 1 and not busy
    assert len(failed) == 1 and message in failed[0]
    assert (
        json.loads(direct[0].content)["messages"] == json.loads(on_bedrock[0].content)["messages"]
    )


def test_a_users_turn_bedrock_fails_skips_the_other_bedrock_doors(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    global_door: list[httpx2.Request] = []
    direct: list[httpx2.Request] = []
    failed: list[str] = []
    every_route(
        monkeypatch,
        settings,
        bedrock_refuses(400, "Access to Anthropic models is not allowed"),
        answered("Global.", global_door),
        answered("Direct.", direct),
    )

    reply = AnthropicProvider().take_turn(
        replace(request([]), on_bedrock_busy=print, on_bedrock_failed=failed.append)
    )

    assert reply.turn.says == "Direct."
    assert not global_door and len(direct) == 1 and len(failed) == 1


def test_when_the_direct_api_fails_too_the_bedrock_failure_stops_the_turn(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    direct: list[httpx2.Request] = []

    def refused(sent: httpx2.Request) -> httpx2.Response:
        direct.append(sent)
        return bedrock_refuses(400, "Cap")(sent)

    both_routes(monkeypatch, settings, bedrock_refuses(400, "Access not allowed"), refused)
    failed: list[str] = []

    with pytest.raises(ModelRequestFailed, match="Access not allowed"):
        AnthropicProvider().take_turn(replace(request([]), on_bedrock_failed=failed.append))

    # Not moved: its retries try Bedrock again, as if there were no direct route.
    assert direct and not failed


@pytest.mark.parametrize("why", ["no direct key", "switched off"])
def test_without_the_direct_route_a_bedrock_failure_stops_the_turn_as_before(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, why: str
) -> None:
    direct: list[httpx2.Request] = []
    failed: list[str] = []
    both_routes(monkeypatch, settings, bedrock_refuses(400, "No"), direct.append)  # type: ignore[arg-type]
    if why == "no direct key":
        settings.CLAUDE_API_KEY = ""
    else:
        settings.CLAUDE_FALLBACK_TO_DIRECT = False

    with pytest.raises(ModelRequestFailed, match="No"):
        AnthropicProvider().take_turn(replace(request([]), on_bedrock_failed=failed.append))

    assert not direct and not failed


def routed_where(
    settings: Settings, bedrock_raises: Exception
) -> tuple[AnthropicProvider, list[str], Callable[[Any], str]]:
    """A provider on Bedrock and the direct API, and a call that `bedrock_raises` on Bedrock
    and answers "direct" on the direct API, noting each route it was asked on."""
    settings.CLAUDE_BEDROCK_API_KEY = "bedrock-key"
    settings.CLAUDE_API_KEY = "direct-key"
    settings.CLAUDE_FALLBACK_TO_DIRECT = True
    settings.CLAUDE_BEDROCK_DOORS = "regional"
    asked: list[str] = []

    def call(client: Any) -> str:
        if isinstance(client, anthropic.AnthropicBedrockMantle):
            asked.append("bedrock")
            raise bedrock_raises
        asked.append("direct")
        return "direct"

    return AnthropicProvider(), asked, call


def a_bedrock_failure(kind: str) -> Exception:
    sent = httpx2.Request("POST", "https://bedrock-mantle.us-east-1.api.aws/v1/messages")
    if kind == "connection":
        return anthropic.APIConnectionError(request=sent)
    if kind == "timeout":
        return anthropic.APITimeoutError(request=sent)
    if kind == "transport":
        return httpx2.ReadError("reset", request=sent)
    if kind == "broken stream":
        return OutsideServiceDown("The stream broke")
    status = 500 if kind == "500" else 403
    return anthropic.APIStatusError(kind, response=httpx2.Response(status, request=sent), body=None)


@pytest.mark.parametrize(
    "kind", ["connection", "timeout", "transport", "broken stream", "500", "403"]
)
def test_any_bedrock_api_failure_sends_a_users_call_direct(settings: Settings, kind: str) -> None:
    provider, asked, call = routed_where(settings, a_bedrock_failure(kind))
    failed: list[str] = []

    reply = provider._routed(replace(request([]), on_bedrock_failed=failed.append), call)

    assert reply == "direct"
    assert asked == ["bedrock", "direct"] and len(failed) == 1


def test_a_failure_of_claudes_own_answer_or_our_code_never_goes_direct(settings: Settings) -> None:
    from gateway.anthropic_adapter import _UnreadableToolInput

    for ours in (
        _UnreadableToolInput("Unreadable", input_tokens=1, output_tokens=1),
        UnusableReply("No summary", input_tokens=1, output_tokens=1),
        ValueError("our own bug"),
    ):
        provider, asked, call = routed_where(settings, ours)
        failed: list[str] = []

        with pytest.raises(type(ours)):
            provider._routed(replace(request([]), on_bedrock_failed=failed.append), call)

        assert asked == ["bedrock"] and not failed


def test_a_summary_bedrock_is_too_busy_for_goes_to_the_direct_api(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    from .test_producer_summary import _BLOCK

    direct: list[httpx2.Request] = []
    busy: list[str] = []

    def to_direct(sent: httpx2.Request) -> httpx2.Response:
        direct.append(sent)
        return httpx2.Response(
            200, headers={"Content-Type": "text/event-stream"}, content=compaction_stream(_BLOCK)
        )

    both_routes(monkeypatch, settings, bedrock_overloaded("529"), to_direct)

    AnthropicProvider().summarize(
        replace(request([Said(by="user", text="Keep working.")]), on_bedrock_busy=busy.append),
        "Summarize",
    )

    [message] = direct
    assert message.url.host == "api.anthropic.com"
    assert json.loads(message.content)["model"] == "claude-opus-5-5"
    assert len(busy) == 1


def test_a_turn_bedrock_answers_never_touches_the_direct_api(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    direct: list[httpx2.Request] = []
    busy: list[str] = []

    def answered(sent: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers=_STREAM, content=stream_reply("On Bedrock."))

    both_routes(monkeypatch, settings, answered, direct.append)  # type: ignore[arg-type]

    reply = AnthropicProvider().take_turn(replace(request([]), on_bedrock_busy=busy.append))

    assert reply.turn.says == "On Bedrock."
    assert not direct and not busy


_GLOBAL_HOST = "bedrock-runtime.us-east-1.amazonaws.com"


def every_route(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    regional: Callable[[httpx2.Request], httpx2.Response],
    global_door: Callable[[httpx2.Request], httpx2.Response],
    direct: Callable[[httpx2.Request], httpx2.Response],
) -> None:
    """Today's Bedrock door, the global door, then the direct API. The global door and the
    direct API are both plain `anthropic.Anthropic` clients, told apart by their host."""

    def plain(sent: httpx2.Request) -> httpx2.Response:
        return global_door(sent) if sent.url.host == _GLOBAL_HOST else direct(sent)

    both_routes(monkeypatch, settings, regional, plain)
    settings.CLAUDE_BEDROCK_DOORS = "regional,global"


def answered(text: str, into: list[httpx2.Request]) -> Callable[[httpx2.Request], httpx2.Response]:
    def send(sent: httpx2.Request) -> httpx2.Response:
        into.append(sent)
        return httpx2.Response(200, headers=_STREAM, content=stream_reply(text))

    return send


def overloaded_into(
    into: list[httpx2.Request], how: str = "529"
) -> Callable[[httpx2.Request], httpx2.Response]:
    def send(sent: httpx2.Request) -> httpx2.Response:
        into.append(sent)
        if how == "503":
            return httpx2.Response(
                503,
                headers={"retry-after-ms": "1"},
                json={"type": "error", "error": {"type": "api_error", "message": "Busy"}},
            )
        return bedrock_overloaded(how)(sent)

    return send


@pytest.mark.parametrize("how", ["529", "mid-stream"])
@pytest.mark.parametrize("chat", ["user", "staff"])
def test_a_turn_todays_door_is_too_busy_for_goes_to_the_global_door_the_same(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, how: str, chat: str
) -> None:
    regional: list[httpx2.Request] = []
    global_door: list[httpx2.Request] = []
    direct: list[httpx2.Request] = []
    moved: list[tuple[str, str]] = []
    busy: list[str] = []
    every_route(
        monkeypatch,
        settings,
        overloaded_into(regional, how),
        answered("Global.", global_door),
        direct.append,  # type: ignore[arg-type]
    )
    photo = Shown(label="Shop photo", key="shop.png")
    turn_request = replace(
        request([Said(by="user", text="Look.", pictures=[photo])]),
        images=(LoadedImage("Shop photo", "shop.png", "image/png", picture(40, 30, (0, 0, 255))),),
        on_bedrock_busy=busy.append if chat == "user" else None,
        on_bedrock_door=lambda door, detail: moved.append((door, detail)),
    )

    reply = AnthropicProvider().take_turn(turn_request)

    assert reply.turn.says == "Global."
    assert regional and len(global_door) == 1 and not direct and not busy
    [(door, detail)] = moved
    assert door == "global" and "Busy" in detail
    assert global_door[0].url.path == "/anthropic/v1/messages"
    assert "bedrock-key" in {*global_door[0].headers.values()} | {
        global_door[0].headers.get("authorization", "").removeprefix("Bearer ")
    }
    sent_regional = json.loads(regional[0].content)
    sent_global = json.loads(global_door[0].content)
    assert sent_global["model"] == "global.anthropic.claude-opus-5-5"
    # The very same request, pictures inline, on the same Bedrock key.
    assert sent_global["messages"] == sent_regional["messages"]
    assert sent_global["system"] == sent_regional["system"]


def test_a_chat_on_the_global_door_asks_there_first(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    regional: list[httpx2.Request] = []
    global_door: list[httpx2.Request] = []
    moved: list[tuple[str, str]] = []
    every_route(
        monkeypatch,
        settings,
        regional.append,  # type: ignore[arg-type]
        answered("Global.", global_door),
        regional.append,  # type: ignore[arg-type]
    )

    reply = AnthropicProvider().take_turn(
        replace(
            request([]),
            bedrock_door="global",
            on_bedrock_door=lambda door, detail: moved.append((door, detail)),
        )
    )

    assert reply.turn.says == "Global."
    assert not regional and len(global_door) == 1 and not moved


@pytest.mark.parametrize("how", ["529", "503"])
def test_when_the_global_door_is_busy_too_a_users_chat_goes_direct(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, how: str
) -> None:
    global_door: list[httpx2.Request] = []
    direct: list[httpx2.Request] = []
    moved: list[tuple[str, str]] = []
    busy: list[str] = []
    every_route(
        monkeypatch,
        settings,
        bedrock_overloaded("529"),
        overloaded_into(global_door, how),
        answered("Direct.", direct),
    )

    reply = AnthropicProvider().take_turn(
        replace(
            request([]),
            on_bedrock_busy=busy.append,
            on_bedrock_door=lambda door, detail: moved.append((door, detail)),
        )
    )

    assert reply.turn.says == "Direct."
    assert global_door and len(direct) == 1 and len(busy) == 1 and not moved
    assert json.loads(direct[0].content)["model"] == "claude-opus-5-5"


def test_when_the_global_door_is_busy_too_a_staff_chat_stops_as_before(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    direct: list[httpx2.Request] = []
    moved: list[tuple[str, str]] = []
    every_route(
        monkeypatch,
        settings,
        bedrock_overloaded("529"),
        bedrock_overloaded("529"),
        direct.append,  # type: ignore[arg-type]
    )

    with pytest.raises(OutsideServiceDown, match="Busy"):
        AnthropicProvider().take_turn(
            replace(request([]), on_bedrock_door=lambda door, detail: moved.append((door, detail)))
        )

    assert not direct and not moved


def test_another_error_on_todays_door_does_not_go_to_the_global_door(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    global_door: list[httpx2.Request] = []

    def refused(sent: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "No"}}
        )

    every_route(monkeypatch, settings, refused, global_door.append, global_door.append)  # type: ignore[arg-type]

    with pytest.raises(ModelRequestFailed, match="No"):
        AnthropicProvider().take_turn(replace(request([]), on_bedrock_door=print))

    assert not global_door


@pytest.mark.parametrize("chat_door", ["", "global"])
def test_with_the_global_door_switched_off_every_call_uses_todays_door(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, chat_door: str
) -> None:
    regional: list[httpx2.Request] = []
    global_door: list[httpx2.Request] = []
    every_route(
        monkeypatch,
        settings,
        answered("Today.", regional),
        global_door.append,  # type: ignore[arg-type]
        global_door.append,  # type: ignore[arg-type]
    )
    settings.CLAUDE_BEDROCK_DOORS = "regional"

    reply = AnthropicProvider().take_turn(replace(request([]), bedrock_door=chat_door))

    assert reply.turn.says == "Today."
    assert len(regional) == 1 and not global_door
    assert json.loads(regional[0].content)["model"] == "anthropic.claude-opus-5-5"


def test_the_global_door_can_be_the_main_door_by_its_setting(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    regional: list[httpx2.Request] = []
    global_door: list[httpx2.Request] = []
    moved: list[tuple[str, str]] = []
    every_route(
        monkeypatch,
        settings,
        answered("Today.", regional),
        overloaded_into(global_door),
        regional.append,  # type: ignore[arg-type]
    )
    settings.CLAUDE_BEDROCK_DOORS = "global,regional"

    reply = AnthropicProvider().take_turn(
        replace(request([]), on_bedrock_door=lambda door, detail: moved.append((door, detail)))
    )

    assert reply.turn.says == "Today."
    assert global_door and len(regional) == 1
    assert [door for door, _ in moved] == ["regional"]


def test_a_summary_todays_door_is_too_busy_for_goes_to_the_global_door(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    from .test_producer_summary import _BLOCK

    global_door: list[httpx2.Request] = []
    moved: list[tuple[str, str]] = []

    def summarized(sent: httpx2.Request) -> httpx2.Response:
        global_door.append(sent)
        return httpx2.Response(
            200, headers={"Content-Type": "text/event-stream"}, content=compaction_stream(_BLOCK)
        )

    every_route(monkeypatch, settings, bedrock_overloaded("529"), summarized, summarized)

    AnthropicProvider().summarize(
        replace(
            request([Said(by="user", text="Keep working.")]),
            on_bedrock_door=lambda door, detail: moved.append((door, detail)),
        ),
        "Summarize",
    )

    [message] = global_door
    assert message.url.host == _GLOBAL_HOST
    assert json.loads(message.content)["model"] == "global.anthropic.claude-opus-5-5"
    assert [door for door, _ in moved] == ["global"]


@pytest.mark.parametrize("chat", ["user", "staff"])
def test_a_global_door_that_refuses_the_call_is_passed_over(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, chat: str
) -> None:
    direct: list[httpx2.Request] = []
    moved: list[tuple[str, str]] = []
    busy: list[str] = []

    def not_enabled(sent: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            403, json={"type": "error", "error": {"type": "permission_error", "message": "No"}}
        )

    every_route(
        monkeypatch, settings, bedrock_overloaded("529"), not_enabled, answered("Direct.", direct)
    )
    turn_request = replace(
        request([]),
        on_bedrock_busy=busy.append if chat == "user" else None,
        on_bedrock_door=lambda door, detail: moved.append((door, detail)),
    )

    if chat == "user":
        assert AnthropicProvider().take_turn(turn_request).turn.says == "Direct."
        assert len(direct) == 1 and "Busy" in busy[0]
    else:
        # Today's overload, as if there were no global door.
        with pytest.raises(OutsideServiceDown, match="Busy"):
            AnthropicProvider().take_turn(turn_request)
        assert not direct
    assert not moved


def test_a_chat_on_the_global_door_tries_todays_door_when_global_is_busy(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    regional: list[httpx2.Request] = []
    global_door: list[httpx2.Request] = []
    moved: list[tuple[str, str]] = []
    every_route(
        monkeypatch,
        settings,
        answered("Today.", regional),
        overloaded_into(global_door),
        regional.append,  # type: ignore[arg-type]
    )

    reply = AnthropicProvider().take_turn(
        replace(
            request([]),
            bedrock_door="global",
            on_bedrock_door=lambda door, detail: moved.append((door, detail)),
        )
    )

    assert reply.turn.says == "Today."
    assert global_door and len(regional) == 1
    assert [door for door, _ in moved] == ["regional"]


def test_a_503_from_todays_door_alone_stops_the_turn_as_before(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    regional: list[httpx2.Request] = []
    direct: list[httpx2.Request] = []
    busy: list[str] = []
    every_route(
        monkeypatch,
        settings,
        overloaded_into(regional, "503"),
        direct.append,  # type: ignore[arg-type]
        direct.append,  # type: ignore[arg-type]
    )
    settings.CLAUDE_BEDROCK_DOORS = "regional"

    with pytest.raises(OutsideServiceDown, match="Busy"):
        AnthropicProvider().take_turn(replace(request([]), on_bedrock_busy=busy.append))

    assert regional and not direct and not busy


class Clock:
    """Stands in for the adapter's clock and sleep: each sleep moves the clock on."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def waiting_on_bedrock(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    bedrock: Callable[[httpx2.Request], httpx2.Response],
) -> Clock:
    """A staff chat's turn on Bedrock that waits out an overload, its waits on a fake clock;
    the SDK's own short waits are not counted."""
    direct: list[httpx2.Request] = []
    both_routes(monkeypatch, settings, bedrock, direct.append)  # type: ignore[arg-type]
    settings.CLAUDE_OVERLOAD_WAIT_SECONDS = 480.0
    settings.CLAUDE_BEDROCK_DOORS = "regional"
    settings.RETRY_JITTER_SHARE = 0.0
    clock = Clock()
    monkeypatch.setattr("gateway.anthropic_adapter._overload_clock", clock.monotonic)
    monkeypatch.setattr("gateway.anthropic_adapter._overload_sleep", clock.sleep)
    return clock


@pytest.mark.parametrize("how", ["529", "mid-stream"])
def test_a_staff_turn_waits_out_a_bedrock_overload_with_growing_waits(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, how: str
) -> None:
    calls = 0

    def busy_then_answers(sent: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        # Each overloaded try is three requests: the first one and its two quick retries.
        if calls <= 6:
            return bedrock_overloaded(how)(sent)
        return httpx2.Response(200, headers=_STREAM, content=stream_reply("Back on Bedrock."))

    clock = waiting_on_bedrock(monkeypatch, settings, busy_then_answers)
    waited: list[tuple[float, bool]] = []

    reply = AnthropicProvider().take_turn(
        replace(
            request([]),
            on_overload_wait=lambda seconds, answered: waited.append((seconds, answered)),
        )
    )

    assert reply.turn.says == "Back on Bedrock."
    assert clock.slept == [10.0, 20.0]
    assert waited == [(30.0, True)]


def test_a_staff_turn_still_overloaded_after_the_wait_stops_as_before(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    clock = waiting_on_bedrock(monkeypatch, settings, bedrock_overloaded("529"))
    waited: list[tuple[float, bool]] = []

    with pytest.raises(OutsideServiceDown, match="Busy"):
        AnthropicProvider().take_turn(
            replace(
                request([]),
                on_overload_wait=lambda seconds, answered: waited.append((seconds, answered)),
            )
        )

    # Growing waits, the last cut to the budget of 8 minutes.
    assert clock.slept == [10.0, 20.0, 40.0, 60.0, 60.0, 60.0, 60.0, 60.0, 60.0, 50.0]
    assert waited == [(480.0, False)]


def test_a_staff_turn_honours_bedrock_saying_how_long_to_wait(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    calls = 0

    def says_wait(sent: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls <= 3:
            # Only the last of the SDK's quick tries says 45 s, which the SDK itself would wait.
            return httpx2.Response(
                529,
                headers={"retry-after": "45"} if calls == 3 else {"retry-after-ms": "1"},
                json={"type": "error", "error": {"type": "overloaded_error", "message": "Busy"}},
            )
        return httpx2.Response(200, headers=_STREAM, content=stream_reply("Answered."))

    clock = waiting_on_bedrock(monkeypatch, settings, says_wait)

    reply = AnthropicProvider().take_turn(
        replace(request([]), on_overload_wait=lambda seconds, answered: None)
    )

    assert reply.turn.says == "Answered."
    assert clock.slept == [45.0]


@pytest.mark.parametrize("why", ["another error", "switched off", "not a staff chat"])
def test_a_turn_does_not_wait_unless_a_staff_chat_is_overloaded(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, why: str
) -> None:
    def refused(sent: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "No"}}
        )

    sent = refused if why == "another error" else bedrock_overloaded("529")
    clock = waiting_on_bedrock(monkeypatch, settings, sent)
    if why == "switched off":
        settings.CLAUDE_OVERLOAD_WAIT_SECONDS = 0.0
    waited: list[tuple[float, bool]] = []
    told = (
        None if why == "not a staff chat" else lambda s, a: waited.append((s, a))  # noqa: E731
    )

    with pytest.raises((ModelRequestFailed, OutsideServiceDown)):
        AnthropicProvider().take_turn(replace(request([]), on_overload_wait=told))

    assert not clock.slept and not waited


def test_a_summary_never_waits_out_an_overload(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    clock = waiting_on_bedrock(monkeypatch, settings, bedrock_overloaded("529"))

    with pytest.raises(OutsideServiceDown):
        AnthropicProvider().summarize(
            replace(request([]), on_overload_wait=lambda seconds, answered: None), "Summarize"
        )

    assert not clock.slept


def test_a_staff_turn_waits_only_once_every_door_is_busy_then_asks_every_door_again(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    regional: list[httpx2.Request] = []
    global_door: list[httpx2.Request] = []
    direct: list[httpx2.Request] = []

    def global_busy_then_answers(sent: httpx2.Request) -> httpx2.Response:
        # Its first try (three requests) answers 503, the global door's "no room".
        if len(global_door) < 3:
            return overloaded_into(global_door, "503")(sent)
        return answered("Global, after the wait.", global_door)(sent)

    every_route(
        monkeypatch,
        settings,
        overloaded_into(regional),
        global_busy_then_answers,
        direct.append,  # type: ignore[arg-type]
    )
    settings.CLAUDE_OVERLOAD_WAIT_SECONDS = 480.0
    settings.RETRY_JITTER_SHARE = 0.0
    clock = Clock()
    monkeypatch.setattr("gateway.anthropic_adapter._overload_clock", clock.monotonic)
    monkeypatch.setattr("gateway.anthropic_adapter._overload_sleep", clock.sleep)
    waited: list[tuple[float, bool]] = []
    moved: list[tuple[str, str]] = []

    reply = AnthropicProvider().take_turn(
        replace(
            request([]),
            on_overload_wait=lambda seconds, answered: waited.append((seconds, answered)),
            on_bedrock_door=lambda door, why: moved.append((door, why)),
        )
    )

    assert reply.turn.says == "Global, after the wait."
    # Both doors were tried before the one wait, and today's door again after it.
    assert len(regional) == 6 and len(global_door) == 4
    assert clock.slept == [10.0]
    assert waited == [(10.0, True)]
    assert [door for door, _ in moved] == ["global"]
    assert not direct
