"""Creating the person who presents the ad, driven through the chat. The producer's model is
faked at the gateway to call create_person on a planned ad, and each test checks what the
tool handed back, what was stored and what was paid for."""

from collections.abc import Callable

import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from agents.producer_common import _the_ad
from chat import messages
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import cast, work
from jobs.library import library_of
from jobs.models import Job, ProducedItem

from .conftest import MUG_FRONT, MUG_SIDE, handoffs, paid_for, results_of

# Each request commits on its own, as on the real server, and so does the producer's work.
pytestmark = [pytest.mark.django_db(transaction=True)]


def test_the_owners_photo_becomes_the_first_presenter_picture(
    fake_model: FakeModel, page_read: str, say: Callable[..., None]
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("create_person", {"photo": 1})]),
        turn(says="Your photo is the presenter picture."),
    )

    say("Use the person in this photo as the presenter.", ("person.png", MUG_FRONT))

    job = Job.objects.get()
    assert job.session is not None
    (owner_photo,) = messages.owner_photos(job.session).values()
    portrait = job.produced.get(kind="portrait")
    assert (portrait.version, portrait.file) == (1, owner_photo.file)
    assert file_store.read(portrait.file) == MUG_FRONT
    assert "draw_person" not in paid_for()


def test_only_the_named_ad_gets_the_owners_photo(
    fake_model: FakeModel, page_read: str, say: Callable[..., None]
) -> None:
    first_ad = Job.objects.get()
    assert first_ad.session is not None
    other_ad = Job.start(first_ad.session)
    first_portrait = first_ad.produced.create(
        kind="portrait", file=file_store.save("other-presenter.png", MUG_SIDE)
    )
    fake_model.respond(
        "produce",
        turn(calls=[("create_person", {"photo": 1})]),
        turn(says="Which ad should use this photo?"),
    )
    say("Use this photo as the presenter.", ("person.png", MUG_FRONT))
    assert "this chat has 2 ads" in results_of("create_person")[-1]
    assert not other_ad.produced.exists()

    fake_model.respond(
        "produce",
        turn(calls=[("create_person", {"ad": 2, "photo": 1})]),
        turn(says="Ad 2 now uses your photo."),
    )
    say("Use it in ad 2.")

    (owner_photo,) = messages.owner_photos(first_ad.session).values()
    assert other_ad.produced.get(kind="portrait").file == owner_photo.file
    assert first_ad.produced.get(kind="portrait") == first_portrait
    assert "draw_person" not in paid_for()


def test_a_recovered_photo_remake_keeps_its_paid_legacy_portrait(session_id: str) -> None:
    job = Job.start(Session.objects.get(pk=session_id))
    call = ToolCall.objects.create(
        session_id=session_id,
        job=job,
        agent="producer",
        call_id="previous-photo-edit",
        tool="remake_person",
        arguments={"remake": "look", "photo": 1},
    )
    paid_file = file_store.save("previously-paid.png", MUG_SIDE)
    owner_file = file_store.save("owner-original.png", MUG_FRONT)
    ModelCall.objects.create(
        job=job,
        session_id=session_id,
        tool_call=call,
        purpose="draw_person",
        provider="fake",
        model="fake",
        attempt=1,
        handoff={},
        output={"file": paid_file},
        outcome=ModelCall.Outcome.SUCCEEDED,
        duration_ms=0,
    )

    portrait = work.remake_person(job, look=True, instruction="", call=call, photo=owner_file)

    assert portrait is not None
    assert portrait.file == paid_file
    assert (
        work.remake_person(job, look=True, instruction="", call=call, photo=owner_file) == portrait
    )
    assert call.model_calls.count() == 1


def test_a_pending_presenter_call_keeps_its_ad_after_another_is_added(session_id: str) -> None:
    job = Job.start(Session.objects.get(pk=session_id))
    call = ToolCall.objects.create(
        session_id=session_id,
        job=job,
        agent="producer",
        call_id="pending-presenter",
        tool="create_person",
        arguments={},
    )
    Job.start(Session.objects.get(pk=session_id))
    call.refresh_from_db()

    assert _the_ad(call, None) == job


def test_a_clip_with_a_reselected_photo_uses_the_current_presenter(session_id: str) -> None:
    job = Job.start(Session.objects.get(pk=session_id))
    reused = file_store.save("first-person.png", MUG_FRONT)
    other = file_store.save("other-person.png", MUG_SIDE)
    original, _, current = [
        job.produced.create(kind="portrait", version=version, file=file)
        for version, file in enumerate((reused, other, reused), 1)
    ]
    scene = job.scenes.create(number=1, line="Meet your new favorite mug.")
    picture = scene.produced.create(
        job=job,
        kind="starting_picture",
        file="starting-picture.png",
        sent={"photos": [{"file": reused}]},
    )
    clip = scene.produced.create(job=job, kind="clip", file="clip.mp4", picture=picture)

    assert work.clip_presenter_is_current(scene, clip)
    picture.sent = {"photos": [{"file": other}]}
    assert not work.clip_presenter_is_current(scene, clip)

    place_file = "same-room-with-presenter.png"
    for version, person in enumerate((original, current), 1):
        job.produced.create(kind="person_in_room", version=version, file=place_file, person=person)
    picture.sent = {"photos": [{"file": place_file}]}
    assert work.clip_presenter_is_current(scene, clip)


def test_an_unchanged_room_picture_keeps_the_new_portrait_provenance(session_id: str) -> None:
    job = Job.start(Session.objects.get(pk=session_id))
    old = job.produced.create(kind="portrait", version=1, file="person.png")
    current = job.produced.create(kind="portrait", version=2, file="person.png")
    scene = job.scenes.create(number=1, line="Meet your new favorite mug.")
    kind = ProducedItem.Kind.SCENE_PERSON_IN_ROOM
    room = scene.produced.create(job=job, kind="scene_room", file="room.png")
    saved = scene.produced.create(
        job=job, kind=kind, file="person-in-room.png", made_from=room, person=old
    )
    scene.place = saved
    scene.save(update_fields=["place"])

    reused = work._kept_place(
        scene, kind, saved.file, made_from=room, prompt="The presenter in the room.", person=current
    )

    assert reused.file == saved.file
    assert reused.person == current
    assert work.own_place(scene, "person_in_room") == reused


def test_the_person_is_drawn_and_its_voice_is_left_for_the_scene_clips(
    fake_model: FakeModel, planned: None, say: Callable[..., None]
) -> None:
    fake_model.respond(
        "produce", turn(calls=[("create_person", {})]), turn(says="Meet your presenter!")
    )

    say("Make the person")

    assert paid_for()[-1] == "draw_person"
    assert fake_model.picture_qualities[-1] == "high"
    assert not {"design_voice", "measure_voice", "speak_line"} & set(paid_for())
    (drawn,) = handoffs("draw_person")
    job = Job.objects.get()
    (presenter,) = cast.members(job)
    assert work.PORTRAIT_PROMPT.split("{who}")[0] in drawn["prompt"]
    assert all(
        detail and detail in drawn["prompt"]
        for detail in (presenter.gender, presenter.age, presenter.looks)
    )
    portrait = job.produced.get(kind="portrait")
    assert (portrait.version, portrait.scene, portrait.cast_name) == (1, None, "presenter")
    assert not job.produced.filter(kind="voice").exists()
    [saved] = [item for item in library_of(job) if item.file == portrait.file]
    assert saved.label == "Portrait of cast member presenter."
    [answer] = results_of("create_person")
    assert f"saved library item {saved.number}" in answer


def test_a_person_that_couldnt_be_made_is_handed_back_as_a_failure_and_nothing_is_kept(
    api: APIClient,
    fake_model: FakeModel,
    planned: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce", turn(calls=[("create_person", {})]), turn(says="I couldn't make the person.")
    )
    fake_model.respond("draw_person", ConnectionError("picture service down"))

    say("Make the person")

    assert results_of("create_person") == [
        "Failed: an unexpected error stopped the tool. The details are in the server log."
    ]
    assert not Job.objects.get().produced.exists()
    assert "design_voice" not in paid_for()
    messages = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert not [message for message in messages if message["attachments"]]
