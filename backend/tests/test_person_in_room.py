"""The Producer can use an approved room in new and saved ads."""

from collections.abc import Callable

import pytest
from django.db.models.signals import pre_save

from adforge import file_store
from agents.models import AskedChangeFiling, ToolCall
from agents.tasks import restart_dead_producers
from chat import messages
from chat.models import Attachment, Message
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs.models import Job, ProducedItem, Scene
from jobs.pace import h3_clip_seconds

from .archived_cards import file_change
from .conftest import ScriptedProducer, handoffs, photo, results_of
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import checked  # noqa: F401 (a fixture)
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

ROOM = "A whitewashed kitchen with a timber island beneath a sunlit window."
NOTE = "Turn the mug slowly so its glaze catches the light."


def place(number: int = 1, description: str = ROOM) -> tuple[str, dict[str, object]]:
    return "set_place", {"scene": number, "new_place": description}


def room_of(number: int) -> ProducedItem:
    return ProducedItem.objects.get(kind=ProducedItem.Kind.SCENE_ROOM, scene__number=number)


def test_one_saved_room_reaches_a_named_talking_shot_and_the_owners_product_close_up(
    checked: None,  # noqa: F811
    fake_model: FakeModel,
    producer: ScriptedProducer,
) -> None:
    producer.told(
        NOTE,
        file_change(2, NOTE),
        place(2),
        "I kept the room and your instruction for the close-up.",
    )
    room = room_of(2)
    filing = AskedChangeFiling.objects.get()
    assert filing.owner_message.text == NOTE and filing.coverage.scene_id == room.scene_id
    [drawn] = handoffs("draw_scene_room")
    assert ROOM in drawn["prompt"]
    assert Attachment.objects.filter(file=room.file).count() == 1
    assert not producer.steps.held

    portrait = Job.objects.get().produced.get(kind=ProducedItem.Kind.PORTRAIT)
    picks = [{"picture": room.pk, "take": "Keep this room and the light from its window."}]
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told(
        "Use this room in both scenes.",
        [draw(1, picks=picks), draw(2, picks=picks, description=NOTE)],
        turn(),
    )
    producer.steps.run_held()
    speaking, close_up = handoffs("draw_scene_picture")
    assert {portrait.file, room.file} <= set(speaking["pictures"])
    assert room.file in close_up["pictures"] and portrait.file not in close_up["pictures"]
    assert NOTE in close_up["prompt"]
    scenes = list(Scene.objects.filter(number__in=(1, 2)).order_by("number"))
    fake_model.respond("transcribe_line", *({"text": scene.line} for scene in scenes))
    producer.told(
        "Film both scenes.",
        [
            film(
                scene.number,
                description=NOTE if scene.number == 2 else "She speaks to camera in the kitchen.",
                owner_asked=scene.number == 2,
                seconds=h3_clip_seconds(len(scene.line.split())),
            )
            for scene in scenes
        ],
        turn(),
    )
    producer.steps.run_held()
    producer.told("Keep both.", [keep(1), keep(2)], turn())
    assert all(answer.startswith("Kept try 1") for answer in results_of("keep_clip"))
    for scene in scenes:
        clip = scene.produced.get(kind=ProducedItem.Kind.CLIP)
        assert clip.picture is not None and clip.sent is not None
        assert clip.sent["starting_picture"]["file"] == clip.picture.file
    assert filing.runs.get().kept == scenes[1].produced.get(kind=ProducedItem.Kind.CLIP)
    assert len(handoffs("draw_scene_room")) == 1
    assert not handoffs("rewrite_clip_prompt")


def test_a_room_draw_paid_before_worker_shutdown_is_kept_once_after_recovery(
    checked: None,  # noqa: F811
    fake_model: FakeModel,
    say: Callable[..., None],
    session_id: str,
) -> None:
    fake_model.respond("produce", turn(calls=[place()]))
    with (
        the_worker_stops(pre_save, ProducedItem, when=lambda item: item.kind == "scene_room"),
        pytest.raises(WorkerStopped),
    ):
        say("Use this kitchen in scene 1.")
    receipt = ModelCall.objects.get(purpose="draw_scene_room")
    assert receipt.output is not None
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.SCENE_ROOM).exists()

    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="The kitchen is ready."))
    restart_dead_producers()

    room = room_of(1)
    assert room.file == receipt.output["file"]
    assert ModelCall.objects.get(purpose="draw_scene_room") == receipt
    assert Attachment.objects.filter(file=room.file).count() == 1
    assert ToolCall.objects.get(tool="set_place").finished


def test_room_draw_failure_leaves_the_producer_free_to_choose_another_place(
    checked: None,  # noqa: F811
    fake_model: FakeModel,
    producer: ScriptedProducer,
) -> None:
    # The fake uses its draw_person script for any draw without reference pictures.
    fake_model.respond("draw_person", ConnectionError("The picture service is unavailable."))
    producer.told("Give scene 1 its own room.", place(), "I can use another setting.")
    assert results_of("set_place")[-1].startswith("Failed:")
    assert Scene.objects.get(number=1).place is None
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.SCENE_ROOM).exists()
    assert not producer.steps.held

    producer.told("Give scene 2 a different room.", place(2), "I'll use this kitchen.")
    room = room_of(2)
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.told(
        "Draw the close-up there.",
        draw(2, picks=[{"picture": room.pk, "take": "Use this kitchen."}]),
        turn(),
    )
    producer.steps_run()
    assert handoffs("draw_scene_picture")[-1]["pictures"][-1] == room.file
    assert Scene.objects.get(number=1).place is None


def test_see_place_opens_an_explicit_room_for_a_scene_with_visible_cast(
    checked: None,  # noqa: F811
    producer: ScriptedProducer,
) -> None:
    producer.told("Set the presenter in this kitchen.", place(), turn())
    room = room_of(1)

    producer.told(
        "Show that setting.", ("see", {"scene": 1, "what": "place", "number": None}), turn()
    )

    seen = ToolCall.objects.filter(tool="see").latest("pk")
    assert seen.answer == "made", seen.result
    assert [picture["key"] for picture in seen.pictures] == [room.file]
    producer.told(
        "Show the setting for ad 9.",
        ("see", {"ad": 9, "scene": 1, "what": "place", "number": None}),
        turn(),
    )
    refused = ToolCall.objects.filter(tool="see").latest("pk")
    assert refused.answer == "cant" and "this chat has no ad 9" in refused.result
    assert not refused.pictures


def test_old_person_and_room_pictures_remain_visible_with_their_saved_provenance(
    checked: None,  # noqa: F811
    producer: ScriptedProducer,
) -> None:
    job = Job.objects.get()
    assert job.session is not None
    portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT)
    before = job.produced.create(
        kind=ProducedItem.Kind.BEFORE_PICTURE,
        file=file_store.save("archived-before-picture.png", photo(27)),
        text=ROOM,
    )
    person = job.produced.create(
        kind=ProducedItem.Kind.PERSON_IN_ROOM,
        file=file_store.save("archived-person-in-room.png", photo(28)),
        made_from=before,
        person=portrait,
    )
    room = job.produced.create(
        kind=ProducedItem.Kind.ROOM_ALONE,
        file=file_store.save("archived-room-alone.png", photo(29)),
        made_from=person,
    )
    messages.add(
        job.session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.PICTURE, p.file) for p in (person, room)],
    )

    producer.told(
        "Show the original settings.",
        [("see", {"scene": n, "what": "place", "number": None}) for n in (1, 2)],
        turn(),
    )

    sees = ToolCall.objects.filter(tool="see").order_by("pk")
    assert [call.answer for call in sees] == ["made", "made"]
    assert [[picture["key"] for picture in call.pictures] for call in sees] == [
        [person.file],
        [room.file],
    ]
    assert room.made_from == person and person.made_from == before and person.person == portrait
    assert not handoffs("draw_scene_room")
