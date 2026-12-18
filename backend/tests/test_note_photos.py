"""Scene-note photos retain their scene and reach the Producer's draw. A bounded
reminder gives the Producer time to handle the file or explain what happened to the owner.
The chat scripts use a finished ad with two talking scenes and one shot of the mug."""

from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient

from adforge import file_store
from agents import note_photos
from agents.models import AskedChangeFiling, SystemNote, ToolCall
from agents.one_agent_scenes import PRODUCT_SHOT_TOOL
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, meanwhile, turn
from jobs.library import OwnerPhoto, PictureLabel, Recoloured, add_to_library, library_of
from jobs.models import Job, Scene, SceneStep
from jobs.notices import warnings_for_ad

from .conftest import (
    LABELLED,
    ScriptedProducer,
    given_to_the_producer,
    handoffs,
    photo,
    producer_turns,
    scripted_turns,
)
from .test_one_agent_scene_pictures import draw
from .test_pause import pause
from .test_scene_pictures import PICTURE_PASSES
from .test_steering_rows import GREEN, Watched, answer_of, watched  # noqa: F401 (a fixture)

pytestmark = [pytest.mark.django_db(transaction=True)]

LID_ON = "the mug with its lid on"
NOTES = "Scene 2: show the lid on, like in my photo"


@pytest.mark.parametrize(
    ("tool", "box", "number"),
    [("use_shop_photo", "library_item", "3"), (PRODUCT_SHOT_TOOL, "photo_this_way", 3)],
)
def test_a_note_photo_used_to_start_the_scenes_picture_needs_no_reminder(
    session_id: str, tool: str, box: str, number: int | str
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session)
    scene = job.scenes.create(number=1, photo_this_way="99")
    message = session.messages.create(seq=1, role=Message.Role.USER, text=NOTES)
    attachment = message.attachments.create(
        position=1, kind=Attachment.Kind.PICTURE, file="owner.png", note_scene=1, note_for=scene
    )
    job.product.library.create(
        number=3,
        file="owner.png",
        source=OwnerPhoto(original=attachment.file).model_dump(),
        kind="side",
        side="front",
        colour="green",
        alone="yes",
        label="The mug with its lid on.",
    )
    session.producer_read_up_to = message.seq
    session.save(update_fields=["producer_read_up_to"])
    call = session.tool_calls.create(
        job=job, tool=tool, arguments={box: number}, answer="made", finished_at=timezone.now()
    )
    scene.steps.create(kind=SceneStep.Kind.DRAW_SCENE_PICTURE, tool_call=call)

    assert not note_photos.hold_the_turn(session)
    attachment.refresh_from_db()
    assert attachment.settled_at is not None


def sending_notes(
    api: APIClient, session_id: str, text: str, scenes: list[int], status: int = 201
) -> dict[str, Any]:
    """The shop owner sends the scene cards' notes `text`, with one photo for each scene
    in `scenes`, each sent with that scene's note, as the cards send them."""
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {
            "text": text,
            "photos": [
                SimpleUploadedFile(f"photo{n}.png", photo(n), content_type="image/png")
                for n in range(1, len(scenes) + 1)
            ],
            "photo_scenes": scenes,
        },
        format="multipart",
    )
    assert sent.status_code == status, sent.json()
    answer: dict[str, Any] = sent.json()
    return answer


def file_note(scene: int, quote: str) -> tuple[str, dict[str, Any]]:
    return (
        "file_scene_change",
        {
            "product_looks_wrong": False,
            "scene": scene,
            "instruction": "Use the owner's photo to show the mug with its lid on.",
            "new_asked_change": "Show the mug with its lid on.",
            "quotes": [quote],
        },
    )


def draw_from_note(scene: int, item: int) -> tuple[str, dict[str, Any]]:
    return draw(
        scene,
        description="The mug sits on the table with its lid on.",
        picks=[{"library_item": item, "take": "Use the owner's mug and lid shape."}],
    )


def filed(number: int, scene: int = 2, *, quote: str = NOTES) -> list[tuple[str, dict[str, Any]]]:
    """Save the photo, file the owner's note, and use the photo in its scene's draw."""
    item = max(each.number for each in library_of(Job.objects.get())) + 1
    return [
        ("add_to_library", {"photos": [{"photo": number, "shows": LID_ON}], "videos": []}),
        file_note(scene, quote),
        draw_from_note(scene, item),
    ]


def owner_said(turn_number: int) -> list[str]:
    """What the shop owner said, as the producer was given it on its turn `turn_number`."""
    return [
        each["text"]
        for each in given_to_the_producer(turn_number)
        if each["kind"] == "said" and each["by"] == "user"
    ]


def reminders() -> list[str]:
    return list(
        SystemNote.objects.filter(kind=SystemNote.Kind.NOTE_PHOTO).values_list("text", flat=True)
    )


@pytest.fixture
def labelled(fake_model: FakeModel) -> None:
    fake_model.respond("label_photo", {**LABELLED, "colour": GREEN, "label": "The mug, lid on."})


def test_a_photo_sent_with_a_scene_note_is_kept_with_its_scene_and_read_so(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    labelled: None,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond("produce", *scripted_turns(*filed(1), reply="Scene 2 uses your photo."))
    first = producer_turns() + 1

    sent = sending_notes(api, session_id, NOTES, [2])

    # Kept with the scene of the note it came with, and the chat is told so.
    (attachment,) = Attachment.objects.filter(message__role="user")
    assert attachment.note_scene == 2
    assert [each["note_scene"] for each in sent["message"]["attachments"]] == [2]
    # The producer read which scene the photo is for.
    assert owner_said(first)[-1] == (
        f"{NOTES}\n\n[Attached 1 picture: owner photo 1 (chat picture 2), "
        "sent with the Scene 2 note]"
    )
    # Picked in scene 2's draw, its turn ended at once.
    assert "Filed the owner's change for scene 2" in answer_of("file_scene_change")
    assert "Started" in answer_of("draw_scene_picture")
    assert reminders() == []
    attachment.refresh_from_db()
    assert attachment.settled_at is not None
    assert ("agent", "Scene 2 uses your photo.") in watched.owner_saw()


def test_a_reply_leaving_the_photo_unused_is_held_until_it_is_in_the_scene(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    labelled: None,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond(
        "produce",
        turn(says="Got it, I'll keep that in mind."),
        *scripted_turns(*filed(1), reply="Scene 2 uses your photo now."),
    )

    sending_notes(api, session_id, NOTES, [2])

    # The reply that left it out didn't end the turn: the app told the producer why.
    (reminder,) = reminders()
    assert reminder.startswith(
        "Owner photo 1, sent with the Scene 2 note, isn't in scene 2's drawing references yet."
    )
    assert "name each photo's library item in draw_scene_picture picks for its scene" in reminder
    assert f"From the app, not the shop owner: {reminder}" in str(
        given_to_the_producer(producer_turns() - 3)
    )
    assert "Started" in answer_of("draw_scene_picture")
    assert [said for said in watched.owner_saw() if said[0] == "agent"] == [
        ("agent", "Got it, I'll keep that in mind."),
        ("agent", "Scene 2 uses your photo now."),
    ]
    # No red notice: it was used.
    assert ("notice", UNUSED) not in watched.owner_saw()


def test_a_photo_put_in_another_scene_is_held_until_its_own_scene_is_handled(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    labelled: None,
    api: APIClient,
    session_id: str,
) -> None:
    # Sent with scene 1's note (her talking), put in scene 2's references instead.
    fake_model.respond(
        "produce",
        *scripted_turns(*filed(1, scene=2, quote="Scene 1: use this"), reply="Done."),
        turn(
            calls=[
                (
                    "cant_use_owner_files",
                    {
                        "reason": "It shows a different mug, so scene 1 stays as it is.",
                        "photos": [1],
                    },
                )
            ]
        ),
        turn(says="Scene 1 stays as it is."),
    )

    sending_notes(api, session_id, "Scene 1: use this", [1])

    (reminder,) = reminders()
    assert reminder.startswith(
        "Owner photo 1, sent with the Scene 1 note, isn't in scene 1's drawing references yet."
    )
    assert (
        "notice",
        "I can't use your photo 1. It shows a different mug, so scene 1 stays as it is.",
    ) in watched.owner_saw()
    assert len(reminders()) == 1
    assert Attachment.objects.get(message__role="user").settled_at is not None
    assert all("?" not in text for role, text in watched.owner_saw() if role != "user")


def test_two_photos_each_with_its_own_scene_are_held_until_both_are_used(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    labelled: None,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond(
        "produce",
        *scripted_turns(
            *filed(2, scene=2, quote="Scene 2: lid on, like this"),
            reply="Scene 2 uses your photo.",
        ),
        turn(
            calls=[
                (
                    "cant_use_owner_files",
                    {
                        "reason": "Its handle is hidden, so I kept scene 1's current picture.",
                        "photos": [1],
                    },
                )
            ]
        ),
        turn(says="Scene 1 keeps its current picture."),
    )
    first = producer_turns() + 1

    # Sent as a form, whose line ends come as two characters each.
    sending_notes(api, session_id, "Scene 1: like this\r\nScene 2: lid on, like this", [1, 2])

    assert owner_said(first)[-1].startswith("Scene 1: like this\nScene 2: lid on, like this\n\n")
    assert owner_said(first)[-1].endswith(
        "[Attached 2 pictures: owner photo 1 (chat picture 2), sent with the Scene 1 note; "
        "owner photo 2 (chat picture 3), sent with the Scene 2 note]"
    )
    # Only the photo still unused is named.
    (reminder,) = reminders()
    assert reminder.startswith("Owner photo 1, sent with the Scene 1 note, isn't in scene 1's")
    assert "owner photo 2" not in reminder.lower()


def test_another_photo_in_the_scene_doesnt_count_for_one_left_out(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    labelled: None,
    api: APIClient,
    session_id: str,
) -> None:
    # Two photos with scene 2's note; only the first is put in its references.
    fake_model.respond(
        "produce",
        *scripted_turns(
            *filed(1, scene=2, quote="Scene 2: lid on, and the handle like this"),
            reply="Scene 2 uses your photo.",
        ),
        turn(
            calls=[
                (
                    "cant_use_owner_files",
                    {
                        "reason": "It doesn't show the handle, so I used the first photo.",
                        "photos": [2],
                    },
                )
            ]
        ),
        turn(says="I used the first photo for scene 2."),
    )

    sending_notes(api, session_id, "Scene 2: lid on, and the handle like this", [2, 2])

    (reminder,) = reminders()
    assert reminder.startswith(
        "Owner photo 2, sent with the Scene 2 note, isn't in scene 2's drawing references yet."
    )
    assert "Owner photo 1" not in reminder


def test_reading_the_plan_then_filing_the_photo_still_needs_its_scene_draw(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    labelled: None,
    api: APIClient,
    session_id: str,
) -> None:
    add, filing, drawing = filed(1)
    fake_model.respond(
        "produce",
        turn(calls=[("read_ad", {"scene": None})]),
        turn(says="I checked the plan."),
        *scripted_turns(add, filing, reply="I saved your photo and filed the scene change."),
        *scripted_turns(drawing, reply="Scene 2 uses your photo."),
    )
    sending_notes(api, session_id, NOTES, [2])

    first, second = reminders()
    assert first == second
    assert first.startswith("Owner photo 1, sent with the Scene 2 note, isn't in scene 2's")
    assert "Started" in answer_of("draw_scene_picture")
    assert Attachment.objects.get(message__role="user").settled_at is not None


def test_a_library_version_keeps_the_owner_photo_handoff_provenance(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    labelled: None,
    api: APIClient,
    session_id: str,
) -> None:
    job = Job.objects.get()
    photo_item = max(each.number for each in library_of(job)) + 1
    colour = job.product_colour
    coloured_file = file_store.save("held-coloured-owner-photo.png", photo(9))

    def recoloured() -> None:
        label = PictureLabel.model_validate({**LABELLED, "colour": colour})
        add_to_library(job, coloured_file, label, Recoloured(of=photo_item, colour=colour))

    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond(
        "produce",
        *scripted_turns(
            ("add_to_library", {"photos": [{"photo": 1, "shows": LID_ON}], "videos": []}),
            meanwhile(recoloured, turn(calls=[file_note(2, NOTES)])),
            draw_from_note(2, photo_item),
            reply="The scene has your photo.",
        ),
    )
    sending_notes(api, session_id, NOTES, [2])
    producer.steps_run()
    attachment = Attachment.objects.get(message__role="user")
    original = next(item for item in library_of(job) if item.number == photo_item)
    assert original.source == OwnerPhoto(original=attachment.file)
    pictures = handoffs("draw_scene_picture")[-1]["pictures"]
    assert original.file in pictures
    assert coloured_file not in pictures
    assert coloured_file in [item.file for item in library_of(job)]
    assert attachment.settled_at is not None
    assert reminders() == []


UNUSED = (
    "The photo you sent with your Scene 2 note wasn't used in scene 2. I'm carrying on without it."
)


def test_a_photo_still_unused_after_two_reminders_is_told_to_the_owner_and_the_turn_ends(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond(
        "produce",
        turn(says="Noted."),
        turn(says="Noted, really."),
        turn(says="Noted, I promise."),
    )

    sending_notes(api, session_id, NOTES, [2])

    assert len(reminders()) == 2
    assert ("notice", UNUSED) in watched.owner_saw()
    job = Job.objects.get()
    assert UNUSED in str(warnings_for_ad(job))
    (attachment,) = Attachment.objects.filter(message__role="user")
    attachment.refresh_from_db()
    assert attachment.settled_at is not None


def test_a_photo_whose_scene_was_removed_holds_nothing(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    # Add another scene to keep the numbering occupied when the note's original scene is removed.
    removed = Scene.objects.get(number=2)
    fake_model.respond(
        "produce",
        *scripted_turns(
            (
                "add_scene",
                {
                    "at": 3,
                    "scene_plan": {
                        "purpose": "Show what the mug looks like on a table.",
                        "seconds": 5,
                        "shows": "A hand sets the mug down on the table.",
                        "text_only": False,
                        "product_setting": "On a table in side light, with a shelf behind.",
                        "photo_showing_shot": "none",
                        "photo_this_way": "none",
                        "distance": "close",
                        "product_motion": "moved",
                    },
                },
            ),
            ("remove_scene", {"scene": 2}),
            reply="Scene 2 is gone.",
        ),
    )

    sending_notes(api, session_id, "Scene 2: drop this scene, it looks like my photo", [2])

    assert "Refused:" not in answer_of("add_scene")
    assert "scene 2 removed" in answer_of("remove_scene")
    assert reminders() == []
    attachment = Attachment.objects.get(message__role="user")
    assert attachment.note_for_id == removed.pk
    assert attachment.settled_at is not None
    assert Scene.objects.get(number=2).pk != removed.pk
    assert ("agent", "Scene 2 is gone.") in watched.owner_saw()


def test_a_photo_whose_scene_moved_is_held_for_the_scene_where_it_is_now(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    labelled: None,
    api: APIClient,
    session_id: str,
) -> None:
    # The two talking scenes swap: the B-roll scene stays in the middle (jobs.plan_rules).
    moved = Scene.objects.get(number=1)
    fake_model.respond(
        "produce",
        *scripted_turns(("reorder_scenes", {"order": [3, 2, 1]}), reply="Moved it to the end."),
        *scripted_turns(
            *filed(1, scene=3, quote="Scene 1: put this one last, lid on like my photo"),
            reply="Scene 3 uses your photo.",
        ),
    )

    sending_notes(api, session_id, "Scene 1: put this one last, lid on like my photo", [1])

    (reminder,) = reminders()
    assert reminder.startswith(
        "Owner photo 1, sent with the Scene 1 note, isn't in scene 3's drawing references yet "
        "(scene 1 is scene 3 now)."
    )
    assert "Filed the owner's change for scene 3" in answer_of("file_scene_change")
    assert "Started" in answer_of("draw_scene_picture")
    # The chat still labels it with the scene its note named.
    (attachment,) = Attachment.objects.filter(message__role="user")
    assert attachment.note_scene == 1
    assert attachment.note_for_id == moved.pk == Scene.objects.get(number=3).pk
    assert attachment.settled_at is not None


def test_while_paused_a_photo_holds_nothing(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    # The shop owner presses pause while the producer reads their note: its turn is cut.
    fake_model.respond(
        "produce",
        meanwhile(lambda: pause(api, session_id), turn(says="I'll use it.")),
    )

    sending_notes(api, session_id, NOTES, [2])

    assert reminders() == []
    assert ("agent", "I'll use it.") not in watched.owner_saw()


def test_a_newer_photo_gets_every_reminder_of_its_own(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    # A file arriving in a later owner message gets its own two reminders, even after
    # an earlier unused file exhausted its reminders.
    fake_model.respond(
        "produce",
        turn(says="Noted."),
        turn(says="Noted again."),
        turn(says="I'm keeping scene 2's existing picture."),
    )
    sending_notes(api, session_id, NOTES, [2])
    assert len(reminders()) == 2
    assert ("notice", UNUSED) in watched.owner_saw()

    fake_model.respond(
        "produce",
        turn(says="Noted."),
        turn(says="Noted, really."),
        turn(says="I'm keeping scene 2's existing picture."),
    )
    sending_notes(api, session_id, "Scene 2: and this one too", [2])

    assert len(reminders()) == 4
    assert all("Owner photo 2" in reminder for reminder in reminders()[-2:])
    assert all("Owner photo 1" not in reminder for reminder in reminders()[-2:])
    assert not Attachment.objects.filter(message__role="user", settled_at__isnull=True).exists()


def test_a_photo_sent_in_the_chat_box_with_no_scene_holds_nothing(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
) -> None:
    producer.told("Here's a photo.", "Nice photo!", photos=[("p.png", photo(1))])

    assert reminders() == []
    (attachment,) = Attachment.objects.filter(message__role="user")
    assert attachment.note_scene is None
    assert (
        owner_said(producer_turns())[-1]
        == "Here's a photo.\n\n[Attached 1 picture: owner photo 1 (chat picture 2)]"
    )


@pytest.mark.parametrize(
    ("scenes", "photos", "text", "refused"),
    [
        ([2, 2, 2, 2], 4, NOTES, "Up to 3 photos can go with one scene's note: scene 2 has 4."),
        ([2], 2, NOTES, "Say which scene's note each photo goes with."),
        ([0], 1, NOTES, "Ensure this value is greater than or equal to 1."),
        ([5], 1, NOTES, "The ad has no scene 5: send the note again."),
        ([2], 1, " ", "Say in the note what to take from its photo."),
    ],
)
def test_photos_sent_with_notes_wrongly_are_refused(
    api: APIClient, session_id: str, scenes: list[int], photos: int, text: str, refused: str
) -> None:
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {
            "text": text,
            "photos": [
                SimpleUploadedFile(f"p{n}.png", photo(n), content_type="image/png")
                for n in range(photos)
            ],
            "photo_scenes": scenes,
        },
        format="multipart",
    )

    assert sent.status_code == 400
    assert refused in str(sent.json())
    assert not Attachment.objects.exists()


@pytest.mark.parametrize(
    ("field", "upload"),
    [
        ("photo", SimpleUploadedFile("p.png", photo(0), content_type="image/png")),
        ("video", SimpleUploadedFile("movement.mp4", b"video", "video/mp4")),
    ],
    ids=["photo", "video"],
)
def test_files_sent_with_ads_but_no_scenes_are_refused(
    api: APIClient, session_id: str, field: str, upload: SimpleUploadedFile
) -> None:
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {"text": NOTES, f"{field}s": [upload], f"{field}_ads": [1]},
        format="multipart",
    )

    assert sent.status_code == 400
    assert sent.json() == {f"{field}_ads": [f"Say which ad's scene each {field} goes with."]}
    assert not Attachment.objects.exists()


@pytest.mark.parametrize("scene, legacy_talking", [(1, False), (1, True), (2, False)])
def test_photo_and_its_actual_note_reach_the_direct_draw_of_either_scene(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    labelled: None,
    api: APIClient,
    session_id: str,
    scene: int,
    legacy_talking: bool,
) -> None:
    if legacy_talking:
        # Older talking plans had no action text; a note must reach these scenes too.
        Scene.objects.filter(number=scene).update(shows="")
    quote = f"Scene {scene}: show the lid on, like in my photo"
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond(
        "produce",
        *scripted_turns(*filed(1, scene=scene, quote=quote), reply="The scene has your photo."),
    )
    sending_notes(api, session_id, quote, [scene])

    assert reminders() == []
    (attachment,) = Attachment.objects.filter(message__role="user")
    assert attachment.settled_at is not None
    (original,) = [
        item
        for item in library_of(Job.objects.get())
        if item.source == OwnerPhoto(original=attachment.file)
    ]
    producer.steps_run()
    filing = AskedChangeFiling.objects.get()
    assert filing.coverage.scene.number == scene
    assert filing.owner_message_id == attachment.message_id
    run = filing.runs.get()
    assert [part["text"] for part in run.quotes] == [quote]
    assert [part["message_id"] for part in run.quotes] == [attachment.message_id]
    assert original.file in handoffs("draw_scene_picture")[-1]["pictures"]


def test_cant_use_owner_files_with_no_choices_leaves_the_attachment_unsettled(
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    session_id: str,
) -> None:
    reason = "A custom background stays."
    producer.told(
        "Here's another mood for the ad.",
        ("cant_use_owner_files", {"photos": [], "videos": [], "reason": reason}),
        "Thanks.",
        photos=[("room.png", photo(2))],
    )
    call = ToolCall.objects.get(session_id=session_id, tool="cant_use_owner_files")
    assert (call.answer, call.result) == (
        "made",
        "No photo or video was named, so nothing was settled.",
    )
    assert (
        Attachment.objects.get(message__session_id=session_id, message__role="user").settled_at
        is None
    )
    assert not any(reason in text for role, text in watched.owner_saw() if role == "notice")


@pytest.mark.parametrize("while_paused", [False, True])
def test_cant_use_owner_files_tells_the_owner_and_settles_named_photos_and_videos_for_free(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    api: APIClient,
    session_id: str,
    while_paused: bool,
) -> None:
    reason = "A photo or video can't replace the presenter in this ad."
    cant_use = turn(
        calls=[
            (
                "cant_use_owner_files",
                {"photos": [1, 1], "videos": [1, 1], "reason": reason},
            )
        ]
    )
    if while_paused:
        # Paused while the producer reads the note: that turn is cut, and nothing more runs
        # until the owner writes again.
        fake_model.respond(
            "produce", meanwhile(lambda: pause(api, session_id), turn(says="I'll pause."))
        )
    fake_model.respond("produce", cant_use, turn(says="The presenter stays as she is."))

    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {
            "text": "Scene 1: use this person as the presenter.",
            "photos": [SimpleUploadedFile("person.png", photo(1), content_type="image/png")],
            "photo_scenes": [1],
            "videos": [SimpleUploadedFile("person.mp4", b"video", content_type="video/mp4")],
            "video_scenes": [1],
        },
        format="multipart",
    )
    assert sent.status_code == 201, sent.json()
    if while_paused:
        assert ("agent", "I'll pause.") not in watched.owner_saw()
        again = api.post(f"/api/sessions/{session_id}/messages/", {"text": "Go on"}, format="json")
        assert again.status_code == 201, again.json()

    notices = [text for role, text in watched.owner_saw() if role == "notice" and reason in text]
    assert notices == [f"I can't use your photo 1 and video 1. {reason}"]
    result = answer_of("cant_use_owner_files")
    assert "Code changed: photo 1 was named twice and was settled once." in result
    assert "Code changed: video 1 was named twice and was settled once." in result
    assert ("agent", "The presenter stays as she is.") in watched.owner_saw()
    assert reminders() == []
    files = Attachment.objects.filter(message__role="user")
    assert files.count() == 2
    assert not files.filter(settled_at__isnull=True).exists()
    assert watched.paid_for() == []
