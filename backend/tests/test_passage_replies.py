"""Passage replies through the same API and Producer turns the browser uses."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from agents.owner_quotes import QuoteNotFound, check_session_quotes
from chat.api import MAX_TEXT_CHARACTERS
from chat.models import Message, Passage, Session
from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import Said

from .conftest import MUG_FRONT, ScriptedProducer
from .test_plan_card import CARD, IDEAS, POINTS_OPENING, _card_shown

pytestmark = pytest.mark.django_db(transaction=True)

PASSAGE_COMMENT = "Show the box too."
PASSAGE: dict[str, Any] = {"message": 2, "text": "End on the cup.", "comment": PASSAGE_COMMENT}


def _reply_in_last_turn(fake_model: FakeModel, comment: str) -> str:
    return next(
        item.text
        for item in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(item, Said) and item.by == "user" and comment in item.text
    )


def test_a_reply_carries_passages_context_and_the_owners_own_words(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond(
        "produce", turn(says="Here's my plan.\n\nStart with a question. End on the cup.")
    )
    say("Help me make an ad.")
    fake_model.respond("produce", turn(says="I'll change both."))
    url = f"/api/sessions/{session_id}/messages/"
    passages = [
        {"message": 2, "text": "Start with a question.", "comment": "Make it a statement."},
        PASSAGE,
    ]

    sent = api.post(url, {"passages": passages, "text": "Keep it short."}, format="json")

    assert sent.status_code == 201, sent.json()
    reply = sent.json()["message"]
    assert reply["passages"] == [{**each, "on_card": False} for each in passages]
    assert reply["text"] == "Make it a statement.\n\nShow the box too.\n\nKeep it short."
    assert reply["text_after_passages"] == "Keep it short."
    assert api.get(url, {"after": 2}).json()[0] == reply
    assert api.get(f"/api/sessions/{session_id}/").json()["messages"][2] == reply

    heard = _reply_in_last_turn(fake_model, "Keep it short.")
    blocks = heard.split("\n\n")
    for block, passage in zip(blocks[1:-1], passages, strict=True):
        assert "#2" in block
        assert "Here's my plan." in block
        assert block.index(passage["text"]) < block.index(passage["comment"])
    assert blocks[-1] == "Keep it short."
    session = Session.objects.get(pk=session_id)
    assert check_session_quotes(session, ["Show the box too."])[0].message.seq == reply["seq"]
    with pytest.raises(QuoteNotFound):
        check_session_quotes(session, ["End on the cup."])

    copied = api.post(f"/api/sessions/{session_id}/copy/")
    assert copied.status_code == 201, copied.json()
    copied_id = copied.json()["id"]
    assert api.get(f"/api/sessions/{copied_id}/").json()["messages"][2] == reply

    # Removing the original source directly leaves its passage available. The copy has its
    # own source message and still describes its opening.
    session.messages.get(seq=PASSAGE["message"]).delete()
    fake_model.respond("produce", turn(), turn())
    say("Can you show me the idea again?")
    without_source = _reply_in_last_turn(fake_model, PASSAGE_COMMENT)
    assert "#2" in without_source
    assert PASSAGE["text"] in without_source
    assert "Here's my plan." not in without_source
    sent_to_copy = api.post(
        f"/api/sessions/{copied_id}/messages/", {"text": "Show it again."}, format="json"
    )
    assert sent_to_copy.status_code == 201
    assert "Here's my plan." in _reply_in_last_turn(fake_model, PASSAGE_COMMENT)


def test_a_passage_from_an_ideas_card_can_be_sent_with_a_photo_and_no_text(
    api: APIClient,
    producer: ScriptedProducer,
    session_id: str,
    product_page_url: str,
) -> None:
    difference = "A straight cut replaces the split screen."
    _card_shown(
        producer,
        product_page_url,
        card={**CARD, "ideas": [{**IDEAS[0], "different_from_video": difference}, *IDEAS[1:]]},
    )
    url = f"/api/sessions/{session_id}/messages/"
    card_message = next(message for message in api.get(url).json() if message["plan_card"])
    passage = {
        "message": card_message["seq"],
        "text": "Opens on Hot   all morning.",
        "comment": "Start later in the morning.",
    }
    kind_passage = {**passage, "text": "Product in use", "comment": "Keep this format."}
    difference_passage = {**passage, "text": difference, "comment": "Use that straight cut."}
    selections = [passage, kind_passage, difference_passage]
    producer.fake_model.respond("produce", turn(says="I'll move the opening."))

    sent = api.post(
        url,
        {
            "passages": json.dumps(selections),
            "photos": [SimpleUploadedFile("cup.png", MUG_FRONT, content_type="image/png")],
        },
        format="multipart",
    )

    assert sent.status_code == 201, sent.json()
    message = sent.json()["message"]
    assert message["text"] == "\n\n".join(each["comment"] for each in selections)
    assert message["text_after_passages"] == ""
    assert message["passages"] == [{**each, "on_card": True} for each in selections]
    assert message["attachments"][0]["kind"] == "picture"
    heard = _reply_in_last_turn(producer.fake_model, "Start later in the morning.")
    blocks = heard.split("\n\n")
    for block, selected in zip(blocks[1:-1], selections, strict=True):
        assert f"#{card_message['seq']}" in block
        assert block.index(selected["text"]) < block.index(selected["comment"])
    assert "owner photo 1" in blocks[-1]

    # Even adjoining lines on the card are distinct texts to select.
    joined = {**passage, "text": "What makes Hot all morning different. Opens on Hot all morning."}
    refused = api.post(url, {"passages": [joined]}, format="json")
    assert refused.status_code == 400
    assert "isn't in message" in refused.json()["passages"][0]
    label = {**passage, "text": "Different from your video"}
    refused = api.post(url, {"passages": [label]}, format="json")
    assert refused.status_code == 400


def test_words_from_one_point_of_a_card_opening_are_accepted_as_card_words(
    api: APIClient, producer: ScriptedProducer, session_id: str, product_page_url: str
) -> None:
    _card_shown(producer, product_page_url, card={**CARD, "opening": POINTS_OPENING})
    url = f"/api/sessions/{session_id}/messages/"
    card_message = next(message for message in api.get(url).json() if message["plan_card"])
    selections = [
        {
            "message": card_message["seq"],
            "text": "**Which colour:** Green",
            "comment": "Use blue instead.",
        },
        {
            "message": card_message["seq"],
            "text": "a last shot can line them up.",
            "comment": "Line them up at the start.",
        },
    ]
    producer.fake_model.respond("produce", turn(says="I'll use blue."))

    sent = api.post(url, {"passages": selections}, format="json")

    assert sent.status_code == 201, sent.json()
    assert sent.json()["message"]["passages"] == [{**each, "on_card": True} for each in selections]
    heard = _reply_in_last_turn(producer.fake_model, "Use blue instead.")
    assert "**Which colour:** Green" in heard


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        ({"passages": [{**PASSAGE, "message": 1}]}, "isn't an agent message in this chat"),
        ({"passages": [{**PASSAGE, "message": 3}]}, "isn't an agent message in this chat"),
        ({"passages": [{**PASSAGE, "text": "Invented words."}]}, "isn't in message"),
        ({"passages": [{**PASSAGE, "comment": "   "}]}, "Add a note to a reply"),
        (
            {"passages": [{**PASSAGE, "comment": ""}, {**PASSAGE, "comment": " "}], "text": "  "},
            "Add a note to a reply",
        ),
        ({"passages": [{**PASSAGE, "comment": "Invalid\x00text."}]}, "Null characters"),
        ({"passages": [PASSAGE] * 11}, "up to 10 passages"),
        ({"passages": [{**PASSAGE, "text": "a" * 2001}]}, "2,000 characters"),
        ({"passages": [PASSAGE], "pasted_page": True}, "from the chat box"),
    ],
)
def test_a_bad_passage_is_refused_with_a_plain_reason(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    say: Callable[..., None],
    data: dict[str, Any],
    reason: str,
) -> None:
    fake_model.respond("produce", turn(says="End on the cup."))
    say("Help with an ad.")
    session = Session.objects.get(pk=session_id)
    Message.objects.create(session=session, seq=3, role=Message.Role.NOTICE, text=PASSAGE["text"])
    url = f"/api/sessions/{session_id}/messages/"

    refused = api.post(url, data, format="json")

    assert refused.status_code == 400, refused.json()
    assert reason in refused.json()["passages"][0]
    assert [message["seq"] for message in api.get(url).json()] == [1, 2, 3]


def test_the_message_limit_counts_comments_and_the_chat_box_together(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="End on the cup."))
    say("Help with an ad.")
    url = f"/api/sessions/{session_id}/messages/"
    text = "a" * (MAX_TEXT_CHARACTERS - len(PASSAGE_COMMENT) - 2)
    send = {"passages": [PASSAGE], "text": text}

    refused = api.post(url, {**send, "text": text + "b"}, format="json")
    assert refused.status_code == 400
    assert "10,000 characters" in refused.json()["text"][0]
    fake_model.respond("produce", turn())
    accepted = api.post(url, send, format="json")
    assert accepted.status_code == 201, accepted.json()
    assert len(accepted.json()["message"]["text"]) == MAX_TEXT_CHARACTERS


@pytest.mark.usefixtures("messages_wait")
def test_a_waiting_passage_reply_can_be_removed_and_cannot_be_edited(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="End on the cup."))
    say("Help with an ad.")
    url = f"/api/sessions/{session_id}/messages/"

    def reply_during_work() -> None:
        sent = api.post(url, {"passages": [PASSAGE]}, format="json")
        assert sent.status_code == 201, sent.json()
        seq = sent.json()["message"]["seq"]
        refused = api.patch(f"{url}{seq}/", {"text": "Change it."}, format="json")
        assert refused.status_code == 409
        assert refused.json()["detail"] == (
            "A reply to selected text can't be edited. Remove it and send it again."
        )
        assert api.delete(f"{url}{seq}/").status_code == 204
        assert api.get(url, {"after": seq, "changed_after": 0}).headers[
            "X-Removed-Messages"
        ] == str(seq)
        assert not Passage.objects.filter(message__session_id=session_id).exists()
        kept = api.post(url, {"passages": [{**PASSAGE, "comment": "Use the mug."}]}, format="json")
        assert kept.status_code == 201

    fake_model.respond(
        "produce", meanwhile(reply_during_work, turn()), turn(says="I'll keep the mug.")
    )
    say("Keep going.")

    heard = _reply_in_last_turn(fake_model, "Use the mug.")
    assert PASSAGE_COMMENT not in heard
    assert PASSAGE["text"] in heard


def test_a_reply_without_a_note_goes_with_other_words_and_is_read_as_the_quote_alone(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="Open on the handle.\n\nThen pour the coffee."))
    say("Help with an ad.")
    url = f"/api/sessions/{session_id}/messages/"
    quiet = {"message": 2, "text": "Open on the handle.", "comment": ""}
    noted = {"message": 2, "text": "Then pour", "comment": "Pour slowly."}
    fake_model.respond("produce", turn(), turn())

    with_note = api.post(url, {"passages": [quiet, noted]}, format="json")
    with_words = api.post(url, {"passages": [quiet], "text": "Keep this."}, format="json")

    assert with_note.status_code == 201, with_note.json()
    assert with_note.json()["message"]["text"] == "Pour slowly."
    assert with_note.json()["message"]["passages"][0]["comment"] == ""
    assert with_words.status_code == 201, with_words.json()
    assert with_words.json()["message"]["text_after_passages"] == "Keep this."
    heard = _reply_in_last_turn(fake_model, "Keep this.")
    assert 'Your words: "Open on the handle."' in heard
    assert "Their comment" not in heard


def test_words_across_two_paragraphs_or_two_table_cells_are_accepted(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    stored = "\n\n".join(
        [
            "Open on the *handle*.",
            "Then pour.",
            "| Ad | Opens on |\n| --- | --- |\n| The pour | Steam *rising* |",
        ]
    )
    fake_model.respond("produce", turn(says=stored))
    say("Help with an ad.")
    fake_model.respond("produce", turn())
    selections = [
        {"message": 2, "text": "the *handle*.\n\nThen", "comment": "Yes."},
        {"message": 2, "text": "pour | Steam *rising", "comment": "Slower."},
    ]

    sent = api.post(
        f"/api/sessions/{session_id}/messages/", {"passages": selections}, format="json"
    )

    assert sent.status_code == 201, sent.json()
    assert [each["text"] for each in sent.json()["message"]["passages"]] == [
        each["text"] for each in selections
    ]
