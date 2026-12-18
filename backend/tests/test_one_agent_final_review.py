"""The Producer reshapes and reviews the whole ad using its existing scene runs."""

from typing import Any, Never

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import AskedChangeFiling
from gateway.fake import FakeModel, turn
from jobs import assembly, notices
from jobs.models import Job, ProducedItem
from jobs.picture_rules import BEFORE_PICTURES, split_picture_answer

from .conftest import REVIEW_FIRST_AD, ScriptedProducer, ScriptStep, handoffs, results_of
from .test_free_scene_plan import free_scene
from .test_idea_feeling import _directions
from .test_one_agent_asked_changes import file_change
from .test_one_agent_film import film, keep
from .test_one_agent_recovery import IDEA, PURPOSE, _approved_plan
from .test_one_agent_scene_pictures import draw
from .test_plan_card import CARD
from .test_producer_assemble import ads, ads_shown

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.QUALITY_CHECKS = False


@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_scene_changes_only_get_the_whole_ad_reminder_after_go(
    planned: None, producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    assert IDEA not in results_of("write_plan")[-1]
    producer.told("Put a line on the opening.", ("edit_scene", {"scene": 1, "overlay": "Morning"}))
    assert IDEA not in results_of("edit_scene")[-1]

    producer.told(
        "Show me the ideas.",
        turn(calls=[("show_plan_card", {**CARD, "ideas": _directions()})]),
    )
    producer.told(
        "Go ahead with the product detail idea.",
        ("take_owners_idea", {"idea": None, "idea_number": 2, "option_named": ""}),
    )
    chosen = Job.objects.get(number=2).chosen_plan
    assert chosen and chosen["idea"]
    fake_model.answer_unscripted("produce", lambda _: turn())
    approved = {**_approved_plan(), "ad": 2}
    producer.told("Plan that ad.", ("write_plan", approved))
    assert IDEA not in results_of("write_plan")[-1]
    addition = free_scene(purpose=PURPOSE, shows="The mug sits by the kitchen door.")
    producer.told(
        "Reshape the ad.",
        ("edit_scene", {"ad": 2, "scene": 1, "overlay": "Quiet mornings"}),
        ("add_scene", {"ad": 2, "at": 3, "scene_plan": addition}),
        ("remove_scene", {"ad": 2, "scene": 3}),
        ("reorder_scenes", {"ad": 2, "order": [2, 1]}),
        draw(1, ad=2),
    )
    producer.steps.run_held()
    producer.told(
        "Use a simpler plan.",
        (
            "give_up",
            {
                "ad": 2,
                "scene": 1,
                "reason": "The angle hid the mug",
                "alternative": "Use a close-up",
            },
        ),
        ("write_plan", approved),
    )

    plan_result, _ = results_of("write_plan")[-1].rsplit("\n\n", 1)
    assert f"Key moment: scene 1 ({PURPOSE})" in plan_result

    for tool in (
        "edit_scene",
        "add_scene",
        "remove_scene",
        "reorder_scenes",
        "give_up",
        "write_plan",
    ):
        body, picture_guidance = split_picture_answer(results_of(tool)[-1])
        ending = body.split("\n\n")[-1]
        assert IDEA in ending and "whole ad" in ending and "filler" in ending, tool
        if tool == "add_scene":
            assert BEFORE_PICTURES in picture_guidance

    producer.told(
        "Show me the proposed replan first.",
        ("edit_scene", {"ad": 2, "scene": 1, "overlay": "Proposed"}),
    )
    assert "whole ad" not in results_of("edit_scene")[-1]


@pytest.mark.parametrize(
    "outcome",
    [
        "revised",
        "failed-join",
        "exhausted",
        "drawing",
        "interrupted",
        "interrupted-ready",
        "kept-earlier",
    ],
)
@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_final_review_keeps_one_delivery_and_uses_the_same_scene_try_budget(
    planned: None,
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    job = Job.objects.get()
    assert job.chosen_plan is not None
    detail = job.chosen_plan["plan_detail"]
    legacy = outcome == "kept-earlier"
    if legacy:
        del job.chosen_plan["plan_detail"]
        job.save(update_fields=["chosen_plan"])
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw both pictures.", [draw(1), draw(2)])
    producer.steps.run_held()
    producer.told("Film both scenes.", [film(1), film(2)])
    producer.steps.run_held()
    if outcome == "exhausted":
        for _ in range(3):
            producer.told("Film scene two again.", film(2))
            producer.steps.run_held()
    if outcome == "drawing":
        producer.told(
            "Draw a new opening and check if the cut is ready.",
            [keep(1), keep(2)],
            ("create_music", {}),
            draw(1, description="A mug beside the kitchen window."),
            ("assemble_ad", {}),
        )
        assert producer.steps.held
        assert "still" in results_of("assemble_ad")[-1]
        assert ads() == []
        return
    ending: list[ScriptStep] = ["I'll check the cut."]
    if outcome in {"interrupted", "interrupted-ready"}:
        producer.expect_stop()

        def interrupted() -> Never:
            if outcome == "interrupted-ready":
                producer.steps.run_next()
            raise RuntimeError("The model stopped during review")

        ending = [interrupted]
        if outcome == "interrupted-ready":
            ending += [keep(2, **{"try": 2}), ("assemble_ad", {}), "Here is the ad."]
    producer.told(
        "Keep these and review the ad.",
        [keep(1), keep(2)],
        ("create_music", {}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        film(2, description="The light travels across the product from a closer angle."),
        *ending,
    )
    if outcome == "interrupted-ready":
        assert len(ads()) == 2
        [delivery] = ads_shown(api, producer.session_id)
        assert delivery["attachments"][0]["url"].endswith(ads()[-1].file)
        return
    [joined] = results_of("assemble_ad")
    assert IDEA in joined and "Scene 1 has 3 tries left" in joined
    assert "printed design or lettering" not in joined
    if legacy:
        assert "\nLook for words over a face" in joined
        assert "The message:" not in joined
    else:
        message = joined.index(f"The message: {detail['message']}")
        carried = [
            joined.index(f"Scene {number} carries: {scene['carries']}")
            for number, scene in enumerate(detail["scenes"], 1)
        ]
        sound_off = joined.index("First, with the sound off:")
        technical = joined.index("Then look for words over a face")
        assert message < min(carried) <= max(carried) < sound_off < technical
    [first] = ads()

    if outcome == "exhausted":
        assert "Scene 2" in joined and "cannot be re-made" in joined
        assert "All four clip tries" in results_of("film")[-1]
        assert len(handoffs("make_broll_clip")) == 5
        expected = first
    else:
        assert "Scene 2 has 3 tries left" in joined
        assert ads_shown(api, producer.session_id) == []
        if outcome == "failed-join":

            def failed(*args: Any, **kwargs: Any) -> None:
                raise assembly.AssemblyFailed("The revised render failed")

            monkeypatch.setattr(assembly, "join", failed)
        if outcome == "kept-earlier":
            producer.woken(
                (
                    "give_up",
                    {
                        "scene": 2,
                        "reason": "The change made it worse",
                        "alternative": "Use the first take",
                    },
                ),
                ("assemble_ad", {}),
                "Here is the ad.",
            )
            assert "keeps its previous clip" in results_of("give_up")[-1]
            assert all(
                warning["kind"] != notices.SCENE_REPLACED_AFTER_GIVE_UP.name
                for warning in Job.objects.get().ad_warnings
            )
        else:
            producer.woken(keep(2, **{"try": 2}), ("assemble_ad", {}), "Here is the ad.")
            assert results_of("keep_clip")[-1].startswith("Kept try 2")
        assert len(handoffs("make_broll_clip")) == 3
        expected = ads()[-1]
        if outcome == "kept-earlier":
            before, after = (
                ProducedItem.objects.get(
                    pk=next(cut["clip"] for cut in ad.cuts if cut["scene"] == 2)
                )
                for ad in (first, expected)
            )
            assert before.file == after.file
        else:
            assert (expected == first) == (outcome == "failed-join")
    [delivery] = ads_shown(api, producer.session_id)
    assert delivery["attachments"][0]["url"].endswith(expected.file)


@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_first_review_continues_the_owner_run_it_just_kept(
    planned: None, producer: ScriptedProducer, fake_model: FakeModel, api: APIClient
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw both scenes.", [draw(1), draw(2)])
    producer.steps.run_held()
    producer.told("Film the opening.", film(1))
    producer.steps.run_held()
    request = "Show the mug closer in scene 2, please."
    producer.told(request, file_change(request), film(2, owner_asked=True))
    run = AskedChangeFiling.objects.get().runs.get()
    producer.woken(
        [keep(1), keep(2)],
        ("create_music", {}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        film(
            2,
            description="Use a lower angle so the mug stays readable.",
            same_picture_reason="Lower the camera after the first frame to keep the mug readable.",
        ),
        "I will compare the new angle.",
    )
    assert "Scene 2 has 3 tries left" in results_of("assemble_ad")[-1]
    assert results_of("film")[-1].startswith("Started filming")
    assert not ads_shown(api, producer.session_id)
    producer.woken(keep(2, **{"try": 2}), ("assemble_ad", {}), "Here is the ad.")
    assert AskedChangeFiling.objects.get().runs.get().pk == run.pk
    run.refresh_from_db()
    assert run.clips == 2
    assert len(handoffs("make_broll_clip")) == 3
    [delivery] = ads_shown(api, producer.session_id)
    assert delivery["attachments"][0]["url"].endswith(ads()[-1].file)
