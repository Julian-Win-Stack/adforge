"""Dev notes (spec #1974): staff's one private note per chat, with its own link, which remembers
the ad and version last typed on; read by staff and by a thread holding the machine key."""

from typing import Any

import pytest
from django.contrib.auth.models import User
from pytest_django import Settings
from rest_framework.test import APIClient

from chat import messages
from chat.models import Attachment, ChatDevNote, DevNote, Message, Session
from jobs.models import Job, ProducedItem, Product
from jobs.work import made_on_now

from .conftest import shop_owner, signed_in_client

pytestmark = pytest.mark.django_db

BASE = "https://app.adforge.test"


@pytest.fixture(autouse=True)
def on_a_machine(settings: Settings) -> None:
    settings.PUBLIC_APP_URL = BASE
    settings.MACHINE_NAME = "prototype"


def staff() -> User:
    return User.objects.create_user(username="julian@adforge.test", is_staff=True)


def ad(session: Session, number: int = 1) -> Job:
    return Job.objects.create(
        session=session,
        number=number,
        product=Product.objects.create(product_url="https://shop.example/products/cuff"),
    )


def finished(job: Job, version: int = 1, **made: object) -> ProducedItem:
    """A finished video of scene 1 (0 to 3 s) and scene 2 (3 to 7 s, cut in two places)."""
    clips = []
    for number in (1, 2):
        scene, _ = job.scenes.get_or_create(number=number)
        picture = scene.produced.create(
            job=job,
            kind=ProducedItem.Kind.STARTING_PICTURE,
            version=version,
            file=f"start_{number}.jpg",
        )
        clips.append(
            scene.produced.create(
                job=job,
                kind=ProducedItem.Kind.CLIP,
                version=version,
                file=f"clip_{number}.mp4",
                picture=picture,
            )
        )
    cuts = [
        {"scene": 1, "clip": clips[0].pk, "start": 0, "end": 3},
        {"scene": 2, "clip": clips[1].pk, "start": 3, "end": 5},
        {"scene": 2, "clip": clips[1].pk, "start": 5, "end": 7},
    ]
    return ProducedItem.objects.create(
        job=job,
        kind=ProducedItem.Kind.FINISHED_AD,
        version=version,
        file=f"ad_v{version}.mp4",
        cuts=cuts,
        seconds=9,
        **made,
    )


def put(client: APIClient, chat: Session, **said: object) -> dict[str, Any]:
    answer = client.put(f"/api/sessions/{chat.pk}/dev-note/", said, format="json")
    assert answer.status_code == 200, answer.content
    found: dict[str, Any] = answer.json()["note"]
    return found


def test_a_chat_has_one_note_which_follows_the_ad_and_version_last_typed_on() -> None:
    julian = staff()
    client = signed_in_client(julian)
    chat = Session.objects.create(name="Copper cuff", owner=shop_owner())
    job = ad(chat)
    ad(chat, 2)
    assert client.get(f"/api/sessions/{chat.pk}/dev-note/").json() == {"note": None}

    before = put(client, chat, ad=2, version=None, text="Wait for the video.")
    finished(job, 1)
    finished(job, 2)
    after = put(client, chat, ad=1, version=2, text="Wait for the video. Clasp drawn wrong.")

    assert (before["ad"], before["version"]) == (2, None)
    assert (after["ad"], after["version"]) == (1, 2)
    assert ChatDevNote.objects.get().updated_by == julian
    assert client.get(f"/api/sessions/{chat.pk}/dev-note/").json() == {"note": after}
    assert after["text"] == "Wait for the video. Clasp drawn wrong."


def test_a_note_carries_absolute_links_to_its_page_the_chat_and_the_video() -> None:
    chat = Session.objects.create(name="Copper cuff", owner=shop_owner())
    video = finished(ad(chat, 2), 1)

    note = put(signed_in_client(staff()), chat, ad=2, version=1, text="Hand blurs.")

    assert note["id"] == str(chat.pk)
    assert note["machine"] == "prototype"
    assert note["chat"] == {
        "id": str(chat.pk),
        "name": "Copper cuff",
        "owner_email": "owner@shop.test",
    }
    assert note["stamp"] is None
    assert note["links"] == {
        "page": f"{BASE}/dev-notes/{chat.pk}",
        "chat": f"{BASE}/chats/{chat.pk}?ad=2&version=1",
        "video": f"{BASE}/media/{video.file}#t=0",
        # The video's first scene's.
        "clip": f"{BASE}/media/clip_1.mp4",
        "picture": f"{BASE}/media/start_1.jpg",
    }


def test_a_note_typed_before_the_ad_has_a_video_shows_its_newest_clip() -> None:
    chat = Session.objects.create(name="Cuff")
    job = ad(chat)
    scene = job.scenes.create(number=3)
    scene.produced.create(job=job, kind=ProducedItem.Kind.CLIP, version=1, file="old.mp4")
    scene.produced.create(job=job, kind=ProducedItem.Kind.CLIP, version=2, file="new.mp4")

    note = put(signed_in_client(staff()), chat, ad=1, version=None, text="Wait for v2.")

    assert note["links"]["video"] == ""
    assert note["links"]["clip"] == f"{BASE}/media/new.mp4"
    assert note["links"]["chat"] == f"{BASE}/chats/{chat.pk}?ad=1"


@pytest.mark.parametrize(("number", "version"), [(4, None), (1, 7), (None, 1), (10**30, 1)])
def test_an_ad_or_version_the_chat_does_not_have_still_keeps_the_words(
    number: int | None, version: int | None
) -> None:
    chat = Session.objects.create(name="Cuff")
    finished(ad(chat), 1)

    note = put(signed_in_client(staff()), chat, ad=number, version=version, text="Kept")

    assert (note["text"], note["ad"], note["version"]) == ("Kept", None, None)
    assert note["links"]["chat"] == f"{BASE}/chats/{chat.pk}"
    assert note["links"]["clip"] == note["links"]["picture"] == ""


def test_a_save_from_a_page_opened_before_the_change_fails_and_leaves_the_note() -> None:
    """That page shows an empty box per version: read as the chat's note, it would wipe it."""
    chat = Session.objects.create(name="Cuff")
    finished(ad(chat), 1)
    client = signed_in_client(staff())
    put(client, chat, ad=1, version=1, text="Kept")

    old = {"ad": 1, "version": 1, "scene": None, "text": ""}
    answer = client.put(f"/api/sessions/{chat.pk}/dev-notes/", old, format="json")

    assert answer.status_code == 404
    assert ChatDevNote.objects.get().text == "Kept"


def test_a_blank_note_leaves_the_list_but_keeps_its_link() -> None:
    chat = Session.objects.create(name="Cuff")
    client = signed_in_client(staff())
    put(client, chat, text="Gone soon")

    put(client, chat, text="  \n")

    assert client.get("/api/dev-notes/").json() == []
    assert client.get(f"/api/dev-notes/{chat.pk}/").status_code == 200


def test_an_account_that_is_not_staff_is_refused_everywhere() -> None:
    owner = shop_owner()
    chat = Session.objects.create(name="Cuff", owner=owner)
    old = DevNote.objects.create(job=ad(chat), text="Old")
    put(signed_in_client(staff()), chat, text="Mine")
    client = signed_in_client(owner)

    url = f"/api/sessions/{chat.pk}/dev-note/"
    assert client.get(url).status_code == 403
    assert client.put(url, {"text": "theirs"}, format="json").status_code == 403
    assert client.get("/api/dev-notes/").status_code == 403
    assert client.get(f"/api/dev-notes/{chat.pk}/").status_code == 403
    assert client.get(f"/api/dev-notes/{old.pk}/").status_code == 403
    assert client.delete(f"/api/dev-notes/{chat.pk}/").status_code == 403
    assert ChatDevNote.objects.get().text == "Mine"


def test_the_machine_key_reads_every_note_newest_first_and_one_by_its_id(
    settings: Settings,
) -> None:
    settings.ADFORGE_MACHINE_KEY = "the-right-key"
    client = signed_in_client(staff())
    first = Session.objects.create(name="Cuff")
    second = Session.objects.create(name="Mug")
    put(client, first, text="Older")
    put(client, second, text="Newer\nsecond line")

    thread = APIClient(HTTP_AUTHORIZATION="Bearer the-right-key")
    listed = thread.get("/api/dev-notes/").json()

    assert [note["id"] for note in listed] == [str(second.pk), str(first.pk)]
    assert thread.get(f"/api/dev-notes/{first.pk}/").json()["text"] == "Older"
    assert APIClient().get("/api/dev-notes/").status_code in (401, 403)


def test_a_finished_ads_stamp_is_in_staff_answers_and_never_in_owners(
    settings: Settings,
) -> None:
    settings.GIT_COMMIT, settings.GIT_BRANCH = "0123456789abcdef", "main"
    owner = shop_owner()
    chat = Session.objects.create(name="Cuff", owner=owner)
    made = finished(ad(chat), 3, made_on=made_on_now())
    messages.add(
        chat,
        role=Message.Role.AGENT,
        text="Here is your ad.",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, made.file)],
    )

    def video_of(client: APIClient) -> dict[str, Any]:
        [message] = client.get(f"/api/sessions/{chat.pk}/").json()["messages"]
        [attachment] = message["attachments"]
        found: dict[str, Any] = attachment
        return found

    for_staff = video_of(signed_in_client(staff()))
    for_owner = video_of(signed_in_client(owner))

    assert for_staff["ad_version"] == for_owner["ad_version"] == 3
    assert for_staff["made_on"] == {
        "machine": "prototype",
        "branch": "main",
        "commit": "0123456789abcdef",
        "at": made.created_at.isoformat(),
    }
    assert "made_on" not in for_owner
    # Polling for new messages answers the same way.
    polled = signed_in_client(owner).get(f"/api/sessions/{chat.pk}/messages/?after=0").json()
    assert polled and all("made_on" not in one for m in polled for one in m["attachments"])


def test_a_finished_ad_is_stamped_with_the_machine_and_code_from_settings(
    settings: Settings,
) -> None:
    settings.GIT_COMMIT, settings.GIT_BRANCH = "abc123", "try-x"

    assert made_on_now() == {"machine": "prototype", "branch": "try-x", "commit": "abc123"}


def test_an_ad_gone_back_to_an_earlier_cut_shows_each_message_its_own_version() -> None:
    """Going back makes a new version on the old file (agents/producer_versions.py): each
    message keeps the version it showed, and the copy keeps the old video's time."""
    chat = Session.objects.create(name="Cuff")
    job = ad(chat)

    def show(version: int, file: str, made_on: dict[str, str] | None) -> None:
        ProducedItem.objects.create(
            job=job,
            kind=ProducedItem.Kind.FINISHED_AD,
            version=version,
            file=file,
            made_on=made_on,
        )
        messages.add(
            chat,
            role=Message.Role.AGENT,
            text="Here is your ad.",
            carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, file)],
        )

    show(1, "ad_one.mp4", {"machine": "live", "branch": "main", "commit": "aaa"})
    show(2, "ad_two.mp4", None)
    show(3, "ad_one.mp4", {"machine": "live", "branch": "main", "commit": "aaa", "at": "then"})

    answer = signed_in_client(staff()).get(f"/api/sessions/{chat.pk}/").json()
    shown = [one for m in answer["messages"] for one in m["attachments"]]

    assert [one["ad_version"] for one in shown] == [1, 2, 3]
    assert shown[2]["made_on"]["at"] == "then"
    assert "made_on" not in shown[1]


def test_an_old_link_opens_its_chats_note_and_delete_ends_every_link() -> None:
    chat, other = Session.objects.create(name="Cuff"), Session.objects.create(name="Mug")
    job = ad(chat)
    old = DevNote.objects.create(job=job, finished=finished(job, 1), text="Old words")
    kept = DevNote.objects.create(job=ad(other), text="Another chat's")
    client = signed_in_client(staff())
    put(client, chat, ad=1, version=1, text="Done testing")
    put(client, other, text="Still testing")

    assert client.get(f"/api/dev-notes/{old.pk}/").json()["text"] == "Done testing"
    # A list opened before the change offers to delete one version's note, not the chat's.
    assert client.delete(f"/api/dev-notes/{old.pk}/").status_code == 405

    assert client.delete(f"/api/dev-notes/{chat.pk}/").status_code == 204

    assert [note["text"] for note in client.get("/api/dev-notes/").json()] == ["Still testing"]
    assert client.get(f"/api/dev-notes/{chat.pk}/").status_code == 404
    assert client.get(f"/api/dev-notes/{old.pk}/").status_code == 404
    assert client.delete(f"/api/dev-notes/{chat.pk}/").status_code == 404
    assert DevNote.objects.get() == kept
