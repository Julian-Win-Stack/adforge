"""Every set of plan choices picks a filming path or has a plain refusal."""

import pytest

from jobs.plan_form import OnScreen, Sound, StartsFrom
from jobs.scene_paths import ScenePath, path_for

ON_CAMERA = "A person talking on screen needs their speaking voice."
DRAWN_START = "A person talking on screen needs a drawn starting picture."
PERSON_SPEAKS = "To hear someone speak on screen, choose a person talking for the shot."
SHOP_PHOTO_VOICE = "Voice-over on a shot starting from a shop photo cannot be filmed yet."
DRAWN_PERSON_MUSIC = "Filming a drawn person using the product with only music isn't available yet."
TEXT_VOICE = "Only-text scenes cannot have a voice-over. Speech comes from filmed clips."
TEXT_MUSIC = "Only-text scenes with music cannot be made yet."

type Expected = tuple[str, str, str | None] | str


@pytest.mark.parametrize(
    ("on_screen", "starts_from", "expected"),
    [
        ("talking", "real_photo", (DRAWN_START, ON_CAMERA, ON_CAMERA)),
        ("talking", "drawn", (("talking", "", None), ON_CAMERA, ON_CAMERA)),
        ("using", "real_photo", (PERSON_SPEAKS, SHOP_PHOTO_VOICE, ("silent", "", "real photo"))),
        ("using", "drawn", (PERSON_SPEAKS, ("broll", "has face", None), DRAWN_PERSON_MUSIC)),
        ("product", "real_photo", (PERSON_SPEAKS, SHOP_PHOTO_VOICE, ("silent", "", "real photo"))),
        (
            "product",
            "drawn",
            (PERSON_SPEAKS, ("broll", "no face", None), ("silent", "", "ai scene")),
        ),
        ("text", "real_photo", (PERSON_SPEAKS, TEXT_VOICE, TEXT_MUSIC)),
        ("text", "drawn", (PERSON_SPEAKS, TEXT_VOICE, TEXT_MUSIC)),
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
