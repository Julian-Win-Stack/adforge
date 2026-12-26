"""Julian's video beside his note in the founding offer's box (ticket #2116): putting it in, its
public address, and who watched it."""

import json
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks, Settings
from rest_framework.test import APIClient

from accounts import founder_video, founding_offer, pay_link
from accounts.models import Card, CardPage, FounderVideo, OfferSettings
from activity import founder_video as watched
from activity import timeline
from activity.models import Row, StaffViewer
from adforge import file_store, monitoring

from .conftest import shop_owner, signed_in_client

pytestmark = pytest.mark.django_db

PAGE = "page-one"
VIEWER = "4b0c6f0e-7d1a-4f0e-9a51-2f7c3e1d9a10"


@pytest.fixture(autouse=True)
def media(settings: Settings, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = tmp_path
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(days=90)).isoformat()
    settings.STRIPE_SECRET_KEY = "sk_test_fake"


def keep(name: str = "one", seconds: float = 30.0) -> FounderVideo:
    """A saved video whose copy is made."""
    return FounderVideo.objects.create(
        token=name,
        file=file_store.save(f"founder-video/{name}.mp4", b"0123456789"),
        still=file_store.save(f"founder-video/{name}.jpg", b"still"),
        seconds=seconds,
        ready_at=timezone.now(),
    )


def box() -> dict[str, Any]:
    found = founding_offer._offer([])
    assert found is not None
    return found


def fake_encode(monkeypatch: pytest.MonkeyPatch) -> None:
    def encode(sent: Path, copy: Path, still: Path) -> float:
        copy.write_bytes(b"copy of " + sent.read_bytes())
        still.write_bytes(b"still")
        return 34.2

    monkeypatch.setattr(founder_video, "_encode", encode)


def staff() -> APIClient:
    return signed_in_client(
        User.objects.create_user(username="julian@adforge.test", email="j@a.test", is_staff=True)
    )


# --- The box and the address ------------------------------------------------------------------


def test_the_box_carries_the_video_only_with_a_note_and_a_saved_file() -> None:
    assert box()["video"] is None
    video = keep()

    assert box()["video"] == {
        "id": video.pk,
        "url": "/shared/note/one/video.mp4",
        "still": "/shared/note/one/still.jpg",
        "seconds": 30.0,
    }

    founding_offer.save({"before_founder_note": ""}, None)
    assert box()["video"] is None
    founding_offer.save({"before_founder_note": "Hi."}, None)
    OfferSettings.objects.update(launched_at=timezone.now())
    assert box()["kind"] == "pay" and box()["video"]["id"] == video.pk


def test_anyone_can_load_the_file_with_a_byte_range() -> None:
    keep()

    whole = APIClient().get("/shared/note/one/video.mp4")
    part = APIClient().get("/shared/note/one/video.mp4", headers={"Range": "bytes=2-4"})
    rest = APIClient().get("/shared/note/one/video.mp4", headers={"Range": "bytes=7-"})
    still = APIClient().get("/shared/note/one/still.jpg")

    assert b"".join(whole.streaming_content) == b"0123456789"  # type: ignore[attr-defined]
    assert whole["Accept-Ranges"] == "bytes"
    assert (part.status_code, part.content, part["Content-Range"]) == (206, b"234", "bytes 2-4/10")
    assert rest.content == b"789"
    assert still["Content-Type"] == "image/jpeg"
    assert APIClient().get("/shared/note/one/other.txt").status_code == 404


def test_on_the_cloud_machine_caddy_is_named_the_file(settings: Settings) -> None:
    settings.SHARED_FILES_SENT_BY_CADDY = True
    video = keep()

    answer = APIClient().get("/shared/note/one/video.mp4")

    assert answer["X-Shared-File"] == file_store.url(video.file)


def test_a_replaced_video_has_a_new_address_and_the_old_ones_files_go(
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    fake_encode(monkeypatch)
    client, old = staff(), keep()
    old_file = old.file
    sent = SimpleUploadedFile("me.mov", b"phone", content_type="video/quicktime")

    with django_capture_on_commit_callbacks():
        said = client.post("/api/auth/offer/video/", {"video": sent}).json()
    # Shops keep the old one while the new one's copy is made.
    assert said["making"] is True and said["saved"]["id"] == old.pk
    new = FounderVideo.objects.get(ready_at=None)
    with django_capture_on_commit_callbacks(execute=True):
        founder_video.make(new.pk)

    said = client.get("/api/auth/offer/video/").json()
    assert (said["making"], said["problem"], said["saved"]["id"]) == (False, "", new.pk)
    assert said["saved"]["seconds"] == 34.2
    assert APIClient().get(said["saved"]["url"]).status_code == 200
    assert APIClient().get("/shared/note/one/video.mp4").status_code == 404
    assert not file_store.exists(old_file)
    assert len(list(file_store.path_of("founder-video").iterdir())) == 2


def test_a_removed_video_leaves_the_note_alone(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    client = staff()
    keep()

    with django_capture_on_commit_callbacks(execute=True):
        said = client.delete("/api/auth/offer/video/").json()

    assert said == {"saved": None, "making": False, "problem": "", "watched": []}
    assert box()["video"] is None and box()["founder_note"]
    assert APIClient().get("/shared/note/one/video.mp4").status_code == 404


def test_a_video_whose_copy_fails_leaves_the_saved_one_and_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reported: list[str] = []
    monkeypatch.setattr(monitoring, "failed", lambda kind, text, **tags: reported.append(kind))
    old = keep()
    new = FounderVideo.objects.create(upload=file_store.save("founder-video/x.mov", b"not a video"))

    founder_video.make(new.pk)

    said = founder_video.state()
    assert said["saved"]["id"] == old.pk
    assert said["problem"] == "This file couldn't be read as a video. Choose another one."
    assert reported == ["founder_video_not_made"]


def test_a_copy_finished_after_its_video_was_removed_is_never_shown(
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    fake_encode(monkeypatch)
    encode = founder_video._encode

    def removed_meanwhile(sent: Path, copy: Path, still: Path) -> float:
        seconds = encode(sent, copy, still)
        founder_video.take_out()
        return seconds

    monkeypatch.setattr(founder_video, "_encode", removed_meanwhile)
    video = FounderVideo.objects.create(upload=file_store.save("founder-video/x.mov", b"phone"))

    with django_capture_on_commit_callbacks(execute=True):
        founder_video.make(video.pk)

    assert founder_video.saved() is None
    assert list(file_store.path_of("founder-video").iterdir()) == []


def test_a_copy_started_after_the_page_called_it_failed_is_not_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_encode(monkeypatch)
    video = FounderVideo.objects.create(upload=file_store.save("founder-video/x.mov", b"phone"))
    FounderVideo.objects.update(uploaded_at=timezone.now() - timedelta(hours=2))

    founder_video.make(video.pk)

    assert founder_video.saved() is None
    assert founder_video.state()["problem"]


def test_only_staff_put_a_video_in_and_only_a_phone_video() -> None:
    sent = SimpleUploadedFile("me.txt", b"words", content_type="text/plain")

    assert signed_in_client().post("/api/auth/offer/video/", {"video": sent}).status_code == 403
    sent.seek(0)
    refused = staff().post("/api/auth/offer/video/", {"video": sent})
    assert (refused.status_code, refused.json()) == (
        400,
        {"video": ["Choose an MP4 or MOV video."]},
    )


@pytest.mark.real_ffmpeg
def test_the_copy_plays_on_every_phone_at_the_uploads_size_in_ordinary_colours(
    tmp_path: Path,
) -> None:
    sent, copy, still = tmp_path / "sent.mov", tmp_path / "copy.mp4", tmp_path / "still.jpg"
    hdr = ["-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-colorspace", "bt2020nc"]
    subprocess.run(
        [django_settings.FFMPEG, "-loglevel", "error"]
        + ["-f", "lavfi", "-i", "testsrc2=s=608x1080:r=60:d=1"]
        + ["-f", "lavfi", "-i", "sine=d=1", "-vf", "format=yuv420p10le,setparams=range=tv"]
        + ["-c:v", "libx265", "-x265-params", "log-level=error", "-preset", "ultrafast", *hdr]
        + ["-af", "volume=-30dB", "-c:a", "aac", "-metadata", "location=+37.7-122.4/", str(sent)],
        check=True,
    )
    assert founder_video._transfer(sent) == "arib-std-b67"

    assert founder_video._encode(sent, copy, still) == pytest.approx(1.0, abs=0.15)

    probed = subprocess.run(
        [django_settings.FFPROBE, "-v", "error", "-show_streams", "-show_format"]
        + ["-of", "json", str(copy)],
        capture_output=True,
        check=True,
    )
    found = json.loads(probed.stdout)
    picture, sound = found["streams"]
    assert (picture["codec_name"], picture["pix_fmt"]) == ("h264", "yuv420p")
    assert (picture["width"], picture["height"]) == (608, 1080)
    assert picture["color_transfer"] == picture["color_primaries"] == "bt709"
    assert picture["level"] <= 40 and picture["avg_frame_rate"] == "30/1"
    assert sound["codec_name"] == "aac"
    assert "location" not in found["format"].get("tags", {})
    assert still.read_bytes()[:2] == b"\xff\xd8"


# --- Who watched ------------------------------------------------------------------------------


def look(play: str, video: FounderVideo, where: str = "meter", **did: Any) -> dict[str, Any]:
    nothing = {"silent": 0, "sound": False, "furthest": 0, "ended": False, "length": video.seconds}
    return {
        "kind": "offer_seen",
        "play": play,
        "where": where,
        "founder_video": video.pk,
        "ago_ms": 0,
    } | (nothing | did)


def report(client: APIClient, *rows: dict[str, Any], to: str = "/api/seen/", **more: Any) -> None:
    said = {"page": PAGE, "visible": True, "session": None, "rows": list(rows), **more}
    assert client.post(to, said, format="json").status_code == 204


def numbers(video: FounderVideo) -> dict[str, list[int]]:
    """The table's rows that count anybody."""
    rows = {str(row.pop("place")): list(row.values()) for row in watched.table(video)}
    return {place: found for place, found in rows.items() if any(found)}


def test_a_look_reported_again_is_one_row_that_never_goes_back() -> None:
    video, client = keep(), signed_in_client(shop_owner())

    report(client, look("a", video, silent=12.4))
    report(client, look("a", video, silent=12.4, sound=True, furthest=22))
    report(client, look("a", video, silent=3, furthest=4))

    row = Row.objects.get()
    kept = ("silent", "sound", "furthest", "ended", "where")
    assert [row.details[name] for name in kept] == [12.4, True, 22, False, "meter"]
    assert timeline.row_words(row) == (
        "Saw the founding offer in the usage meter · Julian's video played with no sound for 12 s"
        " · Played Julian's video with sound, to 0:22 of 0:30"
    )
    report(client, look("a", video, ended=True, furthest=30))
    assert timeline.row_words(Row.objects.get()).endswith(" · Watched Julian's video to the end")


def test_a_box_with_no_video_is_still_seen() -> None:
    client = signed_in_client(shop_owner())

    report(client, {"kind": "offer_seen", "play": "a", "where": "stop", "ago_ms": 0})

    assert timeline.row_words(Row.objects.get()) == "Saw the founding offer in the out-of-ads stop"


def test_a_person_counts_once_per_place_at_their_furthest() -> None:
    video, shop, other = keep(), shop_owner(), User.objects.create_user("other@shop.test")
    client = signed_in_client(shop)
    report(client, look("a", video, silent=2), look("b", video, silent=8, sound=True, furthest=15))
    report(client, look("c", video, "download", sound=True, furthest=30, ended=True))
    report(signed_in_client(other), look("d", video, silent=3))
    Card.objects.create(
        user=shop,
        stripe_customer_id="cus",
        terms_version=founding_offer.current_terms(),
        price=20,
        ads_a_month=30,
    )

    # Saw the box, played 3 s with no sound, tapped for sound, heard half, heard all, saved a card.
    assert numbers(video) == {
        "See pricing": [2, 2, 1, 1, 0, 1],
        "Download press": [1, 0, 1, 1, 1, 1],
        "Total": [2, 2, 1, 1, 1, 1],
    }


def test_the_pay_link_counts_browsers_with_the_card_each_saved_and_leaves_staff_out() -> None:
    video = keep()
    to = "/api/pay/seen/"
    report(APIClient(), look("a", video, silent=9), to=to, viewer=VIEWER)
    report(APIClient(), look("b", video, silent=9), to=to, viewer="somebody-else")
    report(APIClient(), look("c", video, silent=9), to=to, viewer="julians-phone")
    StaffViewer.objects.create(viewer="julians-phone")
    opened = CardPage.objects.create(
        stripe_id="cs_1",
        viewer=VIEWER,
        email="a@shop.test",
        stripe_customer_id="cus",
        terms_version=founding_offer.current_terms(),
        price=20,
        ads_a_month=30,
    )
    Card.objects.create(
        page=opened,
        email="a@shop.test",
        stripe_customer_id="cus",
        terms_version=opened.terms_version,
        price=20,
        ads_a_month=30,
    )

    assert numbers(video) == {"Pay link": [2, 2, 0, 0, 0, 1], "Total": [2, 2, 0, 0, 0, 1]}
    # A shop signed in there is its account.
    shop = shop_owner()
    signed_in = APIClient()
    signed_in.force_login(shop)
    report(signed_in, look("d", video), to=to, viewer=VIEWER)
    assert Row.objects.get(play="d").user == shop


def test_the_pay_link_keeps_only_a_few_real_looks_a_call() -> None:
    video, to = keep(), "/api/pay/seen/"
    made_up = look("a", video) | {"founder_video": video.pk + 99}

    report(APIClient(), made_up, look("", video), to=to, viewer=VIEWER)
    assert not Row.objects.exists()

    report(APIClient(), *(look(f"p{n}", video) for n in range(50)), to=to, viewer=VIEWER)
    assert Row.objects.count() == 5


def test_the_card_page_a_pay_link_opens_keeps_the_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: dict[str, Any] = {}

    def open_for(email: str, site: str, **more: Any) -> None:
        given.update(more)

    monkeypatch.setattr(pay_link, "open_for", open_for)
    sent = {"email": "new@shop.test", "viewer": VIEWER}
    assert APIClient().post("/api/auth/pay-link/", sent, format="json").status_code == 200

    assert given["viewer"] == VIEWER


def test_a_replaced_video_starts_the_table_again() -> None:
    old = keep()
    report(signed_in_client(shop_owner()), look("a", old, silent=9))
    new = keep("two")

    assert numbers(new) == {}
    assert numbers(old)["Total"][0] == 1
