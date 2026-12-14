"""A chat can ask for the pictures that are still being made."""

import json
from collections.abc import Callable, Sequence

import pytest
from rest_framework.test import APIClient

from chat import picture_progress
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.types import EDITING_FOR, Picture, PictureQuality
from jobs.models import Job

from .conftest import HeldSteps
from .test_one_agent_scene_pictures import draw as draw_scene
from .test_one_agent_scene_pictures import saved_plan  # noqa: F401
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)


def test_poll_names_the_picture_only_from_drawing_to_landing(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = f"/api/sessions/{session_id}/messages/"
    headers = "X-Picture-Progress"
    drawing = fake_model.draw
    captured = []

    def draw(
        *, model: str, prompt: str, quality: PictureQuality = "high", on_azure: bool = False
    ) -> Picture:
        response = api.get(path, {"picture_progress": "1"})
        [active] = json.loads(response[headers])["active"]
        assert (active["width"], active["height"]) == (720, 1280)
        assert active["usual_seconds"] == 30
        assert active["elapsed_seconds"] >= 0
        assert active["caption"] is None
        assert json.loads(response[headers])["landed"] == []
        assert headers not in api.get(path).headers
        captured.append(active["key"])
        assert quality == "medium"
        return drawing(model=model, prompt=prompt, quality=quality, on_azure=on_azure)

    monkeypatch.setattr(fake_model, "draw", draw)
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "make_picture",
                    {"prompt": "A yellow mug in a quiet kitchen.", "label": "A yellow mug."},
                )
            ]
        ),
        turn(says="Here it is."),
    )

    say("Please make a picture of a yellow mug.")

    fresh_tab = api.get(path, {"picture_progress": "1"})
    assert json.loads(fresh_tab[headers]) == {"active": [], "landed": []}
    response = api.get(path, {"picture_progress": "1", "picture_keys": ",".join(captured)})
    [posted] = [message for message in response.json() if message["attachments"]]
    assert [picture["kind"] for picture in posted["attachments"]] == ["picture"]
    assert json.loads(response[headers]) == {
        "active": [],
        "landed": [{"key": captured[0], "seq": posted["seq"]}],
    }


def test_refused_picture_has_no_frame(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("make_picture", {"prompt": "", "label": "A yellow mug."})]),
        turn(says="I need something to draw."),
    )
    say("Could you make a picture?")
    response = api.get(f"/api/sessions/{session_id}/messages/", {"picture_progress": "1"})
    assert json.loads(response["X-Picture-Progress"]) == {"active": [], "landed": []}
    assert all(not message["attachments"] for message in response.json())


def test_failed_draw_disappears_and_keeps_the_existing_notice(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gateway.types import BlockedBySafetyFilter

    def refuse(**_: object) -> Picture:
        during = api.get(f"/api/sessions/{session_id}/messages/", {"picture_progress": "1"})
        assert len(json.loads(during["X-Picture-Progress"])["active"]) == 1
        raise BlockedBySafetyFilter("No picture was returned")

    monkeypatch.setattr(fake_model, "draw", refuse)
    fake_model.respond(
        "produce",
        turn(calls=[("make_picture", {"prompt": "A yellow mug.", "label": "A yellow mug."})]),
        turn(says="I couldn't make the picture."),
    )
    say("Please make a picture of a yellow mug.")
    response = api.get(f"/api/sessions/{session_id}/messages/", {"picture_progress": "1"})
    assert json.loads(response["X-Picture-Progress"]) == {"active": [], "landed": []}
    assert any("couldn't make that picture" in message["text"] for message in response.json())


def test_progress_uses_median_of_latest_twenty_picture_times() -> None:
    from chat.picture_progress import usual_seconds

    assert usual_seconds([2, 4, 8, 16], scene=False) == 30
    assert usual_seconds([2, 4, 8, 16], scene=True) == 60
    assert usual_seconds([*range(1, 21), 1000], scene=False) == 10.5
    assert usual_seconds([60, 80, 55, 83, 28], scene=True) == 60


def test_pause_hides_a_picture_that_was_already_drawing(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = f"/api/sessions/{session_id}/"
    captured = []
    drawing = fake_model.draw

    def pause_while_drawing(
        *, model: str, prompt: str, quality: PictureQuality, on_azure: bool = False
    ) -> Picture:
        assert quality == "medium"
        during = api.get(path + "messages/", {"picture_progress": "1"})
        assert len(json.loads(during["X-Picture-Progress"])["active"]) == 1
        stopped = api.post(path + "pause/")
        assert stopped.status_code == 200
        paused = api.get(path + "messages/", {"picture_progress": "1"})
        assert json.loads(paused["X-Picture-Progress"])["active"] == []
        captured.append(True)
        return drawing(model=model, prompt=prompt, quality=quality, on_azure=on_azure)

    monkeypatch.setattr(fake_model, "draw", pause_while_drawing)
    fake_model.respond(
        "produce",
        turn(calls=[("make_picture", {"prompt": "A yellow mug.", "label": "A yellow mug."})]),
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    say("Please make a picture of a yellow mug.")
    assert captured == [True]


@pytest.mark.parametrize("several_ads", [False, True], ids=["one-ad", "several-ads"])
def test_scene_starting_picture_is_named_only_while_visible_work_is_running(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    several_ads: bool,
) -> None:
    path = f"/api/sessions/{session_id}/messages/"
    job = Job.objects.get(session_id=session_id)
    if several_ads:
        Job.start(Session.objects.get(pk=session_id), product_url="https://shop.example/another")
    edit = fake_model.edit
    keys = []

    def edit_while_polling(
        *,
        model: str,
        prompt: str,
        pictures: Sequence[bytes],
        size: str,
        quality: PictureQuality,
        on_azure: bool = False,
    ) -> Picture:
        assert quality == "high"
        during = api.get(path, {"picture_progress": "1"})
        named = json.loads(during["X-Picture-Progress"])["active"]
        if EDITING_FOR.get() == "draw_scene_picture":
            [active] = named
            expected = "Ad 1 · Scene 2 picture" if several_ads else "Scene 2 picture"
            assert active["caption"] == expected
            assert active["usual_seconds"] == 60
            assert f"{active['width']}x{active['height']}" == size
            keys.append(active["key"])
        else:
            assert named == []
        return edit(
            model=model,
            prompt=prompt,
            pictures=pictures,
            size=size,
            quality=quality,
            on_azure=on_azure,
        )

    monkeypatch.setattr(fake_model, "edit", edit_while_polling)
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    calling(
        fake_model,
        say,
        draw_scene(
            2, ad=job.number, picks=[{"library_item": 1, "take": "Show the mug while pouring."}]
        ),
    )
    run(fake_model, steps)
    response = api.get(path, {"picture_progress": "1", "picture_keys": ",".join(keys)})
    progress = json.loads(response["X-Picture-Progress"])
    assert progress["active"] == [] and len(keys) == 1
    [replacement] = progress["landed"]
    assert replacement["key"] == keys[0]
    [landed] = [message for message in response.json() if message["seq"] == replacement["seq"]]
    [picture] = landed["attachments"]
    assert picture["scene"] == 2 and picture["kind"] == "picture"


@pytest.mark.usefixtures("saved_plan")
def test_direct_scene_progress_keeps_its_key_until_the_picture_lands(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    steps: HeldSteps,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job.objects.get(session_id=session_id)
    job.product_photos = []
    job.save(update_fields=["product_photos"])
    job.product.library.all().delete()
    path = f"/api/sessions/{session_id}/messages/"
    draw = fake_model.draw
    keys: list[str] = []

    def draw_while_polling(
        *, model: str, prompt: str, quality: PictureQuality, on_azure: bool = False
    ) -> Picture:
        assert quality == "high"
        response = api.get(path, {"picture_progress": "1"})
        [active] = json.loads(response["X-Picture-Progress"])["active"]
        assert active["caption"] == "Scene 1 picture"
        assert (active["width"], active["height"]) == (720, 1280)
        keys.append(active["key"])
        return draw(model=model, prompt=prompt, quality=quality, on_azure=on_azure)

    monkeypatch.setattr(fake_model, "draw", draw_while_polling)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "draw_scene_picture",
                    {
                        "scene": 1,
                        "real_size": "The whole mug, about a palm high.",
                        "product_words": "none in view",
                        "one_step_because": "no product",
                        "description": "A mug on a shelf.",
                    },
                )
            ]
        ),
    )

    say("Draw the first scene.")
    steps.run_next()

    assert len(keys) == 1
    response = api.get(path, {"picture_progress": "1", "picture_keys": keys[0]})
    progress = json.loads(response["X-Picture-Progress"])
    assert progress["active"] == []
    [landing] = progress["landed"]
    assert landing["key"] == keys[0]
    [posted] = [message for message in response.json() if message["seq"] == landing["seq"]]
    [picture] = posted["attachments"]
    assert picture["scene"] == 1 and picture["kind"] == "picture"


@pytest.mark.usefixtures("saved_plan")
def test_direct_picture_with_references_reopens_progress_after_worker_restart(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    steps: HeldSteps,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = f"/api/sessions/{session_id}/messages/"
    edit = fake_model.edit

    def progress(*, key: str = "") -> picture_progress.Progress:
        response = api.get(path, {"picture_progress": "1", "picture_keys": key})
        status: picture_progress.Progress = json.loads(response["X-Picture-Progress"])
        return status

    def edit_while_polling(
        *,
        model: str,
        prompt: str,
        pictures: Sequence[bytes],
        size: str,
        quality: PictureQuality,
        on_azure: bool = False,
    ) -> Picture:
        assert quality == "high"
        [resumed] = progress()["active"]
        assert resumed["key"] == started["key"]
        assert f"{resumed['width']}x{resumed['height']}" == size
        return edit(
            model=model,
            prompt=prompt,
            pictures=pictures,
            size=size,
            quality=quality,
            on_azure=on_azure,
        )

    monkeypatch.setattr(fake_model, "edit", edit_while_polling)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "draw_scene_picture",
                    {
                        "scene": 1,
                        "real_size": "The whole mug, about a palm high.",
                        "product_words": "none in view",
                        "one_step_because": "no product",
                        "description": "The mug on a shelf.",
                        "picks": [{"library_item": 2, "take": "Use the side angle."}],
                    },
                )
            ]
        ),
    )

    say("Draw the first scene with the product photo.")
    [started] = progress()["active"]
    picture_progress.worker_restarted()
    assert not progress()["active"]
    steps.run_next()

    [landed] = progress(key=started["key"])["landed"]
    assert landed["key"] == started["key"]


def test_restart_hides_the_old_worker_then_reuses_a_live_draw_key(
    api: APIClient, session_id: str
) -> None:
    from uuid import uuid4

    from django.utils import timezone

    from agents.models import ToolCall
    from jobs import step_lines

    session = Session.objects.get(pk=session_id)
    call = ToolCall.objects.create(
        session=session, call_id="the-picture", tool="make_picture", agent="producer", arguments={}
    )
    path = f"/api/sessions/{session_id}/messages/"

    def poll() -> list[picture_progress.ActivePicture]:
        status: picture_progress.Progress = json.loads(
            api.get(path, {"picture_progress": "1"})["X-Picture-Progress"]
        )
        return status["active"]

    first_claim = uuid4()
    Session.objects.filter(pk=session_id).update(
        producer_running=True, producer_copy=first_claim, producer_beat_at=timezone.now()
    )
    with step_lines.for_producer(first_claim):
        picture_progress.start(call, "720x1280")
    [first] = poll()

    picture_progress.worker_restarted()
    assert poll() == []

    next_claim = uuid4()
    Session.objects.filter(pk=session_id).update(
        producer_copy=next_claim, producer_beat_at=timezone.now()
    )
    with step_lines.for_producer(next_claim):
        picture_progress.start(call, "720x1280")
    [resumed] = poll()
    assert resumed["key"] == first["key"]
    assert resumed["usual_seconds"] == first["usual_seconds"]
    assert resumed["elapsed_seconds"] >= first["elapsed_seconds"]
