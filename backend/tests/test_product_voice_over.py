"""Voice-over on a still-to-still product shot through the shop owner's chat."""

import pytest

from adforge import file_store
from agents.scene_prompts import NO_SILENT_VOCALS, OFF_CAMERA_VOICE
from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed
from jobs.models import Job, ProducedItem, Scene

from .conftest import (
    NO_CHOICES,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    handoffs,
    loudness,
    paid_for,
    picture,
    results_of,
)
from .test_one_agent_film import film, keep
from .test_one_agent_scene_media import replace_front_photo
from .test_one_agent_scene_pictures import draw
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, free_scene_from, plan, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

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
    assert results_of("write_plan")[-1].startswith(
        "Saved 1 scene with a total scene length of 5 seconds."
    )
    if source == "real_photo":
        # Keep enough native pixels for both the starting fit and the close frame.
        replace_front_photo(picture(2400, 2800, (143, 170, 140)))

    move = "push in" if source == "real_photo" else "pull back"
    description = (
        "The camera tracks along the rim. Sunlight travels across the glaze. "
        "A curtain moves behind the mug."
    )
    starting_picture = (
        ("use_shop_photo", {"scene": 1, "library_item": 1, "method": "crop"})
        if source == "real_photo"
        else draw()
    )
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told(
        "Film the mug with the voice over.",
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {}),
        starting_picture,
        "I chose the starting frame.",
    )
    started = results_of(starting_picture[0])[-1]
    assert started.startswith("Started"), started
    producer.steps_run()
    producer.told("Look at the closer frame.", ("show_close_frame", {"scene": 1, "closeness": 2}))
    preview = results_of("show_close_frame")[-1]
    assert preview.startswith("Close frame "), preview
    frame = int(preview.split()[2])
    fake_model.respond("transcribe_line", {"text": LINE})
    producer.told(
        "Film it.",
        film(1, move=move, close_frame=frame, seconds=6, description=description),
        "The scene is filming.",
    )
    producer.woken(keep(1), ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's the ad.")

    (shot_sent,) = handoffs("make_broll_clip")
    assert shot_sent["seconds"] == 6  # Thirteen words at the planned pace, with a short tail.
    assert shot_sent["starting_picture"] != shot_sent["end_picture"]
    scene = Scene.objects.get()
    whole = scene.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE).file
    assert shot_sent["starting_picture" if move == "push in" else "end_picture"] == whole
    prompt = shot_sent["prompt"]
    assert LINE in prompt
    assert written["voice"] in prompt
    assert OFF_CAMERA_VOICE in prompt
    assert NO_SILENT_VOCALS not in prompt
    assert description in prompt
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

    [refused] = results_of("write_plan")
    assert refused.startswith("Refused: the plan has problems:")
    assert "Scene 1: The line takes more than 14 seconds to say" in refused
    assert not Scene.objects.exists()


@pytest.mark.parametrize("legacy", [False, True], ids=["free plan", "legacy scene"])
def test_the_producer_can_edit_a_product_shots_spoken_line(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, legacy: bool
) -> None:
    shot = MIXED_SCENES[1]
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[shot], person=None))
    previous_review = {
        "fact_checked": True,
        "fact_check_input": "previous-review",
        "fact_problems": [{"problem": "An earlier version named the wrong colour."}],
    }
    Scene.objects.update(**previous_review)
    if legacy:
        Scene.objects.update(on_screen="", people=None, speaker="", seconds=None)

    def edit(line: str, reason: str = "") -> tuple[str, dict[str, object]]:
        return (
            "edit_scene",
            {
                "scene": 1,
                "line_change_reason": reason,
                "scene_plan": free_scene_from({**shot, "line": line}),
            },
        )

    producer.told(
        "Use a voice-over about the light instead.",
        edit(LINE, "The shop owner asked to describe the light."),
        "I updated the line.",
    )

    scene = Scene.objects.get()
    assert scene.line == LINE
    assert all(getattr(scene, field) == value for field, value in previous_review.items())
    assert (scene.on_screen, scene.starts_from, scene.sound) == ("product", "drawn", "voice_over")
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


def test_the_producer_can_continue_a_saved_drawn_fallback_for_a_real_photo(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    shot = {**MIXED_SCENES[1], "starts_from": "real_photo", "start_photo": 1}
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[shot], person=None))
    scene = Scene.objects.get()
    # Older workers could fall back to a drawn picture while the approved plan kept its source.
    scene.silent = {**(scene.silent or {}), "start": "ai scene"}
    scene.save(update_fields=["silent"])

    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.told(
        "Work on the scene.",
        ("run_planning_checks", NO_CHOICES),
        draw(),
        "I’ll continue.",
    )
    producer.woken("The first picture is drawn.")

    scene.refresh_from_db()
    assert (scene.starts_from, scene.start_photo) == ("real_photo", 1)
    assert scene.silent is not None and scene.silent["start"] == "ai scene"
    assert scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()


def test_an_unsuccessful_product_voice_over_stays_for_spoken_recovery(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    shot = {**MIXED_SCENES[1], "line": LINE}
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[shot], person=None))
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("make_clip", ClipFailed("This shot is unavailable."))
    producer.told(
        "Film this scene.",
        ("run_planning_checks", NO_CHOICES),
        draw(),
        "The picture is being drawn.",
    )
    producer.woken(film(1), turn())
    producer.woken(
        (
            "give_up",
            {
                "scene": 1,
                "reason": "This shot is unavailable.",
                "alternative": "Film the same line with a simpler angle.",
            },
        ),
        "The scene needs another approach.",
    )

    assert Scene.objects.get(number=1).line == LINE
    assert "run ended without a new clip" in results_of("give_up")[-1]
