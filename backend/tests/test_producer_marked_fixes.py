"""The Producer sees a marked video through the ordinary chat on both paths."""

import json
import subprocess
from typing import Any

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models.signals import post_save
from django.utils import timezone
from rest_framework.test import APIClient

from adforge import file_store
from agents import loop, tasks
from agents.models import ToolCall
from chat import marked_fix_pictures
from chat.models import Session
from gateway.fake import FakeModel, meanwhile, turn
from gateway.models import ModelCall
from gateway.types import Happened, Said, StepFinished, ToolUse
from jobs.models import Job, ProducedItem, Scene
from jobs.picture_rules import PICTURE_FIX_FACTS
from jobs.real_pictures import LIST_HEADING

from .conftest import MUG_FRONT, recorded
from .library_photos import label, page_photo
from .test_marked_fixes import BOX, FIX, OTHER_FIX, attached_video, cut
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(scope="module")
def video_bytes(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    path = tmp_path_factory.mktemp("marked-fix-video") / "source.mp4"
    subprocess.run(
        [
            settings.FFMPEG,
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=1080x1920:r=1:d=16",
            "-threads",
            "1",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        capture_output=True,
        check=True,
    )
    return path.read_bytes()


@pytest.fixture
def filmed_ad(
    session_id: str, fake_model: FakeModel, video_bytes: bytes
) -> tuple[Job, ProducedItem, dict[str, int]]:
    fake_model.answer_unscripted("produce", lambda _: turn(says="I have the owner's message."))
    session = Session.objects.get(pk=session_id)
    Job.start(session)
    job = Job.start(session)
    clip2 = job.produced.create(
        kind=ProducedItem.Kind.CLIP,
        scene=Scene.objects.create(job=job, number=2, kind=Scene.Kind.SILENT),
        file=file_store.save("scene-two.mp4", video_bytes),
        seconds=8,
    )
    clip3 = job.produced.create(
        kind=ProducedItem.Kind.CLIP,
        scene=Scene.objects.create(job=job, number=3, kind=Scene.Kind.SILENT),
        file=file_store.save("scene-three.mp4", video_bytes),
        seconds=5,
    )
    video = job.produced.create(
        kind=ProducedItem.Kind.FINISHED_AD,
        file=file_store.save("finished-ad.mp4", video_bytes),
        seconds=16,
        cuts=[cut(2, clip2, 4, 8), cut(3, clip3, 8, 12)],
        end_card={"start": 12, "end": 16},
    )
    return job, video, attached_video(session, video)


def _send(
    api: APIClient, path: str, video: dict[str, int], *fixes: dict[str, Any]
) -> dict[str, Any]:
    sent = api.post(path, {"fixes": {"video": video, "fixes": fixes}}, format="json")
    assert sent.status_code == 201, sent.json()
    message: dict[str, Any] = sent.json()["message"]
    return message


def _given(fake_model: FakeModel, message: dict[str, Any]) -> Said:
    return next(
        item
        for item in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(item, Said)
        and (
            getattr(item, "marked_message", None) == message["seq"]
            or (item.text.startswith("Fixes on ") and item.text == message["text"])
        )
    )


def test_the_producer_sees_both_marked_moments_and_the_close_up_in_one_turn(
    api: APIClient,
    session_id: str,
    filmed_ad: tuple[Job, ProducedItem, dict[str, int]],
    fake_model: FakeModel,
) -> None:
    job, _, video = filmed_ad
    page_photo(job, label("side", "front", "green", "The mug, seen from the front."))
    clip = job.produced.get(kind=ProducedItem.Kind.CLIP, scene__number=2)
    picture = job.produced.create(
        kind=ProducedItem.Kind.STARTING_PICTURE,
        scene=clip.scene,
        file=file_store.save("scene-two.png", MUG_FRONT),
        sent={"form": {"start_from": 7}},
    )
    clip.picture = picture
    clip.save(update_fields=["picture"])
    path = f"/api/sessions/{session_id}/messages/"
    message = _send(api, path, video, {**OTHER_FIX, "at": 9.2}, FIX)

    heard = _given(fake_model, message)
    conversation = fake_model.turns_taken[-1].handoff.conversation
    [note] = [
        item
        for item in conversation
        if isinstance(item, StepFinished) and PICTURE_FIX_FACTS in item.text
    ]
    assert note.passive
    assert conversation.index(note) > conversation.index(heard)
    assert note.text.splitlines()[0].endswith(
        f"Scene 2's current clip was filmed from starting picture {picture.pk}, "
        "which was drawn starting from library photo 7."
    )
    assert "Scene 3's current" not in note.text
    assert f"{PICTURE_FIX_FACTS}\n\n{LIST_HEADING}" in note.text
    assert "The mug, seen from the front." in note.text
    assert heard.text == (
        "The owner marked 2 fixes on Ad 2 (the finished video, 0:16 long). "
        "Times are in this video.\n"
        "The owner's mark is the orange box with a white edge. "
        "It is drawn on top for you and is not part of the video.\n\n"
        "SCENE 2 (0:04 to 0:08): 1 fix\n\n"
        "Fix 1\n"
        "  When:  0:05 (1.0 s into scene 2)\n"
        "  Where: box, middle right (x=576 y=816 w=408 h=576 of the 1080x1920 picture)\n"
        '  Owner\'s words: "Make the knit easier to see."\n'
        "  Pictures: Fix 1: whole picture. Fix 1: close-up.\n\n"
        "SCENE 3 (0:08 to 0:12): 1 fix\n\n"
        "Fix 2\n"
        "  When:  0:09 (1.2 s into scene 3)\n"
        "  Where: no box\n"
        '  Owner\'s words: "  Add a cup of tea.  "\n'
        "  Pictures: Fix 2: whole picture."
    )
    assert [picture.label for picture in fake_model.turns_taken[-1].images] == [
        "Fix 1: whole picture",
        "Fix 1: close-up",
        "Fix 2: whole picture",
    ]
    visible = api.get(path, {"after": video["message"]}).json()[0]["fixes"]["fixes"]
    assert [fix["picture"] for fix in visible] == [
        file_store.url(heard.pictures[number].key) for number in (0, 2)
    ]


def test_a_fix_shows_lettered_boxes_then_its_owners_photo(
    api: APIClient,
    session_id: str,
    filmed_ad: tuple[Job, ProducedItem, dict[str, int]],
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, video = filmed_ad
    path = f"/api/sessions/{session_id}/messages/"
    earlier = api.post(
        path,
        {"photos": [SimpleUploadedFile("prior.png", MUG_FRONT, content_type="image/png")]},
        format="multipart",
    )
    assert earlier.status_code == 201, earlier.json()
    marked = {**FIX, "boxes": [BOX, {"x": 0.05, "y": 0.76, "w": 0.2, "h": 0.2}]}

    sent = api.post(
        path,
        {
            "fixes": json.dumps({"video": video, "fixes": [marked]}),
            "photos": [SimpleUploadedFile("owner.png", MUG_FRONT, content_type="image/png")],
            "photo_fixes": [1],
        },
        format="multipart",
    )

    assert sent.status_code == 201, sent.json()
    heard = _given(fake_model, sent.json()["message"])
    assert "Where: box A, middle right (x=576 y=816 w=408 h=576" in heard.text
    assert "; box B, lower left (x=54 y=1459 w=216 h=384" in heard.text
    assert "Fix 1: owner's photo (owner photo 2, chat picture 2)." in heard.text
    assert [picture.label for picture in fake_model.turns_taken[-1].images] == [
        "Fix 1: whole picture",
        "Fix 1: close-up A",
        "Fix 1: close-up B",
        "Fix 1: owner's photo (owner photo 2, chat picture 2)",
    ]

    def unreadable(*_: object) -> None:
        raise OSError("The preview read failed.")

    monkeypatch.setattr(marked_fix_pictures, "check_readable", unreadable)
    followed = api.post(path, {"text": "Please also keep the handle in view."}, format="json")
    assert followed.status_code == 201, followed.json()
    assert _given(fake_model, sent.json()["message"]) == heard


def test_an_unreadable_owner_photo_leaves_the_mark_and_later_turns_available(
    api: APIClient,
    session_id: str,
    filmed_ad: tuple[Job, ProducedItem, dict[str, int]],
    fake_model: FakeModel,
) -> None:
    _, _, video = filmed_ad
    path = f"/api/sessions/{session_id}/messages/"
    sent = api.post(
        path,
        {
            "fixes": json.dumps({"video": video, "fixes": [FIX]}),
            "photos": [SimpleUploadedFile("broken.png", b"bad bytes", content_type="image/png")],
            "photo_fixes": [1],
        },
        format="multipart",
    )

    assert sent.status_code == 201, sent.json()
    assert len(fake_model.turns_taken) == 1
    message = sent.json()["message"]
    heard = _given(fake_model, message)
    assert "Owner photo 1 could not be opened." in heard.text
    assert [picture.label for picture in heard.pictures] == [
        "Fix 1: whole picture",
        "Fix 1: close-up",
    ]

    followed = api.post(path, {"text": "Please keep the handle in view."}, format="json")
    assert followed.status_code == 201, followed.json()
    assert len(fake_model.turns_taken) == 2
    warnings = api.get(f"/api/sessions/{session_id}/warnings/").json()
    assert [item["kind"] for item in warnings] == ["marked_fix_owner_photo_unreadable"]


def test_a_clip_fix_has_its_own_clock_and_only_the_whole_picture_without_boxes(
    api: APIClient,
    session_id: str,
    filmed_ad: tuple[Job, ProducedItem, dict[str, int]],
    fake_model: FakeModel,
) -> None:
    job, _, _ = filmed_ad
    clip = job.produced.get(scene__number=3)
    Job.objects.filter(session_id=session_id).exclude(pk=job.pk).delete()
    message = _send(
        api,
        f"/api/sessions/{session_id}/messages/",
        {"clip": clip.pk},
        {**OTHER_FIX, "at": 2.1},
        {**OTHER_FIX, "at": 3.0},
    )

    heard = _given(fake_model, message)
    assert heard.text.startswith(
        "The owner marked 2 fixes on the Scene 3 clip (0:05 long). Times are in this clip.\n\nFix"
    )
    assert "orange box" not in heard.text
    assert "SCENE " not in heard.text
    assert "  When:  0:02 (2.1 s into scene 3)" in heard.text
    assert heard.text.count("Where: no box") == 2
    assert [picture.label for picture in heard.pictures] == [
        "Fix 1: whole picture",
        "Fix 2: whole picture",
    ]


def test_a_fix_on_an_old_end_card_names_the_latest_version_and_uses_the_saved_file(
    api: APIClient,
    session_id: str,
    filmed_ad: tuple[Job, ProducedItem, dict[str, int]],
    fake_model: FakeModel,
) -> None:
    job, _, old = filmed_ad
    job.produced.create(
        kind=ProducedItem.Kind.FINISHED_AD, file="not-the-marked-video.mp4", version=2, seconds=16
    )
    message = _send(api, f"/api/sessions/{session_id}/messages/", old, {**OTHER_FIX, "at": 14})

    heard = _given(fake_model, message)
    assert (
        "This is an earlier version; the newest is Ad 2, version 2." in heard.text.splitlines()[0]
    )
    assert "OUTSIDE THE SCENES: 1 fix\n\nFix 1\n  When:  0:14" in heard.text
    assert [picture.label for picture in heard.pictures] == ["Fix 1: whole picture"]


@pytest.mark.parametrize("missing", [True, False], ids=["missing", "corrupt"])
def test_an_unreadable_marked_video_keeps_each_fix_and_records_one_fallback(
    api: APIClient,
    session_id: str,
    filmed_ad: tuple[Job, ProducedItem, dict[str, int]],
    fake_model: FakeModel,
    missing: bool,
) -> None:
    _, video, source = filmed_ad
    if missing:
        file_store.delete(video.file)
    else:
        (settings.MEDIA_ROOT / video.file).write_bytes(b"This is no longer a video.")
    path = f"/api/sessions/{session_id}/messages/"
    message = _send(api, path, source, FIX, OTHER_FIX)

    for attempt in range(2):
        if attempt:
            api.post(path, {"text": "That knit in the fix is the cuff."}, format="json")
        heard = _given(fake_model, message)
        assert str(FIX["words"]) in heard.text
        assert str(OTHER_FIX["words"]) in heard.text
        assert "x=53.33% y=42.50% w=37.78% h=30.00%" in heard.text
        assert heard.text.count("Pictures: none (the picture could not be made)") == 2
        assert heard.pictures == []
        warnings = api.get(f"/api/sessions/{session_id}/warnings/").json()
        assert [item["kind"] for item in warnings] == ["marked_fix_pictures_unavailable"]
        assert len(recorded(api, session_id)) == 1


def test_a_waiting_fix_stays_unrendered_until_the_next_turn(
    api: APIClient,
    session_id: str,
    filmed_ad: tuple[Job, ProducedItem, dict[str, int]],
    fake_model: FakeModel,
) -> None:
    _, _, video = filmed_ad
    path = f"/api/sessions/{session_id}/messages/"
    waiting: list[tuple[dict[str, Any], str]] = []

    def mark_while_working() -> None:
        message = _send(api, path, video, FIX)
        before_pictures = api.get(path, {"after": message["seq"], "changed_after": 0})
        waiting.append((message, before_pictures.headers["X-Message-Change"]))
        assert message["fixes"]["fixes"][0]["picture"] is None

    fake_model.respond(
        "produce", meanwhile(mark_while_working, turn()), turn(says="I'll adjust the knit.")
    )
    api.post(path, {"text": "I’m watching the ad again."}, format="json")

    message, revision = waiting[0]
    heard = _given(fake_model, message)
    assert "SCENE 2 (0:04 to 0:08): 1 fix" in heard.text
    assert len(heard.pictures) == 2
    poll = api.get(path, {"after": message["seq"], "changed_after": revision})
    [updated] = [item for item in poll.json() if item["seq"] == message["seq"]]
    assert updated["fixes"]["fixes"][0]["picture"] == file_store.url(heard.pictures[0].key)


def test_later_marked_pictures_keep_earlier_pictures_in_place(
    api: APIClient,
    session_id: str,
    filmed_ad: tuple[Job, ProducedItem, dict[str, int]],
    fake_model: FakeModel,
) -> None:
    _, _, video = filmed_ad
    path = f"/api/sessions/{session_id}/messages/"
    old = _send(api, path, video, FIX)
    original = _given(fake_model, old)
    _send(api, path, video, {**FIX, "at": 6.0})
    assert _given(fake_model, old) == original

    fake_model.respond(
        "produce",
        turn(calls=[("see", {"what": "marked_fixes", "scene": None, "number": old["seq"]})]),
        turn(says="I can see that mark again."),
    )
    sent = api.post(path, {"text": "Can you read the original mark again?"}, format="json")

    assert sent.status_code == 201, sent.json()
    answer = next(
        item
        for item in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(item, ToolUse) and item.tool == "see"
    )
    assert not answer.pictures
    assert all(f"{pic.label} {loop.SHOWN_EARLIER}" in answer.result for pic in original.pictures)
    assert "1.0 s into scene 2" in answer.result


def test_restarting_after_an_older_reply_waits_for_a_new_owner_message(
    api: APIClient,
    session_id: str,
    filmed_ad: tuple[Job, ProducedItem, dict[str, int]],
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, source = filmed_ad
    path = f"/api/sessions/{session_id}/messages/"

    def before_preview_frames(session: Session, conversation: list[Happened]) -> list[Happened]:
        # A worker from before pictures were added recorded only the old plain message.
        return [
            each.model_copy(update={"marked_message": None}) if isinstance(each, Said) else each
            for each in conversation
        ]

    with monkeypatch.context() as earlier_worker:
        earlier_worker.setattr(loop, "_show_marks", before_preview_frames)
        message = _send(api, path, source, FIX)
    previous = _given(fake_model, message)
    assert previous.marked_message is None
    assert previous.text == message["text"]
    assert previous.pictures == []
    assert len(fake_model.turns_taken) == 1

    the_producer_died(session_id)
    tasks.restart_dead_producers()

    assert len(fake_model.turns_taken) == 1
    sent = api.post(path, {"text": "I mean the cuff on the right."}, format="json")
    assert sent.status_code == 201, sent.json()
    latest = _given(fake_model, message)
    assert latest.marked_message == message["seq"]
    assert "Where: box, middle right" in latest.text
    assert len(latest.pictures) == 2


def test_an_interrupted_paid_turn_keeps_the_same_pictures_on_replay(
    api: APIClient,
    session_id: str,
    filmed_ad: tuple[Job, ProducedItem, dict[str, int]],
    fake_model: FakeModel,
) -> None:
    job, _, source = filmed_ad
    ToolCall.objects.create(
        session_id=session_id,
        job=job,
        agent="producer",
        call_id="older-look",
        tool="see",
        arguments={"what": "clip"},
        result="Here is the earlier clip.",
        answer="made",
        finished_at=timezone.now(),
        pictures=[{"label": "Earlier look", "key": file_store.save("earlier.png", MUG_FRONT)}],
    )
    path = f"/api/sessions/{session_id}/messages/"
    fake_model.respond("produce", turn(says="I'll adjust the knit."))
    stops_after_billing = the_worker_stops(
        post_save, ModelCall, when=lambda call: call.purpose == "produce"
    )

    with stops_after_billing, pytest.raises(WorkerStopped):
        _send(api, path, source, FIX)
    assert [image.label for image in fake_model.turns_taken[-1].images] == [
        "Earlier look",
        "Fix 1: whole picture",
        "Fix 1: close-up",
    ]

    the_producer_died(session_id)
    tasks.restart_dead_producers()

    assert len(fake_model.turns_taken) == 1
    assert api.get(path).json()[-1]["text"] == "I'll adjust the knit."
