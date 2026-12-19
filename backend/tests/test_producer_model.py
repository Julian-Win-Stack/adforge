"""A Producer chat keeps its first model, and GPT usage is recorded at Astra's rates."""

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge.settings import producer_model_from_env
from agents import producer_summary
from agents.models import PictureLeft, ProducerSummary
from chat.models import Session
from gateway import catalog, gateway
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, Said, Turn, UnusableReply

from .conftest import openai_turn, recorded


def test_the_producer_defaults_to_opus_and_names_both_choices_for_an_invalid_model() -> None:
    assert producer_model_from_env({}) == "claude-opus-5-5"
    with pytest.raises(ValueError, match="wrong.*claude-opus-5-5.*gpt-6.3-astra"):
        producer_model_from_env({"PRODUCER_MODEL": "wrong"})


def test_astra_prices_each_kind_of_token() -> None:
    assert catalog.cost_usd(
        "gpt-6.3-astra",
        3_000_000,
        1_000_000,
        cached_tokens=1_000_000,
        cache_write_tokens=1_000_000,
    ) == Decimal("58.40")
    assert catalog.CONTEXT_WINDOW["gpt-6.3-astra"] == catalog.ContextWindow(1_050_000, 922_000)


def _ask(session: Session, text: str) -> Turn:
    return gateway.take_turn(
        session=session,
        purpose="produce",
        instructions="Make the ad.",
        conversation=[Said(by="user", text=text)],
        tools=[],
    )


@pytest.mark.django_db
def test_an_astra_chat_keeps_its_model_and_records_the_bill(
    settings: Settings, openai_server: Callable[..., None]
) -> None:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    session = Session.objects.create()
    first = openai_turn("Hello.")
    first["usage"] = {
        "input_tokens": 1_000,
        "output_tokens": 100,
        "input_tokens_details": {"cached_tokens": 400, "cache_write_tokens": 100},
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": 1_100,
    }
    openai_server(first, openai_turn("Still here."))

    assert _ask(session, "Hi.").says == "Hello."
    settings.PRODUCER_MODEL = "claude-opus-5-5"
    assert _ask(Session.objects.get(pk=session.pk), "Are you there?").says == "Still here."

    first_call, second_call = ModelCall.objects.filter(session=session)
    assert (first_call.provider, first_call.model) == ("openai", "gpt-6.3-astra")
    assert (
        first_call.fresh_input_tokens,
        first_call.cache_read_input_tokens,
        first_call.cache_write_input_tokens,
        first_call.cost_usd,
    ) == (500, 400, 100, Decimal("0.009160"))
    assert second_call.model == "gpt-6.3-astra"


@pytest.mark.parametrize(
    "earlier_models",
    [("claude-opus-5-5",), ("gpt-6.2-sol",), ("gpt-6.2-sol", "claude-opus-5-5")],
)
@pytest.mark.django_db
def test_a_legacy_chat_keeps_using_opus_when_a_box_switches_to_astra(
    settings: Settings, fake_model: FakeModel, earlier_models: tuple[str, ...]
) -> None:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    session = Session.objects.create()
    for index, model in enumerate(earlier_models):
        _prior_turn(
            session,
            model=model,
            provider="anthropic" if model.startswith("claude-") else "openai",
            seconds=60 - index,
        )
    fake_model.respond("produce", turn(says="I'll make the ad."))

    _ask(session, "Please make my ad.")
    assert fake_model.turns_taken[-1].model == "claude-opus-5-5"
    session.refresh_from_db()
    assert session.producer_model == "claude-opus-5-5"


@pytest.mark.parametrize(
    ("reason", "error", "attempts"),
    [
        ("max_output_tokens", UnusableReply, 1),
        ("content_filter", BlockedBySafetyFilter, 3),
    ],
)
@pytest.mark.django_db
def test_an_astra_answer_that_stops_early_keeps_its_cache_bill(
    settings: Settings,
    openai_server: Callable[..., None],
    reason: str,
    error: type[Exception],
    attempts: int,
) -> None:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    session = Session.objects.create()
    reply = openai_turn()
    reply.update(status="incomplete", incomplete_details={"reason": reason})
    reply["usage"]["input_tokens_details"] = {"cached_tokens": 400, "cache_write_tokens": 100}
    openai_server(*([reply] * attempts))

    with pytest.raises(error):
        _ask(session, "Please make my ad.")

    assert session.model_calls.count() == attempts
    for call in session.model_calls.all():
        assert call.outcome == ModelCall.Outcome.FAILED
        assert (call.cache_read_input_tokens, call.cache_write_input_tokens) == (400, 100)
        assert call.cost_usd == Decimal("0.018760")


def _prior_turn(
    session: Session,
    *,
    model: str = "gpt-6.3-astra",
    provider: str = "openai",
    seconds: int = 60,
) -> ModelCall:
    previous = ModelCall.objects.create(
        session=session,
        purpose="produce",
        model=model,
        provider=provider,
        handoff={},
        outcome=ModelCall.Outcome.SUCCEEDED,
        attempt=1,
        duration_ms=1,
        input_tokens=900_000,
        cache_read_input_tokens=900,
        cache_write_input_tokens=100,
    )
    ModelCall.objects.filter(pk=previous.pk).update(
        created_at=timezone.now() - timedelta(seconds=seconds)
    )
    return previous


@pytest.mark.parametrize(
    ("seconds", "read", "change", "missed"),
    [
        (300, 899, "", True),
        (300, 900, "", False),
        (1_501, 0, "", False),
        (300, 0, "service", False),
        (300, 0, "pictures", False),
        (300, 0, "summary", False),
        (300, 899, "abandoned attempt", True),
        (300, 899, "failed fallback", True),
    ],
)
@pytest.mark.django_db
def test_an_astra_cache_miss_is_recorded_only_for_a_warm_turn_on_the_same_prefix(
    api: APIClient,
    session_id: str,
    settings: Settings,
    openai_server: Callable[..., None],
    seconds: int,
    read: int,
    change: str,
    missed: bool,
) -> None:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    session = Session.objects.get(pk=session_id)
    previous = _prior_turn(
        session, provider="azure-openai" if change == "service" else "openai", seconds=seconds
    )
    if change == "pictures":
        PictureLeft.objects.create(session=session, source={}, label="Drawing", key="a.png")
    elif change == "summary":
        ProducerSummary.objects.create(
            session=session,
            after_turn=previous,
            reason=ProducerSummary.Reason.AFTER_DELIVERY,
            outcome=ProducerSummary.Outcome.SAVED,
            input_tokens_before=900_000,
            saved_at=timezone.now(),
        )
    elif change in {"abandoned attempt", "failed fallback"}:
        ModelCall.objects.create(
            session=session,
            purpose="produce",
            model="gpt-6.3-astra",
            provider="azure-openai",
            handoff={},
            outcome=(
                ModelCall.Outcome.STARTED
                if change == "abandoned attempt"
                else ModelCall.Outcome.FAILED
            ),
            attempt=1,
            duration_ms=0,
        )
    reply = openai_turn("Done.")
    reply["usage"]["input_tokens_details"]["cached_tokens"] = read
    openai_server(reply)

    _ask(session, "A follow-up.")
    messages = recorded(api, session_id, kind="gpt_cache_miss")
    assert len(messages) == int(missed)
    if missed:
        current = session.model_calls.last()
        assert current is not None
        assert messages == [
            (
                "problem",
                f"GPT read 899 cached input tokens on call {current.pk}; "
                f"the previous call {previous.pk} read or wrote 1000.",
            )
        ]


@pytest.mark.django_db
def test_a_billed_azure_refusal_does_not_report_a_miss_for_a_turn_openai_answers(
    api: APIClient,
    session_id: str,
    settings: Settings,
    fake_model: FakeModel,
) -> None:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    settings.OPENAI_TEXT_ON_AZURE = True
    session = Session.objects.get(pk=session_id)
    _prior_turn(session, provider="azure-openai")
    fake_model.respond(
        "produce",
        BlockedBySafetyFilter(
            "Filter stopped the answer.",
            of_what_was_made=True,
            input_tokens=1_000,
            output_tokens=100,
        ),
        provider="azure",
    )
    fake_model.respond("produce", turn(says="Done."), provider="openai")

    assert _ask(session, "A follow-up.").says == "Done."
    assert not recorded(api, session_id, kind="gpt_cache_miss")


@pytest.mark.django_db
def test_gpt_safety_summary_replays_a_paid_turn_first(settings: Settings) -> None:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    session = Session.objects.create()
    _prior_turn(session, seconds=300)
    now = timezone.now()
    Session.objects.filter(pk=session.pk).update(producer_gathered_at=now)
    history = [Said(by="user", text="Continue.")]
    paid = Turn(says="Already answered.", calls=())

    prepared = producer_summary.before_turn(session, history, now, lambda _: (paid, []))

    assert prepared.replayed == (paid, [])
    assert not session.producer_summaries.exists()


@pytest.mark.django_db
def test_test_box_only_switch_runs_an_opus_chat_on_astra_and_keeps_its_pin(
    settings: Settings, fake_model: FakeModel
) -> None:
    """TEST BOX ONLY (prototype): copied Opus chats re-run on Astra without Claude spend."""
    session = Session.objects.create(producer_model="claude-opus-5-5")
    settings.TEST_BOX_ONLY_OPUS_CHATS_ON_ASTRA = True
    fake_model.respond("produce", turn(says="I'll make the ad."))
    _ask(session, "Please make my ad.")
    assert fake_model.turns_taken[-1].model == "gpt-6.3-astra"
    session.refresh_from_db()
    assert session.producer_model == "claude-opus-5-5"
    settings.TEST_BOX_ONLY_OPUS_CHATS_ON_ASTRA = False
    assert gateway.producer_model(session) == "claude-opus-5-5"
