"""Write a checked plan through the Producer's normal chat tools, with models faked."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from agents import loop
from agents.models import ToolCall
from agents.plan_tools import WritePlan
from agents.producer import PRODUCER
from chat import messages
from chat.models import Message, Session
from gateway.fake import FakeModel, turn
from jobs.checks import FACT_CHECK_INSTRUCTIONS, PLAN_FORM_FACT_RULES
from jobs.models import Job, Scene

from .conftest import (
    FACTS_OK,
    LABELLED,
    NO_CHOICES,
    READABLE,
    ScriptedProducer,
    chat,
    facts_ok,
    handoffs,
    paid_for,
    results_of,
)
from .test_picker_labels import labelled_page  # noqa: F401 (a fixture)
from .test_plan_card import WHICH_STONE, _answer, _option_card, _read_with_options, _the_card
from .test_producer_checks import failing

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


MIXED_SCENES = [
    {
        "on_screen": "talking",
        "starts_from": "drawn",
        "sound": "speaking",
        "seconds": 6,
        "shows": "The presenter lifts the mug to the window light.",
        "saved_person_in_shot": True,
        "line": "I reach for this mug every morning, even when the house is quiet.",
        "start_photo": None,
    },
    {
        "on_screen": "product",
        "starts_from": "drawn",
        "sound": "voice_over",
        "seconds": 5,
        "shows": "The whole mug sits beside the window, with steam rising.",
        "saved_person_in_shot": False,
        "line": "Look how the morning light moves across the glaze as steam rises.",
        "start_photo": None,
    },
    {
        "on_screen": "using",
        "starts_from": "real_photo",
        "sound": "music",
        "seconds": 3.5,
        "shows": "A person's hands wrap around the mug.",
        "saved_person_in_shot": False,
        "line": None,
        "start_photo": 2,
    },
]


def plan(**changes: Any) -> dict[str, Any]:
    return {
        "scenes": MIXED_SCENES,
        "person": {"looks": "Dark curls and glasses", "gender": "woman"},
        "voice": "Warm, quiet and unhurried",
        "music_mood": "Soft acoustic guitar",
        "product_option": "350 ml",
        "product_colour": "green",
        "product_photos": [1, 2],
        **changes,
    }


def write_through_chat(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    link: str,
    arguments: dict[str, Any],
    *,
    target_seconds: int | None = None,
) -> None:
    fake_model.respond("check_page", READABLE)
    producer.told(
        f"Plan an ad for {link}",
        ("read_page", {"link": link, "target_seconds": target_seconds}),
        ("write_plan", arguments),
        "Here is the plan.",
    )


def test_the_producer_saves_a_mixed_plan_without_a_separate_planner(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())

    assert results_of("write_plan") == ["Saved 3 scenes with a total scene length of 14.5 seconds."]
    assert "plan_ad" not in paid_for()
    job = Job.objects.get()
    assert job.status == Job.Status.PLANNED
    assert job.person_looks == "Dark curls and glasses"
    assert job.person_gender == Job.PersonGender.WOMAN
    assert job.person_voice == "Warm, quiet and unhurried"
    assert job.music_mood == "Soft acoustic guitar"
    assert job.product_option == "350 ml"
    assert job.product_colour == "green"
    assert job.product_photos == [1, 2]
    assert job.end_card == {}

    scenes = list(job.scenes.order_by("number"))
    assert [scene.kind for scene in scenes] == [
        Scene.Kind.TALKING,
        Scene.Kind.SILENT,
        Scene.Kind.SILENT,
    ]
    assert [
        (scene.on_screen, scene.starts_from, scene.sound, scene.seconds) for scene in scenes
    ] == [
        ("talking", "drawn", "speaking", 6),
        ("product", "drawn", "voice_over", 5),
        ("using", "real_photo", "music", 3.5),
    ]
    assert [scene.shows for scene in scenes] == [each["shows"] for each in MIXED_SCENES]
    assert [scene.saved_person_in_shot for scene in scenes] == [True, False, False]
    assert [scene.line for scene in scenes] == [
        MIXED_SCENES[0]["line"],
        MIXED_SCENES[1]["line"],
        "",
    ]
    assert scenes[1].silent == {"start": "ai scene", "photo": None, "seconds": 5}
    assert scenes[2].start_photo == 2
    assert scenes[2].silent == {"start": "real photo", "photo": 2, "seconds": 3.5}
    assert all(not scene.overlay for scene in scenes)


def test_a_valid_mixed_plan_over_target_is_saved_with_its_duration_finding(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan(), target_seconds=11)
    (saved,) = results_of("write_plan")
    assert saved.startswith("Saved 3 scenes")
    assert "17.5 seconds" in saved and "6.5 seconds over the 11-second target" in saved
    scenes = list(Job.objects.get().scenes.order_by("number"))
    assert [scene.line for scene in scenes] == [each["line"] or "" for each in MIXED_SCENES]
    assert [scene.seconds for scene in scenes] == [6, 5, 3.5]

    fake_model.respond("fact_check", FACTS_OK)
    producer.told("Check that plan.", ("run_planning_checks", NO_CHOICES), "I checked the plan.")
    (checked,) = results_of("run_planning_checks")
    assert "6.5 seconds over the 11-second target" in checked
    assert "on screen: product" in checked and "sound: voice over" in checked
    assert "on screen: using" in checked and "sound: music" in checked
    assert not {"shorten_script", "shorten_line", "lengthen_line"} & {
        request.purpose for request in fake_model.asked
    }


def test_a_short_spoken_line_does_not_block_music_or_a_silent_shot(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    # A stored plan can contain a short line from before the checked plan form.
    Scene.objects.filter(number=1).update(line="For you.", seconds=5)
    fake_model.respond("fact_check", FACTS_OK)
    request = "Check the ad and start its silent shot."

    producer.told(
        request,
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {}),
        ("start_scene_agent", {"scene": 3, "instruction": "Make the shot.", "quotes": [request]}),
        "The silent shot is on its way.",
    )

    assert "4 seconds of speech" in results_of("run_planning_checks")[-1]
    assert results_of("create_music")[-1].startswith("Made the music")
    assert results_of("start_scene_agent")[-1].startswith("Started scene 3")


def test_a_short_spoken_line_can_be_planned_and_filmed(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    from .scene_script import script_scene_agents

    short = "For you."
    scene = {**MIXED_SCENES[0], "line": short, "seconds": 5}
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[scene]))
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    fake_model.respond("fact_check", facts_ok(1))
    script_scene_agents(fake_model)

    producer.told(
        "Go ahead and film.",
        ("run_planning_checks", NO_CHOICES),
        ("create_person", {}),
        ("start_scene_agent", {"scene": 1, "instruction": "Make it.", "quotes": ["Go ahead"]}),
        "The shot is on its way.",
    )
    producer.steps_run("The scene is filmed.")

    assert "4 seconds of speech" in results_of("run_planning_checks")[-1]
    assert Scene.objects.get(number=1).line == short
    assert Scene.objects.get(number=1).status == Scene.Status.FINISHED
    assert "lengthen_line" not in paid_for() and "shorten_line" not in paid_for()


@pytest.mark.parametrize("was_wrong", [False, True])
def test_a_changed_silent_shot_on_a_mixed_plan_is_reviewed_again(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, was_wrong: bool
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    first = failing(3, "The guarantees need evidence.", passing=(1, 2)) if was_wrong else FACTS_OK
    fake_model.respond("fact_check", first, facts_ok(3))
    shows = "A hand lifts the mug from the table."

    producer.told(
        "Check the plan and revise scene three.",
        ("run_planning_checks", NO_CHOICES),
        (
            "edit_scene",
            {
                "scene": 3,
                "scene_plan": {**MIXED_SCENES[2], "shows": shows},
                "overlay": "Hand-thrown",
            },
        ),
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {}),
        "The plan is ready.",
    )

    assert results_of("run_planning_checks")[-1].startswith("The checks passed.")
    assert results_of("create_music")[-1].startswith("Made the music")
    assert "shorten_script" not in paid_for()
    _, second = handoffs("fact_check")
    (edited,) = second["lines"]
    assert (edited["scene"], edited["shows"], edited["overlay"]) == (3, shows, "Hand-thrown")


def test_the_producer_gets_all_plan_problems_without_saving_any_of_the_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    scene = {
        **MIXED_SCENES[2],
        "seconds": None,
        "saved_person_in_shot": True,
        "start_photo": 90,
    }
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[scene], person=None, voice=None),
    )

    assert results_of("write_plan") == [
        "Refused: the plan has problems:\n"
        "- Scene 1: Give the scene a length in seconds.\n"
        "- Scene 1: This shot shows the saved person, but the plan has no saved person.\n"
        "- Scene 1: The library has no picture 90. Nothing was done."
    ]
    job = Job.objects.get()
    assert job.status == Job.Status.PAGE_READ
    assert not job.scenes.exists()
    assert not job.music_mood
    assert not job.product_option
    assert job.product_photos == []


def test_the_producer_gets_speech_timing_and_library_problems_in_one_plan_reply(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    talking = MIXED_SCENES[0]
    too_long = {**MIXED_SCENES[1], "line": " ".join(["word"] * 40)}
    too_short = {**talking, "line": "Here it is."}
    too_fast = {
        **talking,
        "seconds": 2,
        "line": "I reach for this mug every morning, even when the house is quiet.",
    }
    wrong_picture = {**MIXED_SCENES[2], "start_photo": 90}
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[too_long, too_short, too_fast, wrong_picture]),
        target_seconds=10,
    )

    (result,) = results_of("write_plan")
    assert "Scene 1: The line takes more than 14 seconds to say." in result
    assert "Scene 2: This line makes a 5-second clip" in result
    assert "Scene 3: The spoken line cannot fit in 2 seconds" in result
    assert "Scene 4: The library has no picture 90." in result
    assert "The scenes and end card total 19.5 seconds" in result
    assert "10-second target" in result
    assert Job.objects.get().status == Job.Status.PAGE_READ
    assert not Scene.objects.exists()


def test_an_unusable_product_picture_gets_one_typed_notice_while_the_plan_is_refused(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    fake_model.answer_unscripted(
        "label_photo",
        lambda _: {
            **LABELLED,
            "kind": "result",
            "colour": "none",
            "side": "none",
            "label": "A result without the product.",
        },
    )
    arguments = plan(product_photos=[])
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("write_plan", arguments),
        ("write_plan", arguments),
        "Please send a clear photo.",
    )

    notice = "I need a clear photo of your product. Attach one so I can make the ad."
    assert chat(api, producer.session_id).count(("notice", notice)) == 1
    warnings = api.get(f"/api/sessions/{producer.session_id}/warnings/").json()
    assert [warning["kind"] for warning in warnings if warning["text"] == notice] == [
        "no_product_photo"
    ]
    assert len(results_of("write_plan")) == 2
    assert all("no usable shop photo" in result for result in results_of("write_plan"))
    assert not Scene.objects.exists()


def test_a_music_only_product_shot_needs_neither_a_person_nor_a_voice(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    scene = {**MIXED_SCENES[2], "on_screen": "product", "shows": "The mug sits on the table."}
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[scene], person=None, voice=None),
    )

    assert results_of("write_plan") == ["Saved 1 scene with a total scene length of 3.5 seconds."]
    job = Job.objects.get()
    assert (job.person_looks, job.person_gender, job.person_voice) == ("", "", "")
    assert job.scenes.get().kind == Scene.Kind.SILENT


def test_spoken_facts_from_the_new_plan_get_the_plan_fact_rules(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[MIXED_SCENES[0]]))
    fake_model.respond("fact_check", facts_ok(1))
    producer.told("Check the ad", ("run_planning_checks", {}), "I checked the plan.")

    (request,) = [request for request in fake_model.asked if request.purpose == "fact_check"]
    assert request.instructions.startswith(FACT_CHECK_INSTRUCTIONS)
    assert request.instructions.endswith(PLAN_FORM_FACT_RULES)
    handed = request.handoff.model_dump()
    assert handed["lines"][0]["line"] == MIXED_SCENES[0]["line"]
    assert "Stoneware Mug" in handed["page_text"]


@pytest.mark.parametrize(("pick", "kept", "usable"), [(0, "Jade", [1, 3]), (2, "all", [1, 2, 3])])
def test_an_unknown_option_reports_the_typo_and_every_photo_problem(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    pick: int,
    kept: str,
    usable: list[int],
) -> None:
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(calls=[("show_plan_card", {**_option_card(WHICH_STONE), "why": "Page read."})]),
    )
    card = _the_card(api, producer.session_id)
    drawn = {**MIXED_SCENES[2], "on_screen": "product", "starts_from": "drawn"}
    bad = plan(
        scenes=[{**drawn, "start_photo": 2}, {**drawn, "start_photo": 90}],
        person=None,
        voice=None,
        product_option="Jdae",
        product_photos=[1],
    )
    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", {**bad, "why": "Plan from the card."})]),
        turn(says="I'll correct the plan."),
    )

    answered = _answer(
        api, producer.session_id, card["id"], choices={"question_1": pick, "plan": 0}
    )
    assert answered.status_code == 201, answered.json()

    (refusal,) = results_of("write_plan")
    assert 'The page does not sell an option called "Jdae".' in refusal
    assert refusal.count("A drawn shot does not start from a shop photo.") == 2
    assert ('Library picture 2 does not show the chosen option, "Jade".' in refusal) == (pick == 0)
    assert "The library has no picture 90." in refusal
    assert not Job.objects.get().scenes.exists()

    producer.told(
        "Go with my choice from the card.",
        (
            "write_plan",
            plan(
                scenes=[{**drawn, "start_photo": None}],
                person=None,
                voice=None,
                product_option=None,
                product_photos=usable,
            ),
        ),
        "The plan is saved.",
    )
    job = Job.objects.get()
    assert job.product_option == kept
    assert job.product_photos == usable


def test_restart_finishes_the_same_write_checkpoint_without_saving_new_scenes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    fake_model.respond("check_page", READABLE)
    producer.told(
        f"Read {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        "Page read.",
    )
    session = Session.objects.get(pk=producer.session_id)
    messages.add(session, role=Message.Role.USER, text="Plan the ad.")
    checkpoint = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="write_plan",
        call_id="write_plan_when_the_worker_stopped",
        arguments=plan(),
        why="Get the plan ready.",
    )
    # The worker stopped after the plan committed, before the loop finished the checkpoint.
    saved = WritePlan.model_validate(checkpoint.arguments).run(checkpoint)
    assert not checkpoint.finished
    scenes_before = list(Job.objects.get().scenes.values_list("pk", flat=True))

    fake_model.respond("produce", turn(says="The plan is ready."))
    loop.run(PRODUCER, session)

    checkpoint.refresh_from_db()
    assert checkpoint.finished and checkpoint.answer == "made"
    assert checkpoint.result == saved
    producer.told(
        "Save another plan with the same scenes.",
        (
            "write_plan",
            plan(
                scenes=[
                    {**scene, "same_as": number} for number, scene in enumerate(MIXED_SCENES, 1)
                ]
            ),
        ),
        "The plan still keeps those scenes.",
    )
    assert "Scene 1 kept earlier scene 1 and its versions." in results_of("write_plan")[-1]
    assert list(Job.objects.get().scenes.values_list("pk", flat=True)) == scenes_before
