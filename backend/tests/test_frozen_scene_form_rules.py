"""Machine rules the scene forms must still present to the scene agent."""

import pytest

from agents.scene_forms import (
    CODE_LINES,
    EditForm,
    PictureForm,
    VideoForm,
    edit_prompt,
    video_prompt,
)


def test_camera_and_pose_respect_the_photographed_product() -> None:
    side_rule = "Never show a side or part no photo shows."
    pose = PictureForm.model_fields["pose"].description or ""
    camera = VideoForm.model_fields["camera"].description or ""
    assert side_rule in pose
    assert side_rule in camera
    assert (
        "The product is shown ready for its action (a pack torn, a cap off) only when a page "
        "photo shows what it looks like open (the dropper, the pump, the powder)."
    ) in pose


def test_a_form_can_leave_a_box_out_and_uses_its_extra_box_for_uncovered_details() -> None:
    for form in (PictureForm, EditForm, VideoForm):
        extra = form.model_fields["anything_else"].description or ""
        assert "never to repeat a box" in extra
        assert '"not needed here"' in extra


def test_scene_agent_is_told_to_keep_the_generated_lines_in_mind() -> None:
    assert "Never write against them." in CODE_LINES


def test_edit_keeps_the_list_and_names_one_change_before_reference_jobs() -> None:
    form = EditForm(
        keep=["the room", "the grip", "not needed here"],
        change=" move the thumb to the lid ",
        anything_else="not needed here",
    )
    assert edit_prompt(form, ["Image 2 shows the grip."]) == (
        "Edit image 1. Keep the room; the grip exactly the same. "
        "Change only this: Move the thumb to the lid. Keep everything else as it is in image 1. "
        "Image 2 shows the grip."
    )


def test_video_has_code_lines_around_creatify_boxes_and_one_then_between_beats() -> None:
    form = VideoForm(
        shot_size="close-up",
        frame_shows="a person at a desk",
        product="a round blue tin",
        camera="locked phone looking down",
        beats=[
            "The hand grips the lid.",
            "Then the hand twists it.",
            "not needed here",
            "And then the lid lifts.",
        ],
        shows_up_later="NOT NEEDED HERE.",
        small_life="a breath",
        anything_else="not needed here",
        lock_line="the tin keeps its exact shape, colour and printed words",
    )
    assert video_prompt(form, line="Get yours.", voice_words="warm") == (
        "Close-up. A person at a desk. A round blue tin. Locked phone looking down. "
        "The hand grips the lid, then the hand twists it, then the lid lifts. A breath. "
        "The tin keeps its exact shape, colour and printed words. "
        "Off camera, the presenter says with warm: <d>[English] Get yours.</d> "
        "Sound: room tone, the action's sounds and the presenter's voice. No music."
    )
    reference = form.model_copy(update={"video_for": "copy the twisting movement"})
    assert video_prompt(reference, reference_mode=True, line="Get yours.", voice_words="warm") == (
        "Close-up. A person at a desk. A round blue tin. Locked phone looking down. "
        "The hand grips the lid, then the hand twists it, then the lid lifts. A breath. "
        "Copy the twisting movement. The clip starts exactly like Image 1. "
        "The tin keeps its exact shape, colour and printed words. "
        "Off camera, the presenter says with warm: <d>[English] Get yours.</d> "
        "Sound: room tone, the action's sounds and the presenter's voice. No music."
    )


@pytest.mark.parametrize("kind", ["talking", "broll"])
def test_every_optional_box_can_be_left_out_including_shot_and_beats(kind: str) -> None:
    form = VideoForm(
        **{
            name: ["not needed here"] if name == "beats" else "not needed here"
            for name in VideoForm.model_fields
        }
    )
    assert video_prompt(form, line="Get yours.", voice_words="warm", kind=kind) == (
        "She talks straight to the lens, and says with warm: <d>[English] Get yours.</d> "
        "Her mouth moves in sync with every word. "
        "Sound: room tone, her clear close voice. No music."
        if kind == "talking"
        else "Off camera, the presenter says with warm: <d>[English] Get yours.</d> "
        "Sound: room tone, the action's sounds and the presenter's voice. No music."
    )
    assert (
        edit_prompt(
            EditForm(
                keep=["not needed here"], change="not needed here", anything_else="not needed here"
            ),
            [],
        )
        == "Edit image 1. Keep everything else as it is in image 1."
    )


@pytest.mark.parametrize("kind", ["talking", "broll"])
def test_h3_speech_is_code_owned_with_voice_sound_and_an_action_after_the_line(kind: str) -> None:
    form = VideoForm(
        shot_size="medium shot",
        frame_shows="a woman at a table",
        product="a red tin",
        camera="the phone stays still",
        beats=["She opens the tin"],
        shows_up_later="not needed here",
        small_life="a breath",
        lock_line="the tin keeps its shape",
        anything_else="not needed here",
        after_last_word="She raises the open tin towards the lens",
    )
    prompt = video_prompt(
        form, line="Only $10, and it's yours.", voice_words="warm and unhurried", kind=kind
    )
    if kind == "talking":
        assert prompt == (
            "Medium shot. A woman at a table. A red tin. "
            "The phone stays still. She opens the tin. A breath. "
            "She talks straight to the lens, and says with warm and unhurried: "
            "<d>[English] Only $10, and it's yours.</d> Her mouth moves in sync with every word. "
            "After the last word, she raises the open tin towards the lens. "
            "The tin keeps its shape. Sound: room tone, her clear close voice. No music."
        )
        return
    assert prompt == (
        "Medium shot. A woman at a table. A red tin. The phone stays still. She opens the tin. "
        "A breath. After the last word, she raises the open tin towards the lens. "
        "The tin keeps its shape. "
        "Off camera, the presenter says with warm and unhurried: "
        "<d>[English] Only $10, and it's yours.</d> "
        "Sound: room tone, the action's sounds and the presenter's voice. No music."
    )


def test_talking_delivery_and_sounds_join_lowercase_and_reference_lines_keep_their_place() -> None:
    form = VideoForm(
        **{
            name: ["not needed here"] if name == "beats" else "not needed here"
            for name in VideoForm.model_fields
        }
    ).model_copy(
        update={
            "delivery": "Warm and pleased.",
            "sounds": "A kettle hums softly.",
            "after_last_word": "She nods",
            "video_for": "Copy the movement",
            "lock_line": "The tin keeps its shape",
        }
    )
    assert video_prompt(
        form,
        reference_mode=True,
        end_picture=True,
        line="Get yours.",
        voice_words="warm",
        kind="talking",
    ) == (
        "She talks straight to the lens, warm and pleased, and says with warm: "
        "<d>[English] Get yours.</d> Her mouth moves in sync with every word. "
        "After the last word, she nods. Copy the movement. "
        "The clip starts exactly like Image 1. Image 1 is the first frame and Image 2 is the last "
        "frame. The tin keeps its shape. "
        "Sound: room tone, a kettle hums softly, her clear close voice. No music."
    )


@pytest.mark.parametrize(
    ("sounds", "sound_line"),
    [
        (
            "Room tone, a fridge humming softly.",
            "Sound: room tone, room tone, a fridge humming softly, "
            "her clear close voice. No music.",
        ),
        (
            "  Room tone.  ",
            "Sound: room tone, room tone, her clear close voice. No music.",
        ),
    ],
)
def test_talking_sounds_preserve_the_agents_room_tone_words(sounds: str, sound_line: str) -> None:
    form = VideoForm(
        **{
            name: ["not needed here"] if name == "beats" else "not needed here"
            for name in VideoForm.model_fields
        }
    ).model_copy(update={"sounds": sounds})
    prompt = video_prompt(form, line="Get yours.", voice_words="warm", kind="talking")
    assert prompt.endswith(sound_line)
