"""Recording what a shop owner does (spec #1766, ticket #1767): what the page reports to
POST /api/seen/, what a shared link's page reports, and what the server records itself."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts.api import account_body
from accounts.auth import machine_user
from accounts.models import Invite, SignUpLink
from activity import recording
from activity.models import Row, Visit
from adforge import monitoring
from chat import messages
from chat.models import Attachment, Message, Session, SharedVideo
from jobs.models import Job, ProducedItem, Product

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


def test_a_replay_address_is_kept_only_on_the_replay_site(settings: Settings) -> None:
    settings.REPLAY_SITE = "https://replays.test"
    owner = signed_in_client()

    ping(owner, replay="https://elsewhere.test/replay/1")
    assert Visit.objects.get().replay == ""
    ping(owner, replay="https://replays.test.evil.test/replay/1")
    assert Visit.objects.get().replay == ""
    ping(owner, replay="https://replays.test/replay/1")
    ping(owner)
    assert Visit.objects.get().replay == "https://replays.test/replay/1"


def test_a_failing_write_still_answers_204_and_is_reported(
    monkeypatch: pytest.MonkeyPatch, failures: list[str]
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the database is gone")

    monkeypatch.setattr(Visit.objects, "bulk_create", broken)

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


def test_a_shared_videos_page_reports_only_plays_and_downloads() -> None:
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


def test_me_gives_screen_replay_only_to_a_shop_with_a_posthog_key(settings: Settings) -> None:
    shop = User.objects.create(username="shop@adforge.test", email="shop@adforge.test")
    staff = User.objects.create(username="staff@adforge.test", is_staff=True)
    settings.REPLAY_SITE = "https://replays.test"

    settings.POSTHOG_KEY = ""
    assert "replay" not in account_body(shop)

    settings.POSTHOG_KEY = "phc_test"
    assert account_body(shop)["replay"] == {
        "key": "phc_test",
        "host": "/relay",
        "ui": "https://replays.test",
        "id": str(shop.pk),
    }
    assert "replay" not in account_body(staff)
    settings.ACTIVITY_RECORDING = False
    assert "replay" not in account_body(shop)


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
