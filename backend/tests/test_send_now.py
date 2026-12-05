"""Send now (spec #1183, ticket #1188): the shop owner makes the Producer read a waiting
message at once. It cuts the Producer's turn in flight as a Pause does, but nothing else
stops: steps being made keep running, the chat is not paused, and the Producer starts a new
turn at once that reads every waiting message, told by one line from the app what was cut.
Driven through the chat."""

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from rest_framework.test import APIClient

from agents import cut, one_agent_scenes, producer_scenes
from agents.loop import MID_WORK, SYSTEM_NOTE
from agents.models import SystemNote, ToolCall
from agents.producer import PRODUCER
from agents.send_now import SEND_NOW_ASKS, SEND_NOW_OPENS
from chat import messages
from chat.api import SEND_A_NEW_MESSAGE
from chat.models import Message, Session
from chat.waiting_messages import ALREADY_READ as READ
from gateway.fake import FakeModel, meanwhile, turn
from jobs import notices
from jobs.models import SceneStep

from .conftest import (
    MUG_FRONT,
    HeldSteps,
    chat,
    given_to_the_producer,
    producer_turns,
    recorded,
    results_of,
)
from .test_pause import pause, scene_call, step_of
from .test_producer_messages import what_the_user_said
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [pytest.mark.django_db(transaction=True)]


def write(api: APIClient, session_id: str, text: str) -> int:
    """The owner sends `text`; it is given back its number."""
    sent = api.post(f"/api/sessions/{session_id}/messages/", {"text": text}, format="json")
    assert sent.status_code == 201, sent.json()
    seq: int = sent.json()["message"]["seq"]
    return seq


def send_now(api: APIClient, session_id: str, seq: int) -> dict[str, Any]:
    """The owner uses Send now on waiting message `seq`."""
    pressed = api.post(f"/api/sessions/{session_id}/messages/{seq}/send-now/", {}, format="json")
    assert pressed.status_code == 200, pressed.json()
    answer: dict[str, Any] = pressed.json()
    return answer


def lines_before(conversation: list[dict[str, Any]], text: str) -> list[str]:
    """The app's lines given directly before the owner's message `text`, nearest last."""
    at = next(
        index
        for index, each in enumerate(conversation)
        if each["kind"] == "said" and each["by"] == "user" and each["text"] == text
    )
    lines: list[str] = []
    for each in reversed(conversation[:at]):
        if each["kind"] != "step_finished" or not each["text"].startswith(SYSTEM_NOTE):
            break
        lines.insert(0, each["text"])
    return lines


def the_send_now_line(conversation: list[dict[str, Any]], text: str) -> str:
    [line] = [each for each in lines_before(conversation, text) if SEND_NOW_OPENS in each]
    return line


def test_send_now_during_the_model_call_throws_the_turn_away_and_reads_the_message_at_once(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    def written_then_sent_now() -> None:
        send_now(api, session_id, write(api, session_id, "Make it warmer first."))

    fake_model.respond(
        "produce",
        meanwhile(
            written_then_sent_now,
            turn(says="Drawing scene 1.", calls=[scene_call(1, "Scene 1 opens the ad.")]),
        ),
        turn(says="Warmer it is."),
    )

    turns = producer_turns()
    say("Make scene 1's picture")

    # The cut turn's reply isn't shown and its call never runs; a new turn reads the message.
    assert ("agent", "Drawing scene 1.") not in chat(api, session_id)
    assert results_of("draw_scene_picture") == []
    assert not SceneStep.objects.exists()
    assert chat(api, session_id)[-1] == ("agent", "Warmer it is.")
    assert producer_turns() == turns + 2
    given = given_to_the_producer(producer_turns())
    assert what_the_user_said(given)[-2:] == ["Make scene 1's picture", "Make it warmer first."]
    line = the_send_now_line(given, "Make it warmer first.")
    assert line.startswith(f"{SYSTEM_NOTE} {SEND_NOW_OPENS}")
    assert line.endswith(SEND_NOW_ASKS)
    # Its line says it all: no second line that it came mid-work.
    assert f"{SYSTEM_NOTE} {MID_WORK}" not in lines_before(given, "Make it warmer first.")
    # Nothing paused: no pause, no paused line, no pause note.
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is False
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.PAUSED).exists()
    assert not [text for role, text in chat(api, session_id) if text.startswith("Paused")]
    assert recorded(api, session_id, kind="turn_cut")


def test_send_now_starts_the_next_model_call_without_waiting_for_the_old_one(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
) -> None:
    asked = threading.Event()
    released = threading.Event()
    seen_while_out: list[bool] = []

    def never_answers() -> Any:
        asked.set()
        released.wait(30)
        return turn(says="Too late.", calls=[("create_music", {"mood": "calm", "why": "x"})])

    def answers_at_once() -> Any:
        # The old call has not returned when this one starts.
        seen_while_out.append(not released.is_set())
        released.set()
        return turn(says="Shorter it is.")

    fake_model.respond("produce", never_answers, answers_at_once)

    def sending() -> None:
        try:
            write(api, session_id, "Make my ad")
        finally:
            connection.close()

    owner = threading.Thread(target=sending)
    owner.start()
    try:
        assert asked.wait(30)
        send_now(api, session_id, write(api, session_id, "Keep it short."))
        owner.join(timeout=30)
        assert not owner.is_alive()
    finally:
        released.set()
        owner.join(timeout=30)

    assert seen_while_out == [True]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and ("agent", "Too late.") not in chat(api, session_id):
        time.sleep(0.1)
    assert ("agent", "Too late.") not in chat(api, session_id)
    assert chat(api, session_id)[-1] == ("agent", "Shorter it is.")
    assert not ToolCall.objects.filter(tool="create_music").exists()
    # The turn that read the message is the one that answered at once.
    [conversation] = [
        given
        for given in map(given_to_the_producer, range(1, producer_turns() + 1))
        if "Keep it short." in what_the_user_said(given)
    ]
    assert SEND_NOW_OPENS in the_send_now_line(conversation, "Keep it short.")


def test_send_now_while_a_turns_calls_run_lets_the_running_one_finish_and_answers_the_rest_not_run(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_ad = next(tool for tool in PRODUCER.tools if tool.name == "read_ad")
    reading = read_ad.run

    def sent_now_while_reading(self: Any, call: ToolCall) -> Any:
        send_now(api, session_id, write(api, session_id, "Use a calmer song."))
        return reading(self, call)

    monkeypatch.setattr(read_ad, "run", sent_now_while_reading)
    why = "Scene 1 opens the ad."
    fake_model.respond(
        "produce",
        turn(
            says="Reading the ad, then drawing.",
            calls=[
                ("read_ad", {"scene": None, "why": why}),
                scene_call(1, why),
                ("create_music", {"mood": "upbeat", "why": why}),
            ],
        ),
        turn(says="A calmer song, then."),
    )

    say("Read the ad and make scene 1")

    # The reply was saved before Send now, so it stays; the running call finished; the rest
    # are answered as not run and start nothing.
    assert ("agent", "Reading the ad, then drawing.") in chat(api, session_id)
    assert not results_of("read_ad")[0].startswith(("Refused", "Not run"))
    [not_drawn] = results_of("draw_scene_picture")
    [no_music] = results_of("create_music")
    assert not_drawn == no_music == cut.SEND_NOW_NOT_RUN
    assert not SceneStep.objects.exists()
    # The next turn reads the message, told which calls weren't run.
    assert chat(api, session_id)[-1] == ("agent", "A calmer song, then.")
    line = the_send_now_line(given_to_the_producer(producer_turns()), "Use a calmer song.")
    assert "draw_scene_picture for scene 1; create_music" in line
    assert "read_ad" not in line


def test_steps_being_made_keep_running_and_report_as_usual_after_send_now(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "produce",
        turn(calls=[scene_call(1, "Scene 1 opens the ad.")]),
        turn(says="Scene 1's picture is on its way."),
    )
    say("Make scene 1's picture")
    assert step_of(1).status == "running"

    def written_then_sent_now() -> None:
        send_now(api, session_id, write(api, session_id, "Also make the music."))

    fake_model.respond(
        "produce",
        meanwhile(written_then_sent_now, turn(says="Looking at the plan.")),
        turn(says="Music next."),
    )
    say("How is it going?")

    # Scene 1's step still runs and was named to the Producer as still being made.
    assert step_of(1).status == "running"
    line = the_send_now_line(given_to_the_producer(producer_turns()), "Also make the music.")
    assert "scene 1's starting picture" in line
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is False

    # It finishes, posts and wakes the Producer as usual.
    fake_model.respond("produce", turn(says="Scene 1 is drawn."))
    turns = producer_turns()
    steps.run_held()
    assert step_of(1).status == "finished"
    assert producer_turns() == turns + 1
    assert chat(api, session_id)[-1] == ("agent", "Scene 1 is drawn.")


def test_send_now_on_the_second_of_two_waiting_messages_reads_both_in_the_order_typed(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    def two_written_then_the_second_sent_now() -> None:
        write(api, session_id, "Make it warmer.")
        send_now(api, session_id, write(api, session_id, "And shorter."))

    fake_model.respond(
        "produce",
        meanwhile(two_written_then_the_second_sent_now, turn(says="On it.")),
        turn(says="Warmer and shorter."),
    )
    say("Make my ad")

    given = given_to_the_producer(producer_turns())
    assert what_the_user_said(given)[-3:] == ["Make my ad", "Make it warmer.", "And shorter."]
    assert SEND_NOW_OPENS in the_send_now_line(given, "And shorter.")
    assert chat(api, session_id)[-1] == ("agent", "Warmer and shorter.")


def test_send_now_with_no_turn_in_flight_is_a_plain_send(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
) -> None:
    fake_model.respond("produce", turn(says="Sure."))
    stamp = Session.objects.get(pk=session_id).cut_stamp
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {"text": "Make it warmer.", "send_now": True},
        format="json",
    )
    assert sent.status_code == 201, sent.json()

    assert chat(api, session_id)[-1] == ("agent", "Sure.")
    assert Session.objects.get(pk=session_id).cut_stamp == stamp
    given = given_to_the_producer(producer_turns())
    assert not [line for line in lines_before(given, "Make it warmer.") if SEND_NOW_OPENS in line]
    assert not recorded(api, session_id, kind="turn_cut")


def test_the_composers_send_now_during_a_turn_cuts_it(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    def sent_now_from_the_composer() -> None:
        sent = api.post(
            f"/api/sessions/{session_id}/messages/",
            {"text": "Stop and use red.", "send_now": True},
            format="json",
        )
        assert sent.status_code == 201, sent.json()

    fake_model.respond(
        "produce",
        meanwhile(sent_now_from_the_composer, turn(says="Using blue.")),
        turn(says="Red it is."),
    )
    say("Make my ad")

    assert ("agent", "Using blue.") not in chat(api, session_id)
    assert chat(api, session_id)[-1] == ("agent", "Red it is.")
    given = given_to_the_producer(producer_turns())
    assert SEND_NOW_OPENS in the_send_now_line(given, "Stop and use red.")


def test_send_now_on_a_message_waiting_through_a_pause_lets_the_producer_read_it(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    waiting: list[int] = []

    def written_then_paused() -> None:
        waiting.append(write(api, session_id, "Make it warmer."))
        pause(api, session_id)

    fake_model.respond("produce", meanwhile(written_then_paused, turn(says="On it.")))
    say("Make my ad")
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is True
    turns = producer_turns()

    fake_model.respond("produce", turn(says="Warmer, then."))
    send_now(api, session_id, waiting[0])

    assert producer_turns() == turns + 1
    assert chat(api, session_id)[-1] == ("agent", "Warmer, then.")
    assert what_the_user_said(given_to_the_producer(producer_turns()))[-1] == "Make it warmer."
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is False


def test_a_message_sent_now_can_no_longer_be_edited_or_removed_and_shows_it_is_sending(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    url = f"/api/sessions/{session_id}/messages/"
    tried: dict[str, Any] = {}

    def sent_now_then_changed() -> None:
        seq = write(api, session_id, "Make it warmer.")
        tried["before"] = api.get(url, {"after": seq - 1}).json()[0]["sending_now"]
        tried["shown"] = send_now(api, session_id, seq)["sending_now"]
        tried["edit"] = api.patch(f"{url}{seq}/", {"text": "Colder."}, format="json")
        tried["remove"] = api.delete(f"{url}{seq}/")

    fake_model.respond(
        "produce", meanwhile(sent_now_then_changed, turn(says="On it.")), turn(says="Warmer.")
    )
    say("Make my ad")

    assert tried["before"] is False
    assert tried["shown"] is True
    for refused in (tried["edit"], tried["remove"]):
        assert refused.status_code == 409
        assert refused.json()["detail"] == READ
    assert Message.objects.filter(text="Make it warmer.", role=Message.Role.USER).exists()


def test_send_now_on_a_message_already_read_is_refused(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond("produce", turn(says="Sure."))
    say("Make it warmer.")
    seq = Message.objects.get(text="Make it warmer.").seq

    pressed = api.post(f"/api/sessions/{session_id}/messages/{seq}/send-now/", {}, format="json")

    assert pressed.status_code == 409
    assert pressed.json()["detail"] == READ


def test_a_scene_tool_of_a_turn_cut_by_send_now_starts_no_step(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool was let run, and the owner uses Send now while it starts its step."""
    starting = producer_scenes._start_step

    def sent_now_meanwhile(*args: Any, **kwargs: Any) -> SceneStep:
        send_now(api, session_id, write(api, session_id, "Wait, not that one."))
        return starting(*args, **kwargs)

    monkeypatch.setattr(producer_scenes, "_start_step", sent_now_meanwhile)
    monkeypatch.setattr(one_agent_scenes, "_start_step", sent_now_meanwhile)
    fake_model.respond(
        "produce", turn(calls=[scene_call(1, "Scene 1 opens the ad.")]), turn(says="Waiting.")
    )

    say("Make scene 1")

    assert results_of("draw_scene_picture") == [f"Refused: {cut.SEND_NOW_NOT_RUN}"]
    assert not SceneStep.objects.exists()
    assert chat(api, session_id)[-1] == ("agent", "Waiting.")


def test_a_pasted_page_sent_with_send_now_is_a_plain_paste(
    api: APIClient, fake_model: FakeModel, checked: None, session_id: str
) -> None:
    session = Session.objects.get(pk=session_id)
    asked = messages.add(session, role=Message.Role.NOTICE, text="Paste the page, please.")
    Message.objects.filter(pk=asked.pk).update(wants_pasted_page=True)
    stamp = session.cut_stamp
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {
            "text": "A product page. " * 20,
            "pasted_page": True,
            "send_now": True,
            "photos": [SimpleUploadedFile("front.png", MUG_FRONT, content_type="image/png")],
        },
        format="multipart",
    )

    assert sent.status_code == 201, sent.json()
    assert sent.json()["message"]["sending_now"] is False
    assert Session.objects.get(pk=session_id).cut_stamp == stamp


def test_send_now_after_a_safety_block_asks_for_a_new_message(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    waiting: list[int] = []

    def written_then_paused() -> None:
        waiting.append(write(api, session_id, "Make it warmer."))
        pause(api, session_id)

    fake_model.respond("produce", meanwhile(written_then_paused, turn(says="On it.")))
    say("Make my ad")
    session = Session.objects.get(pk=session_id)
    notices.record(
        session,
        notices.AD_BLOCKED_BY_FILTER,
        "The safety filter blocked it.",
        Message.Level.PROBLEM,
    )

    pressed = api.post(
        f"/api/sessions/{session_id}/messages/{waiting[0]}/send-now/", {}, format="json"
    )

    assert pressed.status_code == 409
    assert pressed.json()["detail"] == SEND_A_NEW_MESSAGE
    # Still waiting, and still the owner's to change.
    assert Message.objects.get(seq=waiting[0], session=session).sent_now_at is None
