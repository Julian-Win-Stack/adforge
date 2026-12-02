"""Scene-note photos retain their scene and reach its agent through the Producer. A bounded
reminder gives the Producer time to handle the file or explain what happened to the owner.
The chat scripts use a finished ad with two talking scenes and one shot of the mug."""

from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from agents.models import SystemNote
from chat.models import Attachment
from gateway.fake import FakeModel, meanwhile, turn
from jobs.library import PictureLabel, Recoloured, add_to_library, library_of
from jobs.models import Job, Scene
from jobs.notices import warnings_for_ad

from .conftest import (
    LABELLED,
    ScriptedProducer,
    given_to_the_producer,
    photo,
    producer_turns,
    scripted_turns,
)
from .test_pause import pause
from .test_producer_broll import checked  # noqa: F401 (a fixture)
from .test_producer_fixes import shown  # noqa: F401 (a fixture)
from .test_steering_rows import GREEN, Watched, answer_of, watched  # noqa: F401 (a fixture)

pytestmark = [pytest.mark.django_db(transaction=True)]

LID_ON = "the mug with its lid on"
NOTES = "Scene 2: show the lid on, like in my photo"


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


def filed(
    number: int, scene: int = 2, *, quotes: list[str] | None = None
) -> list[tuple[str, dict[str, Any]]]:
    """The producer adds the photo, then hands its note to the scene agent."""
    item = len(library_of(Job.objects.get())) + 1
    handoff = (
        "pass_note",
        {
            "scenes": [
                {
                    "scene": scene,
                    "instruction": f"Use library item {item}: {LID_ON}.",
                    "quotes": quotes or [NOTES],
                }
            ]
        },
    )
    return [
        ("add_to_library", {"photos": [{"photo": number, "shows": LID_ON}], "videos": []}),
        handoff,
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
        f"{NOTES}\n\n[Attached 1 picture: owner photo 1, sent with the Scene 2 note]"
    )
    # Put in scene 2's references, its turn ended at once.
    assert "Scene 2's note opens a new run" in answer_of("pass_note")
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
        "Owner photo 1, sent with the Scene 2 note, isn't in scene 2's note to its agent yet."
    )
    assert f"From the app, not the shop owner: {reminder}" in str(
        given_to_the_producer(producer_turns() - 2)
    )
    assert "Scene 2's note opens a new run" in answer_of("pass_note")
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
        *scripted_turns(*filed(1, scene=2, quotes=["Scene 1: use this"]), reply="Done."),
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
        "Owner photo 1, sent with the Scene 1 note, isn't in scene 1's note to its agent yet."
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
            *filed(2, scene=2, quotes=["Scene 2: lid on, like this"]),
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
        "[Attached 2 pictures: owner photo 1, sent with the Scene 1 note; owner photo 2, sent "
        "with the Scene 2 note]"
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
            *filed(1, scene=2, quotes=["Scene 2: lid on, and the handle like this"]),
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
        "Owner photo 2, sent with the Scene 2 note, isn't in scene 2's note to its agent yet."
    )
    assert "Owner photo 1" not in reminder


def test_an_unrelated_action_doesnt_let_the_photo_go(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    labelled: None,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("read_ad", {"scene": None})]),
        turn(says="I checked the plan."),
        *scripted_turns(*filed(1), reply="Scene 2 uses your photo."),
    )
    sending_notes(api, session_id, NOTES, [2])

    (reminder,) = reminders()
    assert reminder.startswith("Owner photo 1, sent with the Scene 2 note, isn't in scene 2's")
    assert "Scene 2's note opens a new run" in answer_of("pass_note")
    assert Attachment.objects.get(message__role="user").settled_at is not None


def test_a_library_version_keeps_the_owner_photo_handoff_provenance(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    labelled: None,
    api: APIClient,
    session_id: str,
) -> None:
    from adforge import file_store

    from .conftest import handoffs
    from .test_scene_film import FILM
    from .test_scene_pictures import PICTURE_FORM

    job = Job.objects.get()
    photo_item = len(library_of(job)) + 1
    colour = job.product_colour
    coloured_file = file_store.save("held-coloured-owner-photo.png", photo(9))

    def recoloured() -> None:
        label = PictureLabel.model_validate({**LABELLED, "colour": colour})
        add_to_library(job, coloured_file, label, Recoloured(of=photo_item, colour=colour))

    fake_model.respond(
        "produce",
        turn(calls=[("add_to_library", {"photos": [{"photo": 1, "shows": LID_ON}], "videos": []})]),
        meanwhile(
            recoloured,
            turn(
                calls=[
                    (
                        "pass_note",
                        {
                            "scenes": [
                                {
                                    "scene": 2,
                                    "instruction": f"Use item {photo_item}: lid on.",
                                    "quotes": [NOTES],
                                }
                            ]
                        },
                    )
                ]
            ),
        ),
        turn(says="The scene has your photo."),
    )
    sending_notes(api, session_id, NOTES, [2])
    assert reminders() == []

    fake_model.respond(
        "scene_agent",
        turn(
            calls=[
                (
                    "draw_starting_picture",
                    {
                        **PICTURE_FORM,
                        "picks": [
                            {
                                "item": photo_item,
                                "take": "Use the owner's mug and lid shape.",
                            }
                        ],
                    },
                )
            ]
        ),
        turn(calls=[("film", FILM)]),
    )
    producer.steps_run()
    # Versions do not replace the original OwnerPhoto provenance. The agent's
    # pick still names that original; photos of the owner's own things keep their colour.
    original = library_of(job)[photo_item - 1]
    assert original.file in handoffs("draw_scene_picture")[-1]["pictures"]
    assert coloured_file in [item.file for item in library_of(job)]
    assert f"Owner photo 1, sent with this scene's note: library item {photo_item}" in str(
        handoffs("scene_agent")[-1]
    )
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
    fake_model.respond(
        "produce",
        *scripted_turns(
            (
                "add_scene",
                {
                    "at": 3,
                    "scene_plan": {
                        "on_screen": "using",
                        "starts_from": "drawn",
                        "sound": "voice_over",
                        "seconds": 5,
                        "line": "Set it down on the table and it stays warm every single day.",
                        "shows": "A hand sets the mug down on the table.",
                        "saved_person_in_shot": False,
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
    fake_model.respond(
        "produce",
        *scripted_turns(("reorder_scenes", {"order": [3, 2, 1]}), reply="Moved it to the end."),
        *scripted_turns(
            *filed(1, scene=3, quotes=["Scene 1: put this one last, lid on like my photo"]),
            reply="Scene 3 uses your photo.",
        ),
    )

    sending_notes(api, session_id, "Scene 1: put this one last, lid on like my photo", [1])

    (reminder,) = reminders()
    assert reminder.startswith(
        "Owner photo 1, sent with the Scene 1 note, isn't in scene 3's note to its agent yet "
        "(scene 1 is scene 3 now)."
    )
    assert "Scene 3's note opens a new run" in answer_of("pass_note")
    # The chat still labels it with the scene its note named.
    (attachment,) = Attachment.objects.filter(message__role="user")
    assert attachment.note_scene == 1


def test_while_paused_a_photo_holds_nothing(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    # The shop owner presses pause while the producer reads their note.
    fake_model.respond(
        "produce",
        meanwhile(lambda: pause(api, session_id), turn(says="I'll use it.")),
        turn(says="Paused."),
    )

    sending_notes(api, session_id, NOTES, [2])

    assert reminders() == []
    assert [said for said in watched.owner_saw() if said[0] == "agent"][-1] == ("agent", "Paused.")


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
        owner_said(producer_turns())[-1] == "Here's a photo.\n\n[Attached 1 picture: owner photo 1]"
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
@pytest.mark.parametrize("quotes", [[NOTES], ["Go on"]])
def test_photo_in_the_library_and_its_actual_note_handoff_reaches_either_scene_agent(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811
    labelled: None,
    api: APIClient,
    session_id: str,
    quotes: list[str],
    scene: int,
    legacy_talking: bool,
) -> None:
    from .conftest import handoffs

    if legacy_talking:
        # Older talking plans had no action text; a note must reach these scenes too.
        Scene.objects.filter(number=scene).update(shows="")
    item = len(library_of(Job.objects.get())) + 1
    fake_model.respond(
        "produce",
        turn(
            calls=[
                ("add_to_library", {"photos": [{"photo": 1, "shows": LID_ON}], "videos": []}),
                (
                    "pass_note",
                    {
                        "scenes": [
                            {
                                "scene": scene,
                                "instruction": f"Use library item {item} for this scene.",
                                "quotes": quotes,
                            }
                        ]
                    },
                ),
            ]
        ),
        turn(says="The scene has your photo."),
    )
    fake_model.answer_unscripted("produce", lambda _: turn(says="I passed it on."))
    sending_notes(api, session_id, NOTES, [scene])

    assert reminders() == []
    (attachment,) = Attachment.objects.filter(message__role="user")
    assert attachment.settled_at is not None
    fake_model.respond(
        "scene_agent", turn(calls=[("give_up", {"reason": "Another view is needed."})])
    )
    producer.steps_run()
    given = str(handoffs("scene_agent")[-1])
    assert f"Owner photo 1, sent with this scene's note: library item {item}" in given
    assert "From the app, photos handed with this scene's note" in given
    assert quotes[0] in given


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
                {"photos": [1], "videos": [1], "reason": reason},
            )
        ]
    )
    if while_paused:
        # The producer first reads the pause; calls decided before it are held, even free ones.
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
    assert reason in " ".join(text for role, text in watched.owner_saw() if role == "notice")
    assert ("agent", "The presenter stays as she is.") in watched.owner_saw()
    assert reminders() == []
    files = Attachment.objects.filter(message__role="user")
    assert files.count() == 2
    assert not files.filter(settled_at__isnull=True).exists()
    assert watched.paid_for() == []
