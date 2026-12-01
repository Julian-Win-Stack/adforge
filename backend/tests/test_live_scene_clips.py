"""The scene card shows each saved clip before its check and the scene run finish."""

from collections.abc import Callable
from typing import Any

import pytest
from django.db.models.signals import pre_save
from django.utils import timezone
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.tasks import restart_dead_producers
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.types import Turn
from jobs import card_versions
from jobs.models import Job, ProducedItem, SceneStep

from .conftest import CLIP_PRODUCT_OK, HeldSteps, paid_for, results_of
from .test_card_versions import cards
from .test_producer_auto_fix import FLOATS, failing
from .test_producer_broll import calling, run
from .test_producer_picture_then_clip import ads
from .test_producer_plan_edits import owner_says
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, picture_checked  # noqa: F401


@pytest.mark.django_db(transaction=True)
def test_saved_clips_reach_the_scene_card_while_their_checks_run(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    def on_card() -> list[tuple[int, str | None, str, str]]:
        response = api.get(f"/api/sessions/{session_id}/scenes/")
        assert response.status_code == 200
        card = next(each for each in response.json() if each["scene"] == 2)
        return [
            (clip["number"], clip.get("status"), clip["verdict"], clip["problem"])
            for clip in card["versions"]
        ]

    while_checking = []

    def judge(_: Any) -> dict[str, Any]:
        while_checking.append(on_card())
        return failing(FLOATS) if len(while_checking) == 1 else CLIP_PRODUCT_OK

    def film_from_the_earlier_picture() -> Turn:
        first = ProducedItem.objects.filter(scene__number=2, kind="starting_picture").earliest("pk")
        return turn(
            calls=[
                (
                    "film",
                    {
                        "picture": first.pk,
                        "form": {**FILM["form"], "camera": "The phone tracks the hand"},
                    },
                ),
            ]
        )

    fake_model.answer_unscripted("check_clip_product", judge)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        film_from_the_earlier_picture,
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)

    assert while_checking == [
        [(1, "checking", "not_checked", "")],
        [(1, "redoing", "fail", FLOATS), (2, "checking", "not_checked", "")],
    ]
    assert on_card() == [(1, None, "fail", FLOATS), (2, "kept", "pass", "")]

    # The number the owner saw before the retry still selects the first filmed clip.
    fake_model.respond("produce", turn(says="The first clip is back."))
    used = api.post(f"/api/sessions/{session_id}/scenes/2/use/", {"version": 1}, format="json")
    assert used.status_code == 200, used.json()
    assert on_card() == [(1, "kept", "fail", FLOATS), (2, None, "pass", "")]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("worker_stops", [False, True], ids=["uninterrupted", "restarted"])
def test_the_owner_can_keep_a_failed_clip_by_its_card_number_in_chat(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    worker_stops: bool,
) -> None:
    fake_model.respond("check_clip_product", failing(FLOATS), CLIP_PRODUCT_OK)
    retry = {**FILM, "form": {**FILM["form"], "camera": "The phone stays still"}}
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("draw_starting_picture", {**PICTURE_FORM, "light": "Window on the right"})]),
        turn(calls=[("film", retry)]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)
    first, second = cards(api, session_id)[2]
    assert (first["number"], first["verdict"], first["in_ad"]) == (1, "fail", False)
    assert (second["number"], second["status"], second["in_ad"]) == (2, "kept", True)
    assert first["picture"] and second["picture"] and first["picture"] != second["picture"]

    for number in (1, 3):
        fake_model.respond(
            "scene_agent",
            turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
            turn(calls=[("film", FILM)]),
        )
        calling(
            fake_model,
            say,
            (
                "start_scene_agent",
                {"scene": number, "instruction": "Film the planned scene.", "quotes": ["Go on"]},
            ),
        )
        run(fake_model, steps)
    calling(fake_model, say, ("create_music", {"mood": "light upbeat lo-fi"}), ("assemble_ad", {}))
    (ad,) = ads()
    assert [cut["clip"] for cut in ad.cuts if cut["scene"] == 2] == [second["clip"]]
    filmed = paid_for().count("make_broll_clip")

    keep = ("keep_try", {"scene": 2, "version": 1})
    if worker_stops:
        join_not_saved = the_worker_stops(
            pre_save, ProducedItem, when=lambda item: item.kind == ProducedItem.Kind.FINISHED_AD
        )
        fake_model.respond("produce", turn(calls=[keep]))
        with join_not_saved, pytest.raises(WorkerStopped):
            say("keep scene 2 clip 1")
        call = ToolCall.objects.get(tool="keep_try")
        assert call.finished_at is None
        assert ads() == [ad]
        assert cards(api, session_id)[2][0]["status"] == "kept"
        saved_clips = ProducedItem.objects.filter(scene__number=2, kind="clip").count()

        the_producer_died(session_id)
        fake_model.respond("produce", turn(says="The first clip is in the ad."))
        restart_dead_producers()

        call.refresh_from_db()
        assert call.finished_at is not None and call.answer == "made"
        assert ToolCall.objects.filter(tool="keep_try").count() == 1
        assert ProducedItem.objects.filter(scene__number=2, kind="clip").count() == saved_clips
    else:
        owner_says(fake_model, say, "keep scene 2 clip 1", keep)

    assert "The ad was assembled again with it" in results_of("keep_try")[-1]
    kept, replaced = cards(api, session_id)[2]
    assert (kept["clip"], kept["number"], kept["status"], kept["verdict"]) == (
        first["clip"],
        1,
        "kept",
        "fail",
    )
    assert (replaced["clip"], replaced["number"], replaced["in_ad"]) == (second["clip"], 2, False)
    original, joined_again = ads()
    assert original == ad
    (cut,) = [cut for cut in joined_again.cuts if cut["scene"] == 2]
    assert (
        ProducedItem.objects.get(pk=cut["clip"]).file
        == ProducedItem.objects.get(pk=first["clip"]).file
    )
    assert paid_for().count("make_broll_clip") == filmed


@pytest.mark.django_db(transaction=True)
def test_keep_ad_two_scene_two_clip_one_changes_only_that_ads_clip(
    fake_model: FakeModel, say: Callable[..., None], session_id: str
) -> None:
    session = Session.objects.get(pk=session_id)
    first, second = Job.start(session), Job.start(session)
    first_scene = first.scenes.create(number=2, line="Show the mug handle.")
    second_scene = second.scenes.create(number=2, line="Show the mug rim.")
    for job, scene in ((first, first_scene), (second, second_scene)):
        filmed = ToolCall.objects.create(
            session=session,
            job=job,
            agent="producer",
            tool="start_scene_agent",
            call_id=f"filmed-ad-{job.number}",
            arguments={"ad": job.number, "scene": 2},
            finished_at=timezone.now(),
        )
        step = scene.steps.create(
            tool_call=filmed,
            kind=SceneStep.Kind.CLIP,
            status=SceneStep.Status.FINISHED,
            finished_at=timezone.now(),
            **SceneStep.snapshot(scene),
        )
        for number in (1, 2):
            scene.produced.create(
                job=job,
                step=step,
                kind=ProducedItem.Kind.CLIP,
                version=number,
                file=f"ad-{job.number}-clip-{number}.mp4",
            )

    first_before = card_versions.shown(first_scene)
    assert [clip.number for clip in first_before if clip.in_ad] == [2]
    assert [clip.number for clip in card_versions.shown(second_scene) if clip.in_ad] == [2]

    owner_says(
        fake_model,
        say,
        "keep ad 2 scene 2 clip 1",
        ("keep_try", {"ad": 2, "scene": 2, "version": 1}),
    )

    assert results_of("keep_try") == ["Scene 2 keeps clip 1."]
    assert card_versions.shown(first_scene) == first_before
    (kept,) = [clip for clip in card_versions.shown(second_scene) if clip.in_ad]
    assert (kept.number, kept.clip.file) == (1, "ad-2-clip-1.mp4")
    assert "make_broll_clip" not in paid_for()


@pytest.mark.django_db(transaction=True)
def test_a_missing_clip_number_lists_the_clips_on_the_scene_card(
    fake_model: FakeModel, say: Callable[..., None], api: APIClient, session_id: str
) -> None:
    job = Job.start(Session.objects.get(pk=session_id))
    scene = job.scenes.create(number=2, line="Show the mug.")
    # An earlier format gave a starting picture a version even if it never had a clip.
    scene.produced.create(job=job, kind=ProducedItem.Kind.CLIP, version=1, file="first.mp4")
    scene.produced.create(job=job, kind=ProducedItem.Kind.STARTING_PICTURE, file="unused.png")
    scene.produced.create(job=job, kind=ProducedItem.Kind.CLIP, version=2, file="second.mp4")
    before = cards(api, session_id)[2]
    assert [clip["number"] for clip in before] == [1, 3]

    for tool in ("keep_try", "use_version"):
        owner_says(fake_model, say, "keep scene 2 clip 2", (tool, {"scene": 2, "version": 2}))
        assert results_of(tool)[-1] == (
            "Refused: Scene 2 has no clip 2. Choose from 1, 3. Nothing was done."
        )

    assert cards(api, session_id)[2] == before
