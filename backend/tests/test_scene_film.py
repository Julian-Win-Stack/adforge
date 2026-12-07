"""The Producer films its checked picture through the owner's chat."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from gateway.fake import FakeModel, turn

from .conftest import HeldSteps, paid_for, results_of
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_pictures import picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)
FILM: dict[str, Any] = {
    "form": {
        "shot_size": "Close shot",
        "frame_shows": "Hands hold the mug at a desk",
        "product": "The glazed mug",
        "camera": "The phone drifts gently left",
        "beats": ["Tea pours into the mug", "Steam rises"],
        "shows_up_later": "not needed here",
        "small_life": "The fingers shift slightly",
        "lock_line": "The mug keeps its exact shape, colour and printed words",
        "anything_else": "not needed here",
        "after_last_word": "The hand finishes pouring and settles the teapot beside the mug",
    }
}


@pytest.mark.parametrize("scene", [2, 3], ids=["broll", "talking"])
def test_the_producer_adds_the_saved_scene_speech_to_its_film_request(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    scene: int,
) -> None:
    from agents.scene_prompts import LIP_SYNC_LINE, OFF_CAMERA_VOICE
    from jobs.models import Scene

    from .conftest import handoffs
    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw
    from .test_scene_pictures import PICTURE_PASSES

    saved = Scene.objects.get(number=scene)
    description = "Steam curls above the rim as the camera comes closer."
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("transcribe_line", {"text": saved.line})
    calling(fake_model, say, draw(scene))
    steps.run_held()
    calling(fake_model, say, film(scene, description=description))
    steps.run_held()

    [filmed] = handoffs("make_broll_clip")
    prompt = filmed["prompt"]
    assert description in prompt
    assert prompt.count("<d>") == 1
    assert f"<d>[English] {saved.line}</d>" in prompt
    assert (LIP_SYNC_LINE in prompt) is (scene == 3)
    assert (OFF_CAMERA_VOICE in prompt) is (scene == 2)


def test_talking_delivery_is_filmed_as_written_without_a_word_refusal(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from .conftest import handoffs
    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw

    delivery = "She holds the mug beside her face and speaks confidently and precisely."
    calling(fake_model, say, draw(3))
    run(fake_model, steps)
    calling(fake_model, say, film(3, description=delivery))
    run(fake_model, steps)

    (filmed,) = handoffs("make_broll_clip")
    assert delivery in filmed["prompt"]


def test_a_first_clip_is_judged_without_a_description(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
    tmp_path: Path,
) -> None:
    """A clip is kept on its product and pass-through checks alone (#693)."""
    from jobs.models import ProducedItem

    from .conftest import recorded
    from .scene_script import make_scene_clip

    make_scene_clip(fake_model, steps, say)

    assert paid_for().count("make_broll_clip") == 1, results_of("film")
    assert "check_clip_motion" not in paid_for()
    assert "Kept try 1" in results_of("keep_clip")[-1]
    clip = ProducedItem.objects.get(kind="clip", scene__number=2)
    assert clip.ruling is not None and clip.ruling["answers"]["motion"] == []
    assert not [text for _, text in recorded(api, session_id) if "describe" in text]
    card = next(
        row for row in api.get(f"/api/sessions/{session_id}/scenes/").json() if row["scene"] == 2
    )
    assert card["versions"][-1]["verdict"] == "pass"
    assert not card["versions"][-1]["problem"]
    import json

    from evals import grading_page, round_export

    round_export.export_run({"mug": session_id}, tmp_path, "Product check only")
    exported = json.loads((tmp_path / "results.json").read_text())["mug:2"]
    assert exported["tries"][0]["ruling"]["verdict"] == "pass"
    assert exported["tries"][0]["ruling"]["checks"] == {"product": "pass", "pass_through": "pass"}
    assert exported["tries"][0]["judge_saw"] == []
    page = grading_page.page(tmp_path)
    assert "judge: pass" in page
    for retired in ("real_motion", "sudden_change", "does_what_was_ordered", "unreal motion"):
        assert retired not in page


def test_film_without_a_starting_picture_is_refused_without_paying(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    say: Callable[..., None],
) -> None:
    from .test_one_agent_film import film

    calling(fake_model, say, film(2))
    assert "Draw or fit a starting picture" in results_of("film")[0]
    assert "make_broll_clip" not in paid_for()


def test_checked_picture_is_the_only_h3_input_and_judge_sees_its_sources(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from .conftest import handoffs
    from .scene_script import make_scene_clip

    make_scene_clip(fake_model, steps, say)
    sent = handoffs("make_broll_clip")
    assert len(sent) == 1, results_of("film")
    assert sent[0]["starting_picture"]
    assert sent[0]["example_pictures"] == []
    assert sent[0].get("reference_videos", []) == []
    assert sent[0]["prompt_enhancement"] is False
    assert "Kept try 1" in results_of("keep_clip")[-1]
    from gateway.models import ModelCall
    from jobs.models import ProducedItem

    picture = ProducedItem.objects.get(kind="starting_picture", scene__number=2)
    assert picture.sent is not None
    expected = [
        picture.file,
        # The clip judge gets the agent's picks, then the page views the picture was drawn
        # with (#520).
        *[p["file"] for p in picture.sent["photos"] if p.get("library_number") is not None],
    ]
    judge = ModelCall.objects.filter(purpose="check_clip_product").first()
    assert judge is not None
    assert [image["key"] for image in judge.images[: len(expected)]] == expected
    assert len(judge.images) > len(expected)


@pytest.mark.parametrize("check", ["product", "pass_through"])
def test_the_producer_sees_a_failed_clip_check_before_retrying(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    check: str,
) -> None:
    from jobs.models import Scene

    from .test_clip_judge import HANDLE
    from .test_one_agent_film import film, keep
    from .test_one_agent_scene_pictures import draw, recent_results
    from .test_producer_auto_fix import failing

    fault = HANDLE if check == "product" else "The handle passes through the hand."
    answer = (
        failing(fault) if check == "product" else {"answer": "yes", "seconds": [0.4], "what": fault}
    )
    fake_model.respond(f"check_clip_{check}", answer)
    scene = Scene.objects.get(number=2)
    fake_model.respond("transcribe_line", {"text": scene.line}, {"text": scene.line})
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, film(2))
    run(fake_model, steps)
    assert fault in recent_results(fake_model)[-1].text

    calling(fake_model, say, draw(2, description="Frame the actual handle."))
    run(fake_model, steps)
    calling(fake_model, say, film(2, description="The phone tracks the hand."))
    run(fake_model, steps)
    calling(fake_model, say, keep(2, **{"try": 2}))
    assert paid_for().count("make_broll_clip") == 2, results_of("film")
    assert "Kept try 2" in results_of("keep_clip")[-1]


@pytest.mark.parametrize("failed_frame", ["starting", "end"])
def test_worker_restart_collects_the_in_flight_clip_with_its_failed_picture_notice(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
    failed_frame: str,
) -> None:
    from agents import tasks
    from jobs.models import ProducedItem, Scene

    from .conftest import WorkerStopped, recorded
    from .test_one_agent_film import film, keep
    from .test_one_agent_scene_pictures import draw
    from .test_scene_pictures import PICTURE_PASSES

    failed = {**PICTURE_PASSES, "physics": {"passes": False, "says": "The mug floats."}}
    if failed_frame == "starting":
        fake_model.respond("check_scene_picture", failed)
    else:
        fake_model.respond("check_scene_picture", PICTURE_PASSES, failed)

    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    if failed_frame == "end":
        calling(
            fake_model,
            say,
            ("make_end_picture", {"scene": 2, "change": "Fill the mug.", "keep": ["The table"]}),
        )
        run(fake_model, steps)
    selected = ProducedItem.objects.get(kind=f"{failed_frame}_picture", scene__number=2)
    fake_model.respond("collect_clip", WorkerStopped())
    fake_model.respond("transcribe_line", {"text": Scene.objects.get(number=2).line})
    chosen = (
        {"end_picture": selected.pk, "end_picture_reason": "Match the finished result."}
        if failed_frame == "end"
        else {"picture": selected.pk}
    )
    calling(fake_model, say, film(2, **chosen))
    with pytest.raises(WorkerStopped):
        steps.run_held()
    assert paid_for().count("make_broll_clip") == 1
    assert all(
        warning["kind"] != f"failed_{failed_frame}_picture_filmed"
        for warning in api.get(f"/api/sessions/{session_id}/warnings/").json()
    )

    if failed_frame == "end":
        # A newer end picture with the same file must never take the reserved one's place.
        ProducedItem.objects.create(
            job=selected.job,
            scene=selected.scene,
            kind=selected.kind,
            made_from=selected.made_from,
            version=selected.version + 1,
            file=selected.file,
            ruling=selected.ruling,
        )

    fake_model.respond("produce", turn(says="The scene is ready."))
    tasks.carry_on_after_the_worker_starts()
    steps.run_held()
    assert paid_for().count("make_broll_clip") == 1
    calling(
        fake_model, say, keep(2, still_wrong="The mug floats in one frame.", clean_seconds=[0, 4.5])
    )
    assert "Kept try 1" in results_of("keep_clip")[-1]
    notices = [text for _, text in recorded(api, session_id) if "despite its failed check" in text]
    assert len(notices) == 1
    assert f"{failed_frame} picture {selected.pk} despite its failed check" in notices[0]


@pytest.mark.parametrize("checks_on", [True, False])
def test_quality_switch_and_quoted_product_details_in_scene_description(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    settings: Any,
    checks_on: bool,
) -> None:
    from jobs.models import Scene

    from .conftest import handoffs
    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw

    settings.QUALITY_CHECKS = checks_on
    description = 'A hand turns the mug towards the camera so the label reads "KILN".'
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, film(2, description=description))
    run(fake_model, steps)
    (filmed,) = handoffs("make_broll_clip")
    assert description in filmed["prompt"]
    assert filmed["prompt"].count("<d>") == 1
    assert f"<d>[English] {Scene.objects.get(number=2).line}</d>" in filmed["prompt"]
    assert ("check_clip_pass_through" in paid_for()) is checks_on
    assert ("check_scene_picture" in paid_for()) is checks_on


@pytest.mark.parametrize("checks_on", [True, False])
def test_a_clip_description_with_a_counted_action_is_filmed_as_written(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    settings: Any,
    checks_on: bool,
) -> None:
    from .conftest import handoffs
    from .scene_script import make_scene_clip

    settings.QUALITY_CHECKS = checks_on
    make_scene_clip(
        fake_model,
        steps,
        say,
        instruction=(
            "The hand settles after the third wipe. The surface has no streak or edge left."
        ),
    )

    filmed = handoffs("make_broll_clip")
    assert len(filmed) == 1, results_of("film")
    assert "no streak or edge left" in filmed[0]["prompt"]
    assert "after the third wipe" in filmed[0]["prompt"]
    assert "Kept try 1" in results_of("keep_clip")[-1]


@pytest.mark.parametrize("at_cap", [False, True])
def test_failed_filmed_tries_stay_available_when_the_run_ends(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
    at_cap: bool,
) -> None:
    from agents.one_agent_filming import CLIP_TRIES
    from gateway.types import ClipFailed
    from jobs.models import Scene, SceneAgentRun

    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw
    from .test_producer_auto_fix import FLOATS, failing

    count = CLIP_TRIES if at_cap else 1
    scene = Scene.objects.get(number=3)
    fake_model.respond("check_clip_product", *[failing(FLOATS) for _ in range(count)])
    fake_model.respond("transcribe_line", *[{"text": scene.line} for _ in range(count)])
    calling(fake_model, say, draw(3))
    run(fake_model, steps)
    for _ in range(count):
        calling(fake_model, say, film(3))
        run(fake_model, steps)
    if not at_cap:
        fake_model.respond("make_clip", ClipFailed("No clip came back for the second take."))
        calling(fake_model, say, film(3))
        run(fake_model, steps)
    calling(
        fake_model,
        say,
        (
            "give_up",
            {
                "scene": 3,
                "reason": "The action cannot be filmed.",
                "alternative": "Show the product in an earlier scene.",
            },
        ),
    )
    assert paid_for().count("make_broll_clip") == (count if at_cap else 2), results_of("film")
    ended = SceneAgentRun.objects.get(agent_fix__step__scene=scene)
    assert ended.finished_at is not None
    assert ended.agent_fix.tries.filter(clip__isnull=False).count() == count
    card = next(
        each for each in api.get(f"/api/sessions/{session_id}/scenes/").json() if each["scene"] == 3
    )
    assert card["gave_up"]["reason"] == "The action cannot be filmed."
    assert [version["verdict"] for version in card["versions"]] == ["fail"] * count
    assert not any(version["in_ad"] for version in card["versions"])


def test_a_refused_h3_render_reaches_the_producer_and_warnings_report(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    from gateway.types import ClipFailed

    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw, recent_results

    fake_model.respond("make_clip", ClipFailed("Creatify rejected the render"))
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, film(2))
    run(fake_model, steps)

    failure = recent_results(fake_model)[-1]
    assert "Creatify rejected the render" in failure.text
    assert any(
        "the video model couldn't make it" in warning["text"]
        for warning in api.get(f"/api/sessions/{session_id}/warnings/").json()
    )


@pytest.mark.parametrize("filmed", [1, 0], ids=["one filmed first", "none filmed"])
def test_a_last_render_failure_leaves_the_agent_to_keep_what_it_has(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
    filmed: int,
) -> None:
    from agents.one_agent_filming import CLIP_TRIES
    from gateway.types import ClipFailed, RefusedForMoney
    from jobs.models import Scene

    from .test_one_agent_film import film, keep
    from .test_one_agent_scene_pictures import draw, recent_results
    from .test_producer_auto_fix import FLOATS, failing

    fake_model.respond("check_clip_product", *[failing(FLOATS) for _ in range(filmed)])
    fake_model.respond(
        "make_clip",
        *[{} for _ in range(filmed)],
        *[ClipFailed("Creatify rejected the render") for _ in range(CLIP_TRIES - filmed - 1)],
        # A last render refused for money still counts against the filming limit.
        RefusedForMoney("Creatify is out of credits"),
    )
    scene = Scene.objects.get(number=3)
    if filmed:
        fake_model.respond("transcribe_line", {"text": scene.line})
    calling(fake_model, say, draw(3))
    run(fake_model, steps)
    for _ in range(CLIP_TRIES):
        calling(fake_model, say, film(3))
        run(fake_model, steps)

    assert "Creatify is out of credits" in recent_results(fake_model)[-1].text
    calling(fake_model, say, film(3))
    assert results_of("film")[-1].startswith("Refused:")
    assert "All four clip tries" in results_of("film")[-1]
    assert not steps.held
    if filmed:
        calling(fake_model, say, keep(3, still_wrong=FLOATS, clean_seconds=[0, 2.5]))
        assert "Kept try 1" in results_of("keep_clip")[-1]
    else:
        calling(
            fake_model,
            say,
            (
                "give_up",
                {
                    "scene": 3,
                    "reason": "The renderer made no clip.",
                    "alternative": "Move the camera over the original shop photo.",
                },
            ),
        )
        card = next(
            each
            for each in api.get(f"/api/sessions/{session_id}/scenes/").json()
            if each["scene"] == 3
        )
        assert card["gave_up"]["reason"] == "The renderer made no clip."
        assert card["versions"] == []
