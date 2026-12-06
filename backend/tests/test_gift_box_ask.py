from copy import deepcopy
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient

from agents.plan_card import gift_box_direction
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs.library import OwnerPhoto, library_of
from jobs.models import Job, PlanCard
from jobs.notices import GIFT_BOX_PHOTO_MISSING

from .conftest import (
    ScriptedProducer,
    given_to_the_producer,
    picture,
    producer_turns,
    recorded,
    results_of,
    signed_in_client,
)
from .test_accounts import account
from .test_library_build import OWNER_LABEL
from .test_plan_card import CARD, _answer, _card_shown, _messages, _the_card

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def _gift_card(number: int | None = None) -> dict[str, Any]:
    card = deepcopy(CARD)
    card["own_gift_box_photo"] = number
    for index, idea in enumerate(card["ideas"]):
        idea["shows_gift_box"] = index == 0
    return card


def _ideas(card: dict[str, Any]) -> list[dict[str, Any]]:
    return next(q["choices"] for q in card["questions"] if q["key"] == "plan")


def _route(session_id: str, card_id: int) -> str:
    return f"/api/sessions/{session_id}/plan-cards/{card_id}/gift-box/"


def _photo() -> SimpleUploadedFile:
    return SimpleUploadedFile(
        "gift-box.png", picture(720, 720, (131, 78, 45)), content_type="image/png"
    )


@pytest.mark.parametrize("number", [None, 1, 999])
def test_gift_box_ask_appears_only_when_a_gift_idea_needs_a_photo(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    number: int | None,
) -> None:
    _card_shown(producer, product_page_url, card=_gift_card(number))

    saved = PlanCard.objects.get().card
    shown = _the_card(api, session_id)
    assert saved["own_gift_box_photo"] == (1 if number == 1 else None)
    assert [idea["shows_gift_box"] for idea in _ideas(saved)] == [True, False, False]
    assert [idea.get("gift_box_ask") for idea in _ideas(shown)] == [
        None if number == 1 else True,
        None,
        None,
    ]
    assert all("shows_gift_box" not in idea for idea in _ideas(shown))
    assert shown["gift_box"] is None
    if number == 999:
        [answer] = results_of("show_plan_card")
        assert answer.startswith("Code changed:")
        assert "library photo 999 does not exist" in answer
        assert recorded(api, session_id, kind=GIFT_BOX_PHOTO_MISSING.name)


def test_the_ideas_card_requires_the_gift_box_choice(
    producer: ScriptedProducer, product_page_url: str
) -> None:
    card = _gift_card()
    card["ideas"][0].pop("shows_gift_box")
    _card_shown(producer, product_page_url, turn(), card=card)
    [answer] = results_of("show_plan_card")
    assert answer.startswith("Refused:") and "shows_gift_box" in answer
    assert not PlanCard.objects.exists()


def test_add_change_and_remove_gift_box_photo(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
) -> None:
    _card_shown(producer, product_page_url, card=_gift_card())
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
        assert _ideas(card)[0]["gift_box_ask"] is True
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
    assert _ideas(removed.json()["card"])[0]["gift_box_ask"] is True
    [updated] = [
        message
        for message in api.get(since, {"after": after, "changed_after": change}).json()
        if message.get("plan_card")
    ]
    assert updated["plan_card"]["gift_box"] is None


@pytest.mark.parametrize("with_photo", [True, False])
def test_the_go_does_not_wait_for_a_photo_and_names_it_for_a_gift_idea(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    with_photo: bool,
) -> None:
    _card_shown(producer, product_page_url, card=_gift_card())
    saved = PlanCard.objects.get()
    if with_photo:
        fake_model.respond("label_photo", OWNER_LABEL)
        assert api.post(_route(session_id, saved.pk), {"photo": _photo()}).status_code == 200
        saved.refresh_from_db()
    turns = producer_turns()
    fake_model.respond("produce", turn("I'll make the ad."))
    assert _answer(api, session_id, saved.pk, choices={"plan": 0}).status_code == 201
    assert producer_turns() == turns + 1
    saved.refresh_from_db()
    direction = str(given_to_the_producer(turns + 1))
    if with_photo:
        assert gift_box_direction(saved.card["gift_box"]["library"]) in direction
    else:
        assert "draw the gift box from that photo" not in direction
    assert _the_card(api, session_id)["state"] == "answered"
    assert (
        api.post(_route(session_id, saved.pk), {"photo": _photo()}).json()["detail"]
        == "This card is closed."
    )
    assert api.delete(_route(session_id, saved.pk)).status_code == 409


def test_the_go_describes_the_existing_box_only_for_chosen_gift_ideas(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
) -> None:
    card = _gift_card(1)
    card["ideas"][2]["shows_gift_box"] = True
    _card_shown(producer, product_page_url, card=card)
    saved = PlanCard.objects.get()
    turns = producer_turns()
    fake_model.respond("produce", turn("I'll make all three."))
    assert _answer(api, session_id, saved.pk, ideas=[0, 1, 2]).status_code == 201
    prompt = "The shop owner gave their go for these ads"
    direction = next(
        message["text"].split(prompt, maxsplit=1)[1]
        for message in given_to_the_producer(turns + 1)
        if prompt in message.get("text", "")
    )
    _assert_gift_directions(direction)


def _assert_gift_directions(text: str) -> None:
    by_ad = [line for line in text.splitlines() if line.startswith("Ad ")]
    assert len(by_ad) == 3
    assert gift_box_direction(1) in by_ad[0] and gift_box_direction(1) in by_ad[2]
    assert gift_box_direction(1) not in by_ad[1]
    for line, idea in zip(by_ad, CARD["ideas"], strict=True):
        assert f"What is special about this item: {CARD['special']}" in line
        assert f"The shot that shows it: {idea['special_shot']}" in line
        assert f"(product: {idea['shots'][0]['product_where']})" in line


def test_typed_go_keeps_the_gift_box_direction_on_each_selected_gift(
    producer: ScriptedProducer, product_page_url: str
) -> None:
    card = _gift_card(1)
    card["ideas"][2]["shows_gift_box"] = True
    _card_shown(producer, product_page_url, card=card)
    producer.told(
        "Make all three ads.",
        (
            "take_owners_idea",
            {"idea": None, "idea_number": None, "idea_numbers": [1, 2, 3], "option_named": ""},
        ),
        "Planning the ads now.",
    )
    [taken] = results_of("take_owners_idea")
    _assert_gift_directions(taken)


def test_a_closed_card_after_labelling_does_not_take_the_photo(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
) -> None:
    _card_shown(producer, product_page_url, card=_gift_card())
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
    _card_shown(producer, product_page_url, card=_gift_card())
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
