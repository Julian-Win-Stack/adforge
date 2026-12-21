"""Dev notes (spec #1974): staff's private notes on one scene or the whole ad of a finished
video, each with its own link, read by staff and by a thread holding the machine key."""

from typing import Any

import pytest
from django.contrib.auth.models import User
from pytest_django import Settings
from rest_framework.test import APIClient

from chat import messages
from chat.models import Attachment, DevNote, Message, Session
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


def put(client: APIClient, chat: Session, **spot: object) -> dict[str, Any]:
    answer = client.put(f"/api/sessions/{chat.pk}/dev-notes/", spot, format="json")
    assert answer.status_code == 200, answer.content
    found: dict[str, Any] = answer.json()
    return found


def test_a_scene_note_is_saved_per_spot_and_saved_again_in_place() -> None:
    julian = staff()
    client = signed_in_client(julian)
    chat = Session.objects.create(name="Copper cuff", owner=shop_owner())
    job = ad(chat)
    finished(job, 1)
    finished(job, 2)

    first = put(client, chat, ad=1, version=2, scene=2, text="Clasp drawn wrong.")
    again = put(client, chat, ad=1, version=2, scene=2, text="Clasp drawn wrong. Fixed in v3?")
    put(client, chat, ad=1, version=1, scene=2, text="Older video, same scene.")
    put(client, chat, ad=1, version=2, scene=None, text="Testing real-photo branch.")

    assert again["id"] == first["id"]
    assert DevNote.objects.count() == 3
    assert DevNote.objects.get(pk=first["id"]).updated_by == julian
    read = client.get(f"/api/sessions/{chat.pk}/dev-notes/").json()
    spots = {(note["version"], note["scene"]): note["text"] for note in read}
    assert spots == {
        (2, 2): "Clasp drawn wrong. Fixed in v3?",
        (1, 2): "Older video, same scene.",
        (2, None): "Testing real-photo branch.",
    }


def test_a_note_carries_absolute_links_to_its_page_the_chat_spot_and_the_scene() -> None:
    chat = Session.objects.create(name="Copper cuff", owner=shop_owner())
    job = ad(chat, 2)
    video = finished(job, 1)

    note = put(signed_in_client(staff()), chat, ad=2, version=1, scene=2, text="Hand blurs.")

    assert note["machine"] == "prototype"
    assert note["chat"] == {
        "id": str(chat.pk),
        "name": "Copper cuff",
        "owner_email": "owner@shop.test",
    }
    assert (note["ad"], note["version"], note["scene"]) == (2, 1, 2)
    # Scene 2 is cut in two places: it spans from the first start to the last end.
    assert (note["start"], note["end"]) == (3, 7)
    assert note["stamp"] is None
    links = note["links"]
    assert links["page"] == f"{BASE}/dev-notes/{note['id']}"
    assert links["chat"] == f"{BASE}/chats/{chat.pk}?ad=2&version=1&scene=2"
    assert links["video"] == f"{BASE}/media/{video.file}#t=3"
    assert links["clip"] == f"{BASE}/media/clip_2.mp4"
    assert links["picture"] == f"{BASE}/media/start_2.jpg"


def test_a_whole_ad_note_plays_from_the_start_and_its_chat_link_names_no_scene() -> None:
    chat = Session.objects.create(name="Cuff")
    finished(ad(chat), 1)

    note = put(signed_in_client(staff()), chat, ad=1, version=1, scene=None, text="Too slow.")

    assert (note["start"], note["end"]) == (0, 9)
    assert note["links"]["chat"] == f"{BASE}/chats/{chat.pk}?ad=1&version=1"
    assert note["links"]["video"].endswith("#t=0")
    # Its small picture and clip are the video's first scene's.
    assert note["links"]["clip"] == f"{BASE}/media/clip_1.mp4"
    assert note["links"]["picture"] == f"{BASE}/media/start_1.jpg"


def test_an_ad_with_no_finished_video_notes_a_scene_and_shows_its_newest_clip() -> None:
    chat = Session.objects.create(name="Cuff")
    job = ad(chat)
    scene = job.scenes.create(number=3)
    scene.produced.create(job=job, kind=ProducedItem.Kind.CLIP, version=1, file="old.mp4")
    scene.produced.create(job=job, kind=ProducedItem.Kind.CLIP, version=2, file="new.mp4")

    note = put(signed_in_client(staff()), chat, ad=1, version=None, scene=3, text="Wait for v2.")

    assert (note["version"], note["start"], note["end"]) == (None, None, None)
    assert note["links"]["video"] == ""
    assert note["links"]["clip"] == f"{BASE}/media/new.mp4"
    assert note["links"]["chat"] == f"{BASE}/chats/{chat.pk}?ad=1&scene=3"


def test_a_spot_that_does_not_exist_is_refused() -> None:
    chat = Session.objects.create(name="Cuff")
    finished(ad(chat), 1)
    client = signed_in_client(staff())
    url = f"/api/sessions/{chat.pk}/dev-notes/"

    no_ad = client.put(url, {"ad": 4, "version": None, "scene": None, "text": "x"}, format="json")
    no_version = client.put(url, {"ad": 1, "version": 7, "scene": 1, "text": "x"}, format="json")

    assert no_ad.status_code == no_version.status_code == 400
    assert not DevNote.objects.exists()


def test_a_blank_note_leaves_the_lists_but_keeps_its_link() -> None:
    chat = Session.objects.create(name="Cuff")
    finished(ad(chat), 1)
    client = signed_in_client(staff())
    note = put(client, chat, ad=1, version=1, scene=1, text="Gone soon")

    put(client, chat, ad=1, version=1, scene=1, text="  \n")

    assert client.get(f"/api/sessions/{chat.pk}/dev-notes/").json() == []
    assert client.get("/api/dev-notes/").json() == []
    assert client.get(f"/api/dev-notes/{note['id']}/").status_code == 200


def test_an_account_that_is_not_staff_is_refused_everywhere() -> None:
    owner = shop_owner()
    chat = Session.objects.create(name="Cuff", owner=owner)
    finished(ad(chat), 1)
    note = put(signed_in_client(staff()), chat, ad=1, version=1, scene=1, text="Mine")
    client = signed_in_client(owner)

    assert client.get(f"/api/sessions/{chat.pk}/dev-notes/").status_code == 403
    spot = {"ad": 1, "version": 1, "scene": 1, "text": "theirs"}
    assert client.put(f"/api/sessions/{chat.pk}/dev-notes/", spot, format="json").status_code == 403
    assert client.get("/api/dev-notes/").status_code == 403
    assert client.get(f"/api/dev-notes/{note['id']}/").status_code == 403
    assert DevNote.objects.get().text == "Mine"


def test_the_machine_key_reads_every_note_newest_first_and_one_by_its_id(
    settings: Settings,
) -> None:
    settings.ADFORGE_MACHINE_KEY = "the-right-key"
    client = signed_in_client(staff())
    first = Session.objects.create(name="Cuff")
    second = Session.objects.create(name="Mug")
    finished(ad(first), 1)
    finished(ad(second), 1)
    older = put(client, first, ad=1, version=1, scene=1, text="Older")
    newer = put(client, second, ad=1, version=1, scene=None, text="Newer\nsecond line")

    thread = APIClient(HTTP_AUTHORIZATION="Bearer the-right-key")
    listed = thread.get("/api/dev-notes/").json()
    one = thread.get(f"/api/dev-notes/{older['id']}/").json()

    assert [note["id"] for note in listed] == [newer["id"], older["id"]]
    assert one["text"] == "Older"
    assert one["links"]["page"] == f"{BASE}/dev-notes/{older['id']}"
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


def test_staff_delete_a_note_and_it_is_gone_everywhere() -> None:
    chat = Session.objects.create(name="Cuff")
    finished(ad(chat), 1)
    client = signed_in_client(staff())
    gone = put(client, chat, ad=1, version=1, scene=1, text="Done testing")
    kept = put(client, chat, ad=1, version=1, scene=None, text="Still testing")

    assert client.delete(f"/api/dev-notes/{gone['id']}/").status_code == 204

    assert [note["id"] for note in client.get("/api/dev-notes/").json()] == [kept["id"]]
    assert client.get(f"/api/dev-notes/{gone['id']}/").status_code == 404
    assert client.delete(f"/api/dev-notes/{gone['id']}/").status_code == 404


def test_a_shop_owner_cannot_delete_a_note() -> None:
    owner = shop_owner()
    chat = Session.objects.create(name="Cuff", owner=owner)
    finished(ad(chat), 1)
    note = put(signed_in_client(staff()), chat, ad=1, version=1, scene=1, text="Mine")

    assert signed_in_client(owner).delete(f"/api/dev-notes/{note['id']}/").status_code == 403
    assert DevNote.objects.filter(pk=note["id"]).exists()
