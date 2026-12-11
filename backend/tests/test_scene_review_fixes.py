"""The Producer's picture checks and scene recovery through the owner chat."""

import pytest

from adforge import file_store
from agents import pause, tasks
from chat.models import Session
from gateway.fake import FakeModel, turn
from jobs import library
from jobs.models import Job, ProducedItem, ProductVideo, SceneStep

from .conftest import ScriptedProducer, WorkerStopped, a_video, handoffs, results_of
from .test_broll_sent_list_end_to_end import as_owner_videos
from .test_free_scene_plan import free_plan
from .test_one_agent_cast import CAST, shot
from .test_one_agent_recovery import _approved_plan
from .test_one_agent_scene_pictures import draw, recent_results
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_restart_during_pause_finishes_a_started_draw_and_cancels_an_unstarted_draw(
    planned: None, fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", WorkerStopped(), PICTURE_PASSES)
    producer.told("Draw the two scenes.", [draw(1), draw(2)])
    with pytest.raises(WorkerStopped):
        producer.steps.run_next()

    session = Session.objects.get(pk=producer.session_id)
    pause.pause(session)
    tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()

    rows = SceneStep.objects.filter(kind=SceneStep.Kind.DRAW_SCENE_PICTURE).order_by(
        "scene__number"
    )
    started, unstarted = rows
    assert (started.scene.number, started.status) == (1, SceneStep.Status.FINISHED)
    assert (unstarted.scene.number, unstarted.status) == (2, SceneStep.Status.CANCELLED)
    assert unstarted.taken_at is None
    assert len(handoffs("draw_scene_picture")) == 1
    # The producer reads the pause with the owner's next word.
    producer.told("Go on.", "Going on.")
    assert "Cancelled before a worker took them" in str(handoffs("produce")[-1])


def test_drawing_uses_the_new_visible_person_and_checks_the_owner_colour(
    fake_model: FakeModel, producer: ScriptedProducer, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, free_plan(shot([]), cast=[CAST[0]]))
    producer.told(
        "Make the host's portrait.",
        ("create_person", {"name": "host"}),
        "The host's portrait is ready.",
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    request = "Show the host with the mug. The true colour is blue."
    changed = shot(["host"])
    changed["shows"] = "The host holds the mug by the window."
    producer.told(
        request,
        ("edit_scene", {"scene": 1, "scene_plan": changed}),
        draw(1, description=changed["shows"]),
    )
    producer.steps.run_held()

    scene = Job.objects.get().scenes.get(number=1)
    assert scene.people == ["host"]
    portrait = Job.objects.get().produced.get(kind=ProducedItem.Kind.PORTRAIT, cast_name="host")
    [sent] = handoffs("draw_scene_picture")
    assert portrait.file in sent["pictures"]
    [checked] = handoffs("check_scene_picture")
    assert "The true colour is blue." in checked["owner_chat"]


@pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True)
def test_giving_up_on_an_owner_edit_restores_the_picture_and_video_references(
    planned: None, fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    job = Job.objects.get()
    video = job.product.videos.create(
        kind=ProductVideo.Kind.VIDEO,
        position=1,
        file=file_store.save("owner-video.mp4", a_video(96, 64, sound=True, seconds=5)),
    )
    library.keep_watch(
        video,
        library.VideoWatch(
            moments=[
                library.Moment(
                    number=1, start=0, end=3, happens="The mug turns.", on_screen="The mug."
                )
            ],
            look_frames=[],
            colour="green",
            transcript="",
        ),
    )
    as_owner_videos()
    photos = [{"number": 1, "for": "state"}]
    moment = {"video": 1, "moment": 1}
    producer.told(
        "Use the first photo and the opening video moment as references.",
        ("set_references", {"scene": 2, "pictures": photos, "piece": moment}),
    )
    assert "Video moment: video 1, moment 1." in results_of("set_references")[-1]
    scene = job.scenes.get(number=2)
    before = (scene.shows, scene.scene_pictures, scene.piece)
    assert before[1] == photos and before[2] == moment

    fake_model.answer_unscripted("produce", lambda _: turn())
    finding = "The mug floats above the table."
    fake_model.respond(
        "check_scene_picture",
        {**PICTURE_PASSES, "physics": {"passes": False, "says": finding}},
    )
    request = "Try showing a hand lifting the mug instead."
    changed = shot([])
    changed["shows"] = "A hand lifts the mug from the table."
    producer.told(
        request,
        (
            "file_scene_change",
            {
                "product_looks_wrong": False,
                "scene": 2,
                "instruction": "Show a hand lifting the mug.",
                "quotes": [request],
                "new_asked_change": "Show the mug being lifted.",
            },
        ),
        ("edit_scene", {"scene": 2, "scene_plan": changed, "owner_asked": True}),
        draw(2, description=changed["shows"]),
    )
    producer.steps.run_held()
    result = recent_results(fake_model)[-1]
    assert finding in result.text
    scene.refresh_from_db()
    assert (scene.shows, scene.scene_pictures, scene.piece) == (changed["shows"], [], None)

    producer.told(
        "Keep the prior plan if that change isn't workable.",
        (
            "give_up",
            {"scene": 2, "reason": finding, "alternative": "Return to the planned angle."},
        ),
    )
    assert "ended without a new clip" in results_of("give_up")[-1]
    scene.refresh_from_db()
    assert (scene.shows, scene.scene_pictures, scene.piece) == before
    assert not handoffs("make_broll_clip")
