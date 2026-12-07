"""The Producer supplies the video and picture model's fixed lines."""

import pytest

from agents.scene_prompts import (
    LIP_SYNC_LINE,
    NO_SILENT_VOCALS,
    OFF_CAMERA_VOICE,
    ON_CAMERA_VOICE,
    PRODUCT_DESIGN_LINE,
    REFERENCE_END,
    REFERENCE_START,
    PictureEdit,
    camera_sentence,
    edit_prompt,
    pinned_camera,
    prose_video_prompt,
)


def test_edit_keeps_the_list_and_names_one_change_before_reference_jobs() -> None:
    change = "Move the thumb to the lid."
    reference = "Image 2 shows the grip."
    edit = PictureEdit(change=f" {change} ", keep=["the room", "the grip"])
    prompt = edit_prompt(edit, [reference])

    assert all(prompt.index(part) < prompt.index(change) for part in edit.keep)
    assert prompt.index(change) < prompt.index(reference)
    assert PRODUCT_DESIGN_LINE in prompt


@pytest.mark.parametrize(
    ("last_frame", "starting_picture", "reference"),
    [(True, True, REFERENCE_END), (False, True, REFERENCE_START), (False, False, "")],
)
def test_video_references_follow_the_media_actually_sent(
    last_frame: bool, starting_picture: bool, reference: str
) -> None:
    action = "A hand turns the lid."
    prompt = prose_video_prompt(
        action,
        "",
        line="",
        on_camera=False,
        voice_words="",
        gender="",
        has_end=last_frame,
        has_start=starting_picture,
    )

    shot, soundscape, music = prompt.splitlines()
    assert shot.startswith(f"integrated_multimodal_description: [Shot 1] {action}")
    assert soundscape.startswith("overall_soundscape: ")
    assert soundscape.partition(": ")[2].removesuffix(NO_SILENT_VOCALS).strip(", ")
    assert music == "non_diegetic_music: N/A"
    assert (REFERENCE_END in prompt) is (reference == REFERENCE_END)
    assert (REFERENCE_START in prompt) is (reference == REFERENCE_START)
    assert PRODUCT_DESIGN_LINE in prompt
    assert NO_SILENT_VOCALS in soundscape


@pytest.mark.parametrize(("start", "end"), [("", "a wide shot"), ("a close-up", ""), (" ", ".")])
def test_an_incomplete_camera_box_is_left_out_of_an_action_shot(start: str, end: str) -> None:
    assert camera_sentence("Pan Left", start, end, "small") == ""
    assert pinned_camera("push in", start, end).startswith("[Push In] from ")


@pytest.mark.parametrize("on_camera", [False, True])
def test_h3_speech_uses_the_saved_words_and_speaker(on_camera: bool) -> None:
    prompt = prose_video_prompt(
        "A person grips the lid.",
        "The kettle hums.",
        line="Only $10, and it's yours.",
        on_camera=on_camera,
        voice_words="warm and unhurried",
        gender="woman",
    )
    assert "<d>[English] Only $10, and it's yours.</d>" in prompt
    assert "warm and unhurried" in prompt
    assert (LIP_SYNC_LINE in prompt) is on_camera
    _, soundscape, _ = prompt.splitlines()
    assert soundscape.endswith(ON_CAMERA_VOICE if on_camera else OFF_CAMERA_VOICE)
    assert "The kettle hums" in soundscape
    assert "Sound:" not in prompt and "No music." not in prompt
