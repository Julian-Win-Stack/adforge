"""What a drawn picture request carries of the plan's light and look (spec #2125, change 10)."""

import pytest

from agents import product_shots
from agents.models import PLAN_DETAIL
from agents.one_agent_filming import FilmScene, _film_prompt
from agents.plan_tools import EVERY_SHOT_LABEL, ONE_PLACE_LABEL, _look_with_place
from agents.scene_agent import new_place_photo
from jobs.models import Job, ProducedItem, Scene
from jobs.scene_look import OWN_LIGHT_SETTING_LINE, SETTING_LINE, light_per_shot, setting_line

ONE_LIGHT = "A kitchen table in the evening."
OWN_LIGHT = " Light per shot: a kitchen table, oak and cream. "


def planned(place: str | None) -> Job:
    return Job(chosen_plan=None if place is None else {PLAN_DETAIL: {"place": place}})


def test_the_shared_look_keeps_the_place_without_a_label_the_picture_model_would_read() -> None:
    assert _look_with_place("Calm, handheld.", OWN_LIGHT) == (
        f"Calm, handheld. {EVERY_SHOT_LABEL}: a kitchen table, oak and cream."
    )


@pytest.mark.parametrize(
    ("place", "opens"),
    [
        (None, False),
        ("", False),
        (ONE_LIGHT, False),
        ("per shot: warm colours", False),
        ("A kitchen, light per shot: oak", False),
        ("light per shot: oak and cream", True),
        (OWN_LIGHT, True),
    ],
)
def test_only_a_place_that_opens_with_the_words_gives_each_scene_its_own_light(
    place: str | None, opens: bool
) -> None:
    assert light_per_shot(planned(place)) is opens


@pytest.mark.parametrize(
    ("place", "look"),
    [
        ("", "Calm, handheld."),
        (ONE_LIGHT, f"Calm, handheld. {ONE_PLACE_LABEL}: A kitchen table in the evening."),
        ("Per shot: warm colours", f"Calm, handheld. {EVERY_SHOT_LABEL}: warm colours."),
        ("light per shot:", "Calm, handheld."),
    ],
)
def test_the_look_carries_the_place_as_before(place: str, look: str) -> None:
    assert _look_with_place("Calm, handheld.", place) == look


@pytest.mark.parametrize("place", [None, ONE_LIGHT, "per shot: warm colours"])
def test_every_other_plan_asks_for_what_it_asked_before(place: str | None) -> None:
    job = planned(place)
    scene = Scene(job=job, product_setting="On the table, lit from the left.")
    assert setting_line(scene) == SETTING_LINE.format(setting=scene.product_setting)
    assert product_shots.match_line(job, joined=False) == product_shots.ONE_PHOTO_MATCH
    assert product_shots.match_line(job, joined=True) == product_shots.JOINED_MATCH
    assert product_shots.scene_line(job, joined=False) == product_shots.ONE_PHOTO_SCENE
    assert product_shots.scene_line(job, joined=True) == product_shots.JOINED_SCENE


def test_a_scene_names_its_own_light_and_takes_none_from_another_scenes_picture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = planned(OWN_LIGHT)
    scene = Scene(job=job, product_setting="The table in the dark.")
    assert setting_line(scene) == OWN_LIGHT_SETTING_LINE.format(setting=scene.product_setting)
    assert setting_line(Scene(job=job)) == ""
    assert product_shots.match_line(job, joined=False) == product_shots.ONE_PHOTO_MATCH_OWN_LIGHT
    assert product_shots.match_line(job, joined=True) == product_shots.JOINED_MATCH_OWN_LIGHT
    assert product_shots.scene_line(job, joined=False) == product_shots.ONE_PHOTO_SCENE_OWN_LIGHT
    assert product_shots.scene_line(job, joined=True) == product_shots.JOINED_SCENE_OWN_LIGHT

    monkeypatch.setattr(
        new_place_photo, "current_scene_picture", lambda _job, _number: ProducedItem(file="one.png")
    )
    [(_, own)] = new_place_photo.matched(job, [1])
    [(_, shared)] = new_place_photo.matched(planned(ONE_LIGHT), [1])
    assert own.endswith(new_place_photo.MATCH_LINE_OWN_LIGHT)
    assert shared.endswith(new_place_photo.MATCH_LINE)


def test_a_clip_request_carries_the_shared_clip_look_and_not_the_place_box() -> None:
    clip_look = "Slow handheld camera, oak and cream."
    detail = {"place": OWN_LIGHT, "clip_look": clip_look}
    scene = Scene(
        job=Job(chosen_plan={PLAN_DETAIL: detail}),
        number=1,
        on_screen="product",
        saved_person_in_shot=False,
        product_setting="The table in the dark.",
    )
    description = "The table stands in the dark."
    prompt = _film_prompt(
        scene,
        FilmScene(scene=1, description=description, sounds="Room tone."),
        [],
        ("", "", False),
        line="",
        has_start=True,
        has_end=False,
    )
    assert description in prompt and clip_look in prompt
    assert OWN_LIGHT.strip() not in prompt
