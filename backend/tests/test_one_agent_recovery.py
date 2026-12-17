"""The one-agent Producer has room to try another angle without losing the idea."""

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.one_agent_filming import GIVE_UP_ADVICE, UNCHANGED_THIRD_TRY, retry_advice
from agents.one_agent_scenes import CLIP_LIMIT_REACHED
from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed
from jobs import plan_edits
from jobs.models import Job, Scene

from .conftest import REVIEW_FIRST_AD, ScriptedProducer, handoffs, recorded, results_of
from .test_free_scene_plan import free_from_checked
from .test_idea_feeling import _directions
from .test_one_agent_film import film, keep, product_plan
from .test_one_agent_scene_pictures import draw, recent_results
from .test_plan_card import CARD
from .test_producer_auto_fix import failing
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import with_plan_detail

pytestmark = pytest.mark.django_db(transaction=True)

IDEA = "A familiar morning gets one small improvement."
PURPOSE = "Make the improvement visible at a glance."
FINDING = "The hand briefly moves away from the handle."


def _approved_plan() -> dict[str, object]:
    plan = product_plan()
    plan["idea"] = IDEA
    plan["scenes"] = [
        free_from_checked(scene) | {"purpose": PURPOSE, "seconds": 7} for scene in plan["scenes"]
    ]
    return with_plan_detail(plan)


@pytest.mark.parametrize("change_scene", [False, True], ids=["same-scene", "changed-scene"])
@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_four_tries_keep_the_same_scene_run_and_its_purpose(
    planned: None,
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    change_scene: bool,
) -> None:
    job = Job.objects.get()
    scene = job.scenes.get(number=2)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("check_clip_product", lambda _: failing(FINDING))
    producer.told("Draw the starting picture.", draw(scene.number), "Started the picture.")
    producer.steps.run_held()
    assert "replacement steps in Assembly" not in fake_model.turns_taken[-1].instructions

    for number in range(1, 5):
        if number == 3 and change_scene:
            changed = free_from_checked(plan_edits.scene_plan(scene).model_dump()) | {
                "purpose": PURPOSE,
                "shows": "The product is seen from a closer side angle.",
            }
            producer.told(
                "Try a closer angle.",
                ("edit_scene", {"scene": scene.number, "scene_plan": changed}),
                draw(scene.number, description=changed["shows"]),
                "I changed how the scene is framed.",
            )
            assert results_of("edit_scene")[-1].startswith("Changed the plan")
            producer.steps.run_held()
        producer.told("Film the scene.", film(scene.number), "Started filming.")
        assert results_of("film")[-1].startswith("Started")
        producer.steps.run_held()
        result = recent_results(fake_model)[-1]
        assert f"Try {number}." in result.text
        assert IDEA in result.text and PURPOSE in result.text and FINDING in result.text
        phase = "the scene as written" if number <= 2 else "a different scene with the same purpose"
        assert phase in result.text
        assert (UNCHANGED_THIRD_TRY in result.text) == (number == 3 and not change_scene)

    producer.told("Film once more.", film(scene.number), "I checked the remaining tries.")
    refused = results_of("film")[-1].lower()
    assert (
        refused.startswith("refused") and "keep the best take" in refused and "give up" in refused
    )
    assert len(handoffs("make_broll_clip")) == 4
    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    [card] = [card for card in cards if card["scene"] == scene.number]
    assert len(card["versions"]) == 4
    assert Scene.objects.get(pk=scene.pk).purpose == PURPOSE

    producer.told(
        "Keep the best usable moment.",
        keep(scene.number, **{"try": 1, "still_wrong": FINDING, "clean_seconds": [0, 2.5]}),
        "I kept the usable part of the take.",
    )
    assert results_of("keep_clip")[-1].startswith("Kept try 1")
    assert Scene.objects.get(pk=scene.pk).shows == scene.shows


@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_an_abandoned_scene_can_be_removed_and_is_explained_with_the_ad(
    planned: None,
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw both pictures.", [draw(1), draw(2)], "Started both pictures.")
    producer.steps.run_held()
    producer.told("Film the opening.", film(1), "Started the opening clip.")
    producer.steps.run_held()
    clean = recent_results(fake_model)[-1].text
    assert IDEA not in clean and PURPOSE not in clean

    alternative = "Used the opening to show the same detail"
    producer.told(
        "A shorter cut is fine if you can't make the second scene.",
        keep(1),
        (
            "give_up",
            {
                "scene": 2,
                "reason": "The detail is hard to show from that angle",
                "alternative": alternative,
            },
        ),
        ("remove_scene", {"scene": 2}),
        "The opening carries the detail by itself.",
    )
    assert "run ended" in results_of("give_up")[-1]
    assert "scene 2 removed" in results_of("remove_scene")[-1]
    history = f"/api/sessions/{producer.session_id}/messages/"
    assert all(alternative not in message["text"] for message in api.get(history).json())

    producer.told(
        "Join the shorter ad.",
        ("create_music", {}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        "Here is the ad.",
    )
    shown = api.get(history).json()
    videos = [
        message
        for message in shown
        if any(file.get("finished_ad") for file in message["attachments"])
    ]
    [notice] = [message for message in shown if alternative in message["text"]]
    assert videos and notice["seq"] > videos[-1]["seq"]
    assert any(
        "Scene 2 couldn't be made" in text and alternative in text
        for _, text in recorded(api, producer.session_id)
    )

    producer.told("Try a new angle on the opening.", draw(1), turn())
    producer.steps.run_held()
    fallback = "Keep the earlier opening"
    producer.told(
        "It is fine to return to the original view.",
        (
            "give_up",
            {"scene": 1, "reason": "The new angle hides the handle", "alternative": fallback},
        ),
        ("assemble_ad", {}),
        turn(),
    )
    assert "previous clip" in results_of("give_up")[-1]
    assert results_of("assemble_ad")[-1].startswith(
        ("Assembled the ad", "The ad was already assembled")
    )
    shown = api.get(history).json()
    assert all("Scene 1 couldn't be made" not in message["text"] for message in shown)


@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_a_failed_third_try_still_warns_when_the_scene_did_not_change(
    planned: None, producer: ScriptedProducer, fake_model: FakeModel, settings: Settings
) -> None:
    settings.QUALITY_CHECKS = False
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the opening.", draw(1), turn())
    producer.steps.run_held()
    for _ in range(2):
        producer.told("Film the opening.", film(1), turn())
        producer.steps.run_held()

    fake_model.respond("make_clip", ClipFailed("The render did not finish."))
    producer.told("Try the opening once more.", film(1), turn())
    producer.steps.run_held()

    result = recent_results(fake_model)[-1].text
    assert "The render did not finish." in result
    assert IDEA in result and PURPOSE in result and "try 1 of 2" in result
    assert UNCHANGED_THIRD_TRY in result


def _give_up_opening() -> tuple[str, dict[str, str | int]]:
    return "give_up", {
        "scene": 1,
        "reason": "No take shows the detail.",
        "alternative": "Show the detail in the next filmed scene.",
    }


@pytest.mark.parametrize(
    "shot_change",
    [None, "camera-move", "starting-picture", "description"],
    ids=["after-two-tries", "camera-move", "starting-picture", "description"],
)
def test_giving_up_with_tries_left_is_accepted_and_a_different_shot_is_advised(
    page_read: str,
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    shot_change: str | None,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("check_clip_product", lambda _: failing(FINDING))
    producer.told(
        "Show the ideas.", turn(calls=[("show_plan_card", {**CARD, "ideas": _directions()})])
    )
    producer.told(
        "Go ahead with the product detail idea.",
        ("take_owners_idea", {"idea": None, "idea_number": 2, "option_named": ""}),
    )
    producer.told("Plan that ad.", ("write_plan", _approved_plan()))
    assert "Key moment" in results_of("write_plan")[-1]
    producer.told("Draw a starting picture for the next scene.", draw(2), turn())
    producer.steps.run_held()
    [picture] = recent_results(fake_model)[-1].pictures
    picture_number = int(picture.label.split(" (chat picture")[0].split()[-1])
    for _ in range(2):
        producer.told(
            "Film the opening from this picture.", film(1, picture=picture_number), turn()
        )
        producer.steps.run_held()

    tools = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    assert GIVE_UP_ADVICE in tools["give_up"].description

    if shot_change == "starting-picture":
        producer.told(
            "Draw a view from the side.", draw(1, description="A close side view."), turn()
        )
        producer.steps.run_held()
        [*_, new_picture] = recent_results(fake_model)[-1].pictures
        picture_number = int(new_picture.label.split(" (chat picture")[0].split()[-1])
    if shot_change == "description":
        new_plan = free_from_checked(product_plan()["scenes"][0]) | {
            "purpose": PURPOSE,
            "shows": "A hand slowly turns the product around.",
            "seconds": 7,
        }
        producer.told(
            "Change what happens in the shot.",
            ("edit_scene", {"scene": 1, "scene_plan": new_plan}),
            turn(),
        )
        assert results_of("edit_scene")[-1].startswith("Changed the plan")
    if shot_change is not None:
        producer.told(
            "Try with the camera moving left.",
            film(1, picture=picture_number, description="Move left."),
            turn(),
        )
        assert results_of("film")[-1].startswith("Started")
        producer.steps.run_held()
        same_shot = shot_change == "camera-move"
        assert (UNCHANGED_THIRD_TRY in recent_results(fake_model)[-1].text) == same_shot
        sent = handoffs("make_broll_clip")
        assert (sent[2]["starting_picture"] != sent[1]["starting_picture"]) == (
            shot_change == "starting-picture"
        )
    give_up = _give_up_opening()
    producer.told("Can we carry the detail in the next scene?", give_up, turn())

    answer = results_of("give_up")[-1]
    _, decision = give_up
    assert answer.startswith("Scene 1's run ended without a new clip.")
    assert str(decision["reason"]) in answer and str(decision["alternative"]) in answer
    assert IDEA in answer
    assert Scene.objects.get(number=1).status == Scene.Status.PLANNED
    url = f"/api/sessions/{producer.session_id}/scenes/"
    [card] = [card for card in api.get(url).json() if card["scene"] == 1]
    saved_reason = (
        ToolCall.objects.filter(tool="give_up", answer="made", scene_run__finished_at__isnull=False)
        .values_list("scene_run__reason", flat=True)
        .get()
    )
    assert saved_reason == f"{decision['reason']} Alternative: {decision['alternative']}"
    if shot_change is None:
        assert card["gave_up"] == {
            "reason": decision["reason"],
            "alternative": decision["alternative"],
        }
    assert len(card["versions"]) == (2 if shot_change is None else 3)
    assert all(version["in_ad"] is False for version in card["versions"])
    [notice] = recorded(api, producer.session_id, kind="scene_without_clip")
    assert str(decision["reason"]) in notice[1]


@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_a_service_failure_allows_giving_up_without_a_different_shot(
    planned: None, producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("check_clip_product", lambda _: failing(FINDING))
    producer.told("Draw the opening.", draw(1), turn())
    producer.steps.run_held()
    producer.told("Film the opening.", film(1), turn())
    producer.steps.run_held()
    assert FINDING in recent_results(fake_model)[-1].text

    fake_model.respond("make_clip", ClipFailed("The video service could not make this clip."))
    producer.told("Film the opening again.", film(1), turn())
    producer.steps.run_held()
    assert "Background step failed" in recent_results(fake_model)[-1].text
    producer.told("Find another way to show the detail.", _give_up_opening(), turn())

    assert "run ended without a new clip" in results_of("give_up")[-1]


@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_a_text_only_scene_can_be_changed_back_to_footage(
    planned: None, producer: ScriptedProducer
) -> None:
    footage = free_from_checked(product_plan()["scenes"][1]) | {"purpose": PURPOSE}
    request = "Use a text-only screen instead of video in the second scene."
    words_only = {
        **footage,
        "text_only": True,
        "shows": "The offer appears on plain text.",
    }
    producer.told(
        request,
        ("edit_scene", {"scene": 2, "scene_plan": words_only}),
        turn(),
    )
    assert Scene.objects.get(number=2).kind == Scene.Kind.TEXT

    producer.told(
        "Show the product in the second scene again.",
        ("edit_scene", {"scene": 2, "scene_plan": footage}),
        turn(),
    )
    assert results_of("edit_scene")[-1].startswith("Changed the plan")
    assert Scene.objects.get(number=2).shows == footage["shows"]


@pytest.mark.parametrize("ending", ["give_up", "keep_clip"])
@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_ending_a_run_does_not_give_the_scene_four_more_tries(
    planned: None,
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    ending: str,
) -> None:
    job = Job.objects.get()
    scene = job.scenes.get(number=2)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("check_clip_product", lambda _: failing(FINDING))
    producer.told("Draw the starting picture.", draw(scene.number), "Started the picture.")
    producer.steps.run_held()
    for _ in range(4):
        producer.told("Film the scene.", film(scene.number), "Started filming.")
        producer.steps.run_held()
    assert len(handoffs("make_broll_clip")) == 4

    end = (
        ("give_up", {"scene": scene.number, "reason": "No take shows it", "alternative": "Cut it"})
        if ending == "give_up"
        else keep(scene.number, **{"try": 1, "still_wrong": FINDING, "clean_seconds": [0, 2.5]})
    )
    producer.told("Stop there.", end, "I ended the scene's run.")
    assert not results_of(ending)[-1].startswith("Refused")

    pictures = handoffs("make_starting_picture")
    producer.told("Film it again.", film(scene.number), draw(scene.number), "I tried again.")
    assert CLIP_LIMIT_REACHED in results_of("film")[-1]
    assert CLIP_LIMIT_REACHED in results_of("draw_scene_picture")[-1]
    producer.steps.run_held()
    assert len(handoffs("make_broll_clip")) == 4
    assert handoffs("make_starting_picture") == pictures
    assert any(CLIP_LIMIT_REACHED in text for _, text in recorded(api, producer.session_id))


@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_the_owners_change_opens_four_new_tries_after_the_cap(
    planned: None, producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("check_clip_product", lambda _: failing(FINDING))
    producer.told("Draw the second scene.", draw(2), turn())
    producer.steps.run_held()
    for _ in range(4):
        producer.told("Film the scene.", film(2), turn())
        producer.steps.run_held()
    producer.told("Keep the best one.", keep(2), turn())

    request = "Show the mug closer in scene 2."
    filed = (
        "file_scene_change",
        {
            "product_looks_wrong": False,
            "scene": 2,
            "instruction": "Keep the mug closer during the second shot.",
            "quotes": [request],
            "new_asked_change": request,
        },
    )
    producer.told(
        request,
        filed,
        film(2, owner_asked=True, same_picture_reason="The camera can move closer from this view."),
        turn(),
    )
    assert results_of("film")[-1].startswith("Started")
    producer.steps.run_held()
    assert len(handoffs("make_broll_clip")) == 5


@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_a_new_run_after_a_kept_take_carries_on_the_scene_phases(
    planned: None, producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("check_clip_product", lambda _: failing(FINDING))
    producer.told("Draw the opening.", draw(1), turn())
    producer.steps.run_held()
    for _ in range(2):
        producer.told("Film the opening.", film(1), turn())
        producer.steps.run_held()
    producer.told("Keep it for now.", keep(1), turn())

    producer.told("Film the opening again.", film(1), turn())
    producer.steps.run_held()
    result = recent_results(fake_model)[-1].text
    scene = Scene.objects.get(number=1)
    assert retry_advice(scene, 3) in result
    assert UNCHANGED_THIRD_TRY in result
