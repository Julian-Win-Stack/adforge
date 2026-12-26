"""Staff's GPT Producer chats run on Amazon Bedrock; every other account's stay on Azure."""

from collections.abc import Callable
from typing import Any

import pytest
from django.contrib.auth.models import User
from pytest_django import Settings
from pytest_httpserver import HTTPServer

from accounts.auth import machine_user
from adforge import file_store, retry
from agents import producer_summary
from agents.models import ProducerSummary
from chat.models import Session
from gateway import gateway
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.openai_adapter import OpenAIProvider
from gateway.types import (
    OPENAI_COMPACTION,
    CompactionRefused,
    LoadedImage,
    Said,
    Shown,
    Summary,
    ToolUse,
    TurnHandoff,
    TurnRequest,
)

from .conftest import openai_turn, openai_turn_response, picture

_MODEL = "gpt-6.3-astra"


@pytest.fixture(autouse=True)
def bedrock_beside_azure(settings: Settings) -> None:
    settings.PRODUCER_MODEL = _MODEL
    settings.OPENAI_TEXT_ON_AZURE = True
    settings.OPENAI_BEDROCK_API_KEY = "bedrock-key"
    settings.OPENAI_PICTURES_KEY = "direct-test-key"
    settings.RETRY_DELAYS_SECONDS = [0]


def _staff_chat() -> Session:
    return Session.objects.create(owner=User.objects.create(username="julian", is_staff=True))


def _ask(session: Session, text: str = "Hi") -> str:
    return gateway.take_turn(
        session=session,
        purpose="produce",
        instructions="Make the ad.",
        conversation=[Said(by="user", text=text)],
        tools=[],
    ).says


@pytest.mark.django_db
def test_only_staffs_new_chats_go_to_bedrock(fake_model: FakeModel) -> None:
    shop = Session.objects.create(owner=User.objects.create(username="shop"))
    fake_model.respond("produce", turn("Bedrock."), turn("Bedrock."), provider="bedrock")
    fake_model.respond("produce", turn("Azure."), provider="azure")

    assert _ask(_staff_chat()) == "Bedrock."
    assert _ask(Session.objects.create(owner=machine_user())) == "Bedrock."
    assert _ask(shop) == "Azure."
    assert list(ModelCall.objects.values_list("provider", "model")) == [
        ("bedrock-openai", _MODEL),
        ("bedrock-openai", _MODEL),
        ("azure-openai", _MODEL),
    ]


@pytest.mark.django_db
def test_a_chat_started_on_azure_stays_there(settings: Settings, fake_model: FakeModel) -> None:
    session = _staff_chat()
    fake_model.respond("produce", turn("One."), turn("Two."), provider="azure")
    settings.OPENAI_BEDROCK_API_KEY = ""
    _ask(session)
    settings.OPENAI_BEDROCK_API_KEY = "bedrock-key"

    assert _ask(session, "Go on.") == "Two."


@pytest.mark.django_db
@pytest.mark.parametrize("why", ["setting off", "a shop owns it now"])
def test_a_chat_leaves_bedrock_for_good(
    settings: Settings, fake_model: FakeModel, why: str
) -> None:
    session = _staff_chat()
    fake_model.respond("produce", turn("Bedrock."), provider="bedrock")
    fake_model.respond("produce", turn("Azure."), turn("Azure again."), provider="azure")
    _ask(session)

    if why == "setting off":
        settings.OPENAI_BEDROCK_API_KEY = ""
    else:
        session.owner = User.objects.create(username="shop")
        session.save(update_fields=["owner"])
    assert _ask(session, "Go on.") == "Azure."
    settings.OPENAI_BEDROCK_API_KEY = "bedrock-key"
    assert _ask(session, "And on.") == "Azure again."


@pytest.mark.django_db
def test_bedrock_down_is_not_paid_for_elsewhere(fake_model: FakeModel) -> None:
    down = [retry.OutsideServiceDown("Bedrock is unavailable") for _ in range(2)]
    fake_model.respond("produce", *down, provider="bedrock")

    with pytest.raises(retry.OutsideServiceDown, match="after 2 tries"):
        _ask(_staff_chat())

    assert set(ModelCall.objects.values_list("provider", flat=True)) == {"bedrock-openai"}


@pytest.mark.django_db
def test_bedrocks_summary_is_rebuilt_on_azure_once_the_chat_moves(fake_model: FakeModel) -> None:
    session = _staff_chat()
    prefix = TurnHandoff(conversation=[Said(by="user", text="Hi")], tools=[])
    sealed = [{"type": "compaction", "encrypted_content": "bedrock"}]
    fake_model.respond("summarize_producer", {"items": sealed}, provider="bedrock")
    block = gateway.compact_producer(
        session,
        instructions="Make the ad.",
        conversation=prefix.conversation,
        on_recorded=lambda call: None,
    )
    assert block["service"] == "bedrock-openai"
    summary = session.producer_summaries.create(
        reason=ProducerSummary.Reason.AFTER_DELIVERY,
        outcome=ProducerSummary.Outcome.SAVED,
        input_tokens_before=200_000,
        block=block,
        compaction_input={
            "instructions": "Make the ad.",
            "handoff": prefix.model_dump(mode="json"),
        },
    )
    fake_model.respond("summarize_producer", {"items": sealed}, provider="azure")

    rebuilt = producer_summary.compaction_for_service(
        session, summary.pk, "azure-openai", rebuild=True
    )

    assert rebuilt["service"] == "azure-openai"
    assert list(ModelCall.objects.values_list("provider", flat=True)) == [
        "bedrock-openai",
        "azure-openai",
    ]


def _request(*conversation: Any) -> TurnRequest:
    return TurnRequest(
        purpose="produce",
        model=_MODEL,
        instructions="Make the ad.",
        handoff=TurnHandoff(conversation=list(conversation), tools=[]),
        tools=(),
        gpt_settings={"reasoning_effort": "medium", "context_compression": "disabled"},
        on_gpt_bedrock=True,
    )


@pytest.fixture
def bedrock_server(httpserver: HTTPServer, settings: Settings) -> Callable[..., None]:
    settings.OPENAI_BEDROCK_BASE_URL = httpserver.url_for("/bedrock")

    def refuse(what: str) -> None:
        httpserver.expect_ordered_request("/bedrock/responses").respond_with_json(
            {
                "error": {
                    "message": f"invalid encrypted {what}",
                    "type": "invalid_request_error",
                    "param": None,
                    "code": "validation_error",
                }
            },
            status=400,
        )

    return refuse


def test_bedrock_is_asked_with_its_own_key_and_model_name_and_no_image_option(
    httpserver: HTTPServer, bedrock_server: Callable[..., None]
) -> None:
    httpserver.expect_request(
        "/bedrock/responses", headers={"Authorization": "Bearer bedrock-key"}
    ).respond_with_handler(openai_turn_response(openai_turn("Hello!")))

    reply = OpenAIProvider().take_turn(_request(Said(by="user", text="Hi")))

    assert reply.turn.says == "Hello!"
    sent = httpserver.log[0][0].get_json()
    assert sent["model"] == "global.openai.gpt-6.3-astra"
    assert sent["reasoning"]["effort"] == "medium"
    assert "image" not in sent


def test_reasoning_bedrock_cannot_read_is_left_out(
    httpserver: HTTPServer, bedrock_server: Callable[..., None]
) -> None:
    bedrock_server("reasoning")
    httpserver.expect_ordered_request("/bedrock/responses").respond_with_handler(
        openai_turn_response(openai_turn("Hello!"))
    )
    sealed = {"type": "reasoning", "id": "rs_1", "encrypted_content": "azure"}
    call = ToolUse(call_id="1", tool="work", arguments={}, result="Done.", reasoning=[sealed])

    assert OpenAIProvider().take_turn(_request(call)).turn.says == "Hello!"
    first, second = (request.get_json()["input"] for request, _ in httpserver.log)
    assert [item["type"] for item in first] == [
        "reasoning",
        "function_call",
        "function_call_output",
    ]
    assert [item["type"] for item in second] == ["function_call", "function_call_output"]


def test_a_summary_bedrock_cannot_read_is_rebuilt(bedrock_server: Callable[..., None]) -> None:
    bedrock_server("summary")
    items = [{"type": "compaction", "id": "cmp_1", "encrypted_content": "azure"}]
    summary = Summary(
        summary_id=1,
        block={"type": OPENAI_COMPACTION, "service": "azure-openai", "items": items},
    )

    with pytest.raises(CompactionRefused):
        OpenAIProvider().take_turn(_request(summary, Said(by="user", text="Go on.")))


def test_a_summary_is_asked_of_bedrock_too(
    httpserver: HTTPServer, bedrock_server: Callable[..., None]
) -> None:
    items = [{"type": "compaction", "encrypted_content": "bedrock"}]
    httpserver.expect_request(
        "/bedrock/responses/compact", headers={"Authorization": "Bearer bedrock-key"}
    ).respond_with_json({"output": items, "usage": {}})

    reply = OpenAIProvider().compact(_request(Said(by="user", text="Hi")))

    assert reply.items == items
    sent = httpserver.log[0][0].get_json()
    assert sent["model"] == "global.openai.gpt-6.3-astra"
    assert "image" not in sent


@pytest.mark.django_db
def test_pictures_go_to_bedrock_as_jpeg_copies(fake_model: FakeModel) -> None:
    photo = Shown(label="Front", key=file_store.save("front.png", picture(10, 10, (1, 2, 3))))
    asked = [Said(by="user", text="Hi", pictures=[photo])]
    session = _staff_chat()
    fake_model.respond("produce", turn("Bedrock."), provider="bedrock")
    fake_model.respond("summarize_producer", {"items": []}, provider="bedrock")

    gateway.take_turn(
        session=session, purpose="produce", instructions="Go.", conversation=asked, tools=[]
    )
    gateway.compact_producer(
        session, instructions="Go.", conversation=asked, on_recorded=lambda call: None
    )

    for request in (fake_model.turns_taken[0], fake_model.compactions_asked[0]):
        [sent] = request.images
        assert isinstance(sent, LoadedImage) and sent.media_type == "image/jpeg"
