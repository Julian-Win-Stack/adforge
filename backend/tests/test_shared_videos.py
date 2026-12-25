"""Sharing a video by link (spec #1330): a shop owner shares a video the Producer made, and
anyone with the link, signed in or not, watches and downloads that one file."""

from urllib.parse import quote

import pytest
from django.contrib.auth.models import User
from django.http import FileResponse, HttpResponse
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from chat import messages
from chat.models import Attachment, Message, Session, SharedVideo

from .conftest import served, shop_owner, signed_in_client

pytestmark = pytest.mark.django_db

AD = b"the finished ad, byte for byte"
EARLIER = b"the ad's first version"


def new_chat(client: APIClient) -> str:
    made = client.post("/api/sessions/", {}, format="json")
    assert made.status_code == 201, made.json()
    chat: str = made.json()["id"]
    return chat


def delivered(chat: str, *files: tuple[Attachment.Kind, bytes], role: str = "agent") -> int:
    """A message in the chat carrying the files, as the Producer delivers an ad; its number."""
    message = messages.add(
        Session.objects.get(pk=chat),
        role=Message.Role(role),
        text="Here is your ad.",
        carrying=[
            messages.AttachedFile(kind, file_store.save("ad.mp4", data)) for kind, data in files
        ],
    )
    return message.seq


def share_address(chat: str, seq: int, position: int = 1) -> str:
    return f"/api/sessions/{chat}/messages/{seq}/attachments/{position}/share/"


def token_of(link: str) -> str:
    return link.rsplit("/watch/", 1)[1]


def opened(token: str) -> tuple[int, object]:
    """What a stranger's browser gets for the watch page's video: its status, and the
    `video` address when the link works."""
    page = APIClient().get(f"/api/shared/{token}/")
    return page.status_code, page.json().get("video") if page.status_code == 200 else None


def downloaded(address: str) -> bytes:
    got = APIClient().get(address)
    assert got.status_code == 200
    assert isinstance(got, FileResponse)
    assert got["Content-Type"] == "video/mp4"
    return b"".join(got.streaming_content)


def test_a_stranger_opens_a_shared_ad_and_gets_its_exact_file() -> None:
    owner = signed_in_client()
    chat = new_chat(owner)
    seq = delivered(chat, (Attachment.Kind.VIDEO, EARLIER), (Attachment.Kind.VIDEO, AD))

    made = owner.post(share_address(chat, seq, 2))
    assert made.status_code == 201
    link = made.json()["link"]
    assert link.startswith("http://testserver/watch/")
    token = token_of(link)
    assert len(token) >= 32
    # Sharing it again gives the same link.
    again = owner.post(share_address(chat, seq, 2))
    assert (again.status_code, again.json()) == (200, {"link": link})

    # No account, no sign-in: the page learns only where the video is and that, with no founding
    # offer, it may be downloaded (tests/test_shared_download.py).
    page = APIClient().get(f"/api/shared/{token}/")
    assert page.status_code == 200
    assert page.json() == {
        "video": f"/shared/{token}/video.mp4",
        "download": {"state": "open"},
    }
    assert downloaded(f"/shared/{token}/video.mp4") == AD
    assert APIClient().head(f"/shared/{token}/video.mp4").status_code == 200

    # The earlier version gets its own link, to its own file.
    earlier = owner.post(share_address(chat, seq, 1)).json()["link"]
    assert earlier != link
    assert downloaded(f"/shared/{token_of(earlier)}/video.mp4") == EARLIER


def test_links_use_the_public_app_address_whichever_address_the_owner_is_on(
    settings: Settings,
) -> None:
    settings.PUBLIC_APP_URL = "https://app.example.test/"
    settings.ALLOWED_HOSTS = ["testserver", "app.example.test", "old-name.example.test"]
    owner = signed_in_client()
    chat = new_chat(owner)
    seq = delivered(chat, (Attachment.Kind.VIDEO, AD))

    # The owner is still on the old address.
    link = owner.post(share_address(chat, seq), HTTP_HOST="old-name.example.test").json()["link"]

    assert link == f"https://app.example.test/watch/{token_of(link)}"
    # A link handed out on the old address keeps working there.
    old = APIClient().get(f"/shared/{token_of(link)}/video.mp4", HTTP_HOST="old-name.example.test")
    assert old.status_code == 200


def test_behind_caddy_django_names_the_file_for_caddy_to_send(settings: Settings) -> None:
    settings.SHARED_FILES_SENT_BY_CADDY = True
    owner = signed_in_client()
    chat = new_chat(owner)
    seq = delivered(chat, (Attachment.Kind.VIDEO, AD))
    token = token_of(owner.post(share_address(chat, seq)).json()["link"])

    got = APIClient().get(f"/shared/{token}/video.mp4")

    assert got.status_code == 200
    assert isinstance(got, HttpResponse)
    assert got.content == b""
    named = got["X-Shared-File"]
    assert named == f"/media/{quote(Attachment.objects.get().file)}"
    # The address Caddy rewrites to is the very file the owner's own Download gives.
    assert served(named, settings) == AD


def test_stopping_a_link_ends_it_and_sharing_again_makes_a_new_one() -> None:
    owner = signed_in_client()
    chat = new_chat(owner)
    seq = delivered(chat, (Attachment.Kind.VIDEO, AD))
    old = token_of(owner.post(share_address(chat, seq)).json()["link"])

    assert owner.delete(share_address(chat, seq)).status_code == 204

    assert opened(old) == (404, None)
    assert APIClient().get(f"/shared/{old}/video.mp4").status_code == 404
    # Stopping again changes nothing.
    assert owner.delete(share_address(chat, seq)).status_code == 204

    made = owner.post(share_address(chat, seq))
    assert made.status_code == 201
    new = token_of(made.json()["link"])
    assert new != old
    assert opened(old) == (404, None)
    assert opened(new) == (200, f"/shared/{new}/video.mp4")


def test_sharing_a_video_the_app_made_a_link_for_makes_that_link_the_shops() -> None:
    client = signed_in_client()
    owner = shop_owner()
    session = Session.objects.create(owner=owner)
    message = Message.objects.create(session=session, seq=1, role=Message.Role.AGENT)
    video = Attachment.objects.create(
        message=message, position=1, kind=Attachment.Kind.VIDEO, file="ad.mp4"
    )
    made_by_app = SharedVideo.objects.create(attachment=video)

    answer = client.post(share_address(str(session.pk), 1))

    assert token_of(answer.json()["link"]) == made_by_app.token
    assert SharedVideo.objects.get().made_by == owner


def test_only_someone_who_can_see_the_chat_shares_its_video() -> None:
    owner = signed_in_client()
    chat = new_chat(owner)
    seq = delivered(chat, (Attachment.Kind.VIDEO, AD))
    stranger = signed_in_client(User.objects.create_user(username="other@shop.test"))
    staff = signed_in_client(User.objects.create_user(username="julian@app.test", is_staff=True))

    assert stranger.post(share_address(chat, seq)).status_code == 404
    assert APIClient().post(share_address(chat, seq)).status_code == 401
    shared = owner.post(share_address(chat, seq)).json()["link"]
    assert stranger.delete(share_address(chat, seq)).status_code == 404
    assert opened(token_of(shared))[0] == 200

    # Staff see every chat, so they share an owner's video too, and get the same link.
    assert staff.post(share_address(chat, seq)).json() == {"link": shared}


def test_only_a_video_the_producer_made_is_shared() -> None:
    owner = signed_in_client()
    chat = new_chat(owner)
    seq = delivered(chat, (Attachment.Kind.PICTURE, b"a picture"), (Attachment.Kind.VIDEO, AD))
    sent_by_owner = delivered(chat, (Attachment.Kind.VIDEO, b"the owner's video"), role="user")

    assert owner.post(share_address(chat, seq, 1)).status_code == 404
    assert owner.post(share_address(chat, seq, 3)).status_code == 404
    assert owner.post(share_address(chat, 999, 1)).status_code == 404
    assert owner.post(share_address(chat, sent_by_owner, 1)).status_code == 404
    assert owner.post(share_address(chat, seq, 2)).status_code == 201


def test_hiding_the_chat_ends_its_links_and_unknown_links_open_nothing() -> None:
    owner = signed_in_client()
    chat = new_chat(owner)
    seq = delivered(chat, (Attachment.Kind.VIDEO, AD))
    token = token_of(owner.post(share_address(chat, seq)).json()["link"])

    assert owner.delete(f"/api/sessions/{chat}/").status_code == 204

    assert opened(token) == (404, None)
    assert APIClient().get(f"/shared/{token}/video.mp4").status_code == 404
    assert owner.post(share_address(chat, seq)).status_code == 404
    assert opened("not-a-real-link") == (404, None)
    assert APIClient().get("/shared/not-a-real-link/video.mp4").status_code == 404
