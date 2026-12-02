"""Voice-over on a still-to-still product shot through the shop owner's chat."""

import pytest

from adforge import file_store
from agents.scene_forms import BROLL_SOUND, NO_SILENT_VOCALS
from gateway.fake import FakeModel, turn
from gateway.types import Said
from jobs.models import Job, ProducedItem, Scene

from .conftest import (
    NO_CHOICES,
    ScriptedProducer,
    facts_ok,
    handoffs,
    loudness,
    paid_for,
    results_of,
)
from .test_product_shots import SILENT_FILM, SILENT_PICTURE
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, plan, write_through_chat

pytestmark = pytest.mark.django_db(transaction=True)

LINE = "Notice the light crossing the glaze while this mug sits beside the window."


@pytest.mark.parametrize("source", ["real_photo", "drawn"])
@pytest.mark.real_ffmpeg
def test_product_still_shot_speaks_off_camera_and_keeps_captions(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, source: str
) -> None:
    shot = {
        **MIXED_SCENES[1],
        "starts_from": source,
        "start_photo": 1 if source == "real_photo" else None,
        "line": LINE,
    }
    written = plan(scenes=[shot], person=None)
    write_through_chat(producer, fake_model, product_page_url, written)
    assert results_of("write_plan") == ["Saved 1 scene with a total scene length of 5 seconds."]

    move = "push in" if source == "real_photo" else "pull back"
    form = {
        **SILENT_FILM["form"],
        "camera_move": "the camera tracks along the rim",
        "light": "sunlight travels across the glaze",
        "background": "a curtain moves behind the mug",
    }
    picture = (
        ("use_real_photo", {"focus_x": 50, "focus_y": 50})
        if source == "real_photo"
        else ("draw_silent_picture", SILENT_PICTURE)
    )
    fake_model.respond("fact_check", facts_ok(1))
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("transcribe_line", {"text": LINE})
    fake_model.respond(
        "scene_agent",
        turn(calls=[picture]),
        turn(calls=[("show_close_frame", {"closeness": 2.0})]),
        turn(
            calls=[("film_silent", {**SILENT_FILM, "move": move, "closeness": 2.0, "form": form})]
        ),
    )
    message = "Film the mug with the voice over."
    producer.told(
        message,
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {}),
        ("start_scene_agent", {"scene": 1, "instruction": "Film it.", "quotes": [message]}),
        "The scene is being filmed.",
    )
    producer.woken(("assemble_ad", {}), "Here's the ad.")

    (shot_sent,) = handoffs("make_broll_clip")
    assert shot_sent["seconds"] == 6  # Thirteen words at the planned pace, with a short tail.
    assert shot_sent["starting_picture"] != shot_sent["end_picture"]
    scene = Scene.objects.get()
    whole = scene.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE).file
    assert shot_sent["starting_picture" if move == "push in" else "end_picture"] == whole
    prompt = shot_sent["prompt"]
    assert LINE in prompt
    assert written["voice"] in prompt
    assert BROLL_SOUND in prompt
    assert NO_SILENT_VOCALS not in prompt
    for part in ("camera_move", "light", "background"):
        assert form[part].casefold() in prompt.casefold()
    assert paid_for().count("transcribe_line") == 1
    assert "speak_line" not in paid_for() and "draw_person" not in paid_for()

    ad = Job.objects.get().produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert [cut["sounded"] for cut in ad.cuts] == [True]
    assert " ".join(caption["text"] for caption in ad.captions) == LINE
    assert loudness(file_store.read(ad.file), "voice", between=(0.5, 1.0)) > -40


def test_product_shot_voice_over_must_fit_in_a_single_clip(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    shot = {
        **MIXED_SCENES[1],
        "starts_from": "real_photo",
        "start_photo": 1,
        "line": " ".join(["word"] * 40),
    }
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[shot], person=None))

    assert results_of("write_plan") == [
        "Refused: the plan has problems:\n"
        "- Scene 1: The line takes more than 14 seconds to say. Nothing was done."
    ]
    assert not Scene.objects.exists()


@pytest.mark.parametrize("legacy", [False, True], ids=["checked form", "legacy scene"])
def test_the_producer_can_edit_a_product_shots_spoken_line(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, legacy: bool
) -> None:
    shot = MIXED_SCENES[1]
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[shot], person=None))
    on_screen = "" if legacy else "product"
    Scene.objects.update(fact_checked=True, on_screen=on_screen)

    def edit(line: str, reason: str = "") -> tuple[str, dict[str, object]]:
        return (
            "edit_scene",
            {
                "scene": 1,
                "line_change_reason": reason,
                **({"line": line} if legacy else {"scene_plan": {**shot, "line": line}}),
            },
        )

    producer.told(
        "Use a voice-over about the light instead.",
        edit(LINE, "The shop owner asked to describe the light."),
        "I updated the line.",
    )

    scene = Scene.objects.get()
    assert scene.line == LINE
    assert not scene.fact_checked
    assert (scene.on_screen, scene.starts_from, scene.sound) == (on_screen, "drawn", "voice_over")
    assert scene.kind == Scene.Kind.SILENT
    assert "make_broll_clip" not in paid_for()

    producer.told(
        "Try a longer line.",
        edit(" ".join(["word"] * 40)),
        "The line is too long.",
    )

    assert "more than 14 seconds" in results_of("edit_scene")[-1]
    scene.refresh_from_db()
    assert scene.line == LINE


def test_scene_agent_recognizes_a_saved_drawn_fallback_for_a_real_photo(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    shot = {**MIXED_SCENES[1], "starts_from": "real_photo", "start_photo": 1}
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[shot], person=None))
    scene = Scene.objects.get()
    # Older workers could fall back to a drawn picture while the approved plan kept its source.
    scene.silent = {**(scene.silent or {}), "start": "ai scene"}
    scene.save(update_fields=["silent"])

    fake_model.respond("fact_check", facts_ok(1))
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("give_up", {"reason": "The scene needs an owner decision before filming."})]),
    )
    message = "Work on the scene."
    producer.told(
        message,
        ("run_planning_checks", NO_CHOICES),
        ("start_scene_agent", {"scene": 1, "instruction": "Continue.", "quotes": [message]}),
        "I’ll continue.",
    )
    producer.woken("The first picture is drawn.")

    scene_turn = next(item for item in fake_model.turns_taken if item.purpose == "scene_agent")
    intro = scene_turn.handoff.conversation[0]
    assert isinstance(intro, Said)
    assert scene.silent["start"] in intro.text
    assert scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()


def test_an_unsuccessful_product_voice_over_stays_for_spoken_recovery(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    shot = {**MIXED_SCENES[1], "line": LINE}
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[shot], person=None))
    fake_model.respond("fact_check", facts_ok(1))
    gave_up = turn(calls=[("give_up", {"reason": "This shot is unavailable."})])
    fake_model.respond("scene_agent", gave_up, gave_up)
    message = "Film this scene."
    producer.told(
        message,
        ("run_planning_checks", NO_CHOICES),
        ("start_scene_agent", {"scene": 1, "instruction": "Film it.", "quotes": [message]}),
        "The scene is being filmed.",
    )
    producer.woken(
        (
            "pass_note",
            {"scenes": [{"scene": 1, "instruction": "Try a simpler angle.", "quotes": [message]}]},
        ),
        "I’ll try a simpler angle.",
    )
    fake_model.answer_unscripted(
        "produce", lambda _: turn(says="The scene needs another approach.")
    )
    producer.steps.run_next()

    assert Scene.objects.get(number=1).line == LINE
