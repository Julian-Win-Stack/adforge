"""Scene abilities the Producer can use without a separate scene agent."""

from collections.abc import Callable
from pathlib import Path

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge.retry import OutsideServiceDown
from agents import tasks
from agents.scene_agent.draw_starting_picture import SHOP_MODEL_PROMPT
from gateway.fake import FakeModel, turn
from gateway.types import BlockedBySafetyFilter
from jobs import library
from jobs.models import Job, ProducedItem

from .conftest import (
    REVIEW_FIRST_AD,
    HeldSteps,
    ScriptedProducer,
    WorkerStopped,
    handoffs,
    recorded,
    results_of,
)
from .library_photos import label, page_photo
from .test_broll_sent_list_end_to_end import page_with_a_video  # noqa: F401
from .test_free_scene_plan import free_from_checked, free_plan, free_scene
from .test_one_agent_film import film, keep, product_plan, write_through_chat
from .test_one_agent_scene_pictures import draw, recent_results
from .test_owner_video_purpose import send_video
from .test_picker_labels import labelled_page  # noqa: F401
from .test_producer_broll import calling
from .test_product_videos import picks_videos  # noqa: F401
from .test_reference_ads import (
    LABEL,
    TOOL,
    TRANSCRIBE,
    answer,
    breakdown_turn,
    speaking_ad,  # noqa: F401
)
from .test_reference_shots import video
from .test_scene_pictures import PICTURE_PASSES
from .test_scene_reference import video_scene_ready  # noqa: F401
from .test_write_plan import write_through_chat as write_free_plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.fixture
def planned(page_read: str, fake_model: FakeModel, say: Callable[..., None]) -> None:
    scenes = [free_from_checked(scene) for scene in product_plan()["scenes"]]
    calling(fake_model, say, ("write_plan", free_plan(*scenes)))
    assert results_of("write_plan")[-1].startswith("Saved 2 scenes")


@pytest.fixture
def two_shots(tmp_path: Path) -> Path:
    return video(tmp_path / "silent.mp4", ("black", 2.5), ("white", 2.5))


def test_filming_with_a_watched_video_uses_example_pictures_and_names_each_limit(
    video_scene_ready: None,  # noqa: F811
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    calling(fake_model, say, ("set_references", {"scene": 2, "piece": {"video": 1, "moment": 1}}))
    calling(
        fake_model,
        say,
        film(2, picture=1, examples=[1], seconds=7),
        film(2, examples=list(range(1, 11)), seconds=7),
        film(2, seconds=7),
    )
    mixed, too_many, missing = results_of("film")
    assert "Choose either" in mixed
    assert "at most 9 example pictures" in too_many
    assert "Add example pictures or remove the video reference" in missing
    assert not steps.held

    calling(fake_model, say, film(2, examples=[1], seconds=7))
    steps.run_held()
    [sent] = handoffs("make_broll_clip")
    assert sent["starting_picture"] is None
    assert len(sent["example_pictures"]) == 1
    assert len(sent["reference_videos"]) == 1
    assert recent_results(fake_model)[-1].pictures
    [judge] = handoffs("check_clip_references")
    assert any(line.startswith("Image 1:") for line in judge["references"])
    assert any(line.startswith("Video 1:") for line in judge["references"])


def test_an_attached_reference_ad_can_supply_a_filming_moment(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    speaking_ad: bytes,  # noqa: F811
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond(TRANSCRIBE, {"text": "", "words": []})
    fake_model.respond(LABEL, answer())
    breakdown_turn(fake_model)
    send_video(api, producer.session_id, "Make an ad with this camera move.", speaking_ad)
    assert "available as video 1" in results_of(TOOL)[-1]

    producer.told(
        "Use the second movement with our product.",
        ("set_references", {"scene": 1, "piece": {"video": 1, "moment": 2}}),
        film(examples=[1]),
        "The film is underway.",
    )
    producer.steps.run_held()
    [sent] = handoffs("make_broll_clip")
    [piece] = sent["reference_videos"]
    assert piece["start"] == pytest.approx(2.5, abs=0.05)
    assert piece["end"] > piece["start"]
    assert len(sent["example_pictures"]) == 1


def test_the_part_drawn_from_the_owners_words_goes_to_every_scene_that_shows_it(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    part = {
        "what": "the lid",
        "source": "owner's words",
        "looks": "A round wooden lid with a knob.",
    }
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told(
        "Our mug has a round wooden lid with a knob. Show it in both shots.",
        ("set_owner_part", {"scenes": [1, 2], "part": part}),
        [draw(), draw(2)],
        "Both draws are underway.",
    )
    producer.steps.run_held()

    assert len(handoffs("make_part_picture")) == 1
    [item] = [
        item
        for item in library.library_of(Job.objects.get())
        if isinstance(item.source, library.OwnerPart)
    ]
    draws = handoffs("draw_scene_picture")
    assert len(draws) == 2
    assert all(item.file in request["pictures"] for request in draws)


def test_restart_does_not_submit_an_owner_part_draw_with_no_receipt_again(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("make_part_picture", WorkerStopped())
    producer.told(
        "Our mug has a round wooden lid. Show it in the first shot.",
        (
            "set_owner_part",
            {
                "scenes": [1],
                "part": {"what": "lid", "source": "owner's words", "looks": "A round wooden lid."},
            },
        ),
        film(examples=[1]),
    )
    with pytest.raises(WorkerStopped):
        producer.steps.run_next()
    tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()

    assert sum(purpose == "make_part_picture" for purpose, _ in fake_model.edits_asked) == 1
    assert not handoffs("make_broll_clip")
    answer = recent_results(fake_model)[-1].text
    assert "scene 1" in answer.lower() and "receipt" in answer


@pytest.mark.real_ffmpeg
def test_an_example_led_take_can_be_kept_and_joined_after_a_draw(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    settings.QUALITY_CHECKS = False
    proposed = product_plan()
    proposed["scenes"] = proposed["scenes"][:1]
    write_through_chat(producer, fake_model, product_page_url, proposed)
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the frame first.", draw())
    producer.steps.run_held()
    assert recent_results(fake_model)[-1].pictures

    producer.told("Use the product example instead of the drawn frame.", film(examples=[1]))
    producer.steps.run_held()
    [sent] = handoffs("make_broll_clip")
    assert sent["starting_picture"] is None and sent["example_pictures"]
    producer.told(
        "Keep that take and join the ad.",
        keep(1),
        ("create_music", {}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
    )
    assert results_of("keep_clip")[-1].startswith("Kept try 1")
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad")


def test_a_reference_film_reuses_the_product_cutout_and_recolour(
    video_scene_ready: None,  # noqa: F811
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
) -> None:
    original = Job.objects.get().product.library.get(number=1)
    original.alone = "no"
    original.colour = "amber"
    original.save(update_fields=["alone", "colour"])
    fake_model.answer_unscripted("produce", lambda _: turn())
    calling(fake_model, say, ("set_references", {"scene": 2, "piece": {"video": 1, "moment": 1}}))
    calling(fake_model, say, film(2, examples=[1], seconds=7))
    steps.run_held()
    [sent] = handoffs("make_broll_clip")
    items = library.library_of(Job.objects.get())
    cutout = next(item for item in items if item.source == library.ProductOnly(of=1))
    [painted] = [item for item in items if isinstance(item.source, library.Recoloured)]
    assert isinstance(painted.source, library.Recoloured)
    assert painted.source.of == cutout.number
    assert sent["example_pictures"] == [painted.file]


def test_the_draw_sends_the_real_logo_pixels_to_the_picture_model(
    planned: None, fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    calling(fake_model, say, ("create_person", {"name": "presenter"}))
    fake_model.answer_unscripted("produce", lambda _: turn())
    logo = {"shown": True, "description": "A small sun", "image": 1, "box": [250, 250, 750, 750]}
    fake_model.respond("describe_product_logo", logo)
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    calling(fake_model, say, draw(picks=[{"library_item": 1, "take": "The printed side."}]))
    steps.run_held()
    [sent] = handoffs("draw_scene_picture")
    [picture] = recent_results(fake_model)[-1].pictures
    saved = ProducedItem.objects.get(file=picture.key)
    assert saved.sent is not None
    crop = saved.sent["logo"]["crop_file"]
    assert sent["pictures"][-1] == crop
    assert crop != saved.sent["logo"]["source_file"]


def test_the_hard_list_refuses_a_page_how_to_photo_before_a_paid_draw(
    planned: None, fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    job = Job.objects.get()
    job.product.library.filter(number=1).update(kind="how-to", side="none", alone="no")
    fake_model.answer_unscripted("produce", lambda _: turn())
    calling(
        fake_model,
        say,
        draw(picks=[{"library_item": 1, "take": "Copy the motion."}]),
        film(examples=[1]),
    )
    assert "how-to photo" in results_of("draw_scene_picture")[-1]
    assert "Follow its steps in words" in results_of("draw_scene_picture")[-1]
    assert "how-to photo" in results_of("film")[-1]
    assert not steps.held
    assert not handoffs("draw_scene_picture")


def test_a_refused_shop_model_photo_leads_to_a_faceless_alternate(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    scene = free_scene(shows="The shop model lifts the cup by its handle.")
    named = free_scene(shows="Nora lifts the cup by its handle.", people=["Nora"])
    write_free_plan(
        producer,
        fake_model,
        product_page_url,
        free_plan(
            scene,
            named,
            cast=[
                {
                    "name": "Nora",
                    "looks": "Dark curls",
                    "gender": "woman",
                    "voice": "",
                    "age": "early thirties",
                }
            ],
        ),
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    job = Job.objects.get()
    product_only = job.product.library.get(number=1)
    shop_model = page_photo(
        job, label("in-use", "none", "green", "The shop model with the cup.", alone="no")
    )
    original = job.product.library.get(number=shop_model)
    producer.told("Make Nora's picture.", ("create_person", {"name": "Nora"}), turn())
    for scene_number, photo_number in ((1, product_only.number), (2, shop_model)):
        producer.told(
            "Could this photo supply the model?",
            draw(
                scene_number,
                picks=[{"library_item": photo_number, "take": "Model", "whole_shop_model": True}],
            ),
            "The drawing is underway.",
        )
        answer = results_of("draw_scene_picture")[-1]
        assert answer.startswith("Started"), answer
        assert f"Code cleared whole_shop_model for library photo {photo_number}" in answer
        producer.steps.run_held()
        assert SHOP_MODEL_PROMPT not in handoffs("draw_scene_picture")[-1]["prompt"]

    producer.told(
        "Use the person in this photo.",
        draw(
            picks=[
                {"library_item": shop_model, "take": "The shop model.", "whole_shop_model": True},
                {
                    "library_item": product_only.number,
                    "take": "Its shape.",
                    "whole_shop_model": True,
                },
            ]
        ),
        "The drawing is underway.",
    )
    answer = results_of("draw_scene_picture")[-1]
    assert answer.startswith("Started"), answer
    fake_model.respond("draw_scene_picture", BlockedBySafetyFilter("content_policy_violation"))
    producer.steps.run_held()
    assert "faceless person" in recent_results(fake_model)[-1].text
    assert any("safety filter" in text for _, text in recorded(api, producer.session_id))

    producer.told(
        "Keep the action and show a hand instead.",
        draw(description="A hand lifts the cup."),
        "The new drawing is underway.",
    )
    producer.steps.run_held()
    assert recent_results(fake_model)[-1].pictures
    first, alternate = handoffs("draw_scene_picture")[-2:]
    assert original.file in first["pictures"]
    assert original.file not in alternate["pictures"]
    assert product_only.file in alternate["pictures"]


def test_see_opens_a_library_photo_and_a_watched_moment_in_the_same_chat(
    video_scene_ready: None,  # noqa: F811
    fake_model: FakeModel,
    say: Callable[..., None],
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    calling(
        fake_model,
        say,
        ("see", {"what": "library_item", "scene": None, "number": 1}),
        ("see", {"what": "library", "scene": 2, "number": 1, "video": 1}),
    )
    photo_answer, moment_answer = results_of("see")
    assert "library item 1" in photo_answer.lower()
    assert "video 1, moment 1" in moment_answer.lower()


def test_the_owner_can_answer_one_scenes_question_while_another_scene_draws(
    planned: None, fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    calling(fake_model, say, ("create_person", {"name": "presenter"}))
    fake_model.respond(
        "produce",
        turn(calls=[draw(2)]),
        turn(says="Does the lid in scene 1 lift or twist off? I am drawing scene 2 meanwhile."),
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    say("Go ahead with the second scene. Ask me about the lid first.")
    assert len(steps.held) == 1
    steps.run_held()
    built = recent_results(fake_model)[-1]
    assert "Scene 2" in built.text and built.pictures
    assert not results_of("start_scene_agent")

    fake_model.respond(
        "produce", turn(calls=[draw(description="A hand lifts the lid straight off.")])
    )
    say("It lifts straight off.")
    assert len(steps.held) == 1, results_of("draw_scene_picture")[-1]
    steps.run_held()
    built = recent_results(fake_model)[-1]
    assert "Scene 1" in built.text and built.pictures


def test_an_outside_service_failure_names_the_scene_and_leaves_other_work_running(
    planned: None,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
    settings: Settings,
) -> None:
    settings.RETRY_DELAYS_SECONDS = []
    calling(fake_model, say, ("create_person", {"name": "presenter"}))
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("draw_scene_picture", OutsideServiceDown("picture service unavailable"))
    calling(fake_model, say, draw(), draw(2))
    assert len(steps.held) == 2, results_of("draw_scene_picture")
    steps.run_next()
    failed = recent_results(fake_model)[-1]
    assert "scene 1" in failed.text.lower() and "couldn't be made" in failed.text
    assert any("scene 1" in text.lower() for _, text in recorded(api, session_id))
    assert len(steps.held) == 1
    steps.run_held()
    assert recent_results(fake_model)[-1].pictures
