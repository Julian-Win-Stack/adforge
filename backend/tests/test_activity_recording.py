"""Recording what a shop owner does (spec #1766, ticket #1767): what the page reports to
POST /api/seen/, what a shared link's page reports, and what the server records itself."""

import threading
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts.api import account_body
from accounts.auth import machine_user
from accounts.models import Invite, SignUpLink
from activity import recording, watch_mail
from activity.models import Row, StaffAddress, StaffViewer, Visit
from adforge import monitoring
from chat import messages
from chat.models import Attachment, Message, Session, SharedVideo
from jobs.models import Job, ProducedItem, Product
from outreach.models import ShopLink

from .conftest import shop_owner, signed_in_client

pytestmark = pytest.mark.django_db

PAGE = "page-one"


@pytest.fixture(autouse=True)
def failures(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """What recording reported to Sentry. A test that expects no failure gets none."""
    reported: list[str] = []
    monkeypatch.setattr(monitoring, "failed", lambda kind, text, **tags: reported.append(text))
    yield reported
    assert reported == []


def ping(client: APIClient, **given: Any) -> int:
    report = {"page": PAGE, "visible": True, "width": 390, "session": None, "rows": [], **given}
    answer = client.post("/api/seen/", report, format="json")
    return answer.status_code


def test_a_call_starts_a_visit_a_later_one_extends_it_and_hidden_ends_it() -> None:
    owner = signed_in_client()

    assert ping(owner) == 204
    visit = Visit.objects.get()
    assert (visit.user, visit.page, visit.ended_at) == (shop_owner(), PAGE, None)
    assert visit.started_at == visit.last_seen_at

    ping(owner)
    extended = Visit.objects.get()
    assert extended.started_at == visit.started_at
    assert extended.last_seen_at > visit.last_seen_at

    ping(owner, visible=False)
    ended = Visit.objects.get()
    assert ended.ended_at is not None and ended.ended_at >= extended.last_seen_at

    ping(owner)
    assert Visit.objects.count() == 2


def test_a_visit_keeps_the_browsers_viewer_id() -> None:
    owner = signed_in_client()

    ping(owner, viewer=["not", "an", "id"])
    assert Visit.objects.get().viewer == ""

    ping(owner, viewer="viewer-1")
    ping(owner)  # A page from before the id was sent never blanks it.
    assert Visit.objects.get().viewer == "viewer-1"


def test_a_ping_hours_after_the_last_one_starts_a_new_visit() -> None:
    # The hide call was lost (phone locked, laptop slept): the open visit went stale.
    owner = signed_in_client()
    ping(owner)
    hours_ago = timezone.now() - timedelta(hours=3)
    Visit.objects.update(started_at=hours_ago, last_seen_at=hours_ago)

    ping(owner)

    old, new = Visit.objects.order_by("started_at")
    assert (old.started_at, old.last_seen_at, old.ended_at) == (hours_ago, hours_ago, hours_ago)
    assert new.ended_at is None and new.started_at > hours_ago + timedelta(hours=2)


def stored(**given: Any) -> Row:
    """The one row a shop owner's call with the given rows stored."""
    ping(signed_in_client(), **given)
    return Row.objects.get()


def test_ago_ms_sets_the_rows_time_from_the_servers_clock() -> None:
    before = timezone.now()

    row = stored(rows=[{"kind": "chat_shown", "ago_ms": 5200}])

    assert (
        before - timedelta(milliseconds=5200)
        <= row.at
        <= timezone.now() - timedelta(milliseconds=5200)
    )


def played(furthest: float, *, ended: bool = False) -> dict[str, Any]:
    return {
        "kind": "play",
        "ago_ms": 0,
        "play": "play-1",
        "video": "/media/ad.mp4",
        "furthest": furthest,
        "length": 19.0,
        "ended": ended,
    }


def test_a_play_reported_again_keeps_one_row_with_the_furthest_second() -> None:
    owner = signed_in_client()

    ping(owner, rows=[played(0)])
    ping(owner, rows=[played(12.4, ended=True)])
    ping(owner, rows=[played(5.0)])

    row = Row.objects.get()
    assert row.kind == Row.Kind.PLAY
    assert (row.details["furthest"], row.details["ended"]) == (12.4, True)


def test_a_play_stored_by_another_call_meanwhile_never_goes_backwards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A keepalive hide call carrying the play's end lands while a slower ping that carries
    # an earlier second of the same play is still being stored.
    owner = signed_in_client()
    ping(owner, rows=[played(0)])
    looking_up = recording._OwnVideos.look_up

    def meanwhile(videos: recording._OwnVideos, rows: list[Row]) -> None:
        Row.objects.filter(play="play-1").update(
            details={"furthest": 19.0, "ended": True, "length": 19.0, "what": "video"}
        )
        looking_up(videos, rows)

    monkeypatch.setattr(recording._OwnVideos, "look_up", meanwhile)

    ping(owner, rows=[played(5.0)])

    row = Row.objects.get()
    assert (row.details["furthest"], row.details["ended"]) == (19.0, True)


def test_another_accounts_play_id_is_left_alone() -> None:
    ping(signed_in_client(), rows=[played(12.4, ended=True)])
    other = User.objects.create(username="other@shop.test")

    ping(signed_in_client(other), rows=[played(1.0)])

    row = Row.objects.get()
    assert (row.user, row.details["furthest"], row.details["ended"]) == (shop_owner(), 12.4, True)


def test_a_click_carrying_a_download_is_stored_as_a_download() -> None:
    click = {"kind": "click", "ago_ms": 0, "name": "Download", "role": "link"}

    row = stored(rows=[{**click, "area": "Your ads panel", "download": "/media/ad.mp4"}])

    assert row.kind == Row.Kind.DOWNLOAD
    assert row.details["video"] == "/media/ad.mp4"


def finished_ad(number: int, file: str) -> Session:
    """A chat of the shop owner's whose ad `number` finished as `file`."""
    chat = Session.objects.create(owner=shop_owner())
    job = Job.objects.create(
        session=chat, number=number, product=Product.objects.create(product_url="https://s.test/p")
    )
    ProducedItem.objects.create(job=job, kind=ProducedItem.Kind.FINISHED_AD, file=file)
    return chat


def test_a_videos_address_resolves_to_finished_ad_n_of_its_chat() -> None:
    finished_ad(1, "ads/first.mp4")
    second = finished_ad(2, "ads/second ad.mp4")

    row = stored(rows=[{**played(3.0), "video": "/media/ads/second%20ad.mp4", "session": None}])

    assert row.session == second
    assert (row.details["what"], row.details["ad"]) == ("finished_ad", 2)


def test_a_preview_copy_played_is_its_finished_ad_played() -> None:
    chat = finished_ad(1, "ads/first.mp4")
    ProducedItem.objects.update(preview_file="previews/marked.mp4")

    row = stored(rows=[{**played(3.0), "video": "/media/previews/marked.mp4", "session": None}])

    assert row.session == chat
    assert (row.details["what"], row.details["ad"]) == ("finished_ad", 1)


def test_a_video_the_owner_sent_is_their_own_video_in_its_chat() -> None:
    chat = Session.objects.create(owner=shop_owner())
    messages.add(
        chat,
        role=Message.Role.USER,
        text="Use this one",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, "uploads/mine.mp4")],
    )

    row = stored(rows=[{**played(3.0), "video": "/media/uploads/mine.mp4", "session": None}])

    assert row.session == chat
    assert row.details["what"] == "own_video"


def test_staff_and_the_machine_account_store_nothing() -> None:
    staff = User.objects.create(username="staff@adforge.test", is_staff=True)
    for client in (signed_in_client(staff), signed_in_client(machine_user())):
        assert ping(client, rows=[{"kind": "chat_shown", "ago_ms": 0}]) == 204

    assert (Visit.objects.count(), Row.objects.count()) == (0, 0)


def test_with_recording_off_nothing_is_stored(settings: Settings) -> None:
    settings.ACTIVITY_RECORDING = False

    assert ping(signed_in_client(), rows=[{"kind": "chat_shown", "ago_ms": 0}]) == 204

    assert (Visit.objects.count(), Row.objects.count()) == (0, 0)


def test_over_long_strings_are_cut() -> None:
    failed = {"kind": "failed_call", "ago_ms": 0, "method": "POST", "status": 409}

    click = {"kind": "click", "ago_ms": 0, "name": "n" * 500, "area": "Chat"}
    ping(signed_in_client(), rows=[{**failed, "path": "/api/x/?page=2", "said": "s" * 500}, click])
    failed_row, click_row = Row.objects.get(kind="failed_call"), Row.objects.get(kind="click")

    assert failed_row.details["said"] == "s" * 200
    assert failed_row.details["path"] == "/api/x/"
    assert click_row.details["name"] == "n" * 80


def test_a_refusals_code_a_failed_video_and_the_out_of_ads_box_are_kept() -> None:
    failed = {"kind": "failed_call", "ago_ms": 0, "method": "POST", "status": 403}
    video = {"kind": "video_failed", "ago_ms": 0, "video": "/media/ads/ad1.mp4", "error": 4}

    ping(
        signed_in_client(),
        rows=[{**failed, "code": "ad_limit"}, video, {"kind": "out_of_ads_shown", "ago_ms": 0}],
    )

    assert Row.objects.get(kind="failed_call").details["code"] == "ad_limit"
    assert Row.objects.get(kind="video_failed").details["error"] == 4
    assert Row.objects.filter(kind="out_of_ads_shown").count() == 1


def test_unknown_kinds_and_kinds_only_the_server_records_are_skipped() -> None:
    rows = [{"kind": "hovered", "ago_ms": 0}, {"kind": "signed_in", "ago_ms": 0}]

    ping(signed_in_client(), rows=[*rows, {"kind": "chat_shown", "ago_ms": 0}])

    assert list(Row.objects.values_list("kind", flat=True)) == ["chat_shown"]


def test_a_row_naming_someone_elses_chat_keeps_no_chat() -> None:
    other = Session.objects.create(owner=User.objects.create(username="other@shop.test"))
    own = Session.objects.create(owner=shop_owner())

    ping(
        signed_in_client(),
        rows=[
            {"kind": "chat_shown", "ago_ms": 1, "session": str(other.pk)},
            {"kind": "chat_shown", "ago_ms": 0, "session": str(own.pk)},
        ],
    )

    assert list(Row.objects.order_by("at").values_list("session", flat=True)) == [None, own.pk]


def test_a_failing_write_still_answers_204_and_is_reported(
    monkeypatch: pytest.MonkeyPatch, failures: list[str]
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the database is gone")

    monkeypatch.setattr(recording, "_open_visit", broken)

    assert ping(signed_in_client(), rows=[{"kind": "chat_shown", "ago_ms": 0}]) == 204

    assert len(failures) == 1 and "the database is gone" in failures[0]
    assert Visit.objects.count() == 0
    failures.clear()


def test_a_call_makes_at_most_three_queries_and_one_insert() -> None:
    finished_ad(1, "ads/first.mp4")
    chat = finished_ad(2, "ads/second.mp4")
    owner = signed_in_client()
    ping(owner, rows=[{**played(1.0), "play": "earlier"}])
    rows = [
        {"kind": "chat_shown", "ago_ms": 9, "session": str(chat.pk)},
        {"kind": "click", "ago_ms": 8, "name": "Download", "download": "/media/ads/first.mp4"},
        {**played(2.0), "play": "earlier"},
        {**played(0.0), "play": "new", "video": "/media/ads/second.mp4"},
    ]

    with CaptureQueriesContext(connection) as queries:
        ping(owner, page="another-page", rows=rows)

    asked = [query["sql"] for query in queries if not query["sql"].startswith("SAVEPOINT")]
    asked = [sql for sql in asked if not sql.startswith("RELEASE SAVEPOINT")]
    inserts = [sql for sql in asked if sql.startswith('INSERT INTO "activity_row"')]
    assert len(inserts) == 1
    assert len(asked) - len(inserts) <= 3
    assert Row.objects.count() == 4


IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Version/18.0 Mobile Safari/604.1"


def test_signing_in_and_out_makes_rows() -> None:
    User.objects.create_user("owner@shop.test", "owner@shop.test", "a long password 1")
    browser = APIClient(HTTP_USER_AGENT=IPHONE)

    signed = browser.post(
        "/api/auth/sign-in/",
        {"email": "owner@shop.test", "password": "a long password 1"},
        format="json",
    )
    assert signed.status_code == 200
    browser.post("/api/auth/sign-out/")

    rows = list(Row.objects.order_by("at"))
    assert [(row.kind, row.user) for row in rows] == [
        ("signed_in", shop_owner()),
        ("signed_out", shop_owner()),
    ]
    assert rows[0].details == {"device": "phone", "browser": "Safari"}


def shared_video() -> SharedVideo:
    chat = Session.objects.create(owner=shop_owner())
    message = messages.add(
        chat,
        role=Message.Role.AGENT,
        text="Here is your ad.",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, "ads/shared.mp4")],
    )
    return SharedVideo.objects.create(attachment=message.attachments.get(), made_by=shop_owner())


def test_opening_a_shared_link_makes_a_row_and_a_stopped_link_does_not() -> None:
    link = shared_video()
    stopped = shared_video()
    stopped.stopped_at = timezone.now()
    stopped.save()

    APIClient(HTTP_USER_AGENT=IPHONE).get(f"/api/shared/{link.token}/")
    APIClient().get(f"/api/shared/{stopped.token}/")

    row = Row.objects.get()
    assert (row.kind, row.user, row.shared_video, row.session) == (
        "shared_opened",
        None,
        link,
        link.attachment.message.session,
    )
    assert row.details == {"device": "phone", "browser": "Safari"}


def test_a_staff_browser_opening_a_shared_link_stores_nothing() -> None:
    link = shared_video()
    browser = APIClient()
    browser.force_login(User.objects.create(username="staff@adforge.test", is_staff=True))

    browser.get(f"/api/shared/{link.token}/")
    browser.post(f"/api/shared/{link.token}/seen/", {"rows": [played(4.0)]}, format="json")

    assert Row.objects.count() == 0


def test_opening_a_sign_up_link_makes_a_row() -> None:
    link = SignUpLink.objects.create()
    invite = Invite.objects.create(email="new@shop.test")

    APIClient(HTTP_USER_AGENT=IPHONE).get(f"/api/auth/invites/{link.token}/")
    APIClient().get(f"/api/auth/invites/{invite.token}/")

    rows = list(Row.objects.order_by("at"))
    assert [(row.kind, row.user, row.sign_up_link, row.invite) for row in rows] == [
        ("link_opened", None, link, None),
        ("link_opened", None, None, invite),
    ]
    assert rows[0].details == {"device": "phone", "browser": "Safari"}


def test_a_shared_videos_page_reports_only_its_own_kinds() -> None:
    link = shared_video()
    download = {"kind": "click", "ago_ms": 0, "name": "Download", "download": "/shared/x.mp4"}
    rows = [
        played(4.0),
        download,
        {"kind": "click", "ago_ms": 0, "name": "Play"},
        {"kind": "chat_shown", "ago_ms": 0},
    ]

    answer = APIClient().post(
        f"/api/shared/{link.token}/seen/", {"page": PAGE, "rows": rows}, format="json"
    )

    assert answer.status_code == 204
    kept = Row.objects.order_by("kind")
    assert [(row.kind, row.user, row.shared_video) for row in kept] == [
        ("shared_click", None, link),
        ("shared_download", None, link),
        ("shared_play", None, link),
    ]
    assert Visit.objects.count() == 0


def test_a_stopped_shared_link_takes_no_reports() -> None:
    link = shared_video()
    link.stopped_at = timezone.now()
    link.save()

    answer = APIClient().post(
        f"/api/shared/{link.token}/seen/", {"rows": [played(4.0)]}, format="json"
    )

    assert answer.status_code == 404
    assert APIClient().post("/api/shared/nothing/seen/", {}, format="json").status_code == 404
    assert Row.objects.count() == 0


def test_the_page_is_told_to_record_a_shop_but_not_staff_nor_when_off(
    settings: Settings,
) -> None:
    staff = User.objects.create(username="staff@adforge.test", is_staff=True)

    def told(client: APIClient) -> object:
        return client.get("/api/auth/me/").json()["records_activity"]

    assert told(signed_in_client()) is True
    assert told(signed_in_client(staff)) is False
    settings.ACTIVITY_RECORDING = False
    assert told(signed_in_client()) is False


def test_me_says_to_record_the_screen_of_a_shop_only(settings: Settings) -> None:
    shop = User.objects.create(username="shop@adforge.test", email="shop@adforge.test")
    staff = User.objects.create(username="staff@adforge.test", is_staff=True)

    assert account_body(shop)["records_screen"] is True
    assert account_body(staff)["records_screen"] is False
    settings.SCREEN_RECORDINGS = False
    assert account_body(shop)["records_screen"] is False


# --- People and plays that never started on shared links (spec #1971, ticket #1972) -------

VIEWER = "4b0c6f0e-7d1a-4f0e-9a51-2f7c3e1d9a10"


def test_one_browser_keeps_its_viewer_id_on_every_shared_link_and_another_its_own() -> None:
    first, second = shared_video(), shared_video()
    APIClient().get(f"/api/shared/{first.token}/", {"viewer": VIEWER})
    APIClient().get(f"/api/shared/{second.token}/", {"viewer": VIEWER})
    APIClient().get(f"/api/shared/{first.token}/", {"viewer": "lx3k2-9f8a7b"})

    assert [(row.shared_video, row.viewer) for row in Row.objects.order_by("pk")] == [
        (first, VIEWER),
        (second, VIEWER),
        (first, "lx3k2-9f8a7b"),
    ]


def test_a_bad_or_missing_viewer_id_is_kept_blank_and_the_row_still_recorded() -> None:
    link = shared_video()
    APIClient().get(f"/api/shared/{link.token}/", {"viewer": "<script>"})
    APIClient().get(f"/api/shared/{link.token}/")
    APIClient().post(
        f"/api/shared/{link.token}/seen/",
        {"page": PAGE, "viewer": "x" * 65, "rows": [played(4.0)]},
        format="json",
    )

    assert sorted((row.kind, row.viewer) for row in Row.objects.all()) == [
        ("shared_opened", ""),
        ("shared_opened", ""),
        ("shared_play", ""),
    ]


def test_every_row_from_the_watch_page_keeps_viewer_device_and_browser() -> None:
    link = shared_video()
    rows = [
        played(4.0),
        {"kind": "click", "ago_ms": 0, "name": "Download", "download": "/shared/x.mp4"},
        {"kind": "pressed", "ago_ms": 0, "video": "/shared/x.mp4"},
        {"kind": "video_failed", "ago_ms": 0, "video": "/shared/x.mp4", "error": 4},
        {"kind": "question_seen", "ago_ms": 0},
    ]

    APIClient(HTTP_USER_AGENT=IPHONE).post(
        f"/api/shared/{link.token}/seen/",
        {"page": PAGE, "viewer": VIEWER, "rows": rows},
        format="json",
    )

    kept = {row.kind: row for row in Row.objects.all()}
    assert sorted(kept) == [
        "shared_asked",
        "shared_download",
        "shared_failed",
        "shared_play",
        "shared_pressed",
    ]
    for row in kept.values():
        assert (row.viewer, row.page, row.shared_video, row.user) == (VIEWER, PAGE, link, None)
        assert (row.details["device"], row.details["browser"]) == ("phone", "Safari")
    assert kept["shared_failed"].details["error"] == 4
    assert kept["shared_play"].details["furthest"] == 4.0


def test_a_shared_plays_later_report_keeps_when_it_was_last_heard() -> None:
    link = shared_video()
    client = APIClient()
    client.post(
        f"/api/shared/{link.token}/seen/", {"page": PAGE, "rows": [played(4.0)]}, format="json"
    )
    first = Row.objects.get().details["reported"]

    client.post(
        f"/api/shared/{link.token}/seen/", {"page": PAGE, "rows": [played(9.0)]}, format="json"
    )

    kept = Row.objects.get().details
    assert kept["furthest"] == 9.0
    assert kept["reported"] > first


# --- Every report once, and all of it (spec #2138, ticket #2139) ----------------------------

SAID: list[tuple[str, dict[str, Any]]] = [
    (
        "play",
        {
            "video": "/media/ad.mp4",
            "area": "Chat",
            "thing": "Scene 3 clip",
            "from": 0.0,
            "furthest": 5.0,
            "length": 5.0,
            "ended": True,
            "started": True,
            "auto": False,
            "watched": 7.5,
            "starts": 2,
            "pauses": 1,
            "seeks": 1,
            "back": 1,
            "waited": 1.5,
            "stalled": 0.5,
            "sound": True,
            "fullscreen": False,
            "rate": 1.5,
            "stopped": "ended",
        },
    ),
    ("download", {"video": "/media/ad.mp4", "how": "share_menu", "name": "Download", "area": "A"}),
    ("download_stopped", {"video": "/media/ad.mp4", "why": "closed", "area": "Ads"}),
    ("menu_opened", {"on": "video", "file": "/media/…", "blocked": True, "area": "Chat"}),
    (
        "click",
        {
            "name": "Next",
            "role": "link",
            "area": "Ideas card",
            "control": True,
            "thing": "Idea 3 of 5",
            "to": "/chats/12",
            "new_tab": True,
            "state": "opened",
            "off": True,
        },
    ),
    ("picked", {"name": "Language", "choice": "French", "area": "Chat", "thing": "Ad 2"}),
    ("key", {"key": "Escape", "area": "Pricing"}),
    ("typing", {"name": "Message", "area": "Chat", "seconds": 4.5, "chars": 12, "pasted": True}),
    ("typing", {"name": "Password", "area": "", "seconds": 4.0, "chars": None}),
    (
        "files_picked",
        {
            "name": "Attach",
            "area": "Chat",
            "how": "drop",
            "count": 3,
            "pictures": 1,
            "videos": 1,
            "others": 1,
            "bytes": 5_000_000_000,
        },
    ),
    ("copied", {"how": "cut", "from": "box", "chars": 40, "area": "Chat"}),
    ("scroll", {"area": "Chat", "seconds": 2.5, "up": True, "reached": "top"}),
    ("seen", {"name": "Ideas card", "area": "Chat", "thing": "Ad 1"}),
    ("page_shown", {"path": "/activity/12", "keys": ["tab"]}),
    (
        "app_error",
        {"message": "x is undefined", "where": "index-a1.js:12", "how": "promise", "times": 2},
    ),
    ("slow_call", {"method": "POST", "path": "/api/sessions/", "ms": 6100.0, "status": 200}),
    ("offline", {"seconds": 12.0}),
    (
        "failed_call",
        {
            "method": "GET",
            "path": "/api/sessions/",
            "status": 500,
            "said": "",
            "code": "",
            "times": 20,
            "seconds": 57.0,
        },
    ),
    ("video_failed", {"video": "/media/ad.mp4", "error": 4, "area": "Chat"}),
]


@pytest.mark.parametrize(("kind", "said"), SAID, ids=[kind for kind, _ in SAID])
def test_every_kind_keeps_exactly_its_details(kind: str, said: dict[str, Any]) -> None:
    row = stored(rows=[{"kind": kind, "id": "row-1", "ago_ms": 0, "typed": "secret", **said}])

    row.details.pop("reported", None)  # The server's own, on a play.
    assert (row.kind, row.play, row.page, row.details) == (kind, "row-1", PAGE, said)


def test_a_page_load_also_keeps_what_it_was_on() -> None:
    said = {
        "how": "reload",
        "path": "/",
        "keys": ["utm_source"],
        "from": "mail.google.com",
        "ready_ms": 812.0,
        "screen_w": 390,
        "screen_h": 844,
        "ratio": 3.0,
        "touch": True,
        "zone": "America/Los_Angeles",
        "language": "en-US",
        "connection": "4g",
    }
    owner = signed_in_client()
    owner.credentials(HTTP_USER_AGENT=IPHONE)

    ping(owner, rows=[{"kind": "page_loaded", "id": "row-1", "ago_ms": 0, **said}])

    on = {"device": "phone", "browser": "Safari", "system": "iPhone"}
    assert Row.objects.get().details == said | on


@pytest.mark.parametrize("wrong", [["a"], {"a": 1}, "\ud83d nonsense \x00", -1, 1e999, 10**400])
def test_a_detail_of_the_wrong_type_is_dropped_and_the_rest_of_the_call_kept(wrong: Any) -> None:
    # Straight in: a test client can't send half an emoji or a number past the biggest.
    rows: list[dict[str, Any]] = [
        {"kind": kind, "id": f"row-{n}", **dict.fromkeys(said, wrong)}
        for n, (kind, said) in enumerate(SAID)
    ]

    rows += [{"kind": wrong}, {"kind": "chat_shown", "ago_ms": wrong}]
    recording.page_report(shop_owner(), {"page": PAGE, "visible": True, "rows": rows}, "")

    assert Row.objects.filter(kind="chat_shown").count() == 1
    assert Row.objects.count() == len(SAID) + 1
    assert "off" not in Row.objects.get(kind="click").details
    assert "how" not in Row.objects.get(kind="copied").details


def test_a_report_in_the_old_shape_is_stored_as_it_was() -> None:
    owner = signed_in_client()
    click = {"kind": "click", "ago_ms": 0, "name": "Download", "role": "link", "area": "Ads"}

    ping(
        owner,
        rows=[
            played(3.0),
            {**click, "download": "/media/ad.mp4"},
            click,
            {"kind": "typing", "ago_ms": 0, "name": "Message", "area": "Chat"},
        ],
    )

    kept = {row.kind: row.details for row in Row.objects.all()}
    assert kept["play"].pop("reported")
    assert kept == {
        "play": {
            "video": "/media/ad.mp4",
            "from": None,
            "furthest": 3.0,
            "length": 19.0,
            "ended": False,
        },
        "download": {"video": "/media/ad.mp4", "name": "Download", "area": "Ads"},
        "click": {"name": "Download", "role": "link", "area": "Ads", "control": True},
        "typing": {"name": "Message", "area": "Chat"},
    }


def test_a_row_sent_twice_is_stored_once() -> None:
    owner = signed_in_client()
    click = {"kind": "click", "id": "row-1", "ago_ms": 9000, "name": "Next"}

    ping(owner, rows=[click, click])
    ping(owner, rows=[{**click, "ago_ms": 0, "name": "Back", "thing": "Idea 2"}])

    assert "thing" not in Row.objects.get().details
    assert Row.objects.get().details["name"] == "Next"


def test_a_row_that_grows_takes_only_what_is_later() -> None:
    owner = signed_in_client()
    play = {**played(5.0), "id": "row-1", "ago_ms": 9000, "watched": 5.0, "starts": 1, "pauses": 1}
    ping(owner, rows=[{**play, "stopped": "paused", "sound": True}])
    first = Row.objects.get()

    later = {**play, "ago_ms": 0, "watched": 8.0, "starts": 2, "furthest": 8.0, "sound": False}
    ping(owner, rows=[{**later, "stopped": "", "length": 19.5}])
    grown = Row.objects.get()
    ping(owner, rows=[{**play, "stopped": "paused", "length": 18.0, "watched": 1.0}])
    unchanged = Row.objects.get()

    assert first.at == grown.at == unchanged.at
    said = grown.details
    assert (said["watched"], said["starts"], said["pauses"], said["furthest"]) == (8.0, 2, 1, 8.0)
    assert (said["sound"], said["stopped"], said["length"]) == (True, "", 19.5)
    assert said["reported"] > first.details["reported"]
    assert unchanged.details | {"reported": ""} == said | {"reported": ""}


def test_the_call_that_ended_a_play_is_not_undone_by_a_slower_one_as_far_on() -> None:
    owner = signed_in_client()
    play = {**played(5.0), "watched": 5.0, "starts": 1}

    ping(owner, rows=[{**play, "stopped": "ended", "ended": True}])
    ping(owner, rows=[{**play, "stopped": ""}])

    assert Row.objects.get().details["stopped"] == "ended"


def test_words_typed_and_taken_away_leave_the_newest_count() -> None:
    owner = signed_in_client()
    typing = {"kind": "typing", "id": "row-1", "ago_ms": 0, "name": "Message"}

    ping(owner, rows=[{**typing, "seconds": 5, "chars": 40, "pasted": True}])
    ping(owner, rows=[{**typing, "seconds": 9, "chars": 3, "pasted": False}])
    ping(owner, rows=[{**typing, "seconds": 5, "chars": 40, "pasted": False}])

    said = Row.objects.get().details
    assert (said["seconds"], said["chars"], said["pasted"]) == (9, 3, True)


def test_a_growing_row_twice_in_one_call_and_another_accounts_or_kinds_id() -> None:
    call = {"kind": "failed_call", "id": "row-1", "method": "GET", "path": "/api/", "status": 404}
    ping(signed_in_client(), rows=[{**call, "times": 1}, {**call, "times": 20}])

    ping(signed_in_client(), rows=[{"kind": "offline", "id": "row-1", "seconds": 99}])
    other = User.objects.create(username="other@shop.test")
    ping(signed_in_client(other), rows=[{**call, "times": 99}])

    row = Row.objects.get()
    assert (row.kind, row.user, row.details["times"]) == ("failed_call", shop_owner(), 20)


@pytest.mark.django_db(transaction=True)
def test_two_calls_at_once_lose_nothing_a_growing_row_or_a_visit_was_told() -> None:
    owner = shop_owner()
    began = threading.Barrier(8)

    def call(told: int) -> None:
        try:
            began.wait()
            scroll = {"kind": "scroll", "id": "row-1", "seconds": told, "up": told == 3}
            report = {"page": PAGE, "visible": True, "active_ms": 1000, "rows": [scroll]}
            recording.page_report(owner, report, "")
        finally:
            connection.close()

    calls = [threading.Thread(target=call, args=(told,)) for told in range(8)]
    for one in calls:
        one.start()
    for one in calls:
        one.join()

    said = Row.objects.get().details
    assert (said["seconds"], said["up"]) == (7, True)
    assert Visit.objects.get().active_seconds == 8.0


def test_a_row_names_its_own_page_load() -> None:
    left = {"kind": "key", "id": "row-1", "page": "page-before", "ago_ms": 60_000, "key": "Escape"}

    ping(signed_in_client(), rows=[left, {"kind": "key", "id": "row-2", "ago_ms": 0}])

    assert list(Row.objects.order_by("at").values_list("page", flat=True)) == ["page-before", PAGE]


TOKEN = "Xk3-_f9QzT8aLm2Rw7YpB5cVn1Hs4Jd6Ug0EiKoPqAr"
CHAT = "4b0c6f0e-7d1a-4f0e-9a51-2f7c3e1d9a10"


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        (f"/start/{TOKEN}", "/start/…"),
        (f"/chats/{CHAT}/?ad=secret#more", f"/chats/{CHAT}/"),
        (f"/api/auth/password-reset/MTI/{TOKEN}/", "/api/auth/password-reset/…/…/"),
        ("/activity/12", "/activity/12"),
        ("/watch/…", "/watch/…"),
        ("https://checkout.stripe.com/c/pay/secret?key=secret", "checkout.stripe.com"),
        ("//Shop.test:8443/secret", "shop.test"),
        ("shop.test", "shop.test"),
        ("shop.test/secret?a=b", "shop.test"),
        ("mailto:someone@shop.test", None),
        ("someone@shop.test", None),
    ],
)
def test_a_link_keeps_no_token_no_query_and_of_another_site_only_its_host(
    given: str, kept: str | None
) -> None:
    row = stored(rows=[{"kind": "click", "ago_ms": 0, "to": given}])

    assert row.details.get("to") == kept


def test_a_token_or_a_querys_value_is_in_no_row() -> None:
    path = f"/start/{TOKEN}?email=secret"
    site = f"https://shop.test{path}"
    rows = [
        {"kind": "page_loaded", "path": path, "from": site, "keys": ["email", TOKEN]},
        {"kind": "page_shown", "path": path},
        {"kind": "slow_call", "path": path},
        {"kind": "failed_call", "path": path},
        {"kind": "menu_opened", "file": path},
        {"kind": "app_error", "message": f"No {site} or {path}, {TOKEN}", "where": f"{site}:12"},
    ]

    ping(signed_in_client(), rows=rows)

    kept = str(list(Row.objects.values_list("details", flat=True)))
    assert Row.objects.count() == len(rows)
    assert TOKEN not in kept and "secret" not in kept
    loaded = Row.objects.get(kind="page_loaded").details
    assert (loaded["keys"], loaded["from"]) == (["email", "…"], "shop.test")


def test_a_sound_and_a_picture_are_named_as_videos_are() -> None:
    chat = Session.objects.create(owner=shop_owner())
    job = Job.objects.create(
        session=chat, number=1, product=Product.objects.create(product_url="https://s.test/p")
    )
    ProducedItem.objects.create(job=job, kind=ProducedItem.Kind.VOICE, file="ads/voice.mp3")
    message = messages.add(
        chat,
        role=Message.Role.AGENT,
        text="The picture",
        carrying=[messages.AttachedFile(Attachment.Kind.PICTURE, "ads/Scene-2.png")],
    )
    message.attachments.update(ad=1, scene=2)

    ping(
        signed_in_client(),
        rows=[
            {**played(3.0), "video": "/media/ads/voice.mp3"},
            {"kind": "click", "ago_ms": 0, "to": "/media/ads/Scene-2.png?v=2"},
            {"kind": "menu_opened", "ago_ms": 0, "on": "picture", "file": "/media/ads/Scene-2.png"},
        ],
    )

    kept = {row.kind: row for row in Row.objects.all()}
    assert (kept["play"].details["what"], kept["play"].details["ad"]) == ("sound", 1)
    for kind, name in (("click", "to"), ("menu_opened", "file")):
        said = kept[kind].details
        assert (said["what"], said["ad"], said["scene"]) == ("picture", 1, 2)
        assert (said[name], kept[kind].session) == ("/media/ads/Scene-2.png", chat)


def test_a_visit_keeps_time_doing_something_the_window_and_why_it_ended() -> None:
    owner = signed_in_client()

    ping(owner, active_ms=5000, height=700)
    ping(owner, active_ms=2500)
    ping(owner, active_ms="long")
    ping(owner, visible=False, left="closed", active_ms=1000)

    visit = Visit.objects.get()
    assert (visit.active_seconds, visit.height, visit.ended_how) == (8.5, 700, "closed")
    assert visit.by_staff is False


def test_a_visit_ended_by_an_older_page_was_hidden_and_by_silence_says_nothing() -> None:
    owner = signed_in_client()
    ping(owner)
    ping(owner, visible=False)
    ping(owner)
    Visit.objects.filter(ended_at=None).update(last_seen_at=timezone.now() - timedelta(hours=1))
    ping(owner)

    ended = Visit.objects.filter(ended_at__isnull=False).order_by("pk")
    assert [one.ended_how for one in ended] == ["hidden", ""]


def test_a_tab_that_says_hidden_just_before_it_closes_was_closed() -> None:
    owner = signed_in_client()
    ping(owner)
    ping(owner, visible=False, left="hidden")
    ping(owner, visible=False, left="closed")
    closed = Visit.objects.get()
    assert closed.ended_how == "closed"

    # One closed long after it was hidden left the screen by hiding.
    long_ago = timezone.now() - timedelta(minutes=5)
    Visit.objects.update(ended_how="hidden", ended_at=long_ago)
    ping(owner, visible=False, left="closed")
    assert Visit.objects.get().ended_how == "hidden"


def test_a_visit_from_a_browser_or_address_of_staff_is_kept_and_marked() -> None:
    now = timezone.now()
    StaffAddress.objects.create(network="203.0.113.7", last_seen_at=now)
    StaffAddress.objects.create(network="203.0.113.8", last_seen_at=now - timedelta(days=31))
    StaffViewer.objects.create(viewer="staffs")

    def visit(page: str, address: str, viewer: str) -> bool:
        client = APIClient(REMOTE_ADDR=address)
        client.force_authenticate(shop_owner())
        ping(client, page=page, viewer=viewer, rows=[{"kind": "chat_shown", "ago_ms": 0}])
        return Visit.objects.get(page=page).by_staff

    assert visit("a", "203.0.113.7", "a-shop") is True
    assert visit("b", "203.0.113.8", "a-shop") is False
    assert visit("c", "198.51.100.1", "staffs") is True
    assert visit("d", "198.51.100.1", "") is False
    assert Row.objects.count() == 4
    assert list(StaffViewer.objects.values_list("viewer", flat=True)) == ["staffs"]


def test_a_failed_sign_in_a_reset_asked_and_a_password_set_make_rows() -> None:
    owner = User.objects.create_user("owner@shop.test", "owner@shop.test", "a long password 1")
    User.objects.create_user("s@adforge.test", "s@adforge.test", "a long password 1", is_staff=True)
    browser = APIClient(HTTP_USER_AGENT=IPHONE)

    for email in ("Owner@shop.test", "s@adforge.test", "nobody@shop.test"):
        given = {"email": email, "password": "wrong"}
        assert browser.post("/api/auth/sign-in/", given, format="json").status_code == 400
        browser.post("/api/auth/password-reset/", {"email": email}, format="json")
    uid = urlsafe_base64_encode(force_bytes(owner.pk))
    address = f"/api/auth/password-reset/{uid}/{default_token_generator.make_token(owner)}/"
    reset = browser.post(address, {"password": "another long one 2"}, format="json")
    assert reset.status_code == 200

    on = {"device": "phone", "browser": "Safari"}
    assert [(row.kind, row.user, row.details) for row in Row.objects.order_by("pk")] == [
        ("sign_in_failed", owner, on),
        ("reset_asked", owner, on),
        ("password_set", owner, on | {"how": "reset"}),
        ("signed_in", owner, on),
    ]


def at_the_door(address: str = "198.51.100.1", **given: Any) -> int:
    report = {"page": PAGE, "viewer": VIEWER, **given}
    client = APIClient(REMOTE_ADDR=address, HTTP_USER_AGENT=IPHONE)
    return client.post("/api/door/seen/", report, format="json").status_code


def test_a_page_before_sign_in_keeps_its_rows_with_the_viewer_and_the_shops_link() -> None:
    link = ShopLink.objects.create(shop_name="Ring", email="ring@shop.test")
    typing = {"kind": "typing", "id": "row-1", "name": "Email", "seconds": 1, "chars": 4}
    rows = [
        {"kind": "page_loaded", "path": f"/start/{link.token}"},
        {"kind": "click", "name": "Make my ad", "to": f"/media/{TOKEN}"},
        typing,
        {"kind": "chat_shown"},
        {"kind": "click", "download": "/media/ad.mp4"},
        played(3.0),
    ]

    assert at_the_door(link=link.token, rows=rows) == 204
    assert at_the_door(link="unknown", rows=[{"kind": "key", "key": "Escape"}]) == 204
    assert at_the_door(viewer="someone-else", rows=[{**typing, "chars": 9, "seconds": 9}]) == 204
    assert at_the_door(rows="nothing") == 204

    kept = {row.kind: row for row in Row.objects.all()}
    assert sorted(kept) == ["click", "key", "page_loaded", "typing"]
    assert {(row.user, row.viewer, row.page) for row in kept.values()} == {(None, VIEWER, PAGE)}
    assert [kept[kind].shop_link for kind in sorted(kept)] == [link, None, link, link]
    assert kept["page_loaded"].details["path"] == "/start/…"
    assert kept["page_loaded"].details["system"] == "iPhone"
    assert kept["click"].details["to"] == "/media/…"
    assert kept["typing"].details["chars"] == 4
    assert Visit.objects.count() == 0


def test_a_staff_look_at_the_door_stores_nothing(settings: Settings) -> None:
    StaffAddress.objects.create(network="203.0.113.7")
    rows = [{"kind": "key", "key": "Escape"}]

    assert at_the_door("203.0.113.7", rows=rows) == 204
    settings.ACTIVITY_RECORDING = False
    assert at_the_door(viewer="a-shop", rows=rows) == 204

    assert Row.objects.count() == 0


def test_a_shared_page_keeps_how_long_it_was_on_screen_and_its_other_presses() -> None:
    link = shared_video()
    client = APIClient(HTTP_USER_AGENT=IPHONE)

    def report(*rows: dict[str, Any]) -> None:
        said = {"page": PAGE, "viewer": VIEWER, "rows": rows}
        client.post(f"/api/shared/{link.token}/seen/", said, format="json")

    stay = {"kind": "stay", "id": "row-1", "ago_ms": 0}
    report({**stay, "seconds": 5, "active_seconds": 5, "scrolled": True})
    report(
        {**stay, "seconds": 20, "active_seconds": 10, "scrolled": False},
        {"kind": "click", "name": "Try it", "role": "link", "area": "Box", "to": "/start/Abc"},
    )

    on = {"device": "phone", "browser": "Safari"}
    kept = {row.kind: row for row in Row.objects.all()}
    assert kept["shared_stay"].details == on | {
        "seconds": 20,
        "active_seconds": 10,
        "scrolled": True,
    }
    assert kept["shared_click"].details == on | {
        "name": "Try it",
        "role": "link",
        "area": "Box",
        "to": "/start/…",
    }
    assert {(row.shared_video, row.viewer) for row in kept.values()} == {(link, VIEWER)}
    assert watch_mail._due(timezone.now(), every=True) == []
