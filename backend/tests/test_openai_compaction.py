"""Direct tests of the GPT Producer's long-conversation summaries."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from pytest_django import Settings
from pytest_httpserver import HTTPServer

from agents import loop, producer_summary
from agents.models import ProducerSummary, ToolCall
from agents.producer import PRODUCER
from chat.models import Message, Session
from gateway import gateway
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.openai_adapter import OpenAIProvider
from gateway.types import ModelRequestFailed, Said, StepFinished, Summary, ToolUse
from jobs import notices

from .conftest import openai_turn

_MODEL = "gpt-6.3-astra"
_BLOCK = [
    {"role": "user", "content": "The retained user message."},
    {"type": "compaction", "id": "cmp_azure", "encrypted_content": "sealed-on-azure"},
]


def _saved_tools(session: Session, count: int) -> None:
    for number in range(count):
        ToolCall.objects.create(
            session=session,
            agent="producer",
            tool="read_earlier_call",
            call_id=f"history_{number}",
            arguments={"call_id": "opening"},
            reasoning_items=[
                {"type": "reasoning", "id": f"rs_{number}", "encrypted_content": "thinking"}
            ],
            result="The earlier call was checked.",
            finished_at=timezone.now(),
        )


def _paid_turn(session: Session, tokens: int, *, seconds_ago: int) -> ModelCall:
    call = ModelCall.objects.create(
        session=session,
        purpose="produce",
        model=_MODEL,
        provider="azure-openai",
        outcome=ModelCall.Outcome.SUCCEEDED,
        input_tokens=tokens,
        duration_ms=10,
        attempt=1,
        handoff={},
    )
    ModelCall.objects.filter(pk=call.pk).update(
        created_at=timezone.now() - timedelta(seconds=seconds_ago)
    )
    return call


@pytest.mark.django_db
def test_idle_gpt_producer_saves_one_compaction_of_its_oldest_complete_turns(
    fake_model: FakeModel, settings: Settings
) -> None:
    settings.PRODUCER_MODEL = _MODEL
    settings.OPENAI_TEXT_ON_AZURE = True
    session = Session.objects.create()
    _saved_tools(session, 5)
    last = _paid_turn(session, 200_000, seconds_ago=240)
    fake_model.respond("summarize_producer", {"items": _BLOCK, "cached_tokens": 100})

    producer_summary.summarize_when_idle(str(session.pk), last.pk)
    producer_summary.summarize_when_idle(str(session.pk), last.pk)

    [summary] = session.producer_summaries.all()
    assert summary.outcome == ProducerSummary.Outcome.SAVED
    assert summary.block["items"] == _BLOCK
    assert summary.block["service"] == "azure-openai"
    [request] = fake_model.compactions_asked
    assert request.model == _MODEL
    assert [
        (item.call_id, item.reasoning[0]["id"])
        for item in request.handoff.conversation
        if isinstance(item, ToolUse)
    ] == [("history_0", "rs_0"), ("history_1", "rs_1")]
    assert summary.model_call is not None
    assert summary.model_call.purpose == "summarize_producer"
    assert summary.model_call.model == _MODEL
    assert summary.model_call.decision == "saved"
    assert summary.model_call.input_tokens == 1_000
    assert summary.model_call.cache_read_input_tokens == 100
    assert summary.model_call.cost_usd == Decimal("0.01124")


@pytest.mark.django_db
def test_safety_compaction_retries_at_next_turn_and_keeps_twelve_turns(
    fake_model: FakeModel, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.PRODUCER_MODEL = _MODEL
    session = Session.objects.create()
    _saved_tools(session, 15)
    last = _paid_turn(session, 800_000, seconds_ago=0)
    # The paid turn made two parallel calls without supplied reasoning.
    ModelCall.objects.filter(pk=last.pk).update(
        output={"calls": [{"call_id": "history_1"}, {"call_id": "history_2"}]}
    )
    fake_model.respond("summarize_producer", ModelRequestFailed("refused"), {"items": _BLOCK})
    history, *_ = loop._conversation(PRODUCER, session)
    now = timezone.now()
    Session.objects.filter(pk=session.pk).update(producer_gathered_at=now)

    failed = producer_summary.before_turn(session, history, now, lambda _: None)
    assert failed.history == history and not failed.summarized
    attempt = session.producer_summaries.get()
    assert attempt.outcome == ProducerSummary.Outcome.FAILED
    assert len(fake_model.compactions_asked) == 1
    assert Message.objects.filter(session=session, text=producer_summary.SUMMARIZING_LINE).exists()
    assert any(warning["kind"] == "gpt_summary_failed" for warning in notices.warnings_for(session))
    assert not producer_summary.before_turn(session, history, now, lambda _: None).summarized

    later = timezone.now() + timedelta(seconds=1)
    monkeypatch.setattr(timezone, "now", lambda: later)
    Session.objects.filter(pk=session.pk).update(producer_gathered_at=later)
    retried = producer_summary.before_turn(session, history, later, lambda _: None)

    assert retried.summarized and isinstance(retried.history[0], Summary)
    assert [item.call_id for item in retried.history if isinstance(item, ToolUse)] == [
        f"history_{number}" for number in range(3, 15)
    ]
    assert len(fake_model.compactions_asked) == 2
    attempt.refresh_from_db()
    assert attempt.outcome == ProducerSummary.Outcome.SAVED
    assert isinstance(retried.history[-1], StepFinished)


@pytest.mark.django_db
def test_delivery_compaction_overtaken_by_the_owner_is_discarded(
    fake_model: FakeModel, settings: Settings
) -> None:
    settings.PRODUCER_MODEL = _MODEL
    session = Session.objects.create()
    _saved_tools(session, 5)
    last = _paid_turn(session, 200_000, seconds_ago=240)

    def answered() -> dict[str, object]:
        Message.objects.create(
            session=session, role=Message.Role.USER, text="A new request.", seq=1
        )
        return {"items": _BLOCK}

    fake_model.respond("summarize_producer", answered)
    producer_summary.summarize_when_idle(str(session.pk), last.pk)

    attempt = session.producer_summaries.get()
    assert attempt.outcome == ProducerSummary.Outcome.DISCARDED
    assert attempt.block is None and attempt.recovery_note_id is None
    assert attempt.model_call is not None and attempt.model_call.decision == "discarded"


@pytest.mark.django_db
def test_a_foreign_service_rebuilds_the_saved_prefix_once_and_keeps_both_blocks(
    httpserver: HTTPServer, settings: Settings
) -> None:
    settings.PRODUCER_MODEL = _MODEL
    settings.OPENAI_TEXT_ON_AZURE = True
    settings.OPENAI_API_KEY = "azure-test-key"
    settings.OPENAI_BASE_URL = httpserver.url_for("/azure/v1/")
    settings.OPENAI_PICTURES_KEY = "openai-test-key"
    settings.OPENAI_PICTURES_BASE_URL = httpserver.url_for("/v1/")
    session = Session.objects.create()
    _saved_tools(session, 5)
    last = _paid_turn(session, 200_000, seconds_ago=240)
    azure_items = [
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_image", "image_url": "data:image/png;base64,cGlj"}],
        },
        *_BLOCK,
    ]
    direct_items = [
        {"type": "compaction", "id": "cmp_openai", "encrypted_content": "sealed-on-openai"}
    ]
    usage = {
        "input_tokens": 1_000,
        "output_tokens": 100,
        "input_tokens_details": {"cached_tokens": 100, "cache_write_tokens": 0},
    }

    def compact(path: str, items: list[dict[str, object]]) -> None:
        httpserver.expect_ordered_request(path, method="POST").respond_with_json(
            {"id": "compacted", "object": "response.compaction", "output": items, "usage": usage}
        )

    def refuse(path: str, code: str) -> None:
        httpserver.expect_ordered_request(path, method="POST").respond_with_json(
            {"error": {"code": code, "message": "Unable to read this input."}}, status=400
        )

    def take(path: str, says: str) -> None:
        httpserver.expect_ordered_request(path, method="POST").respond_with_json(openai_turn(says))

    compact("/azure/v1/responses/compact", azure_items)
    refuse("/azure/v1/responses", "content_filter")
    refuse("/v1/responses", "invalid_encrypted_content")
    compact("/v1/responses/compact", direct_items)
    take("/v1/responses", "Direct answered.")
    take("/azure/v1/responses", "Azure answered.")
    refuse("/azure/v1/responses", "content_filter")
    take("/v1/responses", "Direct answered again.")

    with gateway.use_model(OpenAIProvider()):
        producer_summary.summarize_when_idle(str(session.pk), last.pk)
        history, *_ = loop._conversation(PRODUCER, session)
        shown = producer_summary.with_summaries(session, history)
        assert isinstance(shown[0], Summary) and shown[0].compaction_picture_count == 1
        for text, expected in (
            ("First request.", "Direct answered."),
            ("Next request.", "Azure answered."),
            ("One more request.", "Direct answered again."),
        ):
            turn = gateway.take_turn(
                session=session,
                purpose="produce",
                instructions=PRODUCER.instructions,
                conversation=[*shown, Said(by="user", text=text)],
                tools=[],
            )
            assert turn.says == expected

    requests = [request.get_json() for request, _ in httpserver.log]
    assert requests[0] == requests[3]
    assert requests[0]["instructions"] == PRODUCER.instructions
    assert [item["type"] for item in requests[0]["input"]] == [
        "reasoning",
        "function_call",
        "function_call_output",
        "reasoning",
        "function_call",
        "function_call_output",
    ]
    for at, prefix in (
        (1, azure_items),
        (2, azure_items),
        (4, direct_items),
        (5, azure_items),
        (6, azure_items),
        (7, direct_items),
    ):
        assert requests[at]["input"][: len(prefix)] == prefix
        assert requests[at]["input"][len(prefix)]["id"] == "rs_2"
        assert requests[at]["input"][len(prefix) + 1]["call_id"] == "history_2"
        assert requests[at]["input"][-2]["role"] == "developer"
    saved = session.producer_summaries.get()
    assert saved.block["items"] == azure_items
    assert saved.block["alternate"]["items"] == direct_items
    assert (
        saved.alternate_model_call is not None and saved.alternate_model_call.provider == "openai"
    )
    assert saved.alternate_model_call.cost_usd == Decimal("0.01124")
    assert (
        sum(warning["kind"] == "gpt_summary_rebuilt" for warning in notices.warnings_for(session))
        == 1
    )
