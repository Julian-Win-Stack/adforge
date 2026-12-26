"""What a drawn picture request carries of the plan's light and look (spec #2125, change 10)."""

import pytest

from agents import product_shots
from agents.models import PLAN_DETAIL
from agents.plan_tools import _look_with_place
from agents.scene_agent import new_place_photo
from jobs.models import Job, ProducedItem, Scene
from jobs.scene_look import setting_line

ONE_LIGHT = "A kitchen table in the evening."
OWN_LIGHT = " Light per shot: a kitchen table, oak and cream. "


def planned(place: str | None) -> Job:
    return Job(chosen_plan=None if place is None else {PLAN_DETAIL: {"place": place}})


def test_the_shared_look_keeps_the_place_without_a_label_the_picture_model_would_read() -> None:
    assert _look_with_place("Calm, handheld.", OWN_LIGHT) == (
        "Calm, handheld. Every shot keeps: a kitchen table, oak and cream."
    )


@pytest.mark.parametrize("place", [None, ONE_LIGHT, "per shot: warm colours"])
def test_every_other_plan_asks_for_what_it_asked_before(place: str | None) -> None:
    job = planned(place)
    scene = Scene(job=job, product_setting="On the table, lit from the left.")
    assert setting_line(scene) == "Product setting: On the table, lit from the left."
    assert product_shots.match_line(job, joined=False) == product_shots.ONE_PHOTO_MATCH
    assert product_shots.match_line(job, joined=True) == product_shots.JOINED_MATCH
    assert product_shots.scene_line(job, joined=False) == product_shots.ONE_PHOTO_SCENE
    assert product_shots.scene_line(job, joined=True) == product_shots.JOINED_SCENE


def test_a_scene_names_its_own_light_and_takes_none_from_another_scenes_picture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = planned(OWN_LIGHT)
    scene = Scene(job=job, product_setting="The table in the dark.")
    said = setting_line(scene)
    assert "The table in the dark." in said and "Product setting" not in said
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
