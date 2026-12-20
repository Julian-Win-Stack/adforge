"""Drawing and filming update the owner's scene cards and preserve saved pictures."""

from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents.loop import SHOWN_EARLIER
from agents.scene_agent.photos import SelectedPhoto
from gateway.fake import FakeModel, turn
from jobs.models import Job, ProducedItem, Scene

from .archived_cards import (
    PICTURE_PASSES,
    checked_cards,  # noqa: F401 (a fixture)
    edit_scene_fields,
    file_change,
    finish_scene,
    saved_picture,
)
from .conftest import (
    HeldSteps,
    given_to_the_producer,
    paid_for,
    picture,
    producer_turns,
    results_of,
)
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("checked_cards")]

FRONT = {"library_item": 1, "take": "Copy the shape and glaze."}


@pytest.fixture(autouse=True)
def picture_checks(fake_model: FakeModel) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


def scene_card(api: APIClient, session_id: str) -> dict[str, Any]:
    response = api.get(f"/api/sessions/{session_id}/scenes/")
    assert response.status_code == 200
    return next(each for each in response.json() if each["scene"] == 2)


def assert_picture_shown_once_before(
    conversation: list[dict[str, Any]], answer: dict[str, Any], key: str
) -> None:
    [shown_at] = [
        index
        for index, item in enumerate(conversation)
        for picture in item.get("pictures", [])
        if picture["key"] == key
    ]
    assert shown_at < conversation.index(answer)


def make_start(fake_model: FakeModel, steps: HeldSteps, say: Callable[..., None]) -> ProducedItem:
    calling(fake_model, say, draw(2, picks=[FRONT]))
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    steps.run_held()
    return Scene.objects.get(number=2).produced.filter(kind="starting_picture").latest("pk")


def test_picture_is_off_the_card_until_filmed_then_joins_its_clip(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    starting = make_start(fake_model, steps, say)
    # Neither the card nor the chat shows a picture before it is filmed (#1970).
    cards = api.get(f"/api/sessions/{session_id}/scenes/").json()
    assert not any(each["scene"] == 2 for each in cards)
    url = file_store.url(starting.file)
    assert url not in str(api.get(f"/api/sessions/{session_id}/messages/").json())

    clip = finish_scene(fake_model, steps, say, 2)
    after = scene_card(api, session_id)
    [version] = after["versions"]
    assert version["picture"] == after["picture"]
    [start] = after["pictures"]
    assert start["clips"] == [1]
    assert clip.picture == starting
    messages = api.get(f"/api/sessions/{session_id}/messages/").json()
    signals = [message["step"] for message in messages if message["step"] is not None]
    assert signals[-1] == {"ad": 1, "scene": 2, "kind": "clip", "state": "made"}


def test_a_saved_end_picture_still_shows_the_clip_that_used_it(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    starting = make_start(fake_model, steps, say)
    assert starting.scene is not None
    end = saved_picture(starting.scene, start=starting)
    [start] = scene_card(api, session_id)["pictures"]
    assert start["ends"] == [{"number": 1, "url": file_store.url(end.file), "clips": []}]
    clip = finish_scene(fake_model, steps, say, 2)
    clip.sent = {**(clip.sent or {}), "end_picture": {"file": end.file}}
    clip.save(update_fields=["sent"])

    after = scene_card(api, session_id)
    [start] = after["pictures"]
    assert start["ends"] == [{"number": 1, "url": file_store.url(end.file), "clips": [1]}]
    [version] = after["versions"]
    assert version["sent"]["end_picture"]["file"] == end.file


@pytest.mark.parametrize(
    "edit",
    [
        ("edit_scene", {"scene": 2, "line": "This mug is just right for a hot cup of tea today."}),
        ("edit_scene", {"scene": 2, "shows": "A hand turns the mug on the desk."}),
        ("set_place", {"scene": 2, "new_place": "A desk beside a tall window."}),
    ],
    ids=["line", "action", "place"],
)
def test_an_edit_makes_the_broll_starting_picture_and_clip_stale(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    edit: tuple[str, dict[str, str | int]],
) -> None:
    make_start(fake_model, steps, say)
    finish_scene(fake_model, steps, say, 2)
    tool, arguments = edit
    if tool == "edit_scene":
        changes = {field: value for field, value in arguments.items() if field != "scene"}
        current = edit_scene_fields(Scene.objects.get(number=2), **changes)
        calling(fake_model, say, (tool, {"scene": 2, "scene_plan": current}))
    else:
        calling(fake_model, say, edit)
    answer = results_of(tool)[-1]
    assert "starting picture" in answer and "clip" in answer and "stale" in answer


def test_only_the_filmed_picture_is_kept_as_a_version_and_the_look_sees_it(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond(
        "check_scene_picture",
        {**PICTURE_PASSES, "physics": {"passes": False, "says": "The hand floats."}},
        PICTURE_PASSES,
    )
    first = make_start(fake_model, steps, say)
    chosen = make_start(fake_model, steps, say)
    assert first.file != chosen.file
    finish_scene(fake_model, steps, say, 2)
    [version] = scene_card(api, session_id)["versions"]
    calling(fake_model, say, ("see", {"scene": 2, "what": "version", "number": 1}))
    conversation = given_to_the_producer(producer_turns())
    [answer] = [each for each in conversation if each.get("tool") == "see"]
    assert version["picture"] == file_store.url(chosen.file)
    assert_picture_shown_once_before(conversation, answer, chosen.file)
    assert any(
        "starting picture" in line.lower() and line.endswith(SHOWN_EARLIER)
        for line in answer["result"].splitlines()
    )


def change_source(number: int, *, remove: bool) -> None:
    source = Job.objects.get().product.library.get(number=number)
    if remove:
        source.delete()
    else:
        source.file = file_store.save("replacement.png", picture(30, 40, (90, 100, 110)))
        source.save(update_fields=["file"])


@pytest.mark.parametrize("number,remove", [(1, True), (1, False), (2, True)])
def test_only_a_photo_used_by_the_picture_makes_it_stale_when_the_library_changes(
    fake_model: FakeModel, steps: HeldSteps, say: Callable[..., None], number: int, remove: bool
) -> None:
    make_start(fake_model, steps, say)
    finish_scene(fake_model, steps, say, 2)

    change_source(number, remove=remove)
    calling(fake_model, say, ("edit_scene", {"scene": 2, "overlay": "A new caption"}))

    answer = results_of("edit_scene")[-1]
    assert ("starting picture and clip are stale" in answer) is (number == 1)


def test_a_removed_picture_source_is_refused_before_paying_for_film(
    fake_model: FakeModel, steps: HeldSteps, say: Callable[..., None]
) -> None:
    make_start(fake_model, steps, say)
    change_source(1, remove=True)

    calling(fake_model, say, film(2))

    assert "out of date" in results_of("film")[-1]
    assert "make_broll_clip" not in paid_for()


def test_an_abandoned_redraw_keeps_the_existing_clip_and_its_picture_current(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    make_start(fake_model, steps, say)
    finish_scene(fake_model, steps, say, 2)
    before = scene_card(api, session_id)
    [original] = before["pictures"]
    assert original == {"number": 1, "url": before["picture"], "clips": [1], "ends": []}

    note = "Try a new angle for the mug."
    fake_model.respond(
        "produce",
        turn(calls=[file_change(2, note), draw(2, description=note, picks=[FRONT])]),
        turn(says="I'll try that angle."),
    )
    say(note)
    steps.run_held()
    live = scene_card(api, session_id)
    redraw, first = live["pictures"]
    assert first == original and redraw["clips"] == []
    assert live["picture"] == before["picture"]
    scene = Scene.objects.get(number=2)
    new_start = scene.produced.filter(kind="starting_picture").latest("pk")
    end = saved_picture(scene, start=new_start)

    calling(
        fake_model,
        say,
        (
            "give_up",
            {
                "scene": 2,
                "reason": "The angle will not work.",
                "alternative": "Keep the first view.",
            },
        ),
    )
    after = scene_card(api, session_id)
    assert after["picture"] == before["picture"]
    assert after["versions"][-1]["url"] == before["versions"][-1]["url"]
    assert after["versions"][-1]["picture"] == original["url"]
    calling(fake_model, say, ("edit_scene", {"scene": 2, "overlay": "A different caption"}))
    assert "clip is stale" not in results_of("edit_scene")[-1]

    calling(
        fake_model,
        say,
        ("see", {"scene": 2, "what": "starting_picture", "number": 2}),
        ("see", {"scene": 2, "what": "end_picture", "number": 1}),
        ("see", {"scene": 2, "what": "end_picture", "number": 99}),
    )
    conversation = given_to_the_producer(producer_turns())
    start_call, end_call, missing = [each for each in conversation if each.get("tool") == "see"]
    [seen_end] = end_call["pictures"]
    assert f"Scene 2, starting picture 2 {SHOWN_EARLIER}" in start_call["result"]
    assert_picture_shown_once_before(conversation, start_call, new_start.file)
    assert seen_end["label"] == "Scene 2, end picture 1"
    assert file_store.url(new_start.file) == redraw["url"]
    assert seen_end["key"] == end.file
    assert "Scene 2 has no end picture 99." in missing["result"]
    assert not missing.get("pictures")


@pytest.mark.parametrize("extra_pick", [False, True])
@pytest.mark.parametrize("remove", [False, True])
def test_edited_picture_and_clip_keep_the_original_draws_photo_dependencies(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    extra_pick: bool,
    remove: bool,
) -> None:
    original = make_start(fake_model, steps, say)
    scene = Scene.objects.get(number=2)
    changed = edit_scene_fields(scene, line="This mug holds a warm drink.")
    calling(fake_model, say, ("edit_scene", {"scene": 2, "scene_plan": changed}))
    scene.refresh_from_db()
    source = scene.job.product.library.get(number=2)
    picked = []
    if extra_pick:
        picked.append(
            SelectedPhoto(
                file=source.file,
                library_number=source.number,
                original_file=source.file,
                line="Use the mug's side.",
            ).model_dump()
        )
    edited = saved_picture(
        scene, sent={"edited_from": original.pk, "photos": picked, "scene": {"line": scene.line}}
    )
    finish_scene(fake_model, steps, say, 2)
    assert scene.produced.filter(kind="clip").latest("pk").picture_id == edited.pk

    change_source(1, remove=remove)
    calling(fake_model, say, ("edit_scene", {"scene": 2, "overlay": "A new caption"}))
    assert "starting picture and clip are stale" in results_of("edit_scene")[-1]
    before = paid_for().count("make_broll_clip")
    calling(fake_model, say, film(2))
    assert "out of date" in results_of("film")[-1]
    assert paid_for().count("make_broll_clip") == before
