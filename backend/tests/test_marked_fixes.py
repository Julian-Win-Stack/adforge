"""The owner can send and read fixes through the ordinary messages API."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from chat import messages
from chat.models import Attachment, MarkedFix, MarkedVideo, Message, Session
from gateway.fake import FakeModel, meanwhile, turn
from jobs.models import Job, ProducedItem, Scene

from .conftest import MUG_FRONT, shop_owner

pytestmark = pytest.mark.django_db(transaction=True)

BOX = {"x": 0.5333, "y": 0.425, "w": 0.3778, "h": 0.3}
FIX = {"at": 5.0, "words": "Make the knit easier to see.", "boxes": [BOX]}
OTHER_FIX = {"at": 9.0, "words": "  Add a cup of tea.  ", "boxes": []}


def cut(scene: int, clip: ProducedItem | None, start: float, end: float) -> dict[str, object]:
    return {
        "scene": scene,
        "clip": clip.pk if clip else None,
        "start": start,
        "end": end,
        "clip_start": 0.0,
        "clip_end": end - start,
    }


def attached_video(
    session: Session, video: ProducedItem, *, include_clip: bool = True
) -> dict[str, int]:
    message = messages.add(
        session,
        role=Message.Role.AGENT,
        carrying=[
            messages.AttachedFile(
                Attachment.Kind.VIDEO,
                video.file,
                scene=video.scene.number if video.scene else None,
                clip=video if include_clip and video.scene else None,
            )
        ],
    )
    return {"message": message.seq, "position": message.attachments.get().position}


@pytest.fixture
def saved_ad(session_id: str, fake_model: FakeModel) -> tuple[Job, ProducedItem, dict[str, int]]:
    fake_model.answer_unscripted("produce", lambda _: turn())
    session = Session.objects.get(pk=session_id)
    Job.start(session)
    job = Job.start(session)
    scene2 = Scene.objects.create(job=job, number=2, kind=Scene.Kind.SILENT)
    scene3 = Scene.objects.create(job=job, number=3, kind=Scene.Kind.SILENT)
    Scene.objects.create(job=job, number=4, kind=Scene.Kind.TEXT)
    clip2 = job.produced.create(
        kind=ProducedItem.Kind.CLIP, scene=scene2, file="scene-two.mp4", seconds=5
    )
    clip3 = job.produced.create(
        kind=ProducedItem.Kind.CLIP, scene=scene3, file="scene-three.mp4", seconds=5
    )
    video = job.produced.create(
        kind=ProducedItem.Kind.FINISHED_AD,
        file="finished-ad.mp4",
        seconds=16,
        cuts=[
            cut(2, clip2, 0, 7),
            cut(3, clip3, 7, 10),
            {**cut(2, clip2, 10, 11), "clip_start": 2.0, "clip_end": 3.0},
            cut(4, None, 11, 13),
        ],
    )
    return job, video, attached_video(session, video)


def test_fixes_come_back_in_time_order_with_the_saved_video_and_exact_words(
    api: APIClient, session_id: str, saved_ad: tuple[Job, ProducedItem, dict[str, int]]
) -> None:
    _, _, video = saved_ad
    url = f"/api/sessions/{session_id}/messages/"
    sent = api.post(url, {"fixes": {"video": video, "fixes": [OTHER_FIX, FIX]}}, format="json")

    assert sent.status_code == 201, sent.json()
    message = sent.json()["message"]
    assert message["text"] == (
        "Fixes on Ad 2 (the finished video):\n"
        "1. 0:05, scene 2: Make the knit easier to see.\n"
        "2. 0:09, scene 3:   Add a cup of tea.  "
    )
    assert message["fixes"] == {
        "video": {
            "label": "Ad 2",
            "finished_ad": True,
            "ad": 2,
            "scene": None,
            "length": 16.0,
            "newest": True,
        },
        "fixes": [
            {**FIX, "number": 1, "scene": 2, "picture": None, "photos": []},
            {**OTHER_FIX, "number": 2, "scene": 3, "picture": None, "photos": []},
        ],
    }
    assert api.get(url, {"after": video["message"]}).json()[0] == message
    history = api.get(f"/api/sessions/{session_id}/").json()["messages"]
    assert history[-1] == message
    assert all(each["fixes"] is None for each in history[:-1])


def test_a_cut_boundary_and_words_page_and_end_card_use_the_actual_cut(
    api: APIClient, session_id: str, saved_ad: tuple[Job, ProducedItem, dict[str, int]]
) -> None:
    _, _, video = saved_ad
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {
            "fixes": {
                "video": video,
                "fixes": [{**FIX, "at": at} for at in (7, 10.5, 11, 14, 16.01)],
            }
        },
        format="json",
    )
    assert sent.status_code == 201, sent.json()
    fixes = sent.json()["message"]["fixes"]["fixes"]
    assert [(fix["at"], fix["scene"]) for fix in fixes] == [
        (7.0, 3),
        (10.5, 2),
        (11.0, None),
        (14.0, None),
        (16.0, None),
    ]

    second_cut = MarkedFix.objects.get(video__message__session_id=session_id, number=2)
    assert (second_cut.cut_start, second_cut.cut_end) == (10.0, 11.0)
    assert (second_cut.scene_seconds, second_cut.clip_seconds) == (0.5, 2.5)


def test_clip_fixes_accept_attachment_and_clip_references(
    api: APIClient, session_id: str, saved_ad: tuple[Job, ProducedItem, dict[str, int]]
) -> None:
    job, _, _ = saved_ad
    clip = job.produced.get(scene__number=3)
    assert job.session is not None
    old_attachment = attached_video(job.session, clip, include_clip=False)
    for video in (old_attachment, {"clip": clip.pk}):
        sent = api.post(
            f"/api/sessions/{session_id}/messages/",
            {"fixes": {"video": video, "fixes": [FIX]}},
            format="json",
        )
        assert sent.status_code == 201, sent.json()
        result = sent.json()["message"]["fixes"]
        assert result["video"] == {
            "label": "Ad 2 · Scene 3 clip",
            "finished_ad": False,
            "ad": 2,
            "scene": 3,
            "length": 5.0,
            "newest": True,
        }
        assert result["fixes"][0]["scene"] == 3


def test_photos_stay_with_the_submitted_fix_after_sorting_and_follow_its_scene(
    api: APIClient, session_id: str, saved_ad: tuple[Job, ProducedItem, dict[str, int]]
) -> None:
    _, _, video = saved_ad
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {
            "fixes": json.dumps({"video": video, "fixes": [OTHER_FIX, FIX, {**FIX, "at": 14}]}),
            "photos": [
                SimpleUploadedFile(f"mug-{n}.png", MUG_FRONT, content_type="image/png")
                for n in range(3)
            ],
            "photo_fixes": [2, 2, 3],
        },
        format="multipart",
    )
    assert sent.status_code == 201, sent.json()
    message = sent.json()["message"]
    files = message["attachments"]
    assert [fix["photos"] for fix in message["fixes"]["fixes"]] == [
        [file["position"] for file in files[:2]],
        [],
        [files[2]["position"]],
    ]
    assert [(file["ad"], file["note_scene"]) for file in files] == [(2, 2), (2, 2), (2, None)]
    assert set(
        Attachment.objects.filter(message__seq=message["seq"]).values_list(
            "note_for__number", flat=True
        )
    ) == {2, None}


def test_previous_ad_stays_saved_and_survives_copy(
    api: APIClient, session_id: str, saved_ad: tuple[Job, ProducedItem, dict[str, int]]
) -> None:
    job, _, video = saved_ad
    job.produced.create(
        kind=ProducedItem.Kind.FINISHED_AD, file="newest.mp4", seconds=18, version=2
    )
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {"fixes": {"video": video, "fixes": [FIX]}},
        format="json",
    )
    assert sent.status_code == 201, sent.json()
    assert not sent.json()["message"]["fixes"]["video"]["newest"]
    copied = api.post(f"/api/sessions/{session_id}/copy/")
    assert copied.status_code == 201, copied.json()
    prior = api.get(f"/api/sessions/{copied.json()['id']}/messages/").json()[-1]
    assert prior["fixes"] == sent.json()["message"]["fixes"]
    copied_video = MarkedVideo.objects.get(message__session_id=copied.json()["id"])
    assert copied_video.source_attachment is not None
    assert copied_video.source_attachment.message.session_id == copied_video.message.session_id


@pytest.mark.parametrize(
    ("edits", "reason"),
    [
        ({"video": {"message": 99, "position": 1}}, "video in this chat"),
        ({"video": {"clip": True}}, "video"),
        ({"fixes": []}, "1 to 10"),
        ({"fixes": [FIX] * 11}, "1 to 10"),
        ({"fixes": [{**FIX, "words": "  "}]}, "what should change"),
        ({"fixes": [{**FIX, "words": "a" * 801}]}, "800"),
        ({"fixes": [{**FIX, "boxes": [BOX] * 4}]}, "3 boxes"),
        ({"fixes": [{**FIX, "boxes": [{**BOX, "x": 0.9}]}]}, "inside"),
        ({"fixes": [{**FIX, "boxes": [{**BOX, "h": 0.01}]}]}, "0.02"),
        ({"fixes": [{**FIX, "at": -0.1}]}, "second"),
        ({"fixes": [{**FIX, "at": 16.2}]}, "length"),
    ],
)
def test_invalid_video_and_fix_values_save_no_message(
    api: APIClient,
    session_id: str,
    saved_ad: tuple[Job, ProducedItem, dict[str, int]],
    edits: dict[str, Any],
    reason: str,
) -> None:
    _, _, video = saved_ad
    url = f"/api/sessions/{session_id}/messages/"
    refused = api.post(url, {"fixes": ({"video": video, "fixes": [FIX]} | edits)}, format="json")
    assert refused.status_code == 400, refused.json()
    assert reason in str(refused.json())
    assert len(api.get(url).json()) == 1


@pytest.mark.parametrize(
    ("extra", "photo_fixes", "photos", "reason"),
    [
        ({"text": "More text."}, [], 0, "nothing else"),
        (
            {"passages": json.dumps([{"message": 1, "text": "old", "comment": "new"}])},
            [],
            0,
            "nothing else",
        ),
        ({"photo_scenes": [2]}, [1], 1, "nothing else"),
        ({"pasted_page": True}, [], 0, "nothing else"),
        ({"videos": True}, [], 0, "nothing else"),
        ({}, [], 1, "each photo"),
        ({}, [2], 1, "fix 2"),
        ({}, [1, 1, 1, 1], 4, "3 photos"),
        ({}, [1], 0, "each photo"),
    ],
)
def test_refuses_mixed_messages_and_invalid_photo_links(
    api: APIClient,
    session_id: str,
    saved_ad: tuple[Job, ProducedItem, dict[str, int]],
    extra: dict[str, Any],
    photo_fixes: list[int],
    photos: int,
    reason: str,
) -> None:
    _, _, video = saved_ad
    url = f"/api/sessions/{session_id}/messages/"
    payload = {
        "fixes": json.dumps({"video": video, "fixes": [FIX]}),
        "photos": [
            SimpleUploadedFile(f"mug-{n}.png", MUG_FRONT, content_type="image/png")
            for n in range(photos)
        ],
        "photo_fixes": photo_fixes,
        **extra,
    }
    if extra.get("videos"):
        payload["videos"] = [SimpleUploadedFile("other.mp4", b"clip", content_type="video/mp4")]
    refused = api.post(url, payload, format="multipart")
    assert refused.status_code == 400, refused.json()
    assert reason in str(refused.json())
    assert len(api.get(url).json()) == 1


def test_a_picture_or_a_clip_of_another_chat_cannot_be_marked(
    api: APIClient, session_id: str, saved_ad: tuple[Job, ProducedItem, dict[str, int]]
) -> None:
    job, _, _ = saved_ad
    assert job.session is not None
    shown = messages.add(
        job.session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.PICTURE, "another.png")],
    )
    outside = Job.start(Session.objects.create(owner=shop_owner()))
    scene = Scene.objects.create(job=outside, number=1)
    clip = outside.produced.create(
        kind=ProducedItem.Kind.CLIP, scene=scene, file="outside.mp4", seconds=6
    )
    for video in (
        {"message": shown.seq, "position": shown.attachments.get().position},
        {"clip": clip.pk},
    ):
        refused = api.post(
            f"/api/sessions/{session_id}/messages/",
            {"fixes": {"video": video, "fixes": [FIX]}},
            format="json",
        )
        assert refused.status_code == 400, refused.json()
        assert "video in this chat" in str(refused.json())


def test_a_waiting_fixes_message_can_be_removed_but_cannot_be_edited(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    say: Callable[..., None],
    saved_ad: tuple[Job, ProducedItem, dict[str, int]],
) -> None:
    _, _, video = saved_ad
    url = f"/api/sessions/{session_id}/messages/"

    def while_working() -> None:
        sent = api.post(url, {"fixes": {"video": video, "fixes": [FIX]}}, format="json")
        assert sent.status_code == 201, sent.json()
        seq = sent.json()["message"]["seq"]
        refused = api.patch(f"{url}{seq}/", {"text": "Change it."}, format="json")
        assert refused.status_code == 409
        assert "can't be edited" in refused.json()["detail"]
        assert api.delete(f"{url}{seq}/").status_code == 204
        assert api.get(url, {"after": seq, "changed_after": 0}).headers[
            "X-Removed-Messages"
        ] == str(seq)
        assert all(message["fixes"] is None for message in api.get(url).json())
        assert not MarkedVideo.objects.filter(
            message__session_id=session_id, message__seq=seq
        ).exists()

    fake_model.respond("produce", meanwhile(while_working, turn()))
    say("Keep going.")
