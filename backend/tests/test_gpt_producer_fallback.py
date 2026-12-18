"""A GPT Producer's Azure fallback through the gateway and the existing picture retry."""

from collections.abc import Callable

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.core.mail import EmailMessage
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks, Settings

from adforge import file_store, retry
from agents.loop import back_to_azure_when_done, take_a_turn
from agents.models import RefusedPicture
from chat.models import Session
from gateway import call_observer, gateway
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, Said, Shown, Turn
from jobs import notices

from .conftest import picture
from .test_bedrock_fallback import page_video_watched, running_step

pytestmark = pytest.mark.django_db

PICTURE_REFUSED = "Image processing blocked due to content policy violation"


@pytest.fixture(autouse=True)
def azure_producer(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    settings.OPENAI_TEXT_ON_AZURE = True
    settings.OPENAI_FALLBACK_TO_DIRECT = True
    settings.OPENAI_PICTURES_KEY = "direct-test-key"
    settings.RETRY_DELAYS_SECONDS = [5, 20, 60, 120]
    settings.RETRY_JITTER_SHARE = 0
    sleeps: list[float] = []
    monkeypatch.setattr(retry, "_sleep", sleeps.append)
    return sleeps


@pytest.fixture
def front_photo() -> Shown:
    return Shown(label="Front photo", key=file_store.save("front.png", picture(10, 10, (1, 2, 3))))


def ask(
    session: Session, text: str, *, purpose: str = "produce", photo: Shown | None = None
) -> Turn:
    return gateway.take_turn(
        session=session,
        purpose=purpose,
        instructions="Make the ad.",
        conversation=[Said(by="user", text=text, pictures=[photo] if photo is not None else [])],
        tools=[],
    )


def test_three_azure_failures_move_the_gpt_producer_and_email_staff_once(
    fake_model: FakeModel,
    azure_producer: list[float],
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    staff = User.objects.create(username="julian", email="staff@example.com", is_staff=True)
    owner = User.objects.create(username="shop", email="shop@example.com")
    session = Session.objects.create(owner=owner, name="Mug ad")
    fake_model.respond(
        "produce",
        *[retry.OutsideServiceDown("Azure is unavailable") for _ in range(3)],
        turn("Azure's fourth try."),
        provider="azure",
    )
    fake_model.respond("produce", turn("On it."), turn("Still filming."), provider="openai")

    with django_capture_on_commit_callbacks(execute=True):
        assert ask(session, "Make an ad.").says == "On it."
        assert ask(session, "Carry on.").says == "Still filming."
    assert list(ModelCall.objects.values_list("provider", "model", "attempt")) == [
        ("azure-openai", "gpt-6.3-astra", 1),
        ("azure-openai", "gpt-6.3-astra", 2),
        ("azure-openai", "gpt-6.3-astra", 3),
        ("openai", "gpt-6.3-astra", 1),
        ("openai", "gpt-6.3-astra", 1),
    ]
    assert azure_producer == [5, 20]
    first, _, _, direct, _ = ModelCall.objects.all()
    assert direct.handoff == first.handoff
    assert direct.system_prompt_id == first.system_prompt_id
    [warning] = notices.warnings_for(session)
    assert warning["kind"] == notices.AZURE_OPENAI_DOWN.name
    assert notices.AZURE_OPENAI_DOWN.failure
    [message] = mail.outbox
    assert message.to == [staff.email]
    assert message.subject == "Azure OpenAI is down: a chat moved to OpenAI's own API"
    assert all(value in message.body for value in (str(session.pk), session.name, owner.email))
    assert "Azure is unavailable" in message.body


def test_a_second_outage_after_azure_resumes_is_a_new_move_and_email(
    fake_model: FakeModel,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    User.objects.create(username="julian", email="staff@example.com", is_staff=True)
    session = Session.objects.create()
    fake_model.respond(
        "produce",
        *[retry.OutsideServiceDown("First outage") for _ in range(3)],
        turn("On Azure again."),
        *[retry.OutsideServiceDown("Second outage") for _ in range(3)],
        provider="azure",
    )
    fake_model.respond("produce", turn("On OpenAI."), turn("On OpenAI again."), provider="openai")

    with django_capture_on_commit_callbacks(execute=True):
        assert ask(session, "Start.").says == "On OpenAI."
        back_to_azure_when_done(session)
        assert ask(session, "Next ad.").says == "On Azure again."
        assert ask(session, "Carry on.").says == "On OpenAI again."

    first, second = mail.outbox
    assert "First outage" in first.body and "Second outage" in second.body


def test_replaying_a_paid_backup_turn_keeps_the_route_and_staff_notice(
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    User.objects.create(username="julian", email="staff@example.com", is_staff=True)
    session = Session.objects.create()
    fake_model.respond(
        "produce",
        *[retry.OutsideServiceDown("Azure stopped") for _ in range(3)],
        turn("Should still be on OpenAI."),
        provider="azure",
    )
    fake_model.respond("produce", turn("On it."), turn("Still on OpenAI."), provider="openai")

    def stop_after_recording(call: ModelCall) -> None:
        if call.provider == "openai" and call.outcome == ModelCall.Outcome.SUCCEEDED:
            raise SystemExit("worker stopped after recording the paid turn")

    with (
        django_capture_on_commit_callbacks(execute=True),
        monkeypatch.context() as interrupted,
        pytest.raises(SystemExit, match="worker stopped"),
    ):
        interrupted.setattr(call_observer, "recorded", stop_after_recording)
        ask(session, "Make an ad.")

    assert ask(session, "Make an ad.").says == "On it."
    assert ask(session, "Carry on.").says == "Still on OpenAI."
    assert len(mail.outbox) == 1
    [warning] = notices.warnings_for(session)
    assert warning["kind"] == notices.AZURE_OPENAI_DOWN.name


@pytest.mark.parametrize("keep_working", [running_step, page_video_watched])
def test_an_outage_move_stays_direct_while_work_remains(
    fake_model: FakeModel, keep_working: Callable[[Session], None]
) -> None:
    session = Session.objects.create(openai_producer_route=Session.OpenAIProducerRoute.AZURE_DOWN)
    keep_working(session)
    fake_model.respond("produce", turn("Still on OpenAI."), provider="openai")

    back_to_azure_when_done(session)

    assert ask(session, "Carry on.").says == "Still on OpenAI."


def test_if_the_backup_fails_azure_is_still_the_error(
    fake_model: FakeModel, mailoutbox: list[EmailMessage]
) -> None:
    session = Session.objects.create()
    fake_model.respond(
        "produce",
        *[retry.OutsideServiceDown("Azure stopped") for _ in range(3)],
        turn("Azure is back."),
        provider="azure",
    )
    fake_model.respond("produce", retry.OutsideServiceDown("OpenAI stopped"), provider="openai")

    with pytest.raises(retry.OutsideServiceDown, match="Azure stopped"):
        ask(session, "Make an ad.")
    assert ask(session, "Try again.").says == "Azure is back."

    assert list(ModelCall.objects.values_list("provider", flat=True)) == [
        "azure-openai",
        "azure-openai",
        "azure-openai",
        "openai",
        "azure-openai",
    ]
    assert mailoutbox == []
    assert notices.warnings_for(session) == []


@pytest.mark.parametrize("failures", [1, 2])
def test_a_short_azure_outage_keeps_the_producer_on_azure(
    failures: int, fake_model: FakeModel, mailoutbox: list[EmailMessage]
) -> None:
    session = Session.objects.create()
    fake_model.respond(
        "produce",
        *[retry.OutsideServiceDown("Azure stopped") for _ in range(failures)],
        turn("Azure is back."),
        turn("Still on Azure."),
        provider="azure",
    )
    assert ask(session, "Make an ad.").says == "Azure is back."
    assert ask(session, "Carry on.").says == "Still on Azure."
    assert mailoutbox == []
    assert notices.warnings_for(session) == []


@pytest.mark.parametrize("disabled", ["switch", "no key", "not a Producer"])
def test_without_an_outage_backup_azure_keeps_its_original_retries(
    disabled: str, fake_model: FakeModel, settings: Settings, azure_producer: list[float]
) -> None:
    if disabled == "switch":
        settings.OPENAI_FALLBACK_TO_DIRECT = False
    elif disabled == "no key":
        settings.OPENAI_PICTURES_KEY = ""
    purpose = "scene_agent" if disabled == "not a Producer" else "produce"
    fake_model.respond(
        purpose,
        *[retry.OutsideServiceDown("Azure stopped") for _ in range(5)],
        provider="azure",
    )
    with pytest.raises(retry.OutsideServiceDown, match="after 5 tries: Azure stopped"):
        ask(Session.objects.create(), "Make a scene.", purpose=purpose)
    assert azure_producer == [5, 20, 60, 120]
    assert list(ModelCall.objects.values_list("provider", flat=True)) == ["azure-openai"] * 5


@pytest.mark.parametrize("owner_name", ["staff", "machine", None])
def test_a_staff_chats_picture_refusal_never_reaches_openai(
    owner_name: str | None, fake_model: FakeModel, front_photo: Shown
) -> None:
    """Julian's rule, “Split: mine remove, shops go OpenAI”, keeps staff and ownerless chats
    on Azure even when a prior refused picture is in the gateway's records."""
    owner = User.objects.create(username=owner_name, is_staff=True) if owner_name else None
    session = Session.objects.create(owner=owner)
    fake_model.respond(
        "produce",
        BlockedBySafetyFilter(PICTURE_REFUSED),
        BlockedBySafetyFilter(PICTURE_REFUSED),
        provider="azure",
    )
    fake_model.respond("produce", turn("Should stay on Azure."), provider="openai")

    for text in ["Read my picture.", "Try the turn again."]:
        with pytest.raises(BlockedBySafetyFilter, match=PICTURE_REFUSED):
            ask(session, text, photo=front_photo)
    assert list(ModelCall.objects.values_list("provider", flat=True)) == ["azure-openai"] * 2


def test_the_gpt_producer_leaves_a_staff_chats_refused_picture_out_on_azure(
    fake_model: FakeModel, mailoutbox: list[EmailMessage], front_photo: Shown
) -> None:
    staff = User.objects.create(username="julian", email="staff@example.com", is_staff=True)
    session = Session.objects.create(owner=staff)
    gave_picture = Said(by="user", text="Use this photo.", pictures=[front_photo])
    fake_model.respond(
        "produce",
        BlockedBySafetyFilter(PICTURE_REFUSED),
        turn("I can carry on."),
        turn("Still on Azure."),
        provider="azure",
    )

    assert (
        take_a_turn(
            session=session,
            job=None,
            purpose="produce",
            instructions="Make the ad.",
            conversation=[gave_picture],
            tools=[],
            done="the work on your ad carried on",
            gathered_at=timezone.now(),
            keep_first_pictures=True,
        ).says
        == "I can carry on."
    )
    assert (
        take_a_turn(
            session=session,
            job=None,
            purpose="produce",
            instructions="Make the ad.",
            conversation=[gave_picture, Said(by="user", text="Carry on.")],
            tools=[],
            done="the work on your ad carried on",
            gathered_at=timezone.now(),
            keep_first_pictures=True,
        ).says
        == "Still on Azure."
    )

    first, retry_call, next_call = ModelCall.objects.all()
    assert [record.provider for record in (first, retry_call, next_call)] == ["azure-openai"] * 3
    assert first.images == [{"label": front_photo.label, "key": front_photo.key}]
    assert retry_call.images == next_call.images == []
    agent_text = retry_call.handoff["conversation"][0]["text"]
    assert front_photo.label in agent_text and "safety filter refused to look at it" in agent_text
    assert RefusedPicture.objects.get(session=session).key == front_photo.key
    [warning] = notices.warnings_for(session)
    assert warning["kind"] == notices.LEFT_OUT_BY_THE_FILTER.name
    assert mailoutbox == []


def test_a_shop_moves_for_good_after_a_picture_refusal_without_email(
    fake_model: FakeModel,
    mailoutbox: list[EmailMessage],
    front_photo: Shown,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    User.objects.create(username="julian", email="staff@example.com", is_staff=True)
    session = Session.objects.create(owner=User.objects.create(username="shop"))
    fake_model.respond("produce", BlockedBySafetyFilter(PICTURE_REFUSED), provider="azure")
    fake_model.respond("produce", turn("On it."), turn("Still going."), provider="openai")

    with django_capture_on_commit_callbacks(execute=True):
        assert ask(session, "Look at my picture.", photo=front_photo).says == "On it."
        back_to_azure_when_done(session)
        assert ask(session, "Carry on.", photo=front_photo).says == "Still going."

    [refused, direct, next_call] = ModelCall.objects.all()
    assert refused.provider == "azure-openai" and direct.provider == next_call.provider == "openai"
    assert refused.handoff == direct.handoff
    assert refused.images == direct.images == next_call.images
    [warning] = notices.warnings_for(session)
    assert warning["kind"] == notices.TEXT_ON_OPENAI.name
    assert mailoutbox == []


@pytest.mark.parametrize("answer_refused", [False, True])
def test_a_text_or_answer_refusal_keeps_the_existing_per_turn_fallback(
    answer_refused: bool, fake_model: FakeModel, mailoutbox: list[EmailMessage]
) -> None:
    staff = User.objects.create(username="julian", email="staff@example.com", is_staff=True)
    session = Session.objects.create(owner=staff)
    fake_model.respond(
        "produce",
        BlockedBySafetyFilter("Text refused", of_what_was_made=answer_refused),
        turn("On Azure again."),
        provider="azure",
    )
    fake_model.respond("produce", turn("On OpenAI for this turn."), provider="openai")

    assert ask(session, "Start.").says == "On OpenAI for this turn."
    assert ask(session, "Carry on.").says == "On Azure again."
    [warning] = notices.warnings_for(session)
    assert warning["kind"] == notices.TEXT_ON_OPENAI.name
    assert mailoutbox == []


def test_an_output_refusal_is_retried_on_openai_even_with_the_picture_error_wording(
    fake_model: FakeModel,
) -> None:
    session = Session.objects.create()
    fake_model.respond(
        "produce",
        BlockedBySafetyFilter(PICTURE_REFUSED, of_what_was_made=True),
        turn("Should still be on OpenAI for this retry."),
        provider="azure",
    )
    fake_model.respond(
        "produce",
        BlockedBySafetyFilter("Input refused"),
        turn("Retried on OpenAI."),
        provider="openai",
    )

    with pytest.raises(BlockedBySafetyFilter, match="Input refused"):
        ask(session, "Make an ad.")

    assert ask(session, "Make an ad.").says == "Retried on OpenAI."
    assert list(ModelCall.objects.values_list("provider", flat=True)) == [
        "azure-openai",
        "openai",
        "openai",
    ]
