from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import picture_rules
from jobs.library import OwnerPhoto, library_of
from jobs.models import Job, PlanCard

from .conftest import (
    ScriptedProducer,
    given_to_the_producer,
    picture,
    producer_turns,
    signed_in_client,
)
from .test_accounts import account
from .test_library_build import OWNER_LABEL
from .test_plan_card import _answer, _card_shown, _messages, _the_card

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def _ideas(card: dict[str, Any]) -> list[dict[str, Any]]:
    return next(q["choices"] for q in card["questions"] if q["key"] == "plan")


def _route(session_id: str, card_id: int) -> str:
    return f"/api/sessions/{session_id}/plan-cards/{card_id}/gift-box/"


def _photo() -> SimpleUploadedFile:
    return SimpleUploadedFile(
        "gift-box.png", picture(720, 720, (131, 78, 45)), content_type="image/png"
    )


def test_new_ideas_card_does_not_ask_for_a_gift_box(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)

    shown = _the_card(api, session_id)
    assert shown["state"] == "open"
    assert all("gift_box_ask" not in idea for idea in _ideas(shown))
    saved = PlanCard.objects.get().card
    assert "own_gift_box_photo" not in saved
    assert all("shows_gift_box" not in idea for idea in _ideas(saved))


def test_saved_gift_idea_still_loads_and_can_be_picked(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
) -> None:
    _card_shown(producer, product_page_url)
    saved = PlanCard.objects.get()
    saved.card["own_gift_box_photo"] = 1
    _ideas(saved.card)[0]["shows_gift_box"] = True
    saved.save(update_fields=["card"])

    shown = _the_card(api, session_id)
    assert all("shows_gift_box" not in idea for idea in _ideas(shown))
    assert all("gift_box_ask" not in idea for idea in _ideas(shown))
    turns = producer_turns()
    fake_model.respond("produce", turn("I'll make the ad."))
    assert _answer(api, session_id, saved.pk, choices={"plan": 0}).status_code == 201
    direction = str(given_to_the_producer(turns + 1))
    assert "gift box" not in direction.lower()
    assert _the_card(api, session_id)["state"] == "answered"


def test_packaging_fact_is_offered_with_picture_forms(
    producer: ScriptedProducer, product_page_url: str
) -> None:
    _card_shown(producer, product_page_url)
    tools = {tool.name: tool for call in producer.fake_model.turns_taken for tool in call.tools}
    fields = {
        "edit_scene_picture": "change",
        "make_end_picture": "change",
        "make_picture": "prompt",
    }
    fact = picture_rules.PACKAGING_FACT
    assert fact in tools["draw_scene_picture"].description
    for name, field in fields.items():
        schema = tools[name].arguments.model_json_schema()
        assert fact in schema["properties"][field]["description"]
    for name in ("show_plan_card", "write_plan"):
        schema = tools[name].arguments.model_json_schema()
        assert fact not in str(schema)
        assert fact not in tools[name].description


def test_add_change_and_remove_gift_box_photo(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
) -> None:
    _card_shown(producer, product_page_url)
    saved = PlanCard.objects.get()
    job = Job.objects.get()
    endpoint = _route(session_id, saved.pk)
    original = len(library_of(job))
    fake_model.respond("label_photo", OWNER_LABEL, OWNER_LABEL)
    labelled_before = ModelCall.objects.filter(purpose="label_photo").count()
    seen = _messages(api, session_id)
    after = seen[-1]["seq"]
    change = max(message.get("change", 0) for message in seen)
    since = f"/api/sessions/{session_id}/messages/"

    for count in (1, 2):
        reply = api.post(endpoint, {"photo": _photo()}, format="multipart")
        assert reply.status_code == 200, reply.json()
        saved.refresh_from_db()
        photo = saved.card["gift_box"]
        entries = library_of(job)
        assert len(entries) == original + count
        assert isinstance(entries[-1].source, OwnerPhoto)
        assert entries[-1].source.original == photo["file"]
        assert entries[-1].number == photo["library"]
        assert ModelCall.objects.filter(purpose="label_photo").count() == labelled_before + count
        card = reply.json()["card"]
        assert card["gift_box"]["url"]
        assert "gift_box_ask" not in _ideas(card)[0]
        [updated] = [
            message
            for message in api.get(since, {"after": after, "changed_after": change}).json()
            if message.get("plan_card")
        ]
        assert updated["plan_card"]["gift_box"] == card["gift_box"]
        change = updated["change"]

    removed = api.delete(endpoint)
    assert removed.status_code == 200
    saved.refresh_from_db()
    assert "gift_box" not in saved.card
    assert len(library_of(job)) == original + 2
    assert removed.json()["card"]["gift_box"] is None
    assert "gift_box_ask" not in _ideas(removed.json()["card"])[0]
    [updated] = [
        message
        for message in api.get(since, {"after": after, "changed_after": change}).json()
        if message.get("plan_card")
    ]
    assert updated["plan_card"]["gift_box"] is None


def test_a_closed_card_after_labelling_does_not_take_the_photo(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
) -> None:
    _card_shown(producer, product_page_url)
    saved = PlanCard.objects.get()
    job = Job.objects.get()
    original = len(library_of(job))

    def the_owner_says_go() -> dict[str, Any]:
        fake_model.respond("produce", turn("I'll make the ad."))
        assert _answer(api, session_id, saved.pk, choices={"plan": 0}).status_code == 201
        return OWNER_LABEL

    fake_model.respond("label_photo", the_owner_says_go)
    reply = api.post(_route(session_id, saved.pk), {"photo": _photo()})
    assert reply.status_code == 409, reply.json()
    assert reply.json()["detail"] == "This card is closed."
    saved.refresh_from_db()
    assert saved.answered_at is not None
    assert "gift_box" not in saved.card
    assert len(library_of(job)) == original + 1


def test_invalid_or_inaccessible_gift_box_upload_leaves_the_card_unchanged(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _card_shown(producer, product_page_url)
    saved = PlanCard.objects.get()
    job = Job.objects.get()
    endpoint = _route(session_id, saved.pk)
    original = library_of(job)
    other = signed_in_client(account("other-gift-shop@example.test"))
    assert other.post(endpoint, {"photo": _photo()}).status_code == 404
    assert other.delete(endpoint).status_code == 404
    assert APIClient().post(endpoint, {"photo": _photo()}).status_code in (401, 403)
    assert api.post(endpoint).json()["detail"] == "Add a photo."
    invalid = SimpleUploadedFile("box.txt", b"box", content_type="text/plain")
    assert api.post(endpoint, {"photo": invalid}).json()["detail"] == "Add a photo."

    with monkeypatch.context() as limited:
        limited.setattr("chat.api.MAX_PHOTO_BYTES", 1)
        reply = api.post(endpoint, {"photo": _photo()})
    assert reply.status_code == 400 and reply.json()["detail"] == "That photo is too large."

    bad_label = {**OWNER_LABEL, "label": " "}
    fake_model.respond("label_photo", bad_label)
    unreadable = api.post(endpoint, {"photo": _photo()})
    assert unreadable.status_code == 400
    assert unreadable.json()["detail"] == "That photo couldn't be read. Try another."
    assert library_of(job) == original
    saved.refresh_from_db()
    assert "gift_box" not in saved.card

    saved.replaced_at = timezone.now()
    saved.save(update_fields=["replaced_at"])
    assert api.post(endpoint, {"photo": _photo()}).status_code == 409
    assert api.delete(endpoint).status_code == 409
