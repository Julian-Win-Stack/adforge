"""The producer's context (spec #247 point 15; ticket #253), driven through the chat: the
producer's conversation holds everything in full until its last turn's input tokens, as the
model reported them, pass the fold point, half the model's window. The first pass hides old
pictures. Once only protected pictures remain, the oldest tool calls fold to one line each.
Both decisions stay on the rows, which keep the original text and pictures. A snapshot
of the ad as it stands is always given last. The producer and every other model are faked at
the gateway; the fake producer reports a turn's input tokens by the size of what it was
given, as a model does."""

import dataclasses
import json
from collections.abc import Callable, Iterator
from decimal import Decimal

import pytest
from django.db.models.signals import post_save
from django.utils import timezone
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents import playbooks
from agents.fold import as_folded, fold_if_past, fold_line, fold_point
from agents.models import SystemNote, ToolCall
from agents.tasks import restart_dead_producers
from chat import messages
from chat.models import Attachment, Message, Session
from gateway import catalog
from gateway.fake import DEFAULT_WHY, FakeModel, turn
from gateway.models import ModelCall
from gateway.types import ToolUse, TurnReply, TurnRequest
from jobs.end_card_example import EXAMPLE_HEADING
from jobs.library import keep_sent_list
from jobs.models import Job, PlanCard, ProducedItem, Scene
from jobs.plan_form import EARLIER_PRESENTER

from .conftest import (
    KEEP_PAGE_TEXT,
    LABELLED,
    NO_FACE,
    READABLE,
    ScriptedProducer,
    a_producer_last_beat,
    chat,
    checked_plan,
    given_to_the_producer,
    openai_answer,
    openai_turn,
    producer_turns,
    results_of,
    sent_list_in_the_store,
    shop_owner,
)
from .test_free_scene_plan import free_plan, free_scene
from .test_one_agent_scene_pictures import draw
from .test_plan_card import CARD, IDEAS, _answer, _card_shown, _the_card
from .test_producer_clip import clipped, pictured, ready, spoken  # noqa: F401 (fixtures)
from .test_producer_restarts import WorkerStopped, the_worker_stops
from .test_write_plan import free_plan_from, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def size_of(request: TurnRequest) -> int:
    """About how many tokens a turn's handoff is, as a model would count it."""
    return len(json.dumps(request.handoff.model_dump(mode="json"))) // 4


@pytest.fixture
def sized(fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake producer reports each turn's input tokens by the size of what it was given."""
    taken = fake_model.take_turn

    def take_turn(request: TurnRequest) -> TurnReply:
        return dataclasses.replace(taken(request), input_tokens=size_of(request))

    monkeypatch.setattr(fake_model, "take_turn", take_turn)


def last_turn_tokens() -> int:
    tokens = ModelCall.objects.filter(purpose="produce").order_by("id").last()
    assert tokens is not None and tokens.input_tokens is not None
    return tokens.input_tokens


def fold_past(settings: Settings, tokens: int) -> None:
    """Set the fold point to `tokens` of the producer model's window."""
    settings.FOLD_PAST_SHARE_OF_WINDOW = tokens / catalog.max_input_tokens(catalog.PRODUCER_MODEL)


def call(tool: str) -> ToolCall:
    return ToolCall.objects.get(tool=tool)


def test_past_the_fold_point_old_picture_answers_lose_pictures_before_any_call_folds(
    fake_model: FakeModel,
    page_read: str,
    sized: None,
    settings: Settings,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        turn(
            calls=[("see", {"what": "library_item", "scene": None, "number": 1}), ("see_page", {})]
        ),
        turn(calls=[("see", {"what": "library_item", "scene": None, "number": 2})]),
        turn(says="I can see the photos."),
    )
    say("Compare the product photos.")
    before = {
        answer["call_id"]: answer
        for answer in given_to_the_producer(producer_turns())
        if answer.get("kind") == "tool_use"
    }
    page, old_look, library, newest_look = before.values()
    assert "pictures" not in page
    assert old_look["pictures"] and library["pictures"] and newest_look["pictures"]

    fold_past(settings, 1)
    fake_model.respond("produce", turn(says="I still have the product in view."))
    say("What did you see?")
    fold_past(settings, catalog.max_input_tokens(catalog.PRODUCER_MODEL))

    rebuilt = []
    for question in ("And what else?", "How does it look?"):
        fake_model.respond("produce", turn(says="The pictures make the shape clear."))
        say(question)
        rebuilt.append(
            {
                answer["call_id"]: answer
                for answer in given_to_the_producer(producer_turns())
                if answer.get("kind") == "tool_use"
            }
        )

    after, again = rebuilt
    assert after == again
    assert after[page["call_id"]] == page
    old_look_id = old_look["call_id"]
    hidden_look = after[old_look_id]
    assert hidden_look["result"].startswith(old_look["result"])
    assert old_look_id in hidden_look["result"]
    assert "pictures" not in hidden_look
    assert after[library["call_id"]] == library
    assert after[newest_look["call_id"]] == newest_look
    assert not ToolCall.objects.exclude(fold_line="").exists()

    # The page stays whole during scene work even after the older look loses its pictures.
    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", free_plan_from(checked_plan()))]),
        turn(says="I have both photos in mind."),
    )
    say("Plan the ad.")
    assert call("write_plan").answer == "made"
    fold_past(settings, 1)
    fake_model.respond("produce", turn(says="The plan is ready."))
    say("Can you keep going?")
    assert not call("read_page").fold_line

    fold_past(settings, catalog.max_input_tokens(catalog.PRODUCER_MODEL))
    fake_model.respond(
        "produce",
        turn(calls=[("read_earlier_call", {"call_id": old_look_id})]),
        turn(says="I can see that original picture again."),
    )
    say("Look again at the first photo.")
    (recovery,) = [
        each
        for each in given_to_the_producer(producer_turns())
        if each.get("tool") == "read_earlier_call"
    ]
    assert recovery["pictures"] == old_look["pictures"]
    (current_library,) = [
        each
        for each in given_to_the_producer(producer_turns())
        if each.get("call_id") == library["call_id"]
    ]
    assert current_library == library


def test_old_background_pictures_can_be_read_again_without_hiding_fresh_results(
    fake_model: FakeModel,
    session_id: str,
    page_read: str,
    sized: None,
    settings: Settings,
    say: Callable[..., None],
) -> None:
    sheet = call("read_page").pictures[0]["key"]

    def finished_note(text: str) -> SystemNote:
        key = file_store.save(f"{text}.jpg", file_store.read(sheet))
        return SystemNote.objects.create(
            session_id=session_id,
            kind=SystemNote.Kind.PAGE_VIDEOS,
            text=text,
            pictures=[{"label": text, "key": key}],
        )

    old = finished_note("First watch completed")
    fake_model.respond("produce", turn(says="I saw the first watch."))
    say("What did the watch find?")

    fresh = [finished_note("Second watch completed"), finished_note("Third watch completed")]
    fold_past(settings, 1)
    fake_model.respond("produce", turn(says="The other watches finished, too."))
    say("How are the other videos?")
    fold_past(settings, catalog.max_input_tokens(catalog.PRODUCER_MODEL))

    note_id = f"system_note_{old.pk}"
    fake_model.respond(
        "produce",
        turn(calls=[("read_earlier_call", {"call_id": note_id})]),
        turn(says="I can see the first watch again."),
    )
    say("Show the first watch again.")

    before_recovery = given_to_the_producer(producer_turns() - 1)
    previous, *recent = [each for each in before_recovery if each.get("passive")]
    assert old.text in previous["text"]
    assert note_id in previous["text"]
    assert "pictures" not in previous
    assert [each["pictures"] for each in recent] == [note.pictures for note in fresh]
    (recovery,) = [
        each
        for each in given_to_the_producer(producer_turns())
        if each.get("tool") == "read_earlier_call"
    ]
    assert recovery["pictures"] == old.pictures


@pytest.fixture
def past_the_fold_point(sized: None, checked: None, settings: Settings) -> Iterator[int]:
    """A planned and checked ad, four tool calls made, whose producer's next turn passes the
    fold point: its last turn was as big as the fold point. Gives the fold point."""
    point = last_turn_tokens()
    fold_past(settings, point)
    yield point


def test_past_the_fold_point_the_oldest_calls_fold_to_a_line_and_the_next_turn_fits(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    say: Callable[..., None],
    checked: None,
    sized: None,
    settings: Settings,
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("read_ad", {"scene": 1}), ("read_ad", {"scene": None})]),
        turn(says="Here are the saved scenes."),
    )
    say("What is in the plan?")
    point = last_turn_tokens()
    settings.FOLD_SHARE_OF_CALLS = 0.25
    fold_past(settings, point)
    before = chat(api, session_id)
    fake_model.respond("produce", turn(says="The script is checked and ready."))

    say("How is it going?")

    # The oldest eligible call folded. The row keeps its tool and outcome.
    page = call("read_page")
    assert not page.fold_line
    assert page.cost_usd() == Decimal("0.0126")
    checks = call("run_planning_checks")
    assert checks.fold_line.startswith("run_planning_checks: made")
    # Nothing is deleted: the row keeps its whole answer.
    assert "Kept 2 product photos" in page.result
    # Advice from the saved plan still matters while the scenes are being made.
    assert call("write_plan").fold_line == ""
    assert call("create_person").fold_line == ""
    assert not ToolCall.objects.filter(tool="read_ad").exclude(fold_line="").exists()

    fake_model.respond("produce", turn(says="Nothing yet."))
    say("Anything new?")

    given = given_to_the_producer(producer_turns())
    (read,) = [each for each in given if each.get("tool") == "read_page"]
    assert read["result"] == page.result
    (given_checks,) = [each for each in given if each.get("tool") == "run_planning_checks"]
    assert given_checks["result"].startswith(checks.fold_line)
    (plan,) = [each for each in given if each.get("tool") == "write_plan"]
    assert plan["result"] == call("write_plan").result
    (person,) = [each for each in given if each.get("tool") == "create_person"]
    assert person["result"] == call("create_person").result
    # The turn after the fold fits, so nothing more is folded.
    assert last_turn_tokens() < point
    assert call("create_person").fold_line == ""
    # The shop owner sees nothing of it.
    assert chat(api, session_id) == [
        *before,
        ("user", "How is it going?"),
        ("agent", "The script is checked and ready."),
        ("user", "Anything new?"),
        ("agent", "Nothing yet."),
    ]


def test_the_page_answer_keeps_one_copy_of_each_planning_tip_until_scenes_settle(
    fake_model: FakeModel,
    page_read: str,
    sized: None,
    settings: Settings,
    producer: ScriptedProducer,
) -> None:
    fold_past(settings, 1)
    settings.QUALITY_CHECKS = False
    settings.FOLD_SHARE_OF_CALLS = 1
    producer.told("What idea do you have?", "The mug works as a gift.")
    assert not call("read_page").fold_line

    producer.told("How would it open?", "A product close-up would show the finish.")
    given = given_to_the_producer(producer_turns())
    (read,) = [each for each in given if each.get("tool") == "read_page"]
    assert read["result"] == call("read_page").result
    books: tuple[playbooks.Playbook, ...] = (
        "planning",
        "starting-guide",
        "ad-types",
        "choosing-the-person",
        "product-shot",
        "setting-the-scene",
        "people",
        "talking-scene",
    )
    for book in books:
        assert read["result"].count(playbooks.read(book)) == 1
        assert playbooks.read(book) not in snapshot_given(producer_turns())
    assert playbooks.read("edit") not in read["result"]

    producer.told("Make that plan.", ("write_plan", free_plan(free_scene())), "The plan is ready.")
    assert call("write_plan").answer == "made"
    assert not call("read_page").fold_line

    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the scene.", draw(), "The picture is underway.")
    producer.steps.run_held()
    assert _given_result(fake_model, call("read_page")) == call("read_page").result
    assert not call("read_page").fold_line
    producer.told(
        "Finish the scene.",
        ("give_up", {"scene": 1, "reason": "The angle failed.", "alternative": "Use words."}),
        "The scene is finished.",
    )
    assert call("read_page").fold_line


@pytest.mark.parametrize("previously_folded", [False, True])
def test_the_ideas_card_keeps_sound_until_the_ad_is_shown(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    sized: None,
    settings: Settings,
    previously_folded: bool,
) -> None:
    settings.QUALITY_CHECKS = False
    settings.FOLD_SHARE_OF_CALLS = 1
    fold_past(settings, 1)
    ideas = [idea.copy() for idea in IDEAS]
    ideas[1]["who_is_on_screen"] = "A commuter uses the mug in the car."
    ideas[1]["face_on_screen"] = "face_shows_feeling"
    _card_shown(producer, product_page_url, card={**CARD, "ideas": ideas})
    shown = call("show_plan_card")
    assert shown.tip_files == ["sound"]
    assert shown.result.endswith(playbooks.read("sound"))
    if previously_folded:
        shown.fold_line = fold_line(shown)
        shown.save(update_fields=["fold_line"])
    expected = (
        f"{as_folded(shown)}\n\n{playbooks.read('sound')}" if previously_folded else shown.result
    )

    producer.told("Why that idea?", "It shows how the mug fits a commute.")
    assert bool(call("show_plan_card").fold_line) == previously_folded
    assert _given_result(fake_model, shown) == expected

    plan = free_plan(free_scene(), free_scene())
    fake_model.respond("produce", turn(calls=[("write_plan", plan)]), turn(says="Plan saved."))
    card = _the_card(api, session_id)
    assert _answer(api, session_id, card["id"], choices={"plan": 0, "length": 1}).status_code == 201
    assert call("write_plan").answer == "made"
    for request in fake_model.turns_taken[-2:]:
        [given] = [
            each
            for each in request.handoff.conversation
            if isinstance(each, ToolUse) and each.call_id == shown.call_id
        ]
        assert given.result == expected

    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the scenes.", [draw(), draw(2)], "The pictures are underway.")
    producer.steps.run_held()
    for number in (1, 2):
        producer.told(
            f"Finish scene {number}.",
            (
                "give_up",
                {"scene": number, "reason": "The angle failed.", "alternative": "Use words."},
            ),
            "The scene is finished.",
        )
        assert results_of("give_up")[-1].startswith(f"Scene {number}'s run ended")
        shown.refresh_from_db()
        assert bool(shown.fold_line) == previously_folded
        assert _given_result(fake_model, shown) == expected

    last = ToolCall.objects.filter(tool="give_up").latest("pk")
    assert last.tip_files == ["edit"]
    assert last.result.endswith(playbooks.read("edit"))
    _show_finished_ad(Job.objects.get(session_id=session_id))
    producer.told("Thanks for the ad.", "Glad it is ready.")
    shown.refresh_from_db()
    assert shown.fold_line
    producer.told("Where can I find it?", "It is in this chat.")
    assert playbooks.read("sound") not in _given_result(fake_model, shown)


@pytest.mark.parametrize("first_idea_has_people", [False, True])
def test_a_later_ideas_card_uses_people_tips_before_its_plan(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    sized: None,
    settings: Settings,
    first_idea_has_people: bool,
) -> None:
    settings.QUALITY_CHECKS = False
    settings.FOLD_SHARE_OF_CALLS = 1
    fold_past(settings, 1)
    people = {
        **IDEAS[1],
        "who_is_on_screen": "A customer raises the mug.",
        "face_on_screen": "face_shows_feeling",
        "spoken_lines": 1,
    }
    people_card = {**CARD, "ideas": [IDEAS[0], people, IDEAS[2]]}
    _card_shown(producer, product_page_url, card=people_card if first_idea_has_people else CARD)
    first_card = _the_card(api, session_id)
    fake_model.respond("produce", turn(says="I have your first idea."))
    assert (
        _answer(api, session_id, first_card["id"], choices={"plan": 0, "length": 1}).status_code
        == 201
    )
    request = "Use only words in the first ad."
    first_plan = free_plan(free_scene(text_only=True, owner_text_only_quote=request))
    producer.told(request, ("write_plan", first_plan), "I saved the first plan.")
    first = Job.objects.get(session_id=session_id)
    assert first.scenes.get().kind == Scene.Kind.TEXT
    _show_finished_ad(first)
    first_shown = call("show_plan_card")
    assert first_shown.tip_files == ["sound"]

    producer.told("Give me ideas for a second ad.", turn(calls=[("show_plan_card", people_card)]))
    second = PlanCard.objects.latest("pk")
    page = call("read_page")
    assert second.tool_call is not None
    assert not second.tool_call.tip_files
    producer.told("What would the person do?", "They lift the mug.")
    result = _given_result(fake_model, page)
    assert playbooks.read("people") in result and playbooks.read("talking-scene") in result
    page.refresh_from_db()
    assert page.fold_line

    fake_model.respond("produce", turn(says="I have your second idea."))
    assert _answer(api, session_id, second.pk, choices={"plan": 1, "length": 1}).status_code == 201
    second_ad = Job.objects.get(session_id=session_id, number=2)
    assert not second_ad.scenes.exists()
    producer.told("What will the second ad show?", "A customer uses the mug.")
    assert _given_result(fake_model, page) == result

    second_plan = free_plan(
        free_scene(saved_person_in_shot=True, line="I reach for this."),
        ad=2,
        person={"looks": "Long hair", "gender": "woman"},
        voice="A quiet, conversational voice",
        key_moment_face=EARLIER_PRESENTER,
    )
    producer.told("Write the second plan.", ("write_plan", second_plan), "I saved the plan.")
    assert second_ad.scenes.count() == 1
    # The latest library pictures can bring the full saved page back during scene work.
    given_page = _given_result(fake_model, page)
    assert playbooks.read("people") in given_page
    assert playbooks.read("talking-scene") in given_page
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Make the presenter's picture.", ("create_person", {"ad": 2}), "Ready.")
    producer.told("Draw the scene.", draw(ad=2), "The picture is underway.")
    producer.steps.run_held()
    producer.told(
        "Finish this scene.",
        (
            "give_up",
            {"ad": 2, "scene": 1, "reason": "The angle failed.", "alternative": "Use words."},
        ),
        "The scene is finished.",
    )
    assert results_of("give_up")[-1].startswith("Scene 1's run ended")
    files = [
        book for names in ToolCall.objects.values_list("tip_files", flat=True) for book in names
    ]
    assert files.count("sound") == files.count("edit") == 1
    assert len(files) == len(set(files))
    assert playbooks.read("people") not in results_of("write_plan")[-1]
    assert playbooks.read("talking-scene") not in results_of("write_plan")[-1]


def test_folded_editing_tips_return_for_an_ad_planned_after_delivery(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    sized: None,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    settings.FOLD_SHARE_OF_CALLS = 1
    fold_past(settings, 1)
    request = "Use only words in the first ad."
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        free_plan(free_scene(text_only=True, owner_text_only_quote=request)),
        owner_request=request,
    )
    first = Job.objects.get()
    delivered_tips = call("write_plan")
    assert all(playbooks.read(book) in delivered_tips.result for book in ("edit", "sound"))
    assert playbooks.read("checking") in delivered_tips.result
    assert EXAMPLE_HEADING in delivered_tips.result
    _show_finished_ad(first)

    producer.told("Thanks for the first ad.", "Glad it is ready.")
    delivered_tips.refresh_from_db()
    assert delivered_tips.fold_line
    producer.told("I want another one.", "I can save a second plan.")
    folded = _given_result(fake_model, delivered_tips)
    assert playbooks.read("edit") not in folded

    producer.told("Give me ideas for a second ad.", turn(calls=[("show_plan_card", CARD)]))
    card = _the_card(api, session_id)
    fake_model.respond("produce", turn(says="I have your second idea."))
    assert _answer(api, session_id, card["id"], choices={"plan": 0, "length": 1}).status_code == 201
    second = Job.objects.get(session_id=session_id, number=2)
    request = "Use only words in the second ad."
    second_plan = free_plan(
        free_scene(text_only=True, owner_text_only_quote=request), ad=second.number
    )
    producer.told(request, ("write_plan", second_plan), "The second plan is ready to edit.")
    assert second.scenes.get().kind == Scene.Kind.TEXT
    restored = _given_result(fake_model, delivered_tips)
    assert restored.startswith(delivered_tips.fold_line)
    assert restored.endswith(f"{playbooks.read('edit')}\n\n{playbooks.read('sound')}")
    assert playbooks.read("checking") not in restored
    assert EXAMPLE_HEADING not in restored

    second_example = ToolCall.objects.get(tool="write_plan", job=second)
    assert EXAMPLE_HEADING in second_example.result
    assert playbooks.read("edit") not in second_example.result
    producer.told("What is left to edit?", "The end card is ready to use.")
    second_example.refresh_from_db()
    assert not second_example.fold_line
    assert EXAMPLE_HEADING in _given_result(fake_model, second_example)

    _show_finished_ad(second)
    producer.told("Is the second ad ready?", "Both ads are ready.")
    assert _given_result(fake_model, delivered_tips) == folded
    second_example.refresh_from_db()
    assert second_example.fold_line


def _given_result(fake_model: FakeModel, tool: ToolCall) -> str:
    [given] = [
        each
        for each in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(each, ToolUse) and each.call_id == tool.call_id
    ]
    return given.result


def _show_finished_ad(job: Job) -> None:
    assert job.session is not None
    ad = job.produced.create(
        kind=ProducedItem.Kind.FINISHED_AD, file=f"ad-{job.number}.mp4", version=1
    )
    messages.add(
        job.session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, ad.file)],
    )


def test_a_producer_that_folded_replied_then_died_takes_no_turn_when_started_again(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    say: Callable[..., None],
    past_the_fold_point: int,
) -> None:
    fake_model.respond("produce", turn(says="The script is checked and ready."))
    say("How is it going?")
    assert not call("read_page").fold_line
    assert call("run_planning_checks").fold_line
    turns = producer_turns()
    # It died after replying, before it turned its flag off.
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=-1)
    # What it would say again, were it wrongly given a turn.
    fake_model.respond("produce", turn(says="The script is checked and ready."))

    restart_dead_producers()

    assert producer_turns() == turns
    assert chat(api, session_id)[-1] == ("agent", "The script is checked and ready.")
    assert not Session.objects.get(pk=session_id).producer_running


def test_a_turn_paid_for_past_the_fold_point_before_the_worker_stopped_isnt_paid_again(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    say: Callable[..., None],
    past_the_fold_point: int,
) -> None:
    turns = producer_turns()
    fake_model.respond("produce", turn(calls=[("read_ad", {"scene": 2})]))
    turn_paid_for = the_worker_stops(
        post_save, ModelCall, when=lambda paid: paid.purpose == "produce"
    )
    with turn_paid_for, pytest.raises(WorkerStopped):
        say("What is scene 2?")
    # Nothing was kept of the turn, so nothing folded yet.
    assert not ToolCall.objects.exclude(fold_line="").exists()
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=-1)
    # Only the turn after it is scripted: paying for the stopped turn again would take this.
    fake_model.respond("produce", turn(says="Scene 2 is planned."))

    restart_dead_producers()

    # The turn paid for before the worker stopped, and the one after it.
    assert producer_turns() == turns + 2
    assert chat(api, session_id)[-1] == ("agent", "Scene 2 is planned.")
    assert len(results_of("read_ad")) == 1
    # The recovered turn also retained its folding decision.
    page = call("read_page")
    assert not page.fold_line
    fake_model.respond("produce", turn(says="The plan is still ready."))
    say("Anything else?")
    given = given_to_the_producer(turns + 3)
    (read,) = [each for each in given if each.get("tool") == "read_page"]
    assert read["result"] == page.result
    (checks,) = [each for each in given if each.get("tool") == "run_planning_checks"]
    checked = call("run_planning_checks")
    assert checks["result"].startswith(checked.fold_line or checked.result)


def test_a_turn_paid_for_before_the_worker_stopped_isnt_paid_again_after_work_changed_the_ad(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    say: Callable[..., None],
    past_the_fold_point: int,
) -> None:
    turns = producer_turns()
    fake_model.respond("produce", turn(calls=[("read_ad", {"scene": 2})]))
    turn_paid_for = the_worker_stops(
        post_save, ModelCall, when=lambda paid: paid.purpose == "produce"
    )
    with turn_paid_for, pytest.raises(WorkerStopped):
        say("What is scene 2?")
    # Work running in the background changes the ad meanwhile, as a fix filming scene 2
    # again with a new shot does, so the ad as it stands is not what the paid turn was given.
    given = snapshot_given(producer_turns())
    Scene.objects.filter(number=2).update(shows="The mug rocks gently on its saucer.")
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=-1)
    # Only the turn after it is scripted: paying for the stopped turn again would take this.
    fake_model.respond("produce", turn(says="Scene 2 is being filmed again."))

    restart_dead_producers()

    assert producer_turns() == turns + 2
    assert chat(api, session_id)[-1] == ("agent", "Scene 2 is being filmed again.")
    # The paid turn was handed back, and the call it asked for ran.
    assert len(results_of("read_ad")) == 1
    # The turn after it is given the ad as it stands now.
    assert snapshot_given(producer_turns()) != given
    assert "The mug rocks gently on its saucer." in snapshot_given(producer_turns())


def snapshot_given(number: int) -> str:
    """The snapshot of the ad the producer was given last on its `number`th turn (from 1)."""
    calls = ModelCall.objects.filter(purpose="produce").order_by("created_at", "id")
    snapshot: str = calls[number - 1].handoff.get("snapshot", "")
    return snapshot


@pytest.fixture
def sent(clipped: None) -> None:  # noqa: F811 (the fixture imported above)
    """Scene 1's clip carries the sent list its video API got."""
    clip = Job.objects.get().produced.get(kind=ProducedItem.Kind.CLIP, scene__number=1)
    filmed = clip.sent or {}
    sent = sent_list_in_the_store().model_copy(
        update={"voice_words": filmed.get("voice_words"), "scene_run": filmed.get("scene_run")}
    )
    keep_sent_list(clip, sent)


def test_the_ad_as_it_stands_is_given_last_and_any_part_is_read_again_in_full(
    fake_model: FakeModel, say: Callable[..., None], sent: None
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("read_ad", {"scene": 1}), ("read_ad", {"scene": None})]),
        turn(says="Scene 1 is made."),
    )

    say("Where are we?")

    snapshot = snapshot_given(producer_turns())
    job = Job.objects.get()
    for purpose in job.scenes.values_list("purpose", flat=True):
        assert purpose and purpose in snapshot
    clip = job.produced.get(kind=ProducedItem.Kind.CLIP, scene__number=1)
    assert f"Clip {clip.pk}." in snapshot
    assert "library items 14, 4, 9, 11, 12, 13" not in snapshot
    assert "It cost" not in snapshot and "Spent in this chat" not in snapshot
    # Not in the conversation itself, which stays as it happened.
    assert snapshot.splitlines()[0] not in json.dumps(given_to_the_producer(producer_turns()))
    # A scene read in full: its sent list's labels, tiers and pieces, and its prompt.
    scene, whole = results_of("read_ad")
    assert "Image 2 (tier 2, for in-use): A hand squeezing the press over a bowl." in scene
    assert "Video 2: page video 2, moment 1, 3-13 s (pieces_over_limit)" in scene
    assert "Left out: The garlic press, closed, seen from the top. (tier 4)" in scene
    # The whole ad: the plan in full and every scene.
    for line in Job.objects.get().scenes.values_list("line", flat=True):
        assert line in whole
    assert "Scene 3" in whole


def test_a_folded_calls_whole_answer_is_read_again_by_its_call_id(
    fake_model: FakeModel, say: Callable[..., None], past_the_fold_point: int, settings: Settings
) -> None:
    fold_past(settings, 1)
    fake_model.respond(
        "produce", turn(says="The script is checked."), turn(says="The plan is ready.")
    )
    say("How is it going?")
    say("Can we film it?")
    fold_past(settings, catalog.max_input_tokens(catalog.PRODUCER_MODEL))
    folded = call("run_planning_checks")
    assert folded.fold_line
    fake_model.respond(
        "produce",
        turn(calls=[("read_earlier_call", {"call_id": folded.call_id})]),
        turn(says="I have the original plan."),
    )
    say("What was the original plan?")

    # The turn after the fold is given it folded, with how to read it again.
    (read,) = [
        each
        for each in given_to_the_producer(producer_turns() - 1)
        if each.get("tool") == folded.tool
    ]
    assert folded.call_id in read["result"]
    assert ToolCall.objects.get(tool="read_earlier_call").result == (
        f"Your {folded.tool} call answered:\n{folded.result}"
    )


def test_the_snapshot_reaches_the_model_last_after_the_conversation(
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    form = free_plan_from(checked_plan(why=DEFAULT_WHY))
    page = {"link": product_page_url, "target_seconds": None, "why": DEFAULT_WHY}
    openai_server(
        openai_turn("", ("call_1", "read_page", page)),
        openai_answer(READABLE),
        openai_answer(KEEP_PAGE_TEXT),
        openai_answer(NO_FACE),
        openai_answer(NO_FACE),
        openai_answer(LABELLED),
        openai_answer(LABELLED),
        openai_turn("", ("call_2", "write_plan", form)),
        openai_turn("Here's the plan."),
    )

    say(f"Make an ad for {product_page_url}")

    turns = [
        json.loads(request.get_data())
        for request, _ in httpserver.log
        if request.path == "/v1/responses" and "tools" in json.loads(request.get_data())
    ]
    # Planned only by the second turn: the last one, after the plan, is given the ad.
    *_, given = turns[-1]["input"]
    assert given.get("role") == "developer"
    assert given["content"].startswith("From the app, not the shop owner: the ad as it stands")
    assert form["idea"] in given["content"]
    assert form["scenes"][0]["purpose"] in given["content"]
    assert all(form["idea"] not in json.dumps(each) for each in turns[0]["input"])


@pytest.mark.parametrize(
    ("azure", "window"), [(0, 922_000), (300_000, 300_000), (2_000_000, 922_000)]
)
def test_the_producers_window_is_its_models_unless_the_azure_deployments_is_lower(
    settings: Settings, azure: int, window: int
) -> None:
    settings.AZURE_OPENAI_MAX_INPUT_TOKENS = azure
    settings.FOLD_PAST_SHARE_OF_WINDOW = 0.5

    assert fold_point("produce") == window // 2


def test_the_whole_window_is_the_input_the_models_page_gives(settings: Settings) -> None:
    settings.AZURE_OPENAI_MAX_INPUT_TOKENS = 0
    settings.FOLD_PAST_SHARE_OF_WINDOW = 1.0

    # gpt-5.6-sol takes at most 922,000 tokens in (its model page, 2026-10-29).
    assert fold_point("produce") == 922_000


# --- The fold rule (unit, in support) ---------------------------------------------------------


def test_short_oldest_calls_never_hold_back_long_newer_ones_from_folding(
    settings: Settings,
) -> None:
    session = Session.objects.create(owner=shop_owner())
    # Ten calls whose one-sentence answers would only grow as a line, then four long ones.
    for number in range(14):
        long = number >= 10
        ToolCall.objects.create(
            session=session,
            agent="producer",
            tool="read_ad" if long else "start_scene_agent",
            call_id=f"call_{number}",
            arguments={} if long else {"scene": 1},
            result=("A long answer. " * 13_000) if long else "Started in the background.",
            answer="made",
            finished_at=timezone.now(),
        )
    point = fold_point("produce")
    ModelCall.objects.create(
        session=session,
        purpose="produce",
        provider="fake",
        model=catalog.MODEL_FOR_PURPOSE["produce"],
        attempt=1,
        handoff={},
        output={},
        outcome=ModelCall.Outcome.SUCCEEDED,
        input_tokens=point + 1,
        duration_ms=10,
    )

    # Past the point turn after turn, the long calls fold, oldest first; the short stay whole.
    folded = [len(fold_if_past(session, "producer", "produce")) for _ in range(3)]

    assert folded == [2, 1, 1]
    assert set(ToolCall.objects.exclude(fold_line="").values_list("tool", flat=True)) == {"read_ad"}
