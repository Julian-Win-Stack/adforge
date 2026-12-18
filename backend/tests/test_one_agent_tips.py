"""One-agent chats receive each playbook at the tool boundary where it applies."""

import re
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import playbooks, producer_tips
from agents.loop import SHOWN_EARLIER, first_pictures, settle
from agents.models import ToolCall
from agents.page_for_producer import PAGE_HEADING
from agents.plan_card import face_kind
from agents.plan_words import WORDS_ADVICE
from agents.producer import PRODUCER
from chat import messages
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, turn
from gateway.types import ToolUse
from jobs.end_card_example import EXAMPLE_HEADING
from jobs.library import GraphicCut, library_of
from jobs.models import Job, ProducedItem, Scene
from jobs.on_screen_check import PASSES
from jobs.picture_rules import (
    BEFORE_IDEAS,
    PEOPLE_BEFORE_IDEAS,
    ROUND_4_BEFORE_IDEAS,
    split_picture_answer,
)
from jobs.plan_form import EARLIER_PRESENTER

from .conftest import LABELLED, ScriptedProducer, results_of, shop_owner
from .test_free_scene_plan import free_plan, free_scene
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_people_picture_rules import people_scenes_in
from .test_plan_card import CARD, IDEAS, _answer, _card_shown, _the_card
from .test_producer_append_only_chat import as_sent
from .test_write_plan import write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

PAGE: tuple[playbooks.Playbook, ...] = (
    "planning",
    "starting-guide",
    "ad-types",
    "choosing-the-person",
    "product-shot",
    "setting-the-scene",
    "people",
    "talking-scene",
)
PRODUCT: tuple[playbooks.Playbook, ...] = ("checking",)
EDIT: tuple[playbooks.Playbook, ...] = ("edit", "sound")


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.QUALITY_CHECKS = False


def books_in(answer: str) -> tuple[playbooks.Playbook, ...]:
    positions = [
        (position, book)
        for book in playbooks.names()
        if (position := answer.find(playbooks.read(book))) >= 0
    ]
    return tuple(book for _, book in sorted(positions))


def assert_ends_with_books(answer: str, *books: playbooks.Playbook) -> None:
    assert books_in(answer) == books
    assert answer.endswith("\n\n".join(playbooks.read(book) for book in books))


def assert_page_advice(answer: str) -> None:
    advice, before_ideas = answer.rsplit("\n\n", 1)
    assert_ends_with_books(advice, *PAGE)
    assert before_ideas.splitlines() == [ROUND_4_BEFORE_IDEAS, PEOPLE_BEFORE_IDEAS]


@pytest.mark.usefixtures("background_on_screen_checks")
def test_the_page_delivers_the_relationship_tip_without_discouraging_hand_actions(
    producer: ScriptedProducer, product_page_url: str
) -> None:
    def label_photo(request: Any) -> dict[str, Any]:
        source = request.handoff.model_dump()["photo"]
        if source.endswith("/cdn/mug-front.png"):
            return {**LABELLED, "printed_text": "a few large words"}
        return LABELLED

    producer.fake_model.answer_unscripted("label_photo", label_photo)
    producer.fake_model.respond(
        "cut_graphic", {"photos": [{"x0": 0, "y0": 10, "x1": 100, "y1": 90, "has_face": False}]}
    )
    _card_shown(producer, product_page_url)

    [cut] = [item for item in library_of(Job.objects.get()) if isinstance(item.source, GraphicCut)]
    assert cut.on_screen == PASSES
    assert isinstance(cut.source, GraphicCut)

    page_call = ToolCall.objects.get(tool="read_page")
    [given_page] = [
        item
        for item in producer.fake_model.turns_taken[-1].handoff.conversation
        if isinstance(item, ToolUse) and item.call_id == page_call.call_id
    ]
    page = given_page.result
    assert f"a photo cut out of page picture {cut.source.of}" in page
    [sent_page] = [
        block
        for _, block in as_sent(producer.fake_model.turns_taken[-1].handoff.conversation)
        if block.get("tool_use_id") == page_call.call_id
    ]
    assert given_page.pictures
    assert sent_page["content"][-2]["type"] == "image"
    assert sent_page["content"][-1] == {"type": "text", "text": BEFORE_IDEAS}
    [seen_page] = first_pictures(
        [given_page], seen={picture.key for picture in given_page.pictures}
    )
    assert isinstance(seen_page, ToolUse)
    assert seen_page.result.endswith(f"{SHOWN_EARLIER}\n\n{BEFORE_IDEAS}")
    for removed in (
        "passing a product between hands can add a third hand",
        "a moving hand can blur the detail",
        "examples that can break include a big hand turn near a tiny product",
    ):
        assert removed not in page.lower()
    people = playbooks.read("people")
    _, _, two_people = people.partition("\n## Two people in one picture\n")
    tips = two_people.strip().split("\n\n", maxsplit=1)[0].splitlines()
    assert len(tips) == 4
    assert page.count(people) == 1


def test_the_product_shot_tips_on_the_page_give_no_clasp_as_a_hand_action_to_film(
    producer: ScriptedProducer, product_page_url: str
) -> None:
    _card_shown(producer, product_page_url)

    page = ToolCall.objects.get(tool="read_page").result
    assert playbooks.read("product-shot") in page
    [hand_row] = [line for line in page.splitlines() if "Hands doing one small thing" in line]
    assert "clasp" not in hand_row
    assert_page_advice(page)


def test_the_scene_and_people_tips_on_the_page_give_small_acting_examples(
    producer: ScriptedProducer, product_page_url: str
) -> None:
    _card_shown(producer, product_page_url)

    page = ToolCall.objects.get(tool="read_page").result
    assert playbooks.read("setting-the-scene") in page
    assert playbooks.read("people") in page
    tips = (playbooks.read("setting-the-scene") + playbooks.read("people")).lower()
    assert not re.search(r"\bhugs?\b", tips)
    for big in (
        "hand to the chest",
        "lively prompt",
        "strong action",
        "hand over hand",
        "where the reaction peaks",
    ):
        assert big not in tips
    for fact in (
        "people filmed between two fixed frames go stiff",
        "the model plays the beats in order and can leave the one that matters too late",
        "touching is fine",
        "name whose hand touches what",
    ):
        assert fact in tips


@pytest.mark.parametrize(
    ("who", "spoken_lines", "show_face"),
    [
        ("A customer reaches for the mug.", 0, True),
        ("A customer reaches for the mug.", 1, True),
        ("NO ONE. The mug is by a window.", 0, False),
        ("No one. A voice speaks over the shot.", 1, False),
    ],
)
def test_the_page_delivers_scene_tips_and_the_ideas_card_delivers_sound_before_the_plan(
    who: str,
    spoken_lines: int,
    show_face: bool,
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    ideas = [idea.copy() for idea in IDEAS]
    ideas[0].update(
        who_is_on_screen=who,
        face_on_screen=face_kind({"who_is_on_screen": who}),
        spoken_lines=spoken_lines,
    )
    _card_shown(producer, product_page_url, card={**CARD, "ideas": ideas})

    page_call = ToolCall.objects.get(tool="read_page")
    card_call = ToolCall.objects.get(tool="show_plan_card")
    assert page_call.tip_files == list(PAGE)
    assert_page_advice(page_call.result)
    assert card_call.result.startswith("The Ideas card is shown.")
    assert card_call.tip_files == ["sound"]
    assert_ends_with_books(card_call.result, "sound")
    card = _the_card(api, session_id)
    assert all("spoken_lines" not in choice for choice in card["questions"][0]["choices"])

    scene = free_scene(saved_person_in_shot=True, line="I reach for this." if spoken_lines else "")
    plan = free_plan(
        scene,
        person={"looks": "Long hair", "gender": "woman"},
        voice="A quiet, conversational voice" if spoken_lines else None,
        key_moment_face=EARLIER_PRESENTER if show_face else None,
    )
    fake_model.respond(
        "produce", turn(calls=[("write_plan", plan)]), turn(says="The plan is saved.")
    )
    assert _answer(api, session_id, card["id"], choices={"plan": 0, "length": 1}).status_code == 201

    writing = fake_model.turns_taken[-2]
    [given_card] = [
        item
        for item in writing.handoff.conversation
        if isinstance(item, ToolUse) and item.call_id == card_call.call_id
    ]
    assert_ends_with_books(given_card.result, "sound")
    [saved] = results_of("write_plan")
    assert saved.startswith("Saved")
    body, _ = split_picture_answer(saved)
    assert_ends_with_books(body, *PRODUCT)
    assert people_scenes_in(saved) == ([1] if not spoken_lines else [])


def test_the_ideas_card_requires_a_spoken_line_count(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    ideas = [idea.copy() for idea in IDEAS]
    del ideas[1]["spoken_lines"]
    fake_model.answer_unscripted("produce", lambda _: turn())
    _card_shown(producer, product_page_url, card={**CARD, "ideas": ideas})

    [refused] = results_of("show_plan_card")
    assert refused.startswith("Refused:") and "spoken_lines" in refused
    assert not Session.objects.get(pk=session_id).plan_cards.exists()


def test_the_page_plan_and_new_scene_kinds_give_tips_once_in_the_chat(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    first = free_plan(free_scene())
    write_through_chat(producer, fake_model, product_page_url, first)
    page = ToolCall.objects.get(tool="read_page")
    assert_page_advice(page.result)
    [plan] = results_of("write_plan")
    plan_with_advice, _ = split_picture_answer(plan)
    assert_ends_with_books(plan_with_advice, *PRODUCT)
    assert plan.index("Key moment:") < plan.index(playbooks.read("checking"))

    job = Job.objects.get()
    assert job.session is not None
    second = Job.start(job.session)
    request = "Write a second ad with only words."
    producer.told(
        request,
        (
            "write_plan",
            free_plan(free_scene(text_only=True), ad=second.number),
        ),
        "The second plan is saved.",
    )
    assert_ends_with_books(results_of("write_plan")[-1], *EDIT)
    producer.told(
        "Give the first ad a line.",
        (
            "edit_scene",
            {"ad": job.number, "scene": 1, "scene_plan": free_scene(line="I reach for this.")},
        ),
        "I added the line.",
    )
    assert "Refused:" not in results_of("edit_scene")[-1]
    assert not books_in(results_of("edit_scene")[-1])
    producer.told(
        "Save another version of the first plan with an on-camera person.",
        (
            "write_plan",
            free_plan(
                free_scene(line="I reach for this.", saved_person_in_shot=True),
                ad=job.number,
                person={"looks": "Long hair", "gender": "woman"},
                voice="A quiet, conversational voice",
            ),
        ),
        "I saved the new plan.",
    )
    assert results_of("write_plan")[-1].startswith("Saved")
    assert not books_in(results_of("write_plan")[-1])
    producer.told(
        "Read the page and editing tips.",
        [
            ("read_page", {"link": product_page_url, "target_seconds": None}),
            ("read_tips", {"name": "edit"}),
            ("read_tips", {"name": "not-a-tip"}),
        ],
        "Here are the editing tips.",
    )
    repeated = ToolCall.objects.filter(tool="read_page").last()
    assert repeated is not None and repeated.answer == "made"
    assert not books_in(repeated.result)
    assert BEFORE_IDEAS not in repeated.result
    known, unknown = results_of("read_tips")
    assert known == playbooks.read("edit")
    assert "Refused" in unknown and "talking-scene" in unknown and "sound" in unknown


@pytest.mark.parametrize("give_up", [False, True])
def test_the_last_scene_delivers_edit_tips(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    give_up: bool,
) -> None:
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        free_plan(
            free_scene() | {"words_on_screen": "For early mornings."},
            free_scene() | {"words_on_screen": "None."},
            free_scene() | {"words_on_screen": "Make the moment yours."},
            idea="Show the product without people.",
        ),
    )
    job = Job.objects.get()
    assert job.session is not None
    plan = job.session.tool_calls.get(tool="write_plan")
    page = job.session.tool_calls.get(tool="read_page")
    fake_model.answer_unscripted("produce", lambda _: turn())

    producer.told("Draw the scenes.", [draw(), draw(2), draw(3)], "The pictures are underway.")
    producer.steps.run_held()
    assert books_in(plan.result) == PRODUCT

    if not give_up:
        producer.told("Film the scenes.", [film(), film(2), film(3)], "The clips are underway.")
        [early] = [
            each
            for each in fake_model.turns_taken[-1].handoff.conversation
            if isinstance(each, ToolUse) and each.call_id == page.call_id
        ]
        assert early.result == page.result
        assert_page_advice(early.result)
        assert PAGE_HEADING in early.result
        producer.steps.run_held()

    def finish(number: int) -> tuple[str, dict[str, object]]:
        if give_up:
            return (
                "give_up",
                {"scene": number, "reason": "The angle failed.", "alternative": "Use words."},
            )
        return keep(number)

    producer.told("Finish the first scene.", finish(1), "One scene is finished.")
    assert not books_in(results_of(finish(1)[0])[-1])
    producer.told("Finish the second scene.", finish(2), "Two scenes are settled.")
    assert EXAMPLE_HEADING not in results_of(finish(2)[0])[-1]
    producer.told("Finish the third scene.", finish(3), "All three scenes are settled.")
    answer = results_of(finish(3)[0])[-1]
    assert_ends_with_books(answer, *EDIT)
    expected = (
        EXAMPLE_HEADING,
        "The on-screen words you planned, each tied to its scene.",
        '- Scene 1: "For early mornings." with data-start="cut:1:start" data-end="cut:1:end-0.2"',
        "- Scene 2: no words.",
        '- Scene 3: "Make the moment yours." with data-start="cut:3:start" '
        'data-end="cut:3:end-0.2"',
        WORDS_ADVICE,
    )
    assert '<div class="card-photo"' in answer and '<img src="picture-' in answer
    positions = [answer.index(line) for line in expected]
    assert positions == sorted(positions)
    assert len([result for result in results_of(finish(3)[0]) if expected[1] in result]) == 1

    second = Job.start(job.session)
    request = "Make the second ad a text-only screen."
    second_words = "Start here." if give_up else "none"
    producer.told(
        request,
        (
            "write_plan",
            free_plan(
                free_scene(text_only=True) | {"words_on_screen": second_words}, ad=second.number
            ),
        ),
        "The second plan is saved.",
    )
    assert second.scenes.count() == 1
    second_answer = results_of("write_plan")[-1]
    assert not books_in(second_answer)
    assert EXAMPLE_HEADING in second_answer
    assert (expected[1] in second_answer) is give_up
    if give_up:
        assert '- Scene 1: "Start here." with data-start="cut:1:start"' in second_answer


@pytest.mark.django_db
def test_the_tip_step_follows_planning_making_and_delivery() -> None:
    session = Session.objects.create(owner=shop_owner())
    assert producer_tips.current_step(session) == producer_tips.TipStep(
        planning=True,
        making_scenes=False,
        scene_advice=frozenset({"people", "talking-scene"}),
        ads_to_show=False,
        product_shots=False,
    )

    job = Job.start(session)
    scene = job.scenes.create(number=1, kind=Scene.Kind.SILENT)
    assert producer_tips.current_step(session) == producer_tips.TipStep(
        planning=False,
        making_scenes=True,
        scene_advice=frozenset({"people", "talking-scene"}),
        ads_to_show=True,
        product_shots=True,
    )

    scene.kind = Scene.Kind.TEXT
    scene.save(update_fields=["kind"])
    editing = producer_tips.current_step(session)
    assert editing == producer_tips.TipStep(
        planning=False,
        making_scenes=False,
        scene_advice=frozenset(),
        ads_to_show=True,
        product_shots=False,
    )

    ad = job.produced.create(kind=ProducedItem.Kind.FINISHED_AD, file="joined.mp4", version=1)
    messages.add(
        session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, ad.file)],
    )
    assert not producer_tips.current_step(session).ads_to_show


def test_settling_a_stale_checkpoint_cannot_replace_its_saved_tips() -> None:
    session = Session.objects.create(owner=shop_owner())
    call = session.tool_calls.create(
        agent="producer",
        tool="see_page",
        call_id="page-view",
        arguments={},
        answer="made",
        result=f"Here is the page.\n\n{PAGE_HEADING}\nThe shop's words.",
    )
    stale_call = ToolCall.objects.get(pk=call.pk)
    agent = PRODUCER
    settle(agent, call, restarted=True, counted=False)
    call.refresh_from_db()
    assert_page_advice(call.result)
    settle(agent, stale_call, restarted=True, counted=False)
    stale_call.refresh_from_db()
    assert stale_call.result == call.result
    assert stale_call.tip_files == list(PAGE)
    assert stale_call.finished_at == call.finished_at


def test_the_people_tips_apply_to_a_shop_model_outside_the_cast() -> None:
    session = Session.objects.create(owner=shop_owner())
    job = Job.start(session)
    job.scenes.create(
        number=1,
        kind=Scene.Kind.BROLL,
        on_screen="using",
        shows="The shop model wears the product.",
        saved_person_in_shot=False,
        line="",
    )
    call = session.tool_calls.create(
        job=job,
        agent="producer",
        tool="write_plan",
        call_id="saved-plan",
        arguments={},
        answer="made",
        result="Saved 1 scene.",
    )
    settle(PRODUCER, call, restarted=True, counted=False)
    call.refresh_from_db()
    assert_ends_with_books(call.result, "checking", "people")


@pytest.mark.parametrize("change", ["edit_scene", "remove_scene"])
def test_the_last_needed_scene_is_resolved_by_a_plan_change(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, change: str
) -> None:
    request = "Use a text-only screen for the second scene."
    words = free_scene(text_only=True)
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        free_plan(
            free_scene() | {"words_on_screen": "The opening line."},
            words | {"words_on_screen": "The second line."},
        ),
        owner_request=request,
    )
    assert books_in(results_of("write_plan")[-1]) == PRODUCT
    request = "Replace the remaining footage with a text-only screen."
    args = {"scene": 1, "scene_plan": words} if change == "edit_scene" else {"scene": 1}
    producer.told(request, (change, args), "The plan is ready to edit.")
    answer = results_of(change)[-1]
    assert_ends_with_books(answer, *EDIT)
    # Each planned line stays with its scene: a removed scene takes its line with it.
    if change == "edit_scene":
        assert '- Scene 1: "The opening line." with data-start="cut:1:start"' in answer
        assert '- Scene 2: "The second line." with data-start="cut:2:start"' in answer
    else:
        assert '- Scene 1: "The second line." with data-start="cut:1:start"' in answer
        assert "The opening line." not in answer


@pytest.mark.parametrize(
    ("who", "face", "books"),
    [
        ("A person holds the mug.", "no_one", ()),
        ("Only the mug, close up.", "people_without_face", ("people",)),
        ("Only the mug, close up.", "face_shows_feeling", ("people",)),
        ("Only the mug, close up.", "face_in_view", ("people",)),
        ("No one.", None, ()),
        ("A customer smiles.", None, ("people",)),
    ],
)
def test_the_people_tips_follow_the_ideas_face_box_over_its_words(
    who: str, face: str | None, books: tuple[str, ...]
) -> None:
    idea: dict[str, Any] = {"who_is_on_screen": who, "spoken_lines": 0}
    if face is not None:
        idea["face_on_screen"] = face
    assert producer_tips._ideas_tips([idea]) == books
