"""Owner notes stay filed while existing scene work settles."""

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge.retry import OutsideServiceDown
from agents.models import AskedChangeFiling
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import stale
from jobs.library import OwnerPart, library_of
from jobs.models import Job, Scene, SceneStep

from .conftest import CLIP_PRODUCT_OK, ScriptedProducer, handoffs, recorded, results_of
from .test_free_scene_plan import free_plan, free_scene
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_pause import pause, resume
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read", "planned"),
    pytest.mark.parametrize(
        "the_plan",
        [
            free_plan(
                free_scene(shows="The mug sits by the window."),
                free_scene(shows="A hand turns the mug on the table."),
                free_scene(shows="The mug sits on a shelf."),
            )
        ],
        indirect=True,
    ),
]


def test_a_note_filed_while_filming_stays_pending_through_pause(
    fake_model: FakeModel, producer: ScriptedProducer, api: APIClient
) -> None:
    request = "Scene 2: Keep the blue handle visible."
    instruction = "Keep the blue handle visible."
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.told("Draw scene 2.", draw(2))
    producer.steps_run()
    producer.told("Film scene 2.", film(2))
    (filming,) = producer.steps.held

    def note_before_the_clip_finishes() -> dict[str, object]:
        step = SceneStep.objects.get(pk=filming)
        assert step.taken_at is not None and step.status == SceneStep.Status.RUNNING
        assert (
            ModelCall.objects.filter(
                purpose="make_broll_clip", outcome=ModelCall.Outcome.SUCCEEDED
            ).count()
            == 1
        )
        producer.told(
            request,
            (
                "file_scene_change",
                {
                    "product_looks_wrong": False,
                    "scene": 2,
                    "instruction": instruction,
                    "quotes": [instruction],
                    "new_asked_change": instruction,
                },
            ),
            film(2, owner_asked=True),
            "I filed the note and will wait for this clip.",
        )
        answer = results_of("file_scene_change")[-1]
        assert "A clip is already filming" in answer
        assert "Wait for it and inspect it against the owner's request." in answer
        assert "Start the change only if it is still needed." in answer
        assert "in progress" in results_of("film")[-1]
        assert pause(api, producer.session_id) == {"paused": True}
        return CLIP_PRODUCT_OK

    fake_model.respond("check_clip_product", note_before_the_clip_finishes)
    producer.steps.run_held()
    # The clip finished while paused, silently: the producer reads it with the owner's next word.
    producer.told("Where are we?", "The clip finished while we were paused.")

    filing = AskedChangeFiling.objects.get()
    assert filing.owner_message.text == request
    assert filing.coverage.scene.number == 2
    assert not filing.runs.exists()
    step = SceneStep.objects.get(pk=filming)
    assert step.status == SceneStep.Status.FINISHED
    assert step.producer_read_at is not None
    assert "Try 1" in step.result
    run = step.tool_call.scene_run
    assert run is not None
    clip = run.agent_fix.tries.get().clip
    assert clip is not None
    given = str(handoffs("produce")[-1]).lower()
    assert "blue handle" in given and "pause" in given
    assert len(fake_model.clips_submitted) == 1

    producer.told(
        "Use the take that finished.",
        [resume("Use the take that finished"), keep(2)],
        "I kept the completed clip.",
    )
    assert results_of("keep_clip")[-1].startswith("Kept try 1")
    scene = Scene.objects.get(number=2)
    assert stale.current_clip(scene) == clip
    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    [card] = [item for item in cards if item["scene"] == 2]
    [version] = card["versions"]
    assert version["in_ad"] and version["picture"] == card["picture"]
    signals = [
        message["step"]
        for message in api.get(f"/api/sessions/{producer.session_id}/messages/").json()
        if message["step"] is not None
    ]
    assert signals[-1] == {"ad": 1, "scene": 2, "kind": "clip", "state": "made"}
    assert not filing.runs.exists()
    assert not producer.steps.held


def test_a_missing_part_picture_does_not_hold_another_scene_and_is_shared_on_retry(
    fake_model: FakeModel, producer: ScriptedProducer, api: APIClient, settings: Settings
) -> None:
    settings.RETRY_DELAYS_SECONDS = []
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("make_part_picture", OutsideServiceDown("the picture service answered 503"))
    part = {
        "what": "lid",
        "source": "owner's words",
        "looks": "A round wooden lid with a knob.",
    }

    producer.told(
        "The mug has a round wooden lid. Show it in scenes 2 and 3, and draw scene 1 too.",
        ("set_owner_part", {"scenes": [2, 3], "part": part}),
        [draw(2), draw(1)],
        "Two drawings are underway.",
    )
    assert len(producer.steps.held) == 2
    part_calls = ModelCall.objects.filter(purpose="make_part_picture").order_by("id")
    assert not part_calls.exists()
    producer.steps.run_held()

    rows = SceneStep.objects.filter(kind=SceneStep.Kind.DRAW_SCENE_PICTURE)
    assert rows.get(scene__number=2).status == SceneStep.Status.FAILED
    assert rows.get(scene__number=1).status == SceneStep.Status.FINISHED
    assert list(part_calls.values_list("outcome", flat=True)) == [ModelCall.Outcome.FAILED]
    assert any(
        "picture of the lid for scene 2 failed" in text
        for _, text in recorded(api, producer.session_id)
    )

    producer.told(
        "Try the two pictures with the lid again.",
        [draw(2), draw(3)],
        "The lid shots are underway.",
    )
    producer.steps.run_held()
    assert rows.filter(scene__number__in=[2, 3], status=SceneStep.Status.FINISHED).count() == 2
    assert list(part_calls.values_list("outcome", flat=True)) == [
        ModelCall.Outcome.FAILED,
        ModelCall.Outcome.SUCCEEDED,
    ]
    [lid] = [item for item in library_of(Job.objects.get()) if isinstance(item.source, OwnerPart)]
    independent, first_lid, second_lid = handoffs("draw_scene_picture")
    assert lid.file not in independent["pictures"]
    assert lid.file in first_lid["pictures"] and lid.file in second_lid["pictures"]
