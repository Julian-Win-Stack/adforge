"""Encrypted reasoning through the chat, with the Responses API on a stand-in server."""

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from django.db.models.signals import post_save, pre_save
from django.utils import timezone
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import SystemNote, ToolCall
from agents.tasks import restart_dead_producers
from chat.models import Session
from gateway import gateway
from gateway.fake import FakeModel, meanwhile, turn
from gateway.models import ModelCall
from gateway.openai_adapter import OpenAIProvider
from gateway.types import Said, StepFinished, ToolUse
from jobs.models import SceneStep

from .conftest import openai_turn, openai_turn_response, picture, recorded
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops

pytestmark = pytest.mark.django_db(transaction=True)
CIPHER = "opaque-encrypted-reasoning-fixture"


def reason(number: int) -> dict[str, Any]:
    return {
        "type": "reasoning",
        "id": f"rs_{number}",
        "summary": [{"type": "summary_text", "text": f"Summary {number}"}],
        "encrypted_content": f"{CIPHER}-{number}",
    }


def reply(number: int, *ids: str, says: str = "") -> dict[str, Any]:
    return openai_turn(
        says,
        *((id_, "unused_tool", {}) for id_ in ids),
        reasoning=[f"Summary {number}"],
        reasoning_id=f"rs_{number}",
        encrypted_content=f"{CIPHER}-{number}",
    )


def given(httpserver: HTTPServer) -> list[dict[str, Any]]:
    return [request.get_json() for request, _ in httpserver.log]


def test_reasoning_returns_with_each_turns_first_call(
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    say: Callable[..., None],
) -> None:
    openai_server(
        reply(1, "call_a", "call_b", says="Checking."),
        reply(2, "call_c"),
        reply(3, says="First reply."),
        reply(4, "call_d"),
        reply(5, says="Next reply."),
    )

    say("Start here.")
    say("Try the next idea.")

    first, second, third, fresh, fifth = given(httpserver)
    assert first["store"] is False
    assert first["include"] == ["reasoning.encrypted_content"]
    assert first["reasoning"] == {"summary": "auto"}
    for request, expected in [
        (first, []),
        (second, [(reason(1), "call_a")]),
        (third, [(reason(1), "call_a"), (reason(2), "call_c")]),
        (fresh, [(reason(1), "call_a"), (reason(2), "call_c")]),
        (fifth, [(reason(1), "call_a"), (reason(2), "call_c"), (reason(4), "call_d")]),
    ]:
        items = request["input"]
        assert [
            (item, items[index + 1]["call_id"])
            for index, item in enumerate(items)
            if item.get("type") == "reasoning"
        ] == expected
        assert all(
            items[index + 1]["type"] == "function_call"
            for index, item in enumerate(items)
            if item.get("type") == "reasoning"
        )
    assert dict(ToolCall.objects.values_list("call_id", "reasoning_items")) == {
        "call_a": [reason(1)],
        "call_b": [],
        "call_c": [reason(2)],
        "call_d": [reason(4)],
    }
    records = list(ModelCall.objects.filter(purpose="produce").order_by("pk"))
    assert all(CIPHER not in json.dumps(row.handoff) for row in records)
    outputs = [row.output for row in records]
    assert all(output is not None for output in outputs)
    assert [output.get("reasoning_items") for output in outputs if output is not None] == [
        [reason(1)],
        [reason(2)],
        None,
        [reason(4)],
        None,
    ]


def test_the_producer_keeps_the_full_conversation_past_half_its_window(
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    page_read: str,
    say: Callable[..., None],
    session_id: str,
) -> None:
    monkeypatch.setattr(fake_model, "INPUT_TOKENS", 500_000)
    session = Session.objects.get(pk=session_id)
    page = session.tool_calls.get(tool="read_page")
    scene = session.jobs.get().scenes.create(number=1)
    png = picture(8, 8, (143, 100, 84), "PNG")

    def finished_background(when: str) -> tuple[SystemNote, SceneStep]:
        watch = f"{when} page watch"
        frame = f"{when} scene picture"
        note = session.system_notes.create(
            kind=SystemNote.Kind.PAGE_VIDEOS,
            text=watch,
            pictures=[{"label": watch, "key": file_store.save(f"{watch}.png", png)}],
        )
        step = scene.steps.create(
            tool_call=page,
            kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
            status=SceneStep.Status.FINISHED,
            finished_at=timezone.now(),
            result=frame,
            pictures=[{"label": frame, "key": file_store.save(f"{frame}.png", png)}],
        )
        return note, step

    background = [finished_background("Earlier")]

    def work_finishes_and_the_owner_writes() -> None:
        background.append(finished_background("Later"))
        say("Use warm light, please.")

    first_view = turn(calls=[("see", {"what": "library_item", "scene": None, "number": 1})])
    next_view = turn(calls=[("see", {"what": "library_item", "scene": None, "number": 2})])
    first_view = replace(first_view, reasoning_items=(reason(1),))
    next_view = replace(next_view, reasoning_items=(reason(2),))
    first = len(fake_model.turns_taken)
    fake_model.respond(
        "produce",
        first_view,
        meanwhile(work_finishes_and_the_owner_writes, next_view),
        turn(says="I'll use warm light."),
    )

    say("Compare the two product views.")

    turns = [each.handoff.conversation for each in fake_model.turns_taken[first:]]
    assert len(turns) == 3
    for previous, current in zip(turns, turns[1:], strict=False):
        assert current[: len(previous)] == previous
    thinking = [
        each.reasoning for each in turns[-1] if isinstance(each, ToolUse) and each.reasoning
    ]
    assert thinking == [[reason(1)], [reason(2)]]
    visible = {
        shown.key for each in turns[-1] if isinstance(each, StepFinished) for shown in each.pictures
    }
    for note, step in background:
        for row in (note, step):
            row.refresh_from_db()
            assert not row.pictures_hidden
            assert row.pictures[0]["key"] in visible
    assert session.messages.get(text="Use warm light, please.").arrived_mid_work
    assert session.model_calls.filter(purpose="produce", input_tokens=500_000).count() == 3
    assert not session.tool_calls.exclude(fold_line="").exists()
    assert not session.tool_calls.filter(pictures_hidden=True).exists()


def test_reasoning_without_ciphertext_keeps_its_summary_and_is_not_sent_back(
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    say: Callable[..., None],
) -> None:
    openai_server(
        openai_turn("", ("call_a", "unused_tool", {}), reasoning=["A summary without ciphertext."]),
        openai_turn("Done."),
    )

    say("Start here.")

    _, follow_up = given(httpserver)
    assert not any(item.get("type") == "reasoning" for item in follow_up["input"])
    first = ModelCall.objects.filter(purpose="produce").first()
    assert first is not None and first.output is not None
    assert first.output["reasoning"] == "A summary without ciphertext."


def test_folded_call_does_not_replay_reasoning_for_changed_arguments(
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    say: Callable[..., None],
) -> None:
    def fold() -> None:
        ToolCall.objects.filter(call_id="fold_me").update(fold_line="unused_tool: couldn't run")

    def fold_before_next_turn(instance: ModelCall, **_: Any) -> None:
        call = instance
        if (
            call.purpose == "produce"
            and call.output
            and call.output["calls"]
            and call.output["calls"][0]["call_id"] == "other"
        ):
            fold()

    pre_save.connect(fold_before_next_turn, sender=ModelCall, weak=False)
    try:
        openai_server(reply(1, "fold_me"), reply(2, "other"), openai_turn("Done."))
        say("Start here.")
    finally:
        pre_save.disconnect(fold_before_next_turn, sender=ModelCall)

    items = given(httpserver)[-1]["input"]
    assert [item for item in items if item.get("type") == "reasoning"] == [reason(2)]
    assert ToolCall.objects.get(call_id="fold_me").reasoning_items == [reason(1)]


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("invalid_encrypted_content", f"Could not decrypt the reasoning: {CIPHER}-1"),
        (None, "Item 'rs_1' of type 'reasoning' was provided without its required following item."),
        (None, "Item with id 'rs_1' not found."),
    ],
)
def test_reasoning_refused_by_the_provider_is_dropped_once(
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    caplog: pytest.LogCaptureFixture,
    code: str | None,
    message: str,
) -> None:
    openai_server(reply(1, "call_a"))
    httpserver.expect_oneshot_request("/v1/responses", method="POST").respond_with_json(
        {"error": {"code": code, "message": message}},
        status=400,
    )
    openai_server(openai_turn("The retry worked."))

    say("Start here.")

    _, refused, retry = given(httpserver)
    assert reason(1) in refused["input"]
    assert retry == {**refused, "input": [item for item in refused["input"] if item != reason(1)]}
    latest = ModelCall.objects.filter(purpose="produce").last()
    assert latest is not None and latest.output is not None
    assert latest.output["says"] == "The retry worked."
    assert "REASONING_DROPPED" in caplog.text
    safe_message = message.replace(f"{CIPHER}-1", "[encrypted reasoning]")
    assert safe_message in caplog.text
    [notice] = recorded(api, session_id, kind="reasoning_dropped")
    assert "produce" in notice[1] and safe_message in notice[1]
    assert CIPHER not in notice[1] and CIPHER not in caplog.text


@pytest.mark.parametrize(
    ("prior_tool", "code", "message"),
    [
        (True, "invalid_request_error", "Invalid request"),
        (False, "invalid_encrypted_content", "Invalid request"),
        (True, None, "Item with id 'other' not found."),
    ],
)
def test_other_bad_requests_do_not_retry_reasoning(
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    say: Callable[..., None],
    prior_tool: bool,
    code: str | None,
    message: str,
) -> None:
    if prior_tool:
        openai_server(reply(1, "call_a"))
    httpserver.expect_oneshot_request("/v1/responses", method="POST").respond_with_json(
        {"error": {"code": code, "message": message}},
        status=400,
    )

    say("Start here.")

    failed = ModelCall.objects.get(purpose="produce", outcome="failed")
    assert "BadRequestError" in failed.error and message in failed.error
    assert len(given(httpserver)) == (2 if prior_tool else 1)


def test_paid_turn_recovers_with_its_reasoning_without_another_provider_call(
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    say: Callable[..., None],
    session_id: str,
) -> None:
    openai_server(reply(1, "call_a"), reply(2, "call_b"), openai_turn("Recovered."))

    with (
        the_worker_stops(
            post_save,
            ModelCall,
            when=lambda call: (
                call.purpose == "produce"
                and call.outcome == ModelCall.Outcome.SUCCEEDED
                and call.output is not None
                and any(request["call_id"] == "call_b" for request in call.output.get("calls", ()))
            ),
        ),
        pytest.raises(WorkerStopped),
    ):
        say("Start here.")

    assert not ToolCall.objects.filter(call_id="call_b").exists()
    the_producer_died(session_id)
    restart_dead_producers()

    first, paid, recovered = given(httpserver)
    assert first["store"] is False
    assert reason(1) in paid["input"]
    assert reason(2) in recovered["input"]
    assert ToolCall.objects.get(call_id="call_b").reasoning_items == [reason(2)]
    assert ModelCall.objects.filter(purpose="produce", outcome="succeeded").count() == 3


@pytest.mark.parametrize("enabled", [False, True])
def test_raw_tool_argument_log_keeps_original_key_order(
    openai_server: Callable[..., None],
    say: Callable[..., None],
    settings: Settings,
    tmp_path: Path,
    enabled: bool,
) -> None:
    path = tmp_path / "raw.jsonl"
    settings.ADFORGE_RAW_ARGUMENTS_LOG = str(path) if enabled else ""
    output = openai_turn("", ("call_a", "unused_tool", {}), ("call_b", "other_tool", {}))
    raw = ['{ "z": 1, "a": 2 }', '{"second":true, "first":null}']
    for item, arguments in zip(output["output"], raw, strict=True):
        item["arguments"] = arguments
    openai_server(output, openai_turn("Done."))

    say("Start here.")

    if enabled:
        assert [json.loads(line) for line in path.read_text().splitlines()] == [
            {"tool": "unused_tool", "raw": raw[0]},
            {"tool": "other_tool", "raw": raw[1]},
        ]
    else:
        assert not path.exists()


def test_openai_retries_without_reasoning_after_azure_safety_fallback(
    httpserver: HTTPServer,
    settings: Settings,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    settings.OPENAI_TEXT_ON_AZURE = True
    settings.OPENAI_API_KEY = "azure-test"
    settings.OPENAI_BASE_URL = httpserver.url_for("/azure")
    settings.OPENAI_PICTURES_KEY = "openai-test"
    settings.OPENAI_PICTURES_BASE_URL = httpserver.url_for("/openai")
    settings.AZURE_SECOND_KEY = ""
    httpserver.expect_ordered_request("/azure/responses").respond_with_handler(
        openai_turn_response(reply(1, "call_a"))
    )
    httpserver.expect_ordered_request("/azure/responses").respond_with_json(
        {"error": {"code": "content_filter", "message": "Blocked by Azure."}}, status=400
    )
    httpserver.expect_ordered_request("/openai/responses").respond_with_json(
        {"error": {"code": "invalid_encrypted_content", "message": "Could not decrypt reasoning."}},
        status=400,
    )
    httpserver.expect_ordered_request("/openai/responses").respond_with_handler(
        openai_turn_response(openai_turn("Done."))
    )

    with gateway.use_model(OpenAIProvider()):
        say("Start here.")

    first, azure, openai, retry = given(httpserver)
    assert first["store"] is False
    assert azure == openai and reason(1) in openai["input"]
    assert not any(item.get("type") == "reasoning" for item in retry["input"])
    assert recorded(api, session_id, kind="reasoning_dropped")
    assert recorded(api, session_id, kind="text_on_openai")


def test_stored_turns_from_before_encrypted_reasoning_still_match(
    httpserver: HTTPServer, openai_server: Callable[..., None], session_id: str
) -> None:
    session = Session.objects.get(pk=session_id)
    first = Said(by="user", text="Go ahead.")
    other = ToolUse(call_id="call_old", tool="unused_tool", arguments={}, result="Done.")
    openai_server(openai_turn("A legacy answer."))

    paid = gateway.take_turn(
        session=session,
        purpose="produce",
        instructions="Reply.",
        conversation=[first, other],
        tools=[],
    )
    (record,) = ModelCall.objects.filter(purpose="produce")
    assert "reasoning" not in record.handoff["conversation"][1]
    assert record.output is not None and "reasoning_items" not in record.output
    conversation: list[Said | ToolUse] = [
        first,
        other.model_copy(update={"reasoning": [reason(1)]}),
    ]

    assert gateway.replay_turn(record, conversation, []) == paid
    assert (
        gateway.take_turn(
            session=session,
            purpose="produce",
            instructions="Reply.",
            conversation=conversation,
            tools=[],
        )
        == paid
    )
    assert len(given(httpserver)) == 1


def test_azure_safety_fallback_does_not_restore_dropped_reasoning(
    httpserver: HTTPServer,
    settings: Settings,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    settings.OPENAI_TEXT_ON_AZURE = True
    settings.OPENAI_API_KEY = "azure-test"
    settings.OPENAI_BASE_URL = httpserver.url_for("/azure")
    settings.OPENAI_PICTURES_KEY = "openai-test"
    settings.OPENAI_PICTURES_BASE_URL = httpserver.url_for("/openai")
    settings.AZURE_SECOND_KEY = ""
    httpserver.expect_ordered_request("/azure/responses").respond_with_handler(
        openai_turn_response(reply(1, "call_a"))
    )
    httpserver.expect_ordered_request("/azure/responses").respond_with_json(
        {"error": {"code": "invalid_encrypted_content", "message": "Could not decrypt reasoning."}},
        status=400,
    )
    httpserver.expect_ordered_request("/azure/responses").respond_with_json(
        {"error": {"code": "content_filter", "message": "Blocked by Azure."}}, status=400
    )
    httpserver.expect_ordered_request("/openai/responses").respond_with_handler(
        openai_turn_response(openai_turn("Done."))
    )

    with gateway.use_model(OpenAIProvider()):
        say("Start here.")

    _, refused, stripped, direct = given(httpserver)
    assert reason(1) in refused["input"]
    assert reason(1) not in stripped["input"] and direct == stripped
    assert len(recorded(api, session_id, kind="reasoning_dropped")) == 1
    assert recorded(api, session_id, kind="text_on_openai")


def test_unwritable_debug_log_does_not_interrupt_a_paid_turn(
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    say: Callable[..., None],
    settings: Settings,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings.ADFORGE_RAW_ARGUMENTS_LOG = str(tmp_path)
    openai_server(reply(1, "call_a"), openai_turn("Done."))

    say("Start here.")

    assert len(given(httpserver)) == 2
    assert ToolCall.objects.get(call_id="call_a").reasoning_items == [reason(1)]
    assert "Could not append raw tool arguments" in caplog.text
