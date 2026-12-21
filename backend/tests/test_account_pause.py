"""The money stop (spec #1535, ticket #1539): an account that has cost $20 per ad it is allowed is
paused. Owner actions that can start a model call are refused, work already running finishes,
and staff get one email each time it crosses its ceiling. Through the chat, with the Producer
scripted and model services faked; ModelCall rows made here set what the account has cost."""

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts.models import AdAllowance
from chat.models import Message
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall

from .conftest import ScriptedProducer, shop_owner, signed_in_client
from .test_one_agent_scene_pictures import draw
from .test_plan_card import _answer, _card_shown, _the_card
from .test_producer_broll import SHOWS, checked  # noqa: F401
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.usefixtures("three_free_ads"),
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

PAUSED = "You've reached the limit for your free ads. Want to keep going?"


@pytest.fixture
def limit_on(settings: Settings) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(minutes=1)).isoformat()


@pytest.fixture
def staff() -> User:
    return User.objects.create_user(
        "julian@adforge.test", "julian@adforge.test", "pw", is_staff=True
    )


def _cost(session_id: str, dollars: str) -> None:
    """A paid model call in the chat that cost `dollars`."""
    ModelCall.objects.create(
        session_id=session_id,
        cost_usd=Decimal(dollars),
        purpose="make_picture",
        handoff={},
        attempt=1,
        duration_ms=1,
        outcome=ModelCall.Outcome.SUCCEEDED,
    )


def _send(api: APIClient, session_id: str, text: str) -> Any:
    return api.post(f"/api/sessions/{session_id}/messages/", {"text": text}, format="multipart")


def _refused_as_paused(response: Any) -> None:
    assert response.status_code == 409, response.content
    body = response.json()
    assert body["code"] == "account_paused"
    assert body["detail"] == PAUSED
    assert body["ad_limit"]["paused"] is True


def _paused_mails() -> list[Any]:
    return [sent for sent in mail.outbox if sent.subject.endswith("reached the money limit")]


@pytest.mark.usefixtures("limit_on")
def test_a_paused_accounts_message_is_refused_until_staff_add_ads(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    _cost(session_id, "60")
    messages_before = Message.objects.filter(session_id=session_id).count()
    calls_before = ModelCall.objects.count()

    refused = _send(api, session_id, "Make the music louder.")

    _refused_as_paused(refused)
    assert Message.objects.filter(session_id=session_id).count() == messages_before
    assert ModelCall.objects.count() == calls_before
    assert api.get(f"/api/sessions/{session_id}/").json()["ad_limit"]["paused"] is True

    AdAllowance.objects.update_or_create(user=shop_owner(), defaults={"free_ads": 6})
    producer.told("Make the music louder.", turn(says="Louder it is."))

    assert "Louder it is." in producer.said()
    assert api.get(f"/api/sessions/{session_id}/").json()["ad_limit"]["paused"] is False


@pytest.mark.usefixtures("limit_on")
def test_a_paused_account_cannot_answer_or_change_an_ideas_card_or_send_now(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    card = _the_card(api, session_id)["id"]
    _cost(session_id, "75")

    _refused_as_paused(_answer(api, session_id, card, ideas=[0]))
    _refused_as_paused(
        api.post(
            f"/api/sessions/{session_id}/plan-cards/{card}/changes/",
            {"notes": {"0": "Make it shorter."}},
            format="json",
        )
    )
    assert _the_card(api, session_id)["state"] == "open"
    _refused_as_paused(api.post(f"/api/sessions/{session_id}/messages/1/send-now/"))


@pytest.mark.parametrize(
    "path",
    [
        "scenes/1/check/?ad=1",
        "scenes/1/use/?ad=1",
        "plan-cards/1/gift-box/",
    ],
)
@pytest.mark.usefixtures("limit_on")
def test_the_scene_buttons_that_start_work_are_refused_while_paused(
    path: str, api: APIClient, session_id: str
) -> None:
    _cost(session_id, "60")

    _refused_as_paused(api.post(f"/api/sessions/{session_id}/{path}", {}, format="json"))


def test_work_already_running_finishes_and_harmless_actions_still_work(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
    settings: Settings,
) -> None:
    producer.told("Draw the mug.", draw(2, description=SHOWS), "I started the picture.")
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(minutes=1)).isoformat()
    _cost(session_id, "60")
    _refused_as_paused(_send(api, session_id, "Draw it bigger."))

    # The picture finishes and wakes the Producer: its turn still runs.
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.steps_run("The picture is ready.")
    assert "The picture is ready." in producer.said()

    assert api.patch(f"/api/sessions/{session_id}/", {"name": "Mugs"}).status_code == 200
    assert api.post(f"/api/sessions/{session_id}/pause/").status_code == 200
    assert api.post("/api/sessions/").status_code == 201


@pytest.mark.usefixtures("limit_on")
def test_staff_are_never_paused_even_in_a_paused_shops_chat(
    producer: ScriptedProducer, product_page_url: str, session_id: str, staff: User
) -> None:
    _card_shown(producer, product_page_url)
    _cost(session_id, "60")
    staff_api = signed_in_client(staff)
    producer.fake_model.respond("produce", turn(says="Staff note read."))

    assert _send(staff_api, session_id, "A note from staff.").status_code == 201

    own = staff_api.post("/api/sessions/").json()["id"]
    _cost(own, "500")
    assert staff_api.get(f"/api/sessions/{own}/").json()["ad_limit"] is None


def test_with_the_limit_off_nothing_is_paused_or_emailed(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str, staff: User
) -> None:
    _card_shown(producer, product_page_url)
    _cost(session_id, "500")

    producer.told("Make it brighter.", turn(says="Brighter."))

    assert "Brighter." in producer.said()
    assert _paused_mails() == []


def test_calls_before_the_limit_was_turned_on_do_not_pause(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    settings: Settings,
    staff: User,
) -> None:
    _card_shown(producer, product_page_url)
    _cost(session_id, "500")
    settings.AD_LIMIT_FROM = timezone.now().isoformat()

    producer.told("Make it brighter.", turn(says="Brighter."))

    assert "Brighter." in producer.said()
    assert _paused_mails() == []


@pytest.mark.usefixtures("limit_on")
def test_staff_get_one_email_per_ceiling_crossed(session_id: str, staff: User) -> None:
    User.objects.create_user(
        "gone@adforge.test", "gone@adforge.test", "pw", is_staff=True, is_active=False
    )
    User.objects.create_user("nomail", "", "pw", is_staff=True)
    _cost(session_id, "59.99")
    assert _paused_mails() == []

    _cost(session_id, "0.01")

    [sent] = _paused_mails()
    assert sent.to == ["julian@adforge.test"]
    assert sent.subject == "owner@shop.test reached the money limit"
    assert "Spent: $60.00" in sent.body
    assert "Limit: $60.00" in sent.body
    assert "Ads started: 0" in sent.body
    assert "/people" in sent.body

    _cost(session_id, "5")
    assert len(_paused_mails()) == 1

    AdAllowance.objects.create(user=shop_owner(), free_ads=6)
    _cost(session_id, "50")
    assert len(_paused_mails()) == 1

    _cost(session_id, "10")
    assert len(_paused_mails()) == 2
    assert "$120.00" in _paused_mails()[1].body


@pytest.mark.usefixtures("limit_on")
def test_a_failed_email_never_fails_the_model_call_and_other_staff_still_get_theirs(
    session_id: str, staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    User.objects.create_user("second@adforge.test", "second@adforge.test", "pw", is_staff=True)
    from django.core.mail import send_mail as real

    from accounts import emails

    def flaky(subject: str, text: str, sender: str, to: list[str], **more: Any) -> int:
        if to == ["julian@adforge.test"]:
            raise OSError("The mail server is down.")
        return real(subject, text, sender, to, **more)

    monkeypatch.setattr(emails, "send_mail", flaky)

    _cost(session_id, "60")

    assert ModelCall.objects.filter(session_id=session_id).count() == 1
    assert [sent.to for sent in _paused_mails()] == [["second@adforge.test"]]


@pytest.mark.usefixtures("limit_on")
def test_clearing_the_gift_box_still_works_while_paused(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    card = _the_card(api, session_id)["id"]
    _cost(session_id, "60")

    cleared = api.delete(f"/api/sessions/{session_id}/plan-cards/{card}/gift-box/")

    assert cleared.status_code == 200, cleared.content
