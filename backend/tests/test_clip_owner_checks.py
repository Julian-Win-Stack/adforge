"""An optional owner check on an unsure clip, through the chat and its scene card."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from chat import messages
from chat.models import Message, Session
from gateway.fake import FakeModel, turn
from jobs.models import Job, ProducedItem

from .conftest import CLIP_PRODUCT_OK, HeldSteps, handoffs, paid_for, shop_owner
from .test_h3_scene_film import h3_agent_ready  # noqa: F401
from .test_h3_scene_words import LINE, words_ready  # noqa: F401
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling, run
from .test_scene_pictures import picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)
WHY = "the underside of the handle"


@pytest.fixture
def unsure_clip(
    fake_model: FakeModel,
    words_ready: Job,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> dict[str, Any]:
    fake_model.respond("transcribe_line", {"text": LINE})
    fake_model.answer_unscripted(
        "check_clip_product",
        lambda _: {**CLIP_PRODUCT_OK, "verdict": "unsure", "references_never_show": WHY},
    )
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, film(2, seconds=6))
    run(fake_model, steps)
    card = next(
        row for row in api.get(f"/api/sessions/{session_id}/scenes/").json() if row["scene"] == 2
    )
    clip: dict[str, Any] = card["versions"][-1]
    assert clip["verdict"] == "unsure"
    return clip


def test_looks_right_marks_the_clip_and_chat_without_starting_anything(
    unsure_clip: dict[str, Any], api: APIClient, session_id: str, steps: HeldSteps
) -> None:
    before = paid_for()
    response = api.post(
        f"/api/sessions/{session_id}/scenes/2/check/",
        {"clip": unsure_clip["clip"], "choice": "right"},
        format="json",
    )
    assert response.status_code == 200, response.json()
    assert response.json()["versions"][-1]["owner_check"] == "right"
    assert paid_for() == before
    assert not steps.held
    again = api.post(
        f"/api/sessions/{session_id}/scenes/2/check/",
        {"clip": unsure_clip["clip"], "choice": "right"},
        format="json",
    )
    assert again.status_code == 200
    assert paid_for() == before


def test_looks_wrong_starts_a_scene_note_with_the_judges_reason_and_owner_words(
    unsure_clip: dict[str, Any],
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    steps: HeldSteps,
) -> None:
    clip = ProducedItem.objects.get(pk=unsure_clip["clip"])
    clip.ruling = {**(clip.ruling or {}), "word_check": {"verdict": "unchecked"}}
    clip.save(update_fields=["ruling"])
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "file_scene_change",
                    {
                        "product_looks_wrong": False,
                        "scene": 2,
                        "new_asked_change": "Put the handle on the other side.",
                        "instruction": "Fix the clip the owner marked wrong.",
                        "quotes": [
                            "This clip looks wrong.",
                            "The handle should be on the other side.",
                        ],
                    },
                ),
                draw(2, description="Put the mug's handle on the other side."),
            ]
        ),
        turn(says="I passed your check on."),
    )
    response = api.post(
        f"/api/sessions/{session_id}/scenes/2/check/",
        {
            "clip": unsure_clip["clip"],
            "choice": "wrong",
            "note": "The handle should be on the other side.",
        },
        format="json",
    )
    assert response.status_code == 200, response.json()
    assert len(steps.held) == 1
    run(fake_model, steps)
    given = str(handoffs("produce")[-1])
    assert "looks wrong" in given
    assert WHY in given
    assert "spoken words could not be checked" not in given.lower()
    assert "The handle should be on the other side." in given
    assert response.json()["versions"][-1]["owner_check"] == "wrong"


def test_an_old_chats_ask_to_watch_a_clip_is_no_longer_shown(
    unsure_clip: dict[str, Any], api: APIClient, session_id: str
) -> None:
    """Asks to watch a clip posted before Julian's Dec 8 call stay stored but leave the chat;
    the scene card still offers the owner's check."""
    clip = ProducedItem.objects.get(pk=unsure_clip["clip"])
    assert clip.scene is not None
    old = "Please watch scene 2's clip: I couldn't check whether it's right."
    messages.add(
        Session.objects.get(pk=session_id),
        role=Message.Role.NOTICE,
        level=Message.Level.INFO,
        text=old,
        watch_clip=clip,
    )

    history = api.get(f"/api/sessions/{session_id}/").json()["messages"]
    polled = api.get(f"/api/sessions/{session_id}/messages/").json()
    for shown in (history, polled):
        assert not [row for row in shown if row["watch"] or row["text"] == old]
    card = next(
        row for row in api.get(f"/api/sessions/{session_id}/scenes/").json() if row["scene"] == 2
    )
    assert card["versions"][-1]["verdict"] == "unsure"
    assert clip.watch_notices.count() == 1


def test_looks_wrong_is_refused_while_two_other_chats_of_the_shop_work(
    unsure_clip: dict[str, Any],
    api: APIClient,
    session_id: str,
    steps: HeldSteps,
    settings: Any,
) -> None:
    # Chats at once (ticket #1561): the note a wrong clip sends is a message like any other.
    settings.ONE_AD_AT_A_TIME = False
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(minutes=1)).isoformat()
    for _ in range(2):
        Session.objects.create(owner=shop_owner(), producer_running=True)
    Session.objects.filter(pk=session_id).update(producer_running=False)
    messages_before = Message.objects.filter(session_id=session_id).count()

    response = api.post(
        f"/api/sessions/{session_id}/scenes/2/check/",
        {"clip": unsure_clip["clip"], "choice": "wrong", "note": "Wrong handle."},
        format="json",
    )

    assert response.status_code == 409, response.json()
    assert response.json()["code"] == "chats_at_once"
    assert Message.objects.filter(session_id=session_id).count() == messages_before
    assert not steps.held
    card = next(
        row for row in api.get(f"/api/sessions/{session_id}/scenes/").json() if row["scene"] == 2
    )
    assert card["versions"][-1]["owner_check"] is None
