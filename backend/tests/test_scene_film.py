"""The scene agent films its checked picture through the owner's chat."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from gateway.fake import FakeModel, turn
from gateway.types import Turn

from .conftest import HeldSteps, paid_for, results_of
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_pictures import PICTURE_FORM, picture_checked  # noqa: F401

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


@pytest.mark.parametrize("scene", [2, 3], ids=["broll-unchanged", "talking-order"])
def test_film_sends_the_scene_kinds_prompt_with_code_owned_speech(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    scene: int,
) -> None:
    from .conftest import handoffs

    form = {
        **FILM["form"],
        **(
            {
                "shot_size": "selfie close-up",
                "camera": "The phone is perfectly steady at eye level",
            }
            if scene == 3
            else {}
        ),
        "frame_shows": "The woman holds the mug at a desk",
        "shows_up_later": "Steam curls above the rim",
        "anything_else": "Sunlight falls across the desk",
        "delivery": "Warm and pleased" if scene == 3 else "Clear ad pace with high-energy",
        "product_move": "At the end of the first sentence she lifts the mug and brings it back, "
        "its photographed side toward the camera",
        "feeling": "She raises her eyebrows, smiles during the line and nods at its end",
        "sounds": "Room tone, a quiet kettle hum",
    }
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", {"form": form})]),
        turn(calls=[("give_up", {"reason": "The clip should pass."})]),
    )
    calling(
        fake_model,
        say,
        (
            "start_scene_agent",
            {"scene": scene, "instruction": "Show the mug.", "quotes": ["go on"]},
        ),
    )
    run(fake_model, steps)

    request = next(each for each in fake_model.turns_taken if each.purpose == "scene_agent")
    film = next(tool for tool in request.tools if tool.name == "film")
    assert (
        "In a talking scene call her the woman, never the presenter, in every box."
        in film.arguments.model_json_schema()["$defs"]["VideoForm"]["description"]
    )
    boxes = film.arguments.model_json_schema()["$defs"]["VideoForm"]["properties"]
    assert "handheld" not in boxes["shot_size"]["description"]
    for rule in (
        "even in a selfie she holds",
        "never write sway, shake, wobble, drift or handheld movement",
        "a slow push in is the only camera move allowed",
    ):
        assert rule in boxes["camera"]["description"]
    (filmed,) = handoffs("make_broll_clip")
    common = (
        "Film this in real-time speed. Movement starts from the very first frame, never a still "
        "opening. "
    )
    if scene == 3:
        common += (
            "Live-action vertical phone footage, UGC, filmed on a steady phone, selfie close-up. "
            "The woman holds the mug at a desk. The glazed mug. "
            "The phone is perfectly steady at eye level. "
            "The phone stays perfectly steady the whole time: no sway, no shake. "
        )
    else:
        common += (
            "Live-action vertical phone footage, UGC, Close shot. "
            "The woman holds the mug at a desk. The glazed mug. The phone drifts gently left. "
        )
    common += "Tea pours into the mug, then steam rises. Steam curls above the rim. "
    if scene == 3:
        assert filmed["prompt"] == (
            common + "Sunlight falls across the desk. "
            "She talks straight to the lens, warm and pleased, and says with "
            "A warm, relaxed woman in her thirties with a soft British accent: "
            "<d>[English] Yours for $24.00, get your Stoneware Mug from Kiln & Co today.</d> "
            "Her mouth moves in sync with every word. At the end of the first sentence "
            "she lifts the mug and brings it back, its photographed side toward the camera. "
            "She raises her eyebrows, smiles during "
            "the line and nods at its end. After the last word, the hand finishes pouring "
            "and settles the teapot beside the mug. "
            "The mug keeps its exact shape, colour and printed words. "
            "Sound: room tone, a quiet kettle hum, her clear close voice. No music."
        )
    else:
        assert filmed["prompt"] == (
            common + "The fingers shift slightly. Sunlight falls across the desk. "
            "After the last word, the hand finishes pouring and settles the teapot "
            "beside the mug. The mug keeps its exact shape, colour and printed words. "
            "Off camera, the presenter says with "
            "A warm, relaxed woman in her thirties with a soft British accent: "
            "<d>[English] Hand-thrown, holds 350 ml, and dishwasher safe too. "
            "At home, every day.</d> "
            "Sound: room tone, the action's sounds and the presenter's voice. No music."
        )


def test_talking_delivery_is_filmed_as_written_without_a_word_refusal(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    # Julian, Nov 9 2026: the delivery-word refusal never fired on a real clip, so the form's
    # instructions carry the rule and filming takes the delivery as written.
    from .conftest import handoffs

    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", {"form": {**FILM["form"], "delivery": "Confident and precise"}})]),
        turn(calls=[("give_up", {"reason": "The clip should pass."})]),
    )
    calling(
        fake_model,
        say,
        (
            "start_scene_agent",
            {"scene": 3, "instruction": "Show the mug.", "quotes": ["go on"]},
        ),
    )
    run(fake_model, steps)

    (filmed,) = handoffs("make_broll_clip")
    assert (
        "She talks straight to the lens, confident and precise, and says with" in filmed["prompt"]
    )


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

    from .conftest import handoffs, recorded
    from .test_producer_broll import BROLL_PLAN

    fake_model.respond("transcribe_line", {"text": BROLL_PLAN["plan"]["scenes"][1]["line"]})
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("give_up", {"reason": "Should have passed."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    assert paid_for().count("make_broll_clip") == 1, results_of("film")
    assert "check_clip_motion" not in paid_for()
    assert "passed" in str(handoffs("produce"))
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
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "scene_agent",
        turn(calls=[("film", FILM)]),
        turn(calls=[("give_up", {"reason": "Need a picture."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)
    assert "no starting picture" in results_of("film")[0]
    assert "make_broll_clip" not in paid_for()


def test_checked_picture_is_the_only_h3_input_and_judge_sees_its_sources(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from .conftest import handoffs
    from .test_scene_pictures import PICTURE_FORM

    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("give_up", {"reason": "Should have passed."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)
    sent = handoffs("make_broll_clip")
    assert len(sent) == 1, results_of("film")
    assert sent[0]["starting_picture"]
    assert sent[0]["example_pictures"] == []
    assert sent[0].get("reference_videos", []) == []
    assert sent[0]["prompt_enhancement"] is False
    assert "passed" in str(handoffs("produce"))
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
def test_failed_clip_is_fixed_in_the_same_scene_chat(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    check: str,
) -> None:
    from .conftest import handoffs
    from .test_clip_judge import HANDLE
    from .test_producer_auto_fix import failing
    from .test_scene_pictures import PICTURE_FORM

    fault = HANDLE if check == "product" else "The handle passes through the hand."
    answer = (
        failing(fault) if check == "product" else {"answer": "yes", "seconds": [0.4], "what": fault}
    )
    fake_model.respond(f"check_clip_{check}", answer)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        # The judge failed the clip, so its fix films a new starting picture.
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", {"form": {**FILM["form"], "camera": "The phone tracks the hand"}})]),
        turn(calls=[("give_up", {"reason": "Should have passed."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)
    assert paid_for().count("make_broll_clip") == 2, results_of("film")
    assert "fails" in str(results_of("film")[0]).lower()
    assert "passes" in str(results_of("film")[1]).lower()
    requests = handoffs("scene_agent")
    assert fault in str(requests[-1])
    assert "passed" in str(handoffs("produce"))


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
    from jobs.models import ProducedItem

    from .conftest import WorkerStopped, handoffs, recorded
    from .test_scene_end_pictures import END_PICTURE
    from .test_scene_pictures import PICTURE_PASSES

    failed = {**PICTURE_PASSES, "physics": {"passes": False, "says": "The mug floats."}}
    if failed_frame == "starting":
        fake_model.respond("check_scene_picture", failed)
    else:
        fake_model.respond("check_scene_picture", PICTURE_PASSES, failed)

    def film_with_legacy_arguments() -> Turn:
        picture = ProducedItem.objects.get(kind="starting_picture", scene__number=2)
        return turn(
            calls=[("film", {**FILM, "picture": None, "closest_picture": picture.pk, "reason": ""})]
        )

    fake_model.respond("collect_clip", WorkerStopped())
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        *([turn(calls=[("make_end_picture", END_PICTURE)])] if failed_frame == "end" else []),
        film_with_legacy_arguments,
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    with pytest.raises(WorkerStopped):
        steps.run_held()
    assert paid_for().count("make_broll_clip") == 1
    assert all(
        warning["kind"] != f"failed_{failed_frame}_picture_filmed"
        for warning in api.get(f"/api/sessions/{session_id}/warnings/").json()
    )

    selected = ProducedItem.objects.get(kind=f"{failed_frame}_picture", scene__number=2)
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
    assert "passed" in str(handoffs("produce"))
    notices = [text for _, text in recorded(api, session_id) if "despite its failed check" in text]
    assert len(notices) == 1
    assert f"{failed_frame} picture {selected.pk} despite its failed check" in notices[0]


@pytest.mark.parametrize("checks_on", [True, False])
@pytest.mark.parametrize("box", ["camera", "delivery", "feeling", "product_move", "sounds"])
def test_quality_switch_and_quoted_video_words_refusal_apply_before_paid_film(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    settings: Any,
    checks_on: bool,
    box: str,
) -> None:
    from .test_scene_pictures import PICTURE_FORM

    settings.QUALITY_CHECKS = checks_on
    bad_form = {"form": {**FILM["form"], box: 'At the word "today", she smiles'}}
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", bad_form)]),
        turn(calls=[("film", FILM)]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)
    assert "video form has quoted text" in str(results_of("film")[0]).lower()
    assert paid_for().count("make_broll_clip") == 1
    assert ("check_clip_pass_through" in paid_for()) is checks_on
    assert ("check_scene_picture" in paid_for()) is checks_on


@pytest.mark.parametrize("checks_on", [True, False])
def test_positive_video_form_with_short_no_x_and_a_counted_beat_is_filmed(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    settings: Any,
    checks_on: bool,
) -> None:
    from .conftest import handoffs
    from .test_scene_pictures import PICTURE_FORM

    settings.QUALITY_CHECKS = checks_on
    form = {
        "form": {
            **FILM["form"],
            "beats": ["The hand wipes the mug", "After the third wipe, the hand settles"],
            "shows_up_later": "The surface is clear, with no streak or edge left",
        }
    }
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", form)]),
        turn(calls=[("give_up", {"reason": "Should have passed."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the wipe.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    filmed = handoffs("make_broll_clip")
    assert len(filmed) == 1, results_of("film")
    assert "no streak or edge left" in filmed[0]["prompt"]
    assert "after the third wipe" in filmed[0]["prompt"]
    assert "passed" in str(handoffs("produce"))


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
    from jobs import work
    from jobs.models import SceneStep

    from .conftest import handoffs, recorded
    from .test_producer_auto_fix import FLOATS, failing
    from .test_scene_pictures import PICTURE_FORM

    count = 2 if at_cap else 1
    fake_model.respond("check_clip_product", *[failing(FLOATS) for _ in range(count)])
    fake_model.respond(
        "scene_agent",
        *[
            turn(calls=[call])
            for _ in range(count)
            for call in (("draw_starting_picture", PICTURE_FORM), ("film", FILM))
        ],
        turn(calls=[("give_up", {"reason": "The action cannot be filmed."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 3, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)
    assert paid_for().count("make_broll_clip") == count, results_of("film")
    ended = SceneStep.objects.get(kind="scene_agent")
    clips = work.clip_tries(ended)
    assert len(clips) == count
    assert "gave up" in str(handoffs("produce"))
    visible = recorded(api, session_id)
    if at_cap:
        assert any("2 tries" in text for kind, text in visible)
    else:
        assert any("last clip stays" in text for kind, text in visible)


def test_a_refused_h3_render_is_told_to_the_agent_and_kept_in_the_warnings_report(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    from gateway.types import ClipFailed

    from .conftest import recorded

    fake_model.respond("make_clip", ClipFailed("Creatify rejected the render"))
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("give_up", {"reason": "H3 would not render it."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    assert "the video model couldn't make the clip" in results_of("film")[-1]
    assert (
        "problem",
        "The scene_agent's film tool failed on scene 2 (ClipFailed: Creatify rejected the "
        "render). The agent was told and carries on.",
    ) in recorded(api, session_id)
    assert not any(
        "film tool failed" in message["text"]
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
    )


@pytest.mark.parametrize("filmed", [1, 0], ids=["one filmed first", "none filmed"])
def test_a_last_try_whose_render_fails_ends_the_run_by_the_cap(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
    filmed: int,
) -> None:
    from gateway.types import ClipFailed, RefusedForMoney
    from jobs.models import AgentFix

    from .conftest import recorded
    from .test_producer_auto_fix import FLOATS, failing

    fake_model.respond("check_clip_product", *[failing(FLOATS) for _ in range(filmed)])
    fake_model.respond(
        "make_clip",
        *[{} for _ in range(filmed)],
        *[ClipFailed("Creatify rejected the render") for _ in range(1 - filmed)],
        # A last render refused for money, not by the video model, ends the run too.
        RefusedForMoney("Creatify is out of credits"),
    )
    fake_model.respond(
        "scene_agent",
        *[
            turn(calls=[call])
            for _ in range(2)
            for call in (("draw_starting_picture", PICTURE_FORM), ("film", FILM))
        ],
        turn(calls=[("film", FILM)]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 3, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    # The run ended on the second clip attempt, so the agent never tries a third clip.
    assert fake_model.left("scene_agent") == 1
    shown = [message["text"] for message in api.get(f"/api/sessions/{session_id}/messages/").json()]
    failed = [text for _, text in recorded(api, session_id) if "film tool failed" in text]
    assert len(failed) == 2 - filmed
    assert "RefusedForMoney: Creatify is out of credits" in failed[-1]
    if filmed:
        # Its tries are the owner's to pick from, as when the second clip fails its check.
        assert AgentFix.objects.get().ended_by_cap
        assert any("None of the 1 tries" in text for text in shown)
    else:
        # No clip to pick from: the failed scene stays in the plan.
        assert not AgentFix.objects.get().ended_by_cap
        assert any(
            "Scene 3 couldn't be filmed as planned" in text and "still in the plan" in text
            for text in shown
        )
