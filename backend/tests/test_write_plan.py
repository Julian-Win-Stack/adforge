"""Write a free-scene plan through the Producer's normal chat tools, with models faked."""

from collections.abc import Mapping
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import loop
from agents.models import ToolCall
from agents.plan_tools import OneAgentWritePlan
from agents.producer import PRODUCER
from chat import messages
from chat.models import Message, Session
from gateway.fake import FakeModel, turn
from jobs import product_look, real_pictures
from jobs.models import Job, Scene
from jobs.picture_rules import BEFORE_PICTURES, LAST_RESORT_FACT, split_picture_answer
from jobs.plan_form import EARLIER_PRESENTER

from .conftest import (
    LABELLED,
    LOOK_WRITTEN,
    NO_CHOICES,
    READABLE,
    ScriptedProducer,
    handoffs,
    paid_for,
    results_of,
    told_text,
)
from .test_one_agent_scene_pictures import draw
from .test_people_picture_rules import people_scenes_in
from .test_picker_labels import labelled_page  # noqa: F401 (a fixture)
from .test_plan_card import WHICH_STONE, _answer, _option_card, _read_with_options, _the_card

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


PRODUCT_SHOT = {
    "product_setting": "On a table in side light, with a shelf behind it.",
    "distance": "close",
    "photo_showing_shot": "none",
}
# A new shot with people that shows the product names the photo its real product comes from,
# or "none" with why it is drawn (spec #1640 part 10.2). Fixture shots are drawn.
PEOPLE_SHOT = {"photo_showing_shot": "none", "draw_reason": "No shop photo shows this view."}


def people_shot_defaults(scene: Mapping[str, Any]) -> dict[str, Any]:
    if scene.get("text_only") or scene.get("same_as") or scene.get("product_motion") == "not shown":
        return {}
    return PEOPLE_SHOT


def photo_this_way_defaults(scene: Mapping[str, Any]) -> dict[str, Any]:
    """Supply the answer for fixture shots unless they are exempt or give their own."""
    if (
        scene.get("text_only")
        or scene.get("same_as")
        or scene.get("product_motion") == "not shown"
        or scene.get("owner_video") is not None
    ):
        return {}
    return {"photo_this_way": "none"}


def free_scene_from(scene: Mapping[str, Any]) -> dict[str, Any]:
    """Give old fixture shots their equivalent free-scene choices."""
    if "on_screen" not in scene:
        defaults = (
            PRODUCT_SHOT
            if not any(
                scene.get(key) for key in ("text_only", "people", "saved_person_in_shot", "same_as")
            )
            else people_shot_defaults(scene)
            if scene.get("people") or scene.get("saved_person_in_shot")
            else {}
        )
        return defaults | photo_this_way_defaults(scene) | dict(scene)
    text_only = scene["on_screen"] == "text"
    line = scene.get("line")
    choices = {
        "shows": scene["shows"],
        "purpose": scene.get("purpose", "Show this moment in the product's story."),
        "seconds": scene.get("seconds"),
        "start_photo": scene.get("start_photo"),
        "text_only": text_only,
        "product_motion": None if text_only else scene.get("product_motion") or "still",
        "people": [EARLIER_PRESENTER] if scene.get("saved_person_in_shot") else [],
        "speaker": EARLIER_PRESENTER if line and not text_only else None,
        "line": line,
    }
    if "same_as" in scene:
        choices["same_as"] = scene["same_as"]
    if not text_only and not scene.get("saved_person_in_shot") and not scene.get("same_as"):
        choices.update(PRODUCT_SHOT)
    elif scene.get("saved_person_in_shot"):
        choices.update(people_shot_defaults(choices | {"same_as": scene.get("same_as")}))
    photo_choice = (
        {"photo_this_way": scene["photo_this_way"]}
        if "photo_this_way" in scene
        else photo_this_way_defaults(choices)
    )
    return choices | photo_choice


def free_plan_from(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Submit reused fixtures as producer tool arguments with free scenes and a named cast."""
    supplied = dict(arguments)
    person = supplied.pop("person", None)
    voice = supplied.pop("voice", None)
    if person or voice:
        supplied.setdefault(
            "cast",
            [
                {
                    "name": EARLIER_PRESENTER,
                    "gender": "woman",
                    "looks": "",
                    "voice": voice or "",
                    "age": "early thirties",
                }
                | (person or {})
            ],
        )
    supplied["scenes"] = [free_scene_from(scene) for scene in supplied["scenes"]]
    supplied.setdefault("idea", "Show how the product fits into the shop owner's customer's day.")
    supplied.setdefault("key_moment", 1)
    return with_plan_detail(supplied)


def with_plan_detail(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Fill write-plan boxes while leaving shared edit and add scene fixtures alone."""
    scene_detail = {"hands": "no people", "words_on_screen": "none", "carries": "nothing"}
    supplied = {
        "message": "The product makes the morning feel familiar.",
        "place": "per shot:",
        "riskiest_shot": "none",
        "product_container": "no",
    } | dict(arguments)
    supplied["scenes"] = [
        scene_detail | photo_this_way_defaults(scene) | scene for scene in supplied["scenes"]
    ]
    return supplied


def write_through_chat(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    link: str,
    arguments: dict[str, Any],
    *,
    target_seconds: int | None = None,
    owner_request: str = "",
) -> None:
    fake_model.respond("check_page", READABLE)
    producer.told(
        f"Plan an ad for {link}\n\n{owner_request}".strip(),
        ("read_page", {"link": link, "target_seconds": target_seconds}),
        ("write_plan", free_plan_from(arguments)),
        "Here is the plan.",
    )


def test_the_producer_saves_a_mixed_plan_without_a_separate_planner(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    mixed = [
        MIXED_SCENES[0] | {"photo_this_way": 2},
        free_scene_from(MIXED_SCENES[1]) | {"hands": "A hand sets the mug on the table."},
        free_scene_from(MIXED_SCENES[2]) | {"hands": "Both hands wrap around the mug."},
    ]
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=mixed))

    assert results_of("write_plan")[-1].startswith(
        "Saved 3 scenes with a total scene length of 14.5 seconds."
    )
    assert people_scenes_in(results_of("write_plan")[-1]) == [2, 3]
    answer = results_of("write_plan")[-1]
    _, closing = split_picture_answer(answer)
    _, _, shots = closing.partition(BEFORE_PICTURES)
    assert shots.strip().splitlines() == [
        f"Scene 1: {real_pictures.KEEP_SHOT.format(number=2)}",
        f"Scene 2: {real_pictures.GUESS_SHOT}",
        f"Scene 3: {real_pictures.EXACT_SHOT.format(number=2)}",
        LAST_RESORT_FACT,
    ]
    assert answer.endswith(LAST_RESORT_FACT)
    assert answer.count(LAST_RESORT_FACT) == 1

    assert "plan_ad" not in paid_for()
    job = Job.objects.get()
    assert job.status == Job.Status.PLANNED
    assert job.cast == free_plan_from(plan())["cast"]
    assert job.idea == free_plan_from(plan())["idea"]
    assert job.music_mood == "Soft acoustic guitar"
    assert job.product_option == "350 ml"
    assert job.product_colour == "green"
    assert job.product_photos == [1, 2]
    assert job.end_card == {}
    saved_call = ToolCall.objects.get(tool="write_plan")
    assert saved_call.form_version == 2
    assert saved_call.arguments["scenes"][0]["photo_this_way"] == 2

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
        ("product", "real_photo", "music", 3.5),
    ]
    assert [scene.shows for scene in scenes] == [each["shows"] for each in MIXED_SCENES]
    assert [scene.people for scene in scenes] == [["presenter"], [], []]
    assert [scene.speaker for scene in scenes] == ["presenter", "presenter", ""]
    assert [scene.photo_this_way for scene in scenes] == ["2", "none", "none"]
    assert all(scene.purpose for scene in scenes)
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
    assert "17.9 seconds" in saved and "6.9 seconds over the 11-second target" in saved
    scenes = list(Job.objects.get().scenes.order_by("number"))
    assert [scene.line for scene in scenes] == [each["line"] or "" for each in MIXED_SCENES]
    assert [scene.seconds for scene in scenes] == [6, 5, 3.5]

    producer.told("Check that plan.", ("run_planning_checks", NO_CHOICES), "I checked the plan.")
    (checked,) = results_of("run_planning_checks")
    assert "6.9 seconds over the 11-second target" in checked
    assert "on screen: product" in checked and "sound: voice over" in checked
    assert "sound: music" in checked
    assert not {"shorten_script", "shorten_line", "lengthen_line"} & {
        request.purpose for request in fake_model.asked
    }


def test_a_short_spoken_line_does_not_block_music_or_a_silent_shot(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    # A stored plan can contain a short line from before the checked plan form.
    Scene.objects.filter(number=1).update(line="For you.", seconds=5)
    request = "Check the ad and start its silent shot."

    producer.told(
        request,
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {}),
        draw(3),
        "The silent shot is on its way.",
    )

    assert "4 seconds of speech" in results_of("run_planning_checks")[-1]
    assert results_of("create_music")[-1].startswith("Made the music")
    assert results_of("draw_scene_picture")[-1].startswith("Started scene 3")


def test_a_short_spoken_line_can_be_planned_and_filmed(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    from .test_one_agent_film import film, keep

    settings.QUALITY_CHECKS = False
    short = "For you."
    scene = {**MIXED_SCENES[0], "line": short, "seconds": 5}
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[scene]))
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    fake_model.respond("transcribe_line", {"text": short})
    fake_model.answer_unscripted("produce", lambda _: turn())

    producer.told(
        "Go ahead and film.",
        ("run_planning_checks", NO_CHOICES),
        ("create_person", {"name": EARLIER_PRESENTER}),
        draw(),
        "The picture is underway.",
    )
    producer.steps.run_next()
    producer.told("Film the shot.", film(), "The clip is underway.")
    producer.steps.run_next()
    producer.told("Keep it.", keep(1), "I kept it.")

    assert "4 seconds of speech" in results_of("run_planning_checks")[-1]
    assert Scene.objects.get(number=1).line == short
    assert Scene.objects.get(number=1).status == Scene.Status.FINISHED
    assert "lengthen_line" not in paid_for() and "shorten_line" not in paid_for()


def test_a_changed_silent_shot_on_a_mixed_plan_keeps_its_edit(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    shows = "A hand lifts the mug from the table."

    producer.told(
        "Check the plan and revise scene three.",
        ("run_planning_checks", NO_CHOICES),
        (
            "edit_scene",
            {
                "scene": 3,
                "scene_plan": free_scene_from(MIXED_SCENES[2]) | {"shows": shows},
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
    edited = Job.objects.get().scenes.get(number=3)
    assert (edited.shows, edited.overlay) == (shows, "Hand-thrown")


def test_the_producer_gets_all_plan_problems_without_saving_any_of_the_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    scene = {
        **MIXED_SCENES[2],
        "seconds": 0,
        "saved_person_in_shot": True,
        "start_photo": 90,
    }
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[scene], person=None, voice=None),
    )

    [refusal] = results_of("write_plan")
    assert refusal.startswith("Refused:")
    assert "Choose a cut above zero and at most 15 seconds" in refusal
    assert "The library has no picture 90." in refusal
    assert 'No cast member named "presenter"' in refusal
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
        plan(scenes=[too_long, too_fast, wrong_picture]),
        target_seconds=10,
    )

    (result,) = results_of("write_plan")
    assert "Scene 1: The line takes more than 14 seconds to say." in result
    assert "Scene 3: The library has no picture 90." in result
    assert "Shorten the line or split the scene" in result
    assert Job.objects.get().status == Job.Status.PAGE_READ
    assert not Scene.objects.exists()


def test_a_plan_without_a_usable_product_photo_reports_advice(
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
        ("write_plan", free_plan_from(arguments)),
        ("write_plan", free_plan_from(arguments)),
        "Please send a clear photo.",
    )

    result = results_of("write_plan")[-1]
    assert result.startswith("Saved 3 scenes")
    assert "The library has no usable shop photo of this product" in result
    assert "These findings are advice" in result
    assert not any(
        notice["kind"] == "no_product_photo"
        for notice in api.get(f"/api/sessions/{producer.session_id}/warnings/").json()
    )
    assert Scene.objects.count() == 3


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

    assert results_of("write_plan")[-1].startswith(
        "Saved 1 scene with a total scene length of 3.5 seconds."
    )
    assert split_picture_answer(results_of("write_plan")[-1])[1].splitlines() == [
        BEFORE_PICTURES,
        f"Scene 1: {real_pictures.EXACT_SHOT.format(number=2)}",
    ]
    job = Job.objects.get()
    assert job.cast == []
    assert job.scenes.get().kind == Scene.Kind.SILENT


@pytest.mark.parametrize(("pick", "kept", "usable"), [(0, "Jade", [1, 3]), (2, "all", [1, 2, 3])])
def test_an_unknown_option_cannot_override_the_owners_choice(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    pick: int,
    kept: str,
    usable: list[int],
) -> None:
    fake_model.answer_unscripted(
        product_look.PURPOSE, lambda _: {**LOOK_WRITTEN, "longest_side_mm": 110}
    )
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(calls=[("show_plan_card", {**_option_card(WHICH_STONE), "why": "Page read."})]),
    )
    card = _the_card(api, producer.session_id)
    assert Job.objects.get().product.longest_side_mm == 110
    assert "No real size was found" not in told_text(handoffs("produce")[-1])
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
        turn(calls=[("write_plan", {**free_plan_from(bad), "why": "Plan from the card."})]),
        turn(says="I'll correct the plan."),
    )

    answered = _answer(
        api, producer.session_id, card["id"], choices={"question_1": pick, "plan": 0}
    )
    assert answered.status_code == 201, answered.json()

    (refusal,) = results_of("write_plan")
    assert "Use their choice or leave the option empty to keep it." in refusal
    assert ('Library picture 2 does not show the chosen option, "Jade".' in refusal) == (pick == 0)
    assert "The library has no picture 90." in refusal
    assert not Job.objects.get().scenes.exists()

    producer.told(
        "Go with my choice from the card.",
        (
            "write_plan",
            free_plan_from(
                plan(
                    scenes=[{**drawn, "start_photo": None, "seconds": 7}] * 2,
                    person=None,
                    voice=None,
                    product_option=None,
                    product_photos=usable,
                )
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
        arguments=free_plan_from(plan())
        | {"added": "Show the handle in close-up.", "cut": "Nothing."},
        why="Get the plan ready.",
    )
    checkpoint.arguments["scenes"][2]["hands"] = "Both hands wrap around the mug."
    checkpoint.save(update_fields=["arguments"])
    # The worker stopped after the plan committed, before the loop finished the checkpoint.
    saved = OneAgentWritePlan.model_validate(checkpoint.arguments).run(checkpoint)
    assert not checkpoint.finished
    assert BEFORE_PICTURES not in saved
    job = Job.objects.get()
    scenes_before = list(job.scenes.values_list("pk", flat=True))
    assert job.chosen_plan is not None
    detail_before = job.chosen_plan["plan_detail"]
    assert detail_before["message"] == checkpoint.arguments["message"]
    # The checkpoint and its saved plan were written before the story box existed.
    detail_before.pop("story", None)
    detail_before.update(added="Show the handle in close-up.", cut="Nothing.")
    job.save(update_fields=["chosen_plan"])
    # ... and before the product container box existed.
    del checkpoint.arguments["product_container"]
    checkpoint.save(update_fields=["arguments"])

    fake_model.respond("produce", turn(says="The plan is ready."))
    loop.run(PRODUCER, session)

    checkpoint.refresh_from_db()
    job.refresh_from_db()
    assert checkpoint.finished and checkpoint.answer == "made"
    saved_body, saved_closing = split_picture_answer(saved)
    body, closing = split_picture_answer(checkpoint.result)
    assert body.startswith(saved_body)
    assert closing == saved_closing
    assert people_scenes_in(checkpoint.result) == [3]
    assert job.chosen_plan == {"plan_detail": detail_before}
    producer.told(
        "Save another plan with the same scenes.",
        (
            "write_plan",
            free_plan_from(
                plan(
                    scenes=[
                        {**scene, "same_as": number} for number, scene in enumerate(MIXED_SCENES, 1)
                    ]
                )
            ),
        ),
        "The plan still keeps those scenes.",
    )
    assert "Scene 1 kept earlier scene 1 and its versions." in results_of("write_plan")[-1]
    assert list(Job.objects.get().scenes.values_list("pk", flat=True)) == scenes_before
