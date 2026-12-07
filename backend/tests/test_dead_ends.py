"""The round 6 dead ends (decisions/dead-ends-root-cause.md): each left an ad that nothing in
the app could finish. Historical clip checkpoints remain explicit fixtures, and the
Producer's current tools recover the affected scenes."""

import dataclasses
import io
from collections.abc import Callable
from datetime import timedelta

import PIL.Image
import PIL.ImageDraw
import pytest
from django.utils import timezone
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from agents import tasks
from agents.models import ToolCall
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import work
from jobs.ad_photos import photos_for_ad
from jobs.library import PagePhoto, PictureLabel, add_to_library
from jobs.models import (
    HISTORICAL_SCENE_WORK,
    AgentFix,
    Job,
    ProducedItem,
    ProductPhoto,
    ProductVideo,
    Scene,
    SceneStep,
)
from jobs.product_videos import save_videos

from .archived_cards import edit_scene_fields
from .conftest import (
    MUG_FRONT,
    REFERENCES_ENOUGH,
    REVIEW_FIRST_AD,
    HeldSteps,
    ScriptedProducer,
    handoffs,
    recorded,
)
from .legacy_ads import archived_broll_checked, archived_planned  # noqa: F401
from .legacy_records import (
    historical_snapshot,
    legacy_clip_of_scene_2,
    seed_legacy_clip,
    seed_legacy_fix,
)
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import (
    calling,
    checked,  # noqa: F401 (a fixture)
    picture_of,
    run,
)
from .test_producer_scenes import step_messages
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def striped() -> bytes:
    """A photo unlike either of the page's, which are each one colour."""
    image = PIL.Image.new("RGB", (800, 600), (236, 229, 206))
    draw = PIL.ImageDraw.Draw(image)
    for left in range(0, 800, 100):
        draw.rectangle((left, 0, left + 49, 599), fill=(60, 40, 120))
    file = io.BytesIO()
    image.save(file, format="PNG")
    return file.getvalue()


MUG_BACK = striped()


def last_result(tool: str) -> str:
    return ToolCall.objects.filter(tool=tool).latest("id").result


def recorded_clip_waiting_for_worker(
    fake_model: FakeModel, steps: HeldSteps, say: Callable[..., None]
) -> SceneStep:
    """An old clip was saved before its worker stopped, but has not been judged yet."""
    step = legacy_clip_of_scene_2(fake_model, steps, say, prepared=True, run_step=False)
    seed_legacy_clip(step)
    # The old producer made Scribe words before it queued filming. Restore that authentic
    # stored transcript so a free keep also keeps captions without asking Scribe again.
    transcript = SceneStep.objects.create(
        scene=step.scene,
        tool_call=step.tool_call,
        kind=SceneStep.Kind.TRANSCRIPT,
        status=SceneStep.Status.FINISHED,
        **historical_snapshot(step.scene),
    )
    ProducedItem.objects.create(
        job=step.scene.job,
        scene=step.scene,
        step=transcript,
        kind=ProducedItem.Kind.TRANSCRIPT,
        version=1,
        made_from=step.made_from,
        text=step.line,
        words=[
            {"text": word, "start": n * 0.4, "end": (n + 1) * 0.4}
            for n, word in enumerate(step.line.split())
        ],
    )
    return step


# --- A scene is finished only when its clip step is ---------------------------------------


@pytest.mark.parametrize(
    "stop",
    ["worker_restart", "retired_dispatch"],
    ids=["old worker restarts after keeping its clip", "old queued step is retired"],
)
def test_a_clip_step_that_stops_after_its_first_clip_leaves_its_scene_to_make_again(
    fake_model: FakeModel,
    clipped_but_2: None,
    steps: HeldSteps,
    say: Callable[..., None],
    stop: str,
) -> None:
    old = recorded_clip_waiting_for_worker(fake_model, steps, say)
    calls = old.tool_call.model_calls.count()
    fake_model.respond("produce", turn(says="The old clip stopped."))
    if stop == "worker_restart":
        steps.held.remove(old.pk)
        SceneStep.objects.filter(pk=old.pk).update(taken_at=timezone.now())
        tasks.carry_on_after_the_worker_starts()
    else:
        steps.run_next()
    old.refresh_from_db()
    assert old.status == SceneStep.Status.FAILED
    assert Scene.objects.get(number=2).status == Scene.Status.PLANNED
    saved = old.produced.get(kind=ProducedItem.Kind.CLIP)
    assert work.kept_before_it_failed(old.scene) == saved
    assert f"version {saved.version}" in old.result
    assert "keep_try" in old.result
    assert "start_scene_agent" not in old.result
    assert old.tool_call.model_calls.count() == calls

    calling(fake_model, say, ("assemble_ad", {}))
    assert "scene 2 isn't finished" in last_result("assemble_ad")
    picture_of(fake_model, steps, say, 2)
    calling(fake_model, say, film(2, seconds=7))
    assert last_result("film").startswith("Started filming scene 2"), last_result("film")
    run(fake_model, steps)
    calling(fake_model, say, keep(2))
    assert last_result("keep_clip").startswith("Kept try 1"), last_result("keep_clip")
    calling(fake_model, say, ("assemble_ad", {}), REVIEW_FIRST_AD)
    ad = ProducedItem.objects.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert [cut["clip"] for cut in ad.cuts if cut["scene"] == 2] == [
        Scene.objects.get(number=2)
        .produced.filter(kind=ProducedItem.Kind.CLIP)
        .latest("version")
        .pk
    ]


# --- The worker-start cleanup survives a try killed mid-judge ------------------------------


def killed_mid_judge_of_try_1(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
) -> SceneStep:
    """Read an old unfinished try whose worker stopped while its clip was judged."""
    step = legacy_clip_of_scene_2(fake_model, steps, say)
    step.kind = HISTORICAL_SCENE_WORK
    step.status = SceneStep.Status.RUNNING
    step.finished_at = None
    step.save(update_fields=["kind", "status", "finished_at"])
    fixing = seed_legacy_fix(step, tries=1, finished=False)
    tried = fixing.tries.get()
    assert tried.clip is not None
    ProducedItem.objects.filter(pk=tried.clip.pk).update(ruling={"pictures": {}})
    return step


def test_a_try_killed_mid_judge_is_cleaned_up_as_the_worker_starts(
    fake_model: FakeModel,
    archived_broll_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    step = killed_mid_judge_of_try_1(fake_model, steps, say)
    try_clip = ProducedItem.objects.get(kind="clip", scene__number=2, remake=1)
    # What the kill leaves: the try judged only as far as its pictures.
    assert try_clip.ruling is not None and set(try_clip.ruling) == {"pictures"}

    # The try isn't taken for an old auto-fix remake, so reading the scene doesn't crash.
    work.versions(Scene.objects.get(number=2))
    fake_model.respond("produce", turn(says="Scene 2 stopped."))
    tasks.carry_on_after_the_worker_starts()

    step.refresh_from_db()
    assert step.status == SceneStep.Status.FAILED
    assert AgentFix.objects.get().finished_at is not None


# --- A step whose worker was killed is failed once its heartbeat stops ---------------------


def queued_film(fake_model: FakeModel, steps: HeldSteps, say: Callable[..., None]) -> SceneStep:
    picture_of(fake_model, steps, say, 2)
    calling(fake_model, say, film(2, seconds=7))
    assert last_result("film").startswith("Started filming scene 2"), last_result("film")
    (step_id,) = steps.held
    steps.held.clear()
    return SceneStep.objects.get(pk=step_id)


def test_a_live_or_waiting_step_is_never_failed_as_dead(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    step = queued_film(fake_model, steps, say)
    long_ago = timezone.now() - timedelta(minutes=30)
    # Queued even for a long time is safe: no worker has taken the step.
    SceneStep.objects.filter(pk=step.pk).update(seen_at=long_ago)
    tasks.fail_dead_steps()
    assert SceneStep.objects.get(pk=step.pk).status == SceneStep.Status.RUNNING

    # A worker finishing a slow render has a current heartbeat.
    SceneStep.objects.filter(pk=step.pk).update(taken_at=long_ago, seen_at=timezone.now())
    tasks.fail_dead_steps()
    assert SceneStep.objects.get(pk=step.pk).status == SceneStep.Status.RUNNING
    assert not handoffs("make_broll_clip")


def test_a_step_failed_as_dead_that_finishes_after_all_stays_failed(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calling(fake_model, say, draw())
    (step_id,) = steps.held
    making = tasks.STEP_WORK[SceneStep.Kind.DRAW_SCENE_PICTURE].make

    def silent_for_long(step: SceneStep) -> ProducedItem | None:
        # Its heartbeat stopped for longer than the limit while it worked, so it was failed.
        made = making(step)
        long_ago = timezone.now() - timedelta(minutes=6)
        SceneStep.objects.filter(pk=step.pk).update(seen_at=long_ago)
        fake_model.respond("produce", turn(says="Scene 1's starting picture stopped."))
        tasks.fail_dead_steps()
        return made

    monkeypatch.setitem(
        tasks.STEP_WORK,
        SceneStep.Kind.DRAW_SCENE_PICTURE,
        dataclasses.replace(
            tasks.STEP_WORK[SceneStep.Kind.DRAW_SCENE_PICTURE], make=silent_for_long
        ),
    )
    steps.run_next()

    step = SceneStep.objects.get(pk=step_id)
    assert step.status == SceneStep.Status.FAILED
    assert Scene.objects.get(number=1).status == Scene.Status.PLANNED


def test_a_step_failed_as_dead_whose_work_then_fails_says_so_once(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calling(fake_model, say, draw())
    (step_id,) = steps.held

    def failed_as_dead_then_raises(step: SceneStep) -> ProducedItem | None:
        SceneStep.objects.filter(pk=step.pk).update(seen_at=timezone.now() - timedelta(minutes=6))
        fake_model.respond("produce", turn(says="Scene 1's starting picture stopped."))
        tasks.fail_dead_steps()
        raise RuntimeError("the video service broke too")

    monkeypatch.setitem(
        tasks.STEP_WORK,
        SceneStep.Kind.DRAW_SCENE_PICTURE,
        dataclasses.replace(
            tasks.STEP_WORK[SceneStep.Kind.DRAW_SCENE_PICTURE], make=failed_as_dead_then_raises
        ),
    )
    steps.run_next()

    step = SceneStep.objects.get(pk=step_id)
    assert step.status == SceneStep.Status.FAILED
    assert step.reason == "Its work stopped partway, and it was never heard from again."
    # The chat's scene card is told once, and why is recorded once (spec #272).
    ended = [
        step for _, _, _, step in step_messages(api, session_id) if step["state"] == "not_made"
    ]
    assert ended == [{"ad": 1, "scene": 1, "kind": "starting_picture", "state": "not_made"}]
    not_made = [text for _, text in recorded(api, session_id) if "couldn't be made" in text]
    assert not_made == ["Scene 1's starting picture couldn't be made: it was stopped partway."]


# --- A page read again only adds photos -----------------------------------------------------


def test_a_page_read_again_after_the_plan_keeps_every_photo_and_its_colour_mark(
    archived_planned: None,  # noqa: F811
) -> None:
    job = Job.objects.get()
    before = list(
        job.product.photos.order_by("position").values_list("pk", "position", "source_url")
    )
    marked = list(photos_for_ad(job).filter(shows_product_colour=True).values_list("pk", flat=True))
    assert marked

    # A second read of the same page, as a slow read and a producer started again did.
    work.save_photos(job, [url for _pk, _position, url in before], faces=frozenset())

    after = list(
        job.product.photos.order_by("position").values_list("pk", "position", "source_url")
    )
    assert after == before
    assert list(
        photos_for_ad(job).filter(shows_product_colour=True).values_list("pk", flat=True)
    ) == (marked)


def test_a_page_read_again_adds_only_the_photos_the_job_doesnt_have(
    checked: None,  # noqa: F811
    httpserver: HTTPServer,
) -> None:
    job = Job.objects.get()
    before = list(
        job.product.photos.order_by("position").values_list(
            "pk", "position", "source_url", "file", "has_face"
        )
    )
    kept = [url for _pk, _position, url, _file, _has_face in before]
    # The page now also has a copy of its front photo under another name, and a new photo.
    httpserver.expect_request("/cdn/mug-front-copy.png").respond_with_data(
        MUG_FRONT, content_type="image/png"
    )
    httpserver.expect_request("/cdn/mug-back.png").respond_with_data(
        MUG_BACK, content_type="image/png"
    )
    copy, new = (
        httpserver.url_for("/cdn/mug-front-copy.png"),
        httpserver.url_for("/cdn/mug-back.png"),
    )

    # The identical downloaded bytes prove it is a copy. A new face mark on the copy
    # cannot change the earlier read's stored photo.
    assert work.save_photos(job, [new, *kept, copy], faces=frozenset({copy})) == []

    after = list(
        job.product.photos.order_by("position").values_list(
            "pk", "position", "source_url", "file", "has_face"
        )
    )
    assert after[:-1] == before
    assert after[-1][2] == new


# --- The ad's colour is advice, never a gate ------------------------------------------------


def test_a_video_with_no_link_is_kept_once_when_the_page_is_read_again(
    checked: None,  # noqa: F811
) -> None:
    job = Job.objects.get()
    player = {"src": "", "poster": "", "kind": "iframe"}
    ProductVideo.objects.create(product=job.product, position=1, source_url="", kind="iframe")

    assert (
        save_videos(
            job,
            [player, {**player, "poster": "https://example.com/p.jpg"}],
            page_url=job.product.product_url,
        )
        == []
    )
    assert job.product.videos.count() == 1


def test_a_colour_photo_beyond_the_old_models_photo_limit_can_be_picked_explicitly(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    job = Job.objects.get()
    # A page with as many photos as a job keeps, plus video pictures, and the one photo in
    # the ad's colour last.
    job.colour_photo_positions = [55]
    job.save(update_fields=["colour_photo_positions"])
    front = job.product.photos.get(position=1)
    for position in range(3, 56):
        ProductPhoto.objects.create(
            product=job.product,
            position=position,
            file=front.file,
            source_url=f"https://example.com/{position}.png",
        )
    for position in range(3, 56):
        add_to_library(
            job,
            front.file,
            PictureLabel(
                kind="side", side="front", alone="yes", colour="green", label=f"View {position}."
            ),
            PagePhoto(photo=position),
        )
    draw_picture_from(fake_model, steps, say, 55)
    made = ProducedItem.objects.get(kind="starting_picture", scene__number=1)
    assert made.sent is not None
    assert made.sent["photos"][0]["library_number"] == 55
    asked = ModelCall.objects.get(purpose="draw_scene_picture")
    assert asked.handoff["pictures"][0] == front.file
    # Automatic page views can fill the remaining slots without displacing the explicit pick.
    assert len(asked.handoff["pictures"]) == 16


def test_a_starting_picture_is_made_with_no_photo_marked_in_the_ads_colour(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    job = Job.objects.get()
    # Every photo shows the product in a pack or beside its other colours, so none is marked.
    job.colour_photo_positions = []
    job.save(update_fields=["colour_photo_positions"])
    draw_picture_from(fake_model, steps, say, 2)
    made = ProducedItem.objects.get(kind="starting_picture", scene__number=1)
    assert made.sent is not None
    assert made.sent["photos"][0]["library_number"] == 2
    assert made.sent["photos"][0]["file"] == job.product.photos.get(position=2).file
    assert (
        ModelCall.objects.get(purpose="check_scene_picture").handoff["product_colour"]
        == job.product_colour
        == "green"
    )


def draw_picture_from(
    fake_model: FakeModel, steps: HeldSteps, say: Callable[..., None], number: int
) -> None:
    """The Producer explicitly selects a library reference for the starting picture."""
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    calling(
        fake_model,
        say,
        draw(1, picks=[{"library_item": number, "take": "Copy this view of the glaze."}]),
    )
    assert last_result("draw_scene_picture").startswith("Started"), last_result(
        "draw_scene_picture"
    )
    run(fake_model, steps)


# --- Whole-build check C (spec #247 Testing Decisions, ticket #266): each dead end of the Oct
# 21 audit, driven by the scripted producer, is a tool answer with the reason, never a stop. --


def red_in_the_chat(api: APIClient, session_id: str) -> list[str]:
    return [
        message["text"]
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
        if message["level"] == "problem"
    ]


@pytest.fixture
def clipped_but_2(
    fake_model: FakeModel,
    archived_broll_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    """Open an older ad with the music and scenes 1 and 3 already saved."""
    calling(fake_model, say, ("create_music", {"mood": "light upbeat lo-fi"}))
    for number in (1, 3):
        legacy_clip_of_scene_2(fake_model, steps, say, prepared=True, scene_number=number)


def test_dead_end_a_clip_from_a_failed_step_is_kept_or_made_again_on_the_producers_say(
    api: APIClient,
    say: Callable[..., None],
    producer: ScriptedProducer,
    fake_model: FakeModel,
    clipped_but_2: None,
    session_id: str,
) -> None:
    old = recorded_clip_waiting_for_worker(fake_model, producer.steps, say)
    kept = old.produced.get(kind=ProducedItem.Kind.CLIP)
    paid = ModelCall.objects.count()

    producer.woken(("keep_try", {"scene": 2, "try_number": 0}), "Scene 2 keeps its clip.")

    old.refresh_from_db()
    assert old.result.startswith("Background step failed: scene 2's clip")
    assert old.status == SceneStep.Status.FINISHED
    assert ("problem", "Scene 2's clip couldn't be made: the video model couldn't make it.") in (
        recorded(api, session_id)
    )
    assert last_result("keep_try") == (
        f"Scene 2's clip (version {kept.version}), made before its step ended, is the scene's "
        "clip now. Scene 2 is finished."
    )
    assert Scene.objects.get(number=2).status == Scene.Status.FINISHED
    assert set(ModelCall.objects.order_by("id")[paid:].values_list("purpose", flat=True)) <= {
        "produce",
    }
    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad.")
    ad = ProducedItem.objects.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert [cut["clip"] for cut in ad.cuts if cut["scene"] == 2] == [kept.pk]
    assert ad.captions


def test_a_saved_clip_that_no_longer_matches_the_scene_cannot_be_kept(
    fake_model: FakeModel,
    archived_broll_checked: None,  # noqa: F811
    producer: ScriptedProducer,
    say: Callable[..., None],
) -> None:
    old = recorded_clip_waiting_for_worker(fake_model, producer.steps, say)
    calls = old.tool_call.model_calls.count()
    producer.woken("Scene 2's old work stopped.")
    Scene.objects.filter(pk=old.scene_id).update(shows="The mug is carried out to the garden.")

    producer.told("Use the clip you saved.", ("keep_try", {"scene": 2, "try_number": 0}), turn())

    assert "changed since that clip was made for it" in last_result("keep_try")
    assert SceneStep.objects.get(pk=old.pk).status == SceneStep.Status.FAILED
    assert old.tool_call.model_calls.count() == calls


def test_a_step_with_no_heartbeat_can_restart_after_the_owner_chooses(
    api: APIClient,
    say: Callable[..., None],
    producer: ScriptedProducer,
    fake_model: FakeModel,
    clipped_but_2: None,
    session_id: str,
) -> None:
    dead = queued_film(fake_model, producer.steps, say)
    paid = len(handoffs("make_broll_clip"))
    # A worker took it before submitting a clip and stopped six minutes ago.
    long_ago = timezone.now() - timedelta(minutes=6)
    SceneStep.objects.filter(pk=dead.pk).update(taken_at=long_ago, seen_at=long_ago)

    fake_model.respond("produce", turn(says="Scene 2 stopped. Film it again or remove it?"))
    tasks.fail_dead_steps()

    dead.refresh_from_db()
    assert fake_model.left("produce") == 0
    assert dead.status == SceneStep.Status.FAILED
    assert "Its work stopped partway, and it was never heard from again." in dead.result
    assert "possibly billed request" in dead.result
    assert ToolCall.objects.filter(tool="film", arguments__scene=2).count() == 1
    assert len(handoffs("make_broll_clip")) == paid
    assert ("problem", "Scene 2's clip couldn't be made: it was stopped partway.") in recorded(
        api, session_id
    )
    assert ("", {"ad": 1, "scene": 2, "kind": "clip", "state": "not_made"}) in [
        (text, signal) for _, _, text, signal in step_messages(api, session_id)
    ]

    producer.told("Film scene 2 again", film(2, seconds=7), "I started scene 2 again.")
    assert last_result("film").startswith("Started filming scene 2"), last_result("film")
    producer.steps_run()
    producer.told("Keep the new clip.", keep(2), "I kept it.")
    assert last_result("keep_clip").startswith("Kept try 1"), last_result("keep_clip")
    assert Scene.objects.get(number=2).status == Scene.Status.FINISHED
    assert len(handoffs("make_broll_clip")) == paid + 1
    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad.")
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()


ON_SALE = "Yours today for just $19.00 from Kiln & Co, now on sale."


def test_dead_end_a_note_with_one_impossible_part_has_the_rest_done_and_that_part_named(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    httpserver: HTTPServer,
) -> None:
    other_product = httpserver.url_for("/products/teapot")
    httpserver.expect_request("/products/teapot").respond_with_data(
        f'<html><head><link rel="canonical" href="{other_product}"></head>'
        "<body><h1>Glass Teapot</h1></body></html>",
        content_type="text/html",
    )
    checked_before = ModelCall.objects.filter(purpose="fact_check").count()
    closing = edit_scene_fields(Scene.objects.get(number=3), line=ON_SALE)
    producer.told(
        f"Add my teapot too ({other_product}), and have scene 3 say it's on sale for $19.",
        [
            ("read_page", {"link": other_product, "target_seconds": None}),
            ("edit_scene", {"scene": 3, "scene_plan": closing}),
        ],
        "Scene 3 now says it's on sale. The teapot needs an ad of its own: start a new ad for it.",
    )

    # The impossible part is a can't, naming why; the rest of the note is done.
    refused = last_result("read_page")
    assert refused.startswith("Refused:") and "start a new ad for that" in refused
    assert ToolCall.objects.filter(tool="read_page").latest("id").answer == "cant"
    edited = ToolCall.objects.get(tool="edit_scene")
    assert edited.answer == "made", edited.result
    assert Scene.objects.get(number=3).line == ON_SALE
    # The new line isn't checked by the edit: it waits for the producer's planning checks
    # (#254: the checks run again on changed lines; code never reruns on its own).
    assert "Run the planning checks to review the claims in scene 3" in edited.result
    assert not Scene.objects.get(number=3).fact_checked
    assert ModelCall.objects.filter(purpose="fact_check").count() == checked_before


def test_a_film_that_runs_at_once_is_not_paid_or_judged_again_on_redelivery(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picture_of(fake_model, steps, say, 2)
    monkeypatch.setattr(tasks.run_scene_step, "delay", tasks.run_scene_step)
    fake_model.respond("check_clip_references", {**REFERENCES_ENOUGH, "verdict": "maybe"})
    fake_model.answer_unscripted("produce", lambda _: turn(says="Scene 2's clip is made."))

    calling(fake_model, say, film(2, seconds=7))
    step = SceneStep.objects.get(kind=SceneStep.Kind.FILM_SCENE, scene__number=2)
    assert step.status == SceneStep.Status.FINISHED, step.result
    tasks.run_scene_step(step.pk)

    assert len(handoffs("make_broll_clip")) == 1
    judged = [asked for asked in fake_model.asked if asked.purpose == "check_clip_references"]
    # Asked twice, by the judge's own ask-again, and never told the rule its answer broke.
    assert len(judged) == 2
    first, again = judged
    assert again.instructions == first.instructions
