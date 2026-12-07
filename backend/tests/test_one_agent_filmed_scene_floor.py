"""Joins report how much planned footage is missing."""

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed
from jobs import notices
from jobs.models import Job, Scene

from .conftest import REVIEW_FIRST_AD, ScriptedProducer, recorded, results_of
from .test_free_scene_plan import free_plan, free_scene
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_producer_assemble import ads, ads_shown, videos_shown

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def one_kept_scene(
    planned: None, producer: ScriptedProducer, fake_model: FakeModel, settings: Settings
) -> None:
    settings.QUALITY_CHECKS = False
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Make the ad.", [draw(1), draw(2), draw(3)])
    producer.steps.run_held()
    producer.told("Start the opening.", film(1))
    producer.steps.run_held()
    producer.told("Keep the opening for the edit.", keep(1))


@pytest.mark.parametrize(
    "the_plan",
    [
        free_plan(
            free_scene(shows="The product sits by the window."),
            free_scene(shows="A hand lifts the product into the light."),
            free_scene(shows="The product is shown against a soft background."),
        ),
    ],
    indirect=True,
)
class TestFilmedSceneFloor:
    def test_the_join_reports_missing_footage_after_unfinished_scenes_are_removed(
        self,
        one_kept_scene: None,
        producer: ScriptedProducer,
        fake_model: FakeModel,
        api: APIClient,
    ) -> None:
        for number in (3, 2):
            fake_model.respond("make_clip", ClipFailed("The filming service could not render."))
            producer.told("Try the next angle.", film(number))
            producer.steps.run_held()
            producer.told(
                "What happened to that angle?",
                (
                    "give_up",
                    {
                        "scene": number,
                        "reason": "The service could not make the clip.",
                        "alternative": "Find another shot that serves the same purpose.",
                    },
                ),
            )
            assert "run ended" in results_of("give_up")[-1]

        producer.told("Is the ad ready?", ("create_music", {}), ("assemble_ad", {}))

        [refusal] = results_of("assemble_ad")
        assert refusal.startswith("Refused:") and "aren't finished" in refusal
        assert "remove_scene" in refusal
        assert not ads()
        assert not ads_shown(api, producer.session_id)
        assert not recorded(api, producer.session_id, kind=notices.TOO_FEW_FILMED_SCENES.name)

        producer.told(
            "Could it work without those angles?",
            ("remove_scene", {"scene": 3}),
            ("remove_scene", {"scene": 2}),
            ("assemble_ad", {}),
            REVIEW_FIRST_AD,
            "Here it is.",
        )
        expected = (
            "1 of 3 planned scenes is filmed. Tell the owner which idea could not be filmed "
            "and why, and offer the closest idea that can be filmed."
        )
        answer = results_of("assemble_ad")[-1]
        assert answer.startswith("Assembled the ad ")
        assert expected in answer
        assert recorded(api, producer.session_id, kind=notices.TOO_FEW_FILMED_SCENES.name) == [
            ("info", expected)
        ]
        [first] = ads()

        producer.told("Check that cut again.", ("assemble_ad", {}))
        reused = results_of("assemble_ad")[-1]
        assert reused.startswith("The ad was already assembled ")
        assert expected in reused
        assert ads() == [first]
        assert recorded(api, producer.session_id, kind=notices.TOO_FEW_FILMED_SCENES.name)[-1] == (
            "info",
            expected,
        )

        producer.told(
            "Try a simpler shot of the same moment.",
            (
                "add_scene",
                {
                    "at": 2,
                    "scene_plan": free_scene(shows="The camera finds the handle in the light."),
                },
            ),
            draw(2),
        )
        producer.steps.run_held()
        producer.told("Film the simpler shot.", film(2))
        producer.steps.run_held()
        producer.told(
            "Show the finished ad.", keep(2), ("assemble_ad", {}), REVIEW_FIRST_AD, "Here it is."
        )

        assert results_of("assemble_ad")[-1].startswith("Assembled the ad")
        assert len(ads_shown(api, producer.session_id)) == 2

    def test_text_only_scenes_count_on_neither_side_of_the_floor(
        self, one_kept_scene: None, producer: ScriptedProducer, api: APIClient
    ) -> None:
        # Start with a text-only scene the owner already requested on a saved ad.
        Scene.objects.filter(number=3).update(
            kind=Scene.Kind.TEXT,
            on_screen="text",
            status=Scene.Status.FINISHED,
            shows="Words on a plain background.",
            seconds=2,
        )
        producer.told(
            "Put ‘Made for daily use’ on my text-only scene.",
            (
                "edit_scene",
                {"scene": 3, "owner_asked": True, "overlay": "Made for daily use"},
            ),
            film(2),
        )
        assert results_of("edit_scene")[-1].startswith("Changed the plan")
        producer.steps.run_held()
        producer.told(
            "Put the ad together.",
            keep(2),
            ("create_music", {}),
            ("assemble_ad", {}),
            REVIEW_FIRST_AD,
            "Here it is.",
        )
        assert results_of("assemble_ad")[-1].startswith("Assembled the ad")
        [first] = ads()
        assert [cut["clip"] is not None for cut in first.cuts] == [True, True, False]

        producer.told("Try a tighter cut.", ("remove_scene", {"scene": 2}), ("assemble_ad", {}))
        assert results_of("assemble_ad")[-1].startswith("Assembled the ad")
        _, second = ads()
        assert [cut["clip"] is not None for cut in second.cuts] == [True, False]

        producer.told(
            "Would another cut work?", ("remove_scene", {"scene": 1}), ("assemble_ad", {})
        )
        assert "0 of 2 planned scenes are filmed" in results_of("assemble_ad")[-1]
        _, _, third = ads()
        assert [cut["clip"] for cut in third.cuts] == [None]
        first_url, second_url, third_url = [
            attached["url"]
            for message in videos_shown(api, producer.session_id)
            for attached in message["attachments"]
            if attached["finished_ad"]
        ]
        assert first_url.endswith(first.file) and second_url.endswith(second.file)
        assert third_url.endswith(third.file)

    def test_a_historical_ad_with_no_saved_count_can_still_be_joined(
        self, one_kept_scene: None, producer: ScriptedProducer, api: APIClient
    ) -> None:
        Job.objects.update(planned_video_scene_count=None)
        producer.told(
            "Review the existing cut.",
            ("remove_scene", {"scene": 3}),
            ("remove_scene", {"scene": 2}),
            ("create_music", {}),
            ("assemble_ad", {}),
            REVIEW_FIRST_AD,
            "Here it is.",
        )

        assert results_of("assemble_ad")[-1].startswith("Assembled the ad")
        assert len(ads_shown(api, producer.session_id)) == 1

    def test_the_owner_can_ask_to_cut_the_plan_to_one_scene(
        self, one_kept_scene: None, producer: ScriptedProducer, api: APIClient
    ) -> None:
        producer.told(
            "Make this a one-scene ad with just the opening.",
            ("remove_scene", {"scene": 3, "owner_asked": True}),
            ("remove_scene", {"scene": 2, "owner_asked": True}),
            ("create_music", {}),
            ("assemble_ad", {}),
            REVIEW_FIRST_AD,
            "Here it is.",
        )

        assert results_of("assemble_ad")[-1].startswith("Assembled the ad")
        assert len(ads_shown(api, producer.session_id)) == 1
