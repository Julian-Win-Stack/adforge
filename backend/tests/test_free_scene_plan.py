"""The one-agent plan accepts free scenes and distinguishes warnings from refusals."""

from collections.abc import Mapping
from typing import Any

import pytest
from django.db import connection
from pytest_django import Settings
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import side_check
from jobs.library import LookFrame, PictureLabel, add_to_library, library_of
from jobs.models import Job, ProducedItem, Scene
from jobs.pace import h3_planned_clip_seconds
from jobs.picture_rules import BEFORE_PICTURES, LAST_RESORT_FACT, PEOPLE_BEFORE_PICTURES
from jobs.plan_form import CLOSE_VIEW_FACT

from .conftest import LABELLED, READABLE, REVIEW_FIRST_AD, ScriptedProducer, results_of
from .test_people_picture_rules import people_scenes_in
from .test_picker_labels import labelled_page  # noqa: F401
from .test_plan_card import WHICH_STONE, _answer, _option_card, _read_with_options, _the_card
from .test_planner_reads_video import video
from .test_write_plan import (
    PRODUCT_SHOT,
    people_shot_defaults,
    photo_this_way_defaults,
    plan,
    with_plan_detail,
    write_through_chat,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def free_scene(**changes: Any) -> dict[str, Any]:
    product = (
        PRODUCT_SHOT
        if not any(
            changes.get(key) for key in ("text_only", "people", "saved_person_in_shot", "same_as")
        )
        else people_shot_defaults(changes)
        if changes.get("people") or changes.get("saved_person_in_shot")
        else {}
    )
    return {
        "purpose": "Show how the product fits in a daily routine.",
        "shows": "The product is used by a window in morning light.",
        "seconds": 5,
        "saved_person_in_shot": False,
        "text_only": False,
        **product,
        **photo_this_way_defaults(changes),
        "product_motion": None if changes.get("text_only") else "still",
        **changes,
    }


def free_plan(*scenes: dict[str, Any], **changes: Any) -> dict[str, Any]:
    arguments = plan(
        **{
            "idea": "Make a familiar moment easier.",
            "key_moment": 1,
            "scenes": list(scenes),
            "person": None,
            "voice": None,
            **changes,
        }
    )
    return with_plan_detail(arguments)


def free_from_checked(scene: Mapping[str, Any]) -> dict[str, Any]:
    """Keep existing one-agent chat fixtures on the free plan schema."""
    return free_scene(
        shows=scene["shows"],
        saved_person_in_shot=scene["saved_person_in_shot"],
        line=scene["line"],
        # These fixtures use the old five-second floor and have no separate source padding.
        seconds=h3_planned_clip_seconds(scene["seconds"], spoken=True),
        start_photo=scene["start_photo"],
        text_only=scene["on_screen"] == "text",
    )


def test_a_moving_product_with_small_print_warns_without_refusing_the_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    fake_model.answer_unscripted(
        "label_photo", lambda _: {**LABELLED, "printed_text": "many words or small print"}
    )
    fake_model.answer_unscripted(
        "mark_product_edges", lambda _: {"edges_cut": ["right"], "whole_product": False}
    )
    shot = free_scene(
        shows="A hand turns the product so its printed side faces the camera.",
        product_motion="moved",
        photo_this_way=1,
    )

    def seen() -> dict[str, object]:
        assert not connection.in_atomic_block
        return {
            "photo_shows": "the front",
            "shot_needs": "the front",
            "unseen_side": False,
            "hidden_state": False,
            "what_hidden": "",
            "why": "The photo shows the printed front.",
        }

    fake_model.respond(side_check.PURPOSE, seen)
    write_through_chat(producer, fake_model, product_page_url, free_plan(shot))

    [answer] = results_of("write_plan")
    assert answer.startswith("Saved 1 scene")
    assert answer.casefold().count("small print can waver") == 1
    assert "Scene 1:" in answer and "findings are advice" in answer
    assert "keep the product still" in answer.casefold() and "read in another shot" in answer
    assert Job.objects.get().scenes.get().product_motion == "moved"
    question = ModelCall.objects.get(purpose=side_check.PURPOSE)
    assert question.handoff["shot"] == shot["shows"]


def test_adding_and_changing_a_moving_scene_warns_about_small_print(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    fake_model.answer_unscripted(
        "label_photo", lambda _: {**LABELLED, "printed_text": "many words or small print"}
    )
    still = free_scene()
    moved = free_scene(
        shows="A person tilts the product towards the light.",
        saved_person_in_shot=True,
        product_motion="moved",
    )
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        free_plan(still, person={"looks": "Long hair", "gender": "woman"}),
    )
    assert "small print can waver" not in results_of("write_plan")[-1].casefold()

    producer.told(
        "Try a different action and add one more shot.",
        ("edit_scene", {"scene": 1, "scene_plan": moved}),
        ("add_scene", {"at": 2, "scene_plan": moved}),
        "I changed the plan.",
    )

    for tool, number in (("edit_scene", 1), ("add_scene", 2)):
        [answer] = results_of(tool)
        assert answer.startswith("Changed the plan:")
        assert f"scene {number}: small print can waver" in answer.casefold()
        assert answer.casefold().count("small print can waver") == 1
        assert people_scenes_in(answer) == [number]
        guide = answer.split(BEFORE_PICTURES)[-1]
        assert guide.startswith(f"\nScene {number}:")
        assert f"Scene {3 - number}:" not in guide
        assert guide.endswith(LAST_RESORT_FACT)
    assert list(Job.objects.get().scenes.values_list("product_motion", flat=True)) == [
        "moved",
        "moved",
    ]

    producer.told(
        "Put a caption on the new shot, add a still shot, and swap the first two shots.",
        ("edit_scene", {"scene": 2, "overlay": "A closer look"}),
        ("add_scene", {"at": 3, "scene_plan": still}),
        ("reorder_scenes", {"order": [2, 1, 3]}),
        ("remove_scene", {"scene": 3}),
        "I updated the plan.",
    )

    overlay = results_of("edit_scene")[-1].casefold()
    assert "scene 2: small print can waver" in overlay
    assert overlay.count("small print can waver") == 1
    assert PEOPLE_BEFORE_PICTURES not in results_of("edit_scene")[-1]
    for tool in ("add_scene", "reorder_scenes", "remove_scene"):
        assert results_of(tool)[-1].startswith("Changed the plan:")
        assert "small print can waver" not in results_of(tool)[-1].casefold()


def test_scene_choices_are_derived_from_the_free_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    request = "Include two text-only scenes."
    text = free_scene(text_only=True, seconds=2)
    wearing = free_scene(
        shows="The person wears the product and speaks.",
        line="I reach for it first thing.",
        saved_person_in_shot=True,
    )
    photo = free_scene(start_photo=1, line="It is there every morning.")
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        free_plan(text, wearing, text, photo, person={"looks": "Dark curls", "gender": "woman"}),
        owner_request=request,
    )

    [saved] = results_of("write_plan")
    assert saved.startswith("Saved 4 scenes")
    assert "advice" in saved.casefold() and "Choose a voice" in saved
    assert "Key moment: scene" in saved
    assert "Does the first second stop the scroll?" not in saved
    tool = next(tool for tool in fake_model.turns_taken[-1].tools if tool.name == "write_plan")
    shape = tool.arguments.model_json_schema()["$defs"]["OneAgentReplannedScene"]["properties"]
    assert not {"on_screen", "starts_from", "sound"} & set(shape)
    assert {"shows", "purpose", "seconds", "text_only", "people", "speaker"} <= set(shape)

    producer.told("Read the current plan.", ("read_ad", {"scene": None}), "Here is the plan.")
    [read] = results_of("read_ad")
    assert all(
        words in read for words in (wearing["line"], photo["line"], "text only", "voice over")
    )
    choices = (
        Job.objects.get()
        .scenes.order_by("number")
        .values_list("kind", "on_screen", "starts_from", "sound")
    )
    assert list(choices) == [
        (Scene.Kind.TEXT, "text", "drawn", "music"),
        (Scene.Kind.TALKING, "talking", "drawn", "speaking"),
        (Scene.Kind.TEXT, "text", "drawn", "music"),
        (Scene.Kind.SILENT, "product", "real_photo", "voice_over"),
    ]


def test_the_planning_tools_explain_how_to_get_a_close_view(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, free_plan(free_scene()))

    tools = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    for name, scene in (
        ("write_plan", "OneAgentReplannedScene"),
        ("edit_scene", "FreeScenePlan"),
        ("add_scene", "NewFreeScenePlan"),
    ):
        distance = tools[name].arguments.model_json_schema()["$defs"][scene]["properties"][
            "distance"
        ]
        assert distance["description"].endswith(f" {CLOSE_VIEW_FACT}")


def test_form_and_service_refusals_give_the_fixes_without_saving_a_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    member = {"name": "Mia", "gender": "woman", "looks": "Dark curls", "voice": ""}
    fake_model.respond("check_page", READABLE)
    producer.told(
        f"Plan an ad for {product_page_url}.",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("write_plan", free_plan(free_scene(seconds=16))),
        ("write_plan", free_plan(free_scene(line="Write " * 18))),
        ("write_plan", free_plan(free_scene(start_photo=999))),
        ("write_plan", free_plan(free_scene(), idea=" ")),
        ("write_plan", free_plan()),
        ("write_plan", free_plan(free_scene(), key_moment=2)),
        ("write_plan", free_plan(free_scene(people=["Mia"]), cast=[member, member])),
        "The plan needs a few fixes.",
    )

    answers = results_of("write_plan")
    assert all(answer.startswith("Refused:") and answer.count("?") == 0 for answer in answers)
    assert "Choose a cut above zero and at most 15 seconds" in answers[0]
    assert "At most 14 words fit" in answers[1] and "Shorten the line" in answers[1]
    assert "no picture 999" in answers[2] and "Use an existing library number" in answers[2]
    assert "idea box" in answers[3]
    assert "Add a scene" in answers[4]
    assert "Key moment: Choose scene 1" in answers[5]
    assert "Give every cast member a different name" in answers[6]
    assert not Job.objects.get().scenes.exists()


@pytest.mark.parametrize("explicit", [False, True])
def test_photo_mismatch_is_advice_until_the_product_option_is_chosen_by_the_owner(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    labelled_page: str,  # noqa: F811
    api: APIClient,
    explicit: bool,
) -> None:
    directions = _option_card(WHICH_STONE, one_agent=True)
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        ("write_plan", free_plan(free_scene(), product_option="Jade", product_photos=[2])),
        turn(calls=[("show_plan_card", {**directions, "why": "Page read."})]),
    )
    [first] = results_of("write_plan")
    assert first.startswith("Saved 1 scene")
    assert 'does not show the chosen option, "Jade"' in first and "findings are advice" in first
    assert '"Rose quartz"' in first
    card = _the_card(api, producer.session_id)
    fake_model.respond("produce", turn(says="I will use Jade."))
    choices = {"plan": 0, "length": 1}
    if explicit:
        choices["question_1"] = 0
    picked = _answer(api, producer.session_id, card["id"], choices=choices)
    assert picked.status_code == 201

    producer.told(
        "Use the option I picked.",
        (
            "write_plan",
            free_plan(free_scene(), ad=2, product_option="Rose quartz", product_photos=[1]),
        ),
        ("write_plan", free_plan(free_scene(), ad=2, product_option="Jade", product_photos=[2])),
        "Use the Jade option and its photos.",
    )
    _, option, photo = results_of("write_plan")
    if explicit:
        assert option.startswith("Refused:") and "Use their choice" in option
        assert photo.startswith("Refused:") and "Choose a photo of the shop owner's option" in photo
    else:
        assert option.startswith("Saved 1 scene") and "findings are advice" in option
        assert photo.startswith("Saved 1 scene") and "findings are advice" in photo


def test_a_free_plan_saves_an_option_without_a_tagged_shop_photo(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
) -> None:
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz", "Set of two"],
        # The third photo is usable for any option, but shows no single option itself.
        ("write_plan", free_plan(free_scene(), product_option="Set of two", product_photos=[3])),
        "I checked the plan.",
    )

    [answer] = results_of("write_plan")
    assert answer.startswith("Saved 1 scene")
    assert 'No usable shop photo shows "Set of two"' not in answer
    job = Job.objects.get()
    assert job.product_option == "Set of two" and job.product_photos == [3]
    assert job.scenes.count() == 1

    producer.told(
        "Please use one of the photographed options.",
        ("write_plan", free_plan(free_scene(), product_option="Jade", product_photos=[2, 3])),
        "Here is the plan.",
    )

    saved = results_of("write_plan")[-1]
    assert saved.startswith("Saved 1 scene")
    assert 'does not show the chosen option, "Jade"' in saved and "findings are advice" in saved
    assert "Key moment: scene" in saved
    assert "Does the first second stop the scroll?" not in saved
    saved_job = Job.objects.get(pk=job.pk)
    assert saved_job.product_option == "Jade" and saved_job.product_photos == [2, 3]
    assert saved_job.scenes.count() == 1


def test_the_owners_option_can_come_from_a_page_video_still(
    producer: ScriptedProducer,
    api: APIClient,
    labelled_page: str,  # noqa: F811
) -> None:
    options = ["Jade", "Rose quartz", "Set of two"]
    _read_with_options(producer, labelled_page, options, "I read the page.")
    job = Job.objects.get()
    page_video = video(job, 1, transcript="")
    add_to_library(
        job,
        library_of(job)[0].file,
        PictureLabel(
            kind="state",
            side="front",
            alone="yes",
            colour="green",
            option="Set of two",
            label="The two pendants together in the video.",
        ),
        LookFrame(video=page_video.position, second=1),
    )
    question = WHICH_STONE | {"choices": options, "product_options": options, "pick": 2}
    producer.told("Show me ideas.", turn(calls=[("show_plan_card", _option_card(question))]))
    card = _the_card(api, producer.session_id)
    producer.fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "write_plan",
                    free_plan(free_scene(), product_option="Set of two", product_photos=[3]),
                )
            ]
        ),
        turn(says="The plan is ready."),
    )
    answer = _answer(
        api, producer.session_id, card["id"], choices={"plan": 0, "length": 1, "question_1": 2}
    )
    assert answer.status_code == 201, answer.content
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    job.refresh_from_db()
    assert job.product_option == "Set of two"


def test_a_scene_edit_can_keep_an_earlier_plan_with_an_unphotographed_option(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
) -> None:
    scene = free_scene()
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz", "Set of two"],
        ("write_plan", free_plan(scene, product_option="Jade", product_photos=[1])),
        "Here is the plan.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    job = Job.objects.get()
    # An earlier free plan could save this option while its photos showed other versions.
    job.product_option = "Set of two"
    job.save(update_fields=["product_option"])

    shows = "A hand turns the product towards the window."
    producer.told(
        "Change what happens in the first scene.",
        ("edit_scene", {"scene": 1, "scene_plan": {**scene, "shows": shows}}),
        "I changed the shot.",
    )

    [answer] = results_of("edit_scene")
    assert answer.startswith("Changed the plan:") and "findings are advice" in answer
    job.refresh_from_db()
    assert job.scenes.get().shows == shows
    assert job.product_option == "Set of two"


def test_old_photo_tags_give_a_way_forward_when_the_page_changes(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
) -> None:
    _read_with_options(producer, labelled_page, ["Jade", "Rose quartz"], "I read the page.")
    product = Job.objects.get().product
    # Reading a changed page can update the available options before the old tags are replaced.
    product.product_options = ["Onyx", "Set of two"]
    product.save(update_fields=["product_options"])

    producer.told(
        "Use the set of two.",
        ("show_plan_card", _option_card(None, "Set of two", one_agent=True)),
        ("write_plan", free_plan(free_scene(), product_option="Set of two", product_photos=[3])),
        "I checked the photos.",
    )

    [card] = results_of("show_plan_card")
    [plan] = results_of("write_plan")
    assert card.startswith("Refused:")
    assert all(option in card for option in ("Set of two", "Jade", "Rose quartz"))
    assert "'all'" in card
    assert plan.startswith("Saved 1 scene")
    assert Job.objects.get().product_option == "Set of two"


def test_scene_edits_return_advice_and_keep_the_changes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    shot = free_scene()
    request = "Add a text-only scene and move it to the start."
    text = free_scene(
        text_only=True,
        seconds=2,
        line="Say this in a text-only scene.",
    )
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        free_plan(
            shot | {"hands": "A hand steadies the product."},
            voice="A calm voice",
            target_seconds=2,
        ),
    )
    producer.told(
        "Leave the opening on screen a second longer and start from the other photo.",
        ("edit_scene", {"scene": 1, "scene_plan": shot | {"seconds": 6, "start_photo": 2}}),
        "The opening is longer and uses the other photo.",
    )
    assert people_scenes_in(results_of("edit_scene")[-1]) == [1]
    producer.told(
        request,
        ("add_scene", {"at": 2, "scene_plan": text}),
        ("reorder_scenes", {"order": [2, 1]}),
        ("edit_scene", {"scene": 2, "scene_plan": shot | {"shows": "Only the mug on the sill."}}),
        ("remove_scene", {"scene": 2}),
        "The words page scene is first.",
    )
    for tool in ("add_scene", "reorder_scenes", "edit_scene", "remove_scene"):
        answer = results_of(tool)[-1]
        assert answer.startswith("Changed the plan:") and "findings are advice" in answer
    assert "seconds over the 2-second target" in results_of("reorder_scenes")[-1].split("advice")[1]
    assert PEOPLE_BEFORE_PICTURES not in results_of("edit_scene")[-1]
    remaining = Job.objects.get().scenes.get()
    assert remaining.kind == Scene.Kind.TEXT and remaining.purpose == text["purpose"]
    producer.told(
        "Replace the last scene.",
        ("remove_scene", {"scene": 1}),
        ("add_scene", {"at": 1, "scene_plan": shot}),
        "The replacement scene is ready.",
    )
    assert results_of("add_scene")[-1].startswith("Changed the plan:")


@pytest.mark.real_ffmpeg
def test_a_saved_presenter_from_an_earlier_plan_still_films_and_joins_with_captions(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    api: APIClient,
) -> None:
    settings.QUALITY_CHECKS = False
    line = "This is how I start my morning."
    scene = free_scene(
        shows="The person speaks while lifting the product and taking a sip.",
        saved_person_in_shot=True,
        line=line,
    )
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        free_plan(
            scene,
            person={"looks": "Dark curls", "gender": "woman"},
            voice="Warm and conversational",
        ),
    )
    # The ad and scene fields as they were stored before named casts.
    job = Job.objects.get()
    job.cast = None
    job.person_gender = "woman"
    job.person_looks = "Dark curls"
    job.person_voice = "Warm and conversational"
    job.save(update_fields=["cast", "person_gender", "person_looks", "person_voice"])
    job.scenes.update(people=None, speaker="")
    producer.told("Read the ad.", ("read_ad", {"scene": None}), "Here is the plan.")
    assert "presenter" in results_of("read_ad")[-1]
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("transcribe_line", {"text": line})
    producer.told(
        "Make the presenter.", ("create_person", {"name": "presenter"}), "Portrait ready."
    )
    producer.told(
        "Draw the first picture.",
        (
            "draw_scene_picture",
            {
                "scene": 1,
                "real_size": "The whole mug, about a palm high.",
                "product_words": "none in view",
                "one_step_because": "no product",
                "description": "Hands hold the product by the window.",
            },
        ),
        "I started its picture.",
    )
    producer.steps.run_next()
    producer.told(
        "Film that shot.",
        ("film", {"scene": 1, "description": scene["shows"], "sounds": "Quiet room tone."}),
        "The scene is filming.",
    )
    producer.steps.run_next()
    producer.told(
        "Show me the ad.",
        (
            "keep_clip",
            {"scene": 1, "try": 1, "still_wrong": "", "key_moment_seconds": [0.8, 1.4]},
        ),
        ("create_music", {}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        "Here's the ad.",
    )
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad")
    ad = Job.objects.get().produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert " ".join(caption["text"] for caption in ad.captions) == line
    messages = api.get(f"/api/sessions/{producer.session_id}/messages/").json()
    assert any(attachment["finished_ad"] for msg in messages for attachment in msg["attachments"])

    narrator = {
        "name": "presenter",
        "looks": "Dark curls",
        "gender": "woman",
        "voice": "Warm and conversational",
    }
    prior = job.scenes.get()
    producer.told(
        "Save the same scene with its named cast.",
        ("write_plan", free_plan(scene | {"same_as": 1}, cast=[narrator])),
        "The existing scene is still in this plan.",
    )
    assert "kept earlier scene 1" in results_of("write_plan")[-1]
    job.refresh_from_db()
    assert job.person_voice == narrator["voice"]
    assert job.scenes.get().pk == prior.pk
