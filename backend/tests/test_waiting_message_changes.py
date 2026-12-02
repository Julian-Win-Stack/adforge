from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections, transaction
from rest_framework.test import APIClient

from adforge import file_store
from agents import note_photos, scene_agent, scene_tools, tasks
from agents.models import SystemNote, ToolCall
from chat import messages, waiting_messages
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, meanwhile, turn
from jobs.models import Job, OwnerQuestion, Scene, SceneAgentRun, SceneStep

from .conftest import (
    MUG_FRONT,
    HeldSteps,
    a_producer_last_beat,
    chat,
    given_to_the_producer,
    producer_turns,
)
from .test_note_photos import sending_notes
from .test_producer_broll import calling
from .test_producer_messages import what_the_user_said
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

READ = "The agent has already read this message. Send a new message."


@pytest.mark.parametrize("ad", [None, 2])
def test_the_producer_reads_only_the_edited_interrupt_with_its_original_photo(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None], ad: int | None
) -> None:
    url = f"/api/sessions/{session_id}/messages/"
    if ad is not None:
        session = Session.objects.get(pk=session_id)
        parent = Job.start(session)
        assert Job.start(session).number == ad and parent.number == 1

    def edit_during_the_first_turn() -> None:
        data = {
            "text": "Make it ten seconds.",
            "photos": [SimpleUploadedFile("front.png", MUG_FRONT, content_type="image/png")],
        }
        sent = api.post(url, {**data, **({"ad": ad} if ad is not None else {})}, format="multipart")
        assert sent.status_code == 201
        original = api.get(url, {"after": 1}).json()[0]
        edited = api.patch(f"{url}2/", {"text": "Make it fifteen seconds."}, format="json")
        assert edited.status_code == 200
        assert edited.json()["attachments"] == original["attachments"]
        assert edited.json().get("ad") == original.get("ad") == ad
        assert edited.json()["text"] == "Make it fifteen seconds."

    def try_to_change_the_message_the_agent_has_now_read() -> None:
        refused = api.patch(f"{url}2/", {"text": "Make it five seconds."}, format="json")
        assert refused.status_code == 409
        assert refused.json()["detail"] == READ
        refused = api.delete(f"{url}2/")
        assert refused.status_code == 409
        assert refused.json()["detail"] == READ

    fake_model.respond(
        "produce",
        meanwhile(edit_during_the_first_turn, turn()),
        meanwhile(try_to_change_the_message_the_agent_has_now_read, turn(says="Fifteen seconds.")),
    )

    say("Make an ad for my mug.")

    heard = given_to_the_producer(2)
    assert what_the_user_said(heard) == [
        "Make an ad for my mug.",
        "Make it fifteen seconds.\n\n[Attached 1 picture: owner photo 1]",
    ]
    assert ("user", "Make it fifteen seconds.") in chat(api, session_id)
    [edited] = api.get(url, {"after": 3, "changed_after": 0}).json()
    assert (edited["seq"], edited["text"]) == (2, "Make it fifteen seconds.")
    assert edited.get("ad") == ad
    if ad is not None:
        assert any(
            each["kind"] == "step_finished" and f"ad {ad}" in each["text"].lower() for each in heard
        )


def test_removing_a_waiting_message_keeps_other_media_numbers(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    url = f"/api/sessions/{session_id}/messages/"

    def send_media(text: str) -> dict[str, Any]:
        response = api.post(
            url,
            {
                "text": text,
                "photos": [SimpleUploadedFile("mug.png", MUG_FRONT, content_type="image/png")],
                "videos": [SimpleUploadedFile("mug.mp4", b"video", content_type="video/mp4")],
            },
            format="multipart",
        )
        assert response.status_code == 201
        message: dict[str, Any] = response.json()["message"]
        return message

    def send_then_remove_media() -> None:
        withdrawn = send_media("Withdraw this picture and video.")
        retained = send_media("Use these instead.")
        assert (withdrawn["seq"], retained["seq"]) == (2, 3)
        assert api.delete(f"{url}2/").status_code == 204
        poll = api.get(url, {"after": 3, "changed_after": 0})
        assert poll.json() == []
        assert poll.headers["X-Removed-Messages"] == "2"
        assert [message["seq"] for message in api.get(url).json()] == [1, 3]
        for uploaded in withdrawn["attachments"]:
            assert not file_store.exists(uploaded["url"].split("/media/", 1)[-1])

    fake_model.respond(
        "produce",
        meanwhile(send_then_remove_media, turn()),
        turn(says="I'll use these."),
    )

    say("Make an ad for my mug.")

    assert what_the_user_said(given_to_the_producer(2)) == [
        "Make an ad for my mug.",
        "Use these instead.\n\n[Attached 1 picture and 1 video: owner photo 2 and owner video 2]",
    ]
    assert [message["seq"] for message in api.get(url).json()] == [1, 3, 4]
    session = Session.objects.get(pk=session_id)
    [owner_picture] = messages.owner_photos(session).values()
    assert messages.chat_pictures(session) == {2: owner_picture}
    messages.add(
        session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.PICTURE, owner_picture.file)],
    )
    assert [
        (number, picture.message.seq) for number, picture in messages.chat_pictures(session).items()
    ] == [(2, 3), (3, 5)]


def test_withdrawing_the_only_queued_message_leaves_the_worker_nothing_to_answer(
    api: APIClient, session_id: str, say: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"/api/sessions/{session_id}/messages/"
    queued: list[str] = []
    monkeypatch.setattr(tasks.run_producer, "delay", queued.append)
    say("Make an ad for a mug.")
    assert api.delete(f"{url}1/").status_code == 204

    assert queued == [session_id]
    tasks.run_producer.run(queued[0])

    assert chat(api, session_id) == []
    assert producer_turns() == 0
    session = api.get(f"/api/sessions/{session_id}/").json()
    assert session["name"] == ""


def test_a_product_name_survives_edits_to_the_first_waiting_message(
    api: APIClient, session_id: str, say: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"/api/sessions/{session_id}/messages/"
    monkeypatch.setattr(tasks.run_producer, "delay", lambda _: None)
    say("Make an ad for a mug.")
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=session_id)
        waiting_messages.name_if_automatic(locked, "Insulated travel mug")

    assert (
        api.patch(f"{url}1/", {"text": "Make an ad for a cup."}, format="json").status_code == 200
    )
    assert api.get(url).headers["X-Session-Name"] == "Insulated%20travel%20mug"
    assert api.delete(f"{url}1/").status_code == 204
    assert api.get(url).headers["X-Session-Name"] == "Insulated%20travel%20mug"


def test_editing_or_removing_does_not_end_a_newer_pause_or_wake_the_producer(
    api: APIClient, session_id: str, say: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"/api/sessions/{session_id}/messages/"
    queued: list[str] = []
    monkeypatch.setattr(tasks.run_producer, "delay", queued.append)
    say("Make an ad for a mug.")
    assert api.post(f"/api/sessions/{session_id}/pause/").json() == {"paused": True}

    edited = api.patch(f"{url}1/", {"text": "L'été de la tasse"}, format="json")
    assert edited.status_code == 200
    assert api.get(url).headers["X-Session-Paused"] == "true"
    assert api.get(url).headers["X-Session-Name"] == "L%27%C3%A9t%C3%A9%20de%20la%20tasse"
    assert api.delete(f"{url}1/").status_code == 204
    assert api.get(url).headers["X-Session-Paused"] == "true"
    assert api.get(url).headers["X-Session-Name"] == ""
    assert queued == [session_id]


def test_an_edit_started_during_conversation_building_is_refused(
    api: APIClient, session_id: str, say: Callable[..., None], fake_model: FakeModel
) -> None:
    url = f"/api/sessions/{session_id}/messages/1/"
    attempting_edit = Event()
    edited: Future[tuple[int, str]] | None = None
    fake_model.respond("produce", turn(says="Ten seconds."))

    def edit_on_a_second_connection() -> tuple[int, str]:
        def while_taking_the_lock(execute: Callable[..., Any], sql: str, *args: Any) -> Any:
            if 'FROM "chat_session"' in sql and "FOR UPDATE" in sql:
                attempting_edit.set()
            return execute(sql, *args)

        try:
            with connection.execute_wrapper(while_taking_the_lock):
                changed = APIClient().patch(url, {"text": "Fifteen seconds."}, format="json")
                return changed.status_code, str(changed.json().get("detail", ""))
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as browser:

        def after_reading_the_old_text(execute: Callable[..., Any], sql: str, *args: Any) -> Any:
            nonlocal edited
            result = execute(sql, *args)
            # The Producer's history query joins the answered plan card.
            if edited is None and 'FROM "chat_message"' in sql and '"jobs_plancard"' in sql:
                edited = browser.submit(edit_on_a_second_connection)
                assert attempting_edit.wait(timeout=10)
            return result

        with connection.execute_wrapper(after_reading_the_old_text):
            say("Ten seconds, please.")
        assert edited is not None
        assert edited.result(timeout=10) == (409, READ)

    assert what_the_user_said(given_to_the_producer(1)) == ["Ten seconds, please."]
    assert ("user", "Ten seconds, please.") in chat(api, session_id)


def test_a_scene_picture_check_can_take_waiting_words_before_the_producer_reads_them(
    api: APIClient,
    session_id: str,
    say: Callable[..., None],
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
) -> None:
    url = f"/api/sessions/{session_id}/messages/"
    notes: list[int] = []

    def send_while_the_scene_works() -> None:
        a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=60)
        response = api.post(url, {"text": "The handle is painted green."}, format="json")
        assert response.status_code == 201
        notes.append(response.json()["message"]["seq"])

    def check_picture() -> dict[str, Any]:
        [seq] = notes
        poll = api.get(url)
        assert int(poll.headers["X-Producer-Read-Up-To"]) < seq
        assert poll.headers["X-Taken-Messages"] == str(seq)
        for refused in (
            api.patch(f"{url}{seq}/", {"text": "The handle is blue."}, format="json"),
            api.delete(f"{url}{seq}/"),
        ):
            assert (refused.status_code, refused.json()["detail"]) == (409, READ)
        return PICTURE_PASSES

    fake_model.respond(
        "scene_agent",
        meanwhile(
            send_while_the_scene_works, turn(calls=[("draw_starting_picture", PICTURE_FORM)])
        ),
        turn(calls=[("give_up", {"reason": "Only a picture was needed."})]),
    )
    fake_model.respond("check_scene_picture", check_picture)
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the mug.", "quotes": ["Go on"]}),
    )
    steps.run_next()
    assert ("user", "The handle is painted green.") in chat(api, session_id)


def test_a_waiting_note_photo_does_not_hold_the_preceding_turn_open(
    api: APIClient,
    session_id: str,
    scene_agent_ready: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tasks.run_producer, "delay", lambda *_: None)
    sent = sending_notes(api, session_id, "Use this mug photo in scene 2.", [2])
    message = sent["message"]
    session = Session.objects.get(pk=session_id)
    assert not note_photos.hold_the_turn(session)
    assert not SystemNote.objects.filter(session=session, kind=SystemNote.Kind.NOTE_PHOTO).exists()
    assert api.delete(f"/api/sessions/{session_id}/messages/{message['seq']}/").status_code == 204
    assert not note_photos.hold_the_turn(session)


def test_a_pending_paste_reserves_its_photo_number_without_exposing_the_photo(
    session_id: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    pending = messages.add(session, role=Message.Role.USER, text="A page", pasted_page=True)
    other = messages.add(session, role=Message.Role.USER, text="Use this photo.")
    for source in (pending, other):
        Attachment.objects.create(
            message=source, kind=Attachment.Kind.PICTURE, file=f"mug-{source.seq}.png", position=1
        )
    assert list(messages.owner_photos(session, through=other.seq)) == [2]
    pending.pasted_page_result = messages.PASTE_ACCEPTED
    pending.save(update_fields=["pasted_page_result"])
    assert list(messages.owner_photos(session, through=other.seq)) == [1, 2]


def test_a_busy_scene_gets_only_the_owner_words_the_producer_had_for_its_call(
    api: APIClient,
    session_id: str,
    scene_agent_ready: None,  # noqa: F811
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the mug.", "quotes": ["Go on"]}),
    )
    monkeypatch.setattr(tasks.run_producer, "delay", lambda *_: None)
    url = f"/api/sessions/{session_id}/messages/"
    sent = api.post(url, {"text": "Private draft before I finish editing."}, format="json")
    assert sent.status_code == 201
    checkpoint = ToolCall.objects.get(session_id=session_id, tool="start_scene_agent")
    assert "was passed to scene 2" in scene_tools.forward_change(
        checkpoint, Scene.objects.get(number=2), "Show the new view."
    )
    pending = SceneAgentRun.objects.latest("id")
    assert [quote["text"] for quote in pending.quotes] == ["Go on"]
    assert api.delete(f"{url}{sent.json()['message']['seq']}/").status_code == 204


def test_a_legacy_joined_answer_holds_its_companion_messages_only(
    api: APIClient,
    session_id: str,
    scene_agent_ready: None,  # noqa: F811
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the mug.", "quotes": ["Go on"]}),
    )
    step = SceneStep.objects.get(scene__number=2, kind=SceneStep.Kind.SCENE_AGENT)
    question = OwnerQuestion.objects.create(
        scene=step.scene,
        agent_fix=scene_agent.started(step),
        tool_call=step.tool_call,
        question="Can I use another photo?",
        wants=OwnerQuestion.Wants.PHOTO,
    )
    monkeypatch.setattr(tasks.run_producer, "delay", lambda *_: None)
    say("See my photo.", ("front.png", MUG_FRONT))
    say("The handle should be visible.")
    say("The handle")
    session = Session.objects.get(pk=session_id)
    photo, companion, unrelated = reversed(
        list(session.messages.filter(role=Message.Role.USER).order_by("-seq")[:3])
    )
    question.answer = {
        "words": f"{photo.text}\n{companion.text}",
        "photos": [photo.attachments.get().file],
        "videos": [],
        "taken": True,
    }
    question.save(update_fields=["answer"])

    url = f"/api/sessions/{session_id}/messages/"
    refused = api.delete(f"{url}{companion.seq}/")
    assert (refused.status_code, refused.json()["detail"]) == (409, READ)
    assert api.delete(f"{url}{unrelated.seq}/").status_code == 204
