"""Direct tests of the GPT Producer's long-conversation summaries."""

from collections.abc import Mapping, Sequence
from datetime import timedelta
from decimal import Decimal
from traceback import format_exception

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks, Settings
from pytest_httpserver import HTTPServer

from adforge import file_store, retry
from agents import loop, producer_summary
from agents.models import PictureLeft, ProducerSummary, SystemNote, ToolCall
from agents.producer import PRODUCER
from chat import session_copy
from chat.models import Message, Session
from gateway import gateway
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.openai_adapter import OpenAIProvider
from gateway.types import (
    OPENAI_COMPACTION,
    CompactionRefused,
    Happened,
    ModelRequestFailed,
    Said,
    Shown,
    StepFinished,
    Summary,
    ToolUse,
    TurnHandoff,
    TurnRequest,
)
from jobs import notices

from .conftest import openai_turn, openai_turn_response, photo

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
    assert isinstance(summary.block, dict)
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
    session = Session.objects.create(
        gpt_producer_settings={"reasoning_effort": "high", "context_compression": "enabled"}
    )
    _saved_tools(session, 5)
    last = _paid_turn(session, 200_000, seconds_ago=240)
    azure_items: list[Mapping[str, object]] = [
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

    def compact(path: str, items: Sequence[Mapping[str, object]]) -> None:
        httpserver.expect_ordered_request(path, method="POST").respond_with_json(
            {"id": "compacted", "object": "response.compaction", "output": items, "usage": usage}
        )

    def refuse(path: str, code: str, message: str = "Unable to read this input.") -> None:
        httpserver.expect_ordered_request(path, method="POST").respond_with_json(
            {"error": {"code": code, "message": message}}, status=400
        )

    def take(path: str, says: str) -> None:
        httpserver.expect_ordered_request(path, method="POST").respond_with_handler(
            openai_turn_response(openai_turn(says))
        )

    compact("/azure/v1/responses/compact", azure_items)
    refuse("/azure/v1/responses", "content_filter")
    refuse("/v1/responses", "invalid_encrypted_content", "Could not decrypt item 'rs_2'.")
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
    assert requests[0] == requests[4]
    assert requests[0]["instructions"] == PRODUCER.instructions
    assert requests[0]["reasoning"] == {"effort": "high"}
    assert requests[0]["image"] == {"context_compression": "enabled"}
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
        (3, azure_items),
        (5, direct_items),
        (6, azure_items),
        (7, azure_items),
        (8, direct_items),
    ):
        assert requests[at]["input"][: len(prefix)] == prefix
        first_kept = requests[at]["input"][len(prefix)]
        if at in {3, 5}:
            assert first_kept["call_id"] == "history_2"
        else:
            assert first_kept["id"] == "rs_2"
            assert requests[at]["input"][len(prefix) + 1]["call_id"] == "history_2"
        assert requests[at]["input"][-2]["role"] == "developer"
    saved = session.producer_summaries.get()
    assert isinstance(saved.block, dict)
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


@pytest.mark.django_db
def test_rebuilding_keeps_the_cut_when_a_clip_snapshot_expired(
    fake_model: FakeModel, settings: Settings
) -> None:
    settings.PRODUCER_MODEL = _MODEL
    settings.OPENAI_TEXT_ON_AZURE = True
    session = Session.objects.create()
    still_kept = file_store.save("retained.png", photo(17, 2, 2))
    prefix = TurnHandoff(
        conversation=[
            Said(
                by="user",
                text="Keep this reference.",
                pictures=[Shown(label="Reference", key=still_kept)],
            ),
            ToolUse(
                call_id="old_call",
                tool="read_earlier_call",
                arguments={},
                result="Old result.",
                pictures=[Shown(label="Old frame", key="clip_frame_1234567.jpg")],
                reasoning=[
                    {"type": "reasoning", "id": "rs_old", "encrypted_content": "ciphertext"}
                ],
            ),
        ],
        tools=[],
    )
    summary = session.producer_summaries.create(
        reason=ProducerSummary.Reason.AFTER_DELIVERY,
        outcome=ProducerSummary.Outcome.SAVED,
        input_tokens_before=200_000,
        cut_source={"tool": 42},
        block={"type": OPENAI_COMPACTION, "service": "azure-openai", "items": _BLOCK},
        compaction_input={
            "instructions": "Make the ad.",
            "handoff": prefix.model_dump(mode="json"),
        },
    )
    alternate = [{"type": "compaction", "encrypted_content": "direct"}]
    fake_model.respond("summarize_producer", {"items": alternate}, provider="openai")

    block = producer_summary.compaction_for_service(session, summary.pk, "openai", rebuild=True)

    assert block["items"] == alternate
    [request] = fake_model.compactions_asked
    assert [image.key for image in request.images] == [still_kept]
    _, call = request.handoff.conversation
    assert isinstance(call, ToolUse) and not call.reasoning
    assert "Old result." in call.result and "Old frame has left" in call.result
    assert "read_earlier_call" in call.result
    summary.refresh_from_db()
    assert summary.cut_source == {"tool": 42}
    assert isinstance(summary.compaction_input, dict)
    assert summary.compaction_input["handoff"] == prefix.model_dump(mode="json")
    assert any(w["kind"] == "picture_file_missing" for w in notices.warnings_for(session))


@pytest.mark.django_db
def test_a_copied_compaction_keeps_the_session_local_marked_message_number() -> None:
    session = Session.objects.create()
    marked = Message.objects.create(
        session=session, role=Message.Role.USER, text="Mark this video.", seq=23
    )
    prefix = TurnHandoff(
        conversation=[Said(by="user", text="Mark this video.", marked_message=marked.seq)], tools=[]
    )
    session.producer_summaries.create(
        reason=ProducerSummary.Reason.AFTER_DELIVERY,
        outcome=ProducerSummary.Outcome.SAVED,
        input_tokens_before=200_000,
        block={"type": OPENAI_COMPACTION, "service": "azure-openai", "items": _BLOCK},
        compaction_input={
            "instructions": "Make the ad.",
            "handoff": prefix.model_dump(mode="json"),
        },
    )

    copied = session_copy.copy(session)

    assert copied.messages.get().pk != marked.pk
    saved_input = copied.producer_summaries.get().compaction_input
    assert isinstance(saved_input, dict)
    assert saved_input["handoff"] == prefix.model_dump(mode="json")


@pytest.mark.parametrize("drop_reasoning", [False, True])
def test_a_terminal_error_does_not_expose_the_saved_seal(
    httpserver: HTTPServer, settings: Settings, drop_reasoning: bool
) -> None:
    settings.OPENAI_TEXT_ON_AZURE = False
    settings.OPENAI_API_KEY = "openai-test-key"
    settings.OPENAI_BASE_URL = httpserver.url_for("/v1/")
    opaque = "a-secret-seal"
    compacted = Summary(
        summary_id=1,
        block={
            "type": OPENAI_COMPACTION,
            "service": "openai",
            "items": [{"type": "compaction", "id": "cmp_1", "encrypted_content": opaque}],
        },
    )
    history: list[Happened] = [compacted, Said(by="user", text="Continue the ad.")]
    if drop_reasoning:
        history.append(
            ToolUse(
                call_id="call_1",
                tool="read_earlier_call",
                arguments={},
                result="The call result.",
                reasoning=[
                    {"type": "reasoning", "id": "rs_1", "encrypted_content": "old-reasoning"}
                ],
            )
        )
        httpserver.expect_ordered_request("/v1/responses", method="POST").respond_with_json(
            {"error": {"code": "invalid_encrypted_content", "message": "Could not decrypt rs_1."}},
            status=400,
        )
    httpserver.expect_ordered_request("/v1/responses", method="POST").respond_with_json(
        {"error": {"code": "invalid_encrypted_content", "message": f"Cannot read {opaque}."}},
        status=400,
    )
    request = TurnRequest(
        purpose="produce",
        model=_MODEL,
        instructions="Make the ad.",
        handoff=TurnHandoff(conversation=history, tools=[]),
        tools=(),
    )

    with pytest.raises(ModelRequestFailed, match=r"Cannot read \[encrypted content\]") as error:
        OpenAIProvider().take_turn(request)

    assert opaque not in "".join(format_exception(error.value))
    assert len(httpserver.log) == 1 + drop_reasoning


@pytest.mark.django_db
def test_rebuilt_prefix_makes_room_on_the_direct_route_during_an_azure_outage(
    fake_model: FakeModel,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    settings.PRODUCER_MODEL = _MODEL
    settings.OPENAI_TEXT_ON_AZURE = True
    settings.OPENAI_PICTURES_KEY = "test-key"
    settings.OPENAI_FALLBACK_TO_DIRECT = True
    settings.PRODUCER_PICTURES_MOST_COUNT = 2
    settings.PRODUCER_PICTURES_LEFT_COUNT = 1
    settings.PRODUCER_PICTURES_CURRENT_COUNT = 2
    settings.RETRY_JITTER_SHARE = 0
    sleeps: list[float] = []
    monkeypatch.setattr(retry, "_sleep", sleeps.append)
    User.objects.create(username="staff", email="staff@example.com", is_staff=True)
    session = Session.objects.create()
    earlier = [
        Shown(
            label=f"Earlier picture {seed}", key=file_store.save(f"older-{seed}.png", photo(seed))
        )
        for seed in (1, 2)
    ]
    current = Shown(label="New picture", key=file_store.save("new.png", photo(3)))
    old = SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.NUDGE,
        text="Earlier pictures.",
        pictures=[item.model_dump() for item in earlier],
        read_at=timezone.now(),
    )
    live = SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.NUDGE,
        text="New picture.",
        pictures=[current.model_dump()],
        read_at=timezone.now(),
    )
    history, *_ = loop._conversation(PRODUCER, session)
    prefix = TurnHandoff(conversation=history[:1], tools=[])
    assert prefix.conversation[0].source_id == f"note:{old.pk}"
    retained = [{"type": "input_image", "image_url": "data:image/png;base64,b2xk"}]
    primary = [*_BLOCK, {"type": "message", "role": "user", "content": retained}]
    native = [
        {"type": "compaction", "encrypted_content": "direct"},
        {"type": "message", "role": "user", "content": retained * 2},
    ]
    session.producer_summaries.create(
        reason=ProducerSummary.Reason.AFTER_DELIVERY,
        outcome=ProducerSummary.Outcome.SAVED,
        input_tokens_before=200_000,
        cut_source={"note": live.pk},
        end_source={"note": live.pk},
        block={"type": OPENAI_COMPACTION, "service": "azure-openai", "items": primary},
        compaction_input={"instructions": PRODUCER.instructions, "handoff": prefix.model_dump()},
        saved_at=timezone.now(),
    )
    fake_model.respond(
        "produce",
        *[retry.OutsideServiceDown("Azure is unavailable") for _ in range(3)],
        provider="azure",
    )
    fake_model.respond(
        "produce",
        CompactionRefused("OpenAI refused the Azure summary"),
        turn("Worked."),
        provider="openai",
    )
    fake_model.respond("summarize_producer", {"items": native}, provider="openai")

    with django_capture_on_commit_callbacks(execute=True):
        result = loop.take_a_turn(
            session=session,
            job=None,
            purpose="produce",
            instructions=PRODUCER.instructions,
            conversation=history,
            tools=(),
            done="carried on",
            gathered_at=timezone.now(),
            keep_first_pictures=True,
        )

    assert result.says == "Worked."
    assert sleeps == [5, 20]
    assert len(fake_model.turns_taken) == 5 and len(fake_model.compactions_asked) == 1
    for request in fake_model.turns_taken[:-1]:
        assert [picture.key for picture in request.images] == [current.key]
    direct = fake_model.turns_taken[-1]
    assert not direct.images
    assert isinstance(direct.handoff.conversation[0], Summary)
    assert direct.handoff.conversation[0].block["items"] == native
    assert PictureLeft.objects.get(session=session).key == current.key
    call = session.model_calls.get(purpose="produce", outcome=ModelCall.Outcome.SUCCEEDED)
    assert call.provider == "openai" and call.images == []
    [message] = mail.outbox
    assert message.to == ["staff@example.com"]
