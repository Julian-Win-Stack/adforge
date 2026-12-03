"""Every set of plan choices picks a filming path or has a plain refusal."""

import pytest

from chat.models import Session
from jobs.models import Job, Scene
from jobs.plan_form import OnScreen, Sound, StartsFrom
from jobs.scene_paths import ScenePath, can_redraw_shop_model, path_for

ON_CAMERA = "A person talking on screen needs their speaking voice."
DRAWN_START = "A person talking on screen needs a drawn starting picture."
PERSON_SPEAKS = "To hear someone speak on screen, choose a person talking for the shot."
SHOP_PHOTO_VOICE = "Voice-over on a shop photo of someone using the product cannot be filmed yet."
TEXT_VOICE = "Only-text scenes cannot have a voice-over. Speech comes from filmed clips."
TEXT_START = "Choose drawn for the automatic plain backdrop of an only-text scene."

type Expected = tuple[str, str, str | None] | str


@pytest.mark.parametrize(
    ("on_screen", "starts_from", "expected"),
    [
        ("talking", "real_photo", (DRAWN_START, ON_CAMERA, ON_CAMERA)),
        ("talking", "drawn", (("talking", "", None), ON_CAMERA, ON_CAMERA)),
        ("using", "real_photo", (PERSON_SPEAKS, SHOP_PHOTO_VOICE, ("silent", "", "real photo"))),
        (
            "using",
            "drawn",
            (PERSON_SPEAKS, ("broll", "has face", None), ("broll", "has face", None)),
        ),
        (
            "product",
            "real_photo",
            (PERSON_SPEAKS, ("silent", "", "real photo"), ("silent", "", "real photo")),
        ),
        (
            "product",
            "drawn",
            (PERSON_SPEAKS, ("silent", "", "ai scene"), ("silent", "", "ai scene")),
        ),
        ("text", "real_photo", (PERSON_SPEAKS, TEXT_VOICE, TEXT_START)),
        ("text", "drawn", (PERSON_SPEAKS, TEXT_VOICE, ("text", "", None))),
    ],
)
def test_every_kind_of_scene_has_a_path_or_a_reason(
    on_screen: OnScreen, starts_from: StartsFrom, expected: tuple[Expected, Expected, Expected]
) -> None:
    sounds: tuple[Sound, ...] = ("speaking", "voice_over", "music")
    paths = [path_for(on_screen, starts_from, sound) for sound in sounds]
    assert (
        tuple(
            (path.kind, path.person_shown, path.silent_start)
            if isinstance(path, ScenePath)
            else path
            for path in paths
        )
        == expected
    )


@pytest.mark.parametrize(
    ("one_agent", "on_screen", "eligible"),
    [(True, "product", True), (False, "product", False), (False, "using", True)],
)
def test_a_drawn_scene_without_named_people_can_redraw_a_shop_model(
    one_agent: bool, on_screen: OnScreen, eligible: bool
) -> None:
    scene = Scene(
        job=Job(session=Session(one_agent=one_agent)),
        on_screen=on_screen,
        starts_from="drawn",
        saved_person_in_shot=False,
        purpose="Show someone using the product.",
    )
    assert can_redraw_shop_model(scene) is eligible
