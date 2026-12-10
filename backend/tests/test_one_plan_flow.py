"""The Producer plans and makes an ad through the Ideas card and one free-scene plan."""

import subprocess
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings as django_settings
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import playbooks
from agents.models import ToolCall
from agents.plan_tools import OneAgentReplannedScene
from agents.producer import PRODUCER
from gateway.fake import FakeModel, turn
from gateway.openai_adapter import _tool
from gateway.types import Said, Turn
from jobs import assembly, words_page
from jobs.models import Job, ProducedItem, Scene
from jobs.work import scene_speech

from .conftest import (
    MUG_FRONT,
    READABLE,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    handoffs,
    paid_for,
    results_of,
    scripted_turns,
)
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_plan_card import CARD, _answer, _the_card
from .test_write_plan import MIXED_SCENES, free_plan_from, plan, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_the_live_producer_only_offers_the_free_scene_plan() -> None:
    tools = {tool.name for tool in PRODUCER.tools}
    assert {"show_plan_card", "write_plan", "set_cut_windows", "write_words_page"} <= tools
    assert tools.isdisjoint(
        {"plan_ad", "choose_ad_style", "plan_product_shots", "make_up_a_person"}
    )


@pytest.mark.parametrize(
    ("place", "look", "saved_look"),
    [
        ("  A kitchen window at dawn.  ", "", "Place: A kitchen window at dawn."),
        (
            "Per shot: warm light, soft shadows",
            "Gentle motion.",
            "Gentle motion. Every shot keeps: warm light, soft shadows.",
        ),
        (
            "a kitchen window",
            "A KITCHEN WINDOW, with side light.",
            "A KITCHEN WINDOW, with side light.",
        ),
    ],
)
def test_the_approved_plan_saves_and_returns_its_story_with_the_scene_detail(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    place: str,
    look: str,
    saved_look: str,
) -> None:
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        turn(calls=[("show_plan_card", CARD)]),
    )
    card = _the_card(api, producer.session_id)
    fake_model.respond("produce", turn(says="I will plan your choice."))
    assert _answer(api, producer.session_id, card["id"], use_picks=True).status_code == 201
    job = Job.objects.get()
    chosen = job.chosen_plan
    assert chosen and not job.scenes.exists()
    arguments = free_plan_from(plan(person=None, voice=None, scenes=[MIXED_SCENES[2]]))
    story = "From zero to three seconds, two hands warm around the mug."
    arguments.update(
        story=f"  {story}  ",
        message="  Something familiar makes the rush feel manageable.  ",
        place=place,
        riskiest_shot="  none  ",
        look=look,
    )
    arguments["scenes"][0].update(
        hands="  no people  ", words_on_screen="  none  ", carries="  The mug beside the keys.  "
    )
    producer.told("Plan that choice.", ("write_plan", arguments), "The plan is ready.")

    [saved] = results_of("write_plan")
    assert saved.startswith("Saved 1 scene")
    assert story in saved
    assert "a container holds or hides the product" not in saved
    assert "Does the first second stop the scroll?" not in saved
    job.refresh_from_db()
    assert job.look == saved_look
    assert job.chosen_plan == chosen | {
        "plan_detail": {
            "story": story,
            "message": "Something familiar makes the rush feel manageable.",
            "place": place.strip(),
            "riskiest_shot": "none",
            "product_container": "no",
            "scenes": [
                {
                    "hands": "no people",
                    "words_on_screen": "none",
                    "carries": "The mug beside the keys.",
                }
            ],
        }
    }
    offered = next(spec for spec in fake_model.turns_taken[-1].tools if spec.name == "write_plan")
    schema: dict[str, Any] | None = _tool(offered)["parameters"]
    assert schema is not None
    order = list(schema["properties"])
    assert order[:5] == ["story", "message", "place", "riskiest_shot", "product_container"]
    assert order.index("look") < order.index("scenes") < order.index("cast")
    assert {"story", "message", "place", "riskiest_shot", "product_container"} <= set(
        schema["required"]
    )
    container = schema["properties"]["product_container"]
    assert "gift box, bag, wrapping" in container["description"]
    assert "own bag or case" in container["description"]
    assert not {"added", "cut"}.intersection(order)
    scene = schema["$defs"]["OneAgentReplannedScene"]
    assert {"hands", "words_on_screen", "carries"} <= set(scene["required"])


def test_blank_plan_detail_boxes_refuse_without_saving_the_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        turn(calls=[("show_plan_card", CARD)]),
    )
    card = _the_card(api, producer.session_id)
    fake_model.respond("produce", turn(says="I will plan your choice."))
    assert _answer(api, producer.session_id, card["id"], use_picks=True).status_code == 201
    job = Job.objects.get()
    original_choice, original_look = job.chosen_plan, job.look
    good = free_plan_from(plan(person=None, voice=None, scenes=[MIXED_SCENES[2]] * 2))
    good.update(
        message="A calm morning.",
        place="A kitchen.",
        riskiest_shot="none",
    )
    for scene in good["scenes"]:
        scene.update(hands="no people", words_on_screen="none", carries="nothing")
    top = ("message", "place", "riskiest_shot", "product_container")
    per_scene = ("hands", "words_on_screen", "carries")
    producer.told(
        "Work out the details for my ad.",
        *(
            ("write_plan", good | {box: None if box == "product_container" else " \t "})
            for box in top
        ),
        *(
            ("write_plan", good | {"scenes": [good["scenes"][0], good["scenes"][1] | {box: " "}]})
            for box in per_scene
        ),
        "The plan needs complete detail.",
    )
    expected = [f"the {box} box is blank." for box in top]
    expected.extend(f"Scene 2: the {box} box is blank." for box in per_scene)
    for answer, phrase in zip(results_of("write_plan"), expected, strict=True):
        assert answer.startswith("Refused:") and phrase in answer
    job.refresh_from_db()
    assert not job.scenes.exists()
    assert job.chosen_plan == original_choice and job.look == original_look


GIFT_BOX_FACTS = (
    "picture model knows no sizes",
    "product's real size",
    "real_size box",
    "person holding it",
    "video model makes up whatever the starting picture doesn't show",
    "already in the starting picture",
)


def test_a_plan_with_a_container_holding_the_product_gets_the_gift_box_advice(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        turn(calls=[("show_plan_card", CARD)]),
    )
    card = _the_card(api, producer.session_id)
    fake_model.respond("produce", turn(says="I will plan your choice."))
    assert _answer(api, producer.session_id, card["id"], use_picks=True).status_code == 201
    first = free_plan_from(plan(person=None, voice=None, scenes=[MIXED_SCENES[2]]))
    kept = free_plan_from(plan(person=None, voice=None, scenes=[MIXED_SCENES[2] | {"same_as": 1}]))
    producer.told(
        "Plan that choice as a gift.",
        ("write_plan", first | {"product_container": "yes"}),
        "The plan is ready.",
    )
    producer.told("Now without the gift wrap.", ("write_plan", kept), "Replanned.")
    producer.told(
        "Wrap it again.", ("write_plan", kept | {"product_container": "yes"}), "Replanned."
    )

    gift, plain, gift_again = results_of("write_plan")
    for answer in (gift, gift_again):
        assert all(fact in answer for fact in GIFT_BOX_FACTS)
    assert not any(fact in plain for fact in GIFT_BOX_FACTS)
    assert "a container holds or hides the product" not in plain
    stored = list(ToolCall.objects.filter(tool="write_plan").order_by("created_at"))
    assert [call.result for call in stored] == [gift, plain, gift_again]
    chosen = Job.objects.get().chosen_plan
    assert chosen and chosen["plan_detail"]["product_container"] == "yes"


def test_the_producer_gets_the_ad_types_guide_for_ideas_planning_and_music(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    ad_types = playbooks.read("ad-types")
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        turn(calls=[("show_plan_card", {**CARD, "why": "Give the owner ideas to choose from."})]),
    )
    producer.told("Read the guide.", ("read_tips", {"name": "ad-types"}), "I have the guide.")
    assert results_of("read_tips") == [ad_types]

    brief = "A 20-second instrumental track, 100 BPM, light drums and piano, lift at the reveal."
    fake_model.respond(
        "produce",
        *scripted_turns(
            ("write_plan", free_plan_from(plan(scenes=[MIXED_SCENES[0]], music_mood=brief))),
            ("run_planning_checks", {}),
            ("create_music", {}),
            "The plan and its music are ready.",
        ),
    )

    # The owner fixes 15 seconds, so this one-scene plan is not held to its own length.
    answered = _answer(
        api,
        producer.session_id,
        _the_card(api, producer.session_id)["id"],
        choices={"plan": 0, "length": 1},
    )

    assert answered.status_code == 201, answered.json()
    assert Job.objects.get().status == Job.Status.READY_TO_RENDER
    assert len(handoffs("make_music")) == 1

    producer.told(
        "Replace the music with something quieter.",
        ("create_music", {"mood": "A quiet instrumental track with soft guitar and brushes."}),
        "The replacement track is ready.",
    )

    assert len(handoffs("make_music")) == 2


@pytest.mark.real_ffmpeg
def test_the_owner_goes_from_a_link_through_ideas_and_one_mixed_plan_to_the_ad(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False

    def draw_layer(
        html: str, *, output: Path, seconds: float, **_: Any
    ) -> words_page.Drawing[words_page.Draft]:
        subprocess.run(
            [
                django_settings.FFMPEG,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=black@0:s={assembly.FRAME_WIDTH}x{assembly.FRAME_HEIGHT}:r={assembly.FRAME_RATE},format=argb",
                "-t",
                str(seconds),
                "-c:v",
                "qtrle",
                str(output),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        return words_page.Drawing(words_page.Draft(output, {0.0: MUG_FRONT}, ("Stoneware Mug",)))

    monkeypatch.setattr(words_page, "draw_words_draft", draw_layer)
    approved = {
        **CARD["ideas"][1],
        "opens": "The presenter lifts the mug beside a car cup holder.",
    }
    ideas = {**CARD, "ideas": [CARD["ideas"][0], approved, CARD["ideas"][2]], "ideas_pick": 2}
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        turn(calls=[("show_plan_card", {**ideas, "why": "Present the ideas together."})]),
    )
    assert not Job.objects.get().scenes.exists()
    assert "draw_person" not in paid_for()

    silent = {
        **MIXED_SCENES[2],
        "on_screen": "product",
        "starts_from": "drawn",
        "start_photo": None,
    }
    complete = [{**MIXED_SCENES[0], "shows": approved["opens"]}, MIXED_SCENES[1], silent]
    broken = [{**complete[0], "seconds": 0}, *complete[1:]]

    def plan_from_the_approved_idea(scenes: list[dict[str, Any]]) -> Turn:
        conversation = fake_model.turns_taken[-1].handoff.conversation
        [go] = [
            part.text
            for part in conversation
            if isinstance(part, Said) and "The shop owner gave their go for" in part.text
        ]
        assert approved["title"] in go
        opening = approved["opens"]
        assert opening in go
        arguments = free_plan_from(plan(scenes=[{**scenes[0], "shows": opening}, *scenes[1:]]))
        return turn(calls=[("write_plan", arguments | {"idea": approved["title"]})])

    fake_model.respond("transcribe_line", *({"text": scene["line"]} for scene in complete[:2]))
    fake_model.respond(
        "produce",
        *scripted_turns(
            lambda: plan_from_the_approved_idea(broken),
            lambda: plan_from_the_approved_idea(complete),
            ("create_person", {"name": "presenter"}),
            ("run_planning_checks", {}),
            ("create_music", {}),
            [draw(number, description=scene["shows"]) for number, scene in enumerate(complete, 1)],
            "The scenes are being made.",
        ),
    )

    answered = _answer(
        api, producer.session_id, _the_card(api, producer.session_id)["id"], use_picks=True
    )

    assert answered.status_code == 201, answered.json()
    refused, saved = results_of("write_plan")
    assert "Scene 1" in refused and "Choose a cut above zero" in refused
    assert saved.startswith("Saved 3 scenes")
    assert ToolCall.objects.filter(tool="write_plan").values("read_up_to").distinct().count() == 1
    assert all(answer.startswith("Started scene") for answer in results_of("draw_scene_picture"))

    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.steps.run_held()
    producer.told("Film the three scenes.", [film(number) for number in (1, 2, 3)], "Filming.")
    producer.steps.run_held()
    html = '<p data-start="end-card:start" style="position:absolute;top:220px">Stoneware Mug</p>'
    producer.told(
        "Keep these clips and show me the ad.",
        [keep(number) for number in (1, 2, 3)],
        ("set_cut_windows", {}),
        ("write_words_page", {"html": html}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        "Here's your ad.",
    )
    kept = results_of("keep_clip")
    assert len(kept) == 3
    for number, answer in enumerate(kept, 1):
        assert answer.startswith(f"Kept try 1 for scene {number}.\nClean all the way.")
    assert playbooks.read("edit") in kept[-1]

    job = Job.objects.get()
    assert (job.chosen_plan or {})["idea"] == {**approved, "seconds": 15}
    assert job.scenes.get(number=1).shows == approved["opens"]
    assert list(job.scenes.values_list("status", flat=True)) == [Scene.Status.FINISHED] * 3
    assert job.words_page is not None and job.words_page["html"] == html
    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert [cut["sounded"] for cut in ad.cuts] == [True, True, False]
    assert len(ad.cuts) == 3 and ad.captions
    assert "plan_ad" not in paid_for()
    assert not ToolCall.objects.filter(tool__in=["plan_ad", "choose_ad_style"]).exists()


def test_two_ads_use_their_own_person_voice_and_music(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    settings.QUALITY_CHECKS = False
    first = plan(scenes=[MIXED_SCENES[0]], music_mood="Gentle acoustic guitar")
    write_through_chat(producer, fake_model, product_page_url, first)
    one = Job.objects.get()
    assert one.session is not None
    two = Job.start(one.session)
    second = plan(
        scenes=[MIXED_SCENES[0]],
        person={"looks": "Short silver hair", "gender": "man"},
        voice="A bright steady voice",
        music_mood="Brisk soft piano",
    )

    producer.told(
        "Use a different person, voice, and music in the second ad.",
        ("write_plan", free_plan_from(second) | {"ad": 2}),
        ("run_planning_checks", {"ad": 1}),
        ("run_planning_checks", {"ad": 2}),
        ("create_person", {"ad": 1, "name": "presenter"}),
        ("create_person", {"ad": 2, "name": "presenter"}),
        ("create_music", {"ad": 1}),
        ("create_music", {"ad": 2}),
        "They each have their own sound and presenter.",
    )

    one.refresh_from_db()
    two.refresh_from_db()
    assert one.cast == free_plan_from(first)["cast"]
    assert two.cast == free_plan_from(second)["cast"]
    assert scene_speech(one.scenes.get())[0] == "a woman's voice. Warm, quiet and unhurried"
    assert scene_speech(two.scenes.get())[0] == "a man's voice. A bright steady voice"
    for kind in (ProducedItem.Kind.PORTRAIT, ProducedItem.Kind.MUSIC):
        assert one.produced.get(kind=kind).file != two.produced.get(kind=kind).file
    assert one.music_mood == "Gentle acoustic guitar"
    assert two.music_mood == "Brisk soft piano"

    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("transcribe_line", {"text": MIXED_SCENES[0]["line"]})
    producer.told("Draw the second ad first.", draw(ad=2), "Drawing the second ad.")
    producer.steps.run_next()
    producer.told("Film the second ad first.", film(ad=2), "Filming the second ad.")
    producer.steps.run_next()
    producer.told("Keep the take.", keep(1, ad=2), "I kept it.")

    assert one.scenes.get().status != Scene.Status.FINISHED
    assert two.scenes.get().status == Scene.Status.FINISHED


@pytest.mark.parametrize("the_plan", [free_plan_from(plan())], indirect=True)
def test_the_shared_plan_fixture_uses_the_producers_form(planned: None) -> None:
    [answer] = results_of("write_plan")
    assert answer.startswith("Saved 3 scenes")
    assert not ToolCall.objects.filter(tool="plan_ad").exists()
    assert "plan_ad" not in paid_for()


ROOM_FOR_WORDS_FACTS = (
    "drawn over the finished footage and cannot move the product",
    "product in the middle",
    "place the product so an empty area is left for its line",
    "say where in the picture request",
    "strips the apps cover",
)


def test_a_plan_with_on_screen_words_says_which_shots_need_room_for_them(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        turn(calls=[("show_plan_card", CARD)]),
    )
    card = _the_card(api, producer.session_id)
    fake_model.respond("produce", turn(says="I will plan your choice."))
    assert _answer(api, producer.session_id, card["id"], use_picks=True).status_code == 201
    three = [MIXED_SCENES[2]] * 3
    worded = free_plan_from(plan(person=None, voice=None, scenes=three))
    worded["scenes"][0]["words_on_screen"] = "Made for slow mornings"
    worded["scenes"][1]["words_on_screen"] = "none"
    worded["scenes"][2]["words_on_screen"] = "Yours every day"
    plain = free_plan_from(plan(person=None, voice=None, scenes=three))
    producer.told("Plan that choice.", ("write_plan", worded), "The plan is ready.")
    producer.told("Now without words.", ("write_plan", plain), "Replanned.")

    with_words, without_words = results_of("write_plan")
    assert all(fact in with_words for fact in ROOM_FOR_WORDS_FACTS)
    assert '- Scene 1: "Made for slow mornings"' in with_words
    assert '- Scene 3: "Yours every day"' in with_words
    assert '- Scene 2: "' not in with_words
    assert "the top 15%, the bottom 20% and the right 10%" in with_words
    assert not any(fact in without_words for fact in ROOM_FOR_WORDS_FACTS)


def test_the_plan_words_box_says_a_shot_with_words_needs_room_in_its_picture() -> None:
    box = OneAgentReplannedScene.model_fields["words_on_screen"].description
    told = " ".join((box or "").split())
    assert "drawn over the finished footage and cannot move the product" in told
    assert "needs an empty area for them in its picture" in told
