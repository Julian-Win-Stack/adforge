"""Staff's own looks at shared links are left out (spec #1971, ticket #1972 items 6-9): the
addresses staff use, the viewer ids seen from them, and This was me on a row."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.test import RequestFactory
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from activity import staff_looks, timeline
from activity.models import Row, StaffAddress, StaffViewer
from adforge import monitoring
from chat import messages
from chat.models import Attachment, Message, Session, SharedVideo

from .conftest import shop_owner

pytestmark = pytest.mark.django_db

VIEWER = "4b0c6f0e-7d1a-4f0e-9a51-2f7c3e1d9a10"
HOME = "203.0.113.7"


def link() -> SharedVideo:
    chat = Session.objects.create(owner=shop_owner(), name="Ring")
    message = messages.add(
        chat,
        role=Message.Role.AGENT,
        text="Here is your ad.",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, "ads/shared.mp4")],
    )
    Attachment.objects.filter(message=message).update(ad=1)
    return SharedVideo.objects.create(attachment=message.attachments.get(), made_by=shop_owner())


def staff() -> User:
    return User.objects.create_user("staff@adforge.test", "staff@adforge.test", is_staff=True)


def open_from(shared: SharedVideo, address: str, viewer: str = VIEWER, forwarded: str = "") -> None:
    APIClient(REMOTE_ADDR=address).get(
        f"/api/shared/{shared.token}/",
        {"viewer": viewer},
        headers={"X-Forwarded-For": forwarded} if forwarded else None,
    )


def test_a_signed_in_staff_request_remembers_its_address_once_every_few_minutes() -> None:
    browser = APIClient(REMOTE_ADDR=HOME)
    browser.force_login(staff())

    browser.get("/api/activity/links/")
    first = StaffAddress.objects.get()
    browser.get("/api/activity/links/")

    assert first.network == HOME
    assert StaffAddress.objects.get().last_seen_at == first.last_seen_at


def test_a_shop_or_signed_out_request_remembers_no_address() -> None:
    shop = APIClient(REMOTE_ADDR=HOME)
    shop.force_login(shop_owner())
    shop.get("/api/auth/me/")
    APIClient(REMOTE_ADDR=HOME).get("/api/auth/me/")

    assert StaffAddress.objects.count() == 0


def test_a_staff_request_still_works_when_remembering_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reported: list[str] = []
    monkeypatch.setattr(monitoring, "failed", lambda kind, text, **tags: reported.append(kind))

    def broken(**_: object) -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(StaffAddress.objects, "update_or_create", broken)
    browser = APIClient(REMOTE_ADDR=HOME)
    browser.force_login(staff())

    assert browser.get("/api/activity/links/").status_code == 200
    assert reported == ["staff_address_not_kept"]


def test_a_link_opened_from_a_staff_address_seen_within_30_days_stores_nothing() -> None:
    shared = link()
    StaffAddress.objects.create(network=HOME, last_seen_at=timezone.now() - timedelta(days=29))
    StaffAddress.objects.create(
        network="198.51.100.9", last_seen_at=timezone.now() - timedelta(days=31)
    )

    open_from(shared, HOME)
    open_from(shared, "198.51.100.9", viewer="other-viewer")
    APIClient(REMOTE_ADDR=HOME).post(
        f"/api/shared/{shared.token}/seen/",
        {"viewer": "third", "rows": [{"kind": "pressed", "ago_ms": 0}]},
        format="json",
    )

    assert [row.viewer for row in Row.objects.all()] == ["other-viewer"]


def test_a_viewer_id_once_seen_from_a_staff_address_is_skipped_on_any_address() -> None:
    shared = link()
    StaffAddress.objects.create(network=HOME)

    open_from(shared, HOME)
    open_from(shared, "198.51.100.9")
    open_from(shared, "198.51.100.9", viewer="a-shop")

    assert StaffViewer.objects.filter(viewer=VIEWER).exists()
    assert [row.viewer for row in Row.objects.all()] == ["a-shop"]


def test_the_deploy_robots_opens_are_not_recorded_and_ones_already_kept_do_not_count() -> None:
    shared = link()

    open_from(shared, "198.51.100.9", viewer=staff_looks.ROBOT_VIEWER)
    assert not Row.objects.exists()

    Row.objects.create(
        kind=Row.Kind.SHARED_OPENED,
        at=timezone.now(),
        shared_video=shared,
        viewer=staff_looks.ROBOT_VIEWER,
    )
    (video,) = timeline.links("https://a.test/")["shared_videos"]
    assert (video["opens"], video["people"]) == (0, 0)


def test_ipv6_addresses_match_by_their_64_and_behind_caddy_the_last_forwarded_one(
    settings: Settings,
) -> None:
    request = RequestFactory().get("/", REMOTE_ADDR="2001:db8:1:2:aaaa::1")
    assert staff_looks.network(request) == "2001:db8:1:2::/64"
    StaffAddress.objects.create(network="2001:db8:1:2::/64")
    shared = link()

    open_from(shared, "2001:db8:1:2:bbbb::9")
    settings.SHARED_FILES_SENT_BY_CADDY = True
    open_from(shared, "172.18.0.5", viewer="shop", forwarded=f"{HOME}, 192.0.2.1")
    open_from(shared, "172.18.0.5", viewer="faked", forwarded="2001:db8:1:2::5, 192.0.2.1")
    settings.SHARED_FILES_SENT_BY_CADDY = False
    open_from(shared, "192.0.2.1", viewer="direct", forwarded="2001:db8:1:2::5")

    assert sorted(row.viewer for row in Row.objects.all()) == ["direct", "faked", "shop"]


def test_this_was_me_hides_one_row_and_undo_brings_it_back() -> None:
    shared = link()
    open_from(shared, HOME, viewer="")
    row = Row.objects.get()
    julian = APIClient()
    julian.force_login(staff())

    assert (
        julian.post(f"/api/activity/rows/{row.pk}/mine/", {"mine": True}, format="json").status_code
        == 204
    )
    hidden = timeline.links("https://app.test/")["shared_videos"][0]
    assert (hidden["opens"], hidden["seen"][0]["mine"]) == (0, True)
    assert timeline.person_timeline(shop_owner())["rows"] == [
        one
        for one in timeline.person_timeline(shop_owner())["rows"]
        if one["kind"] != "shared_opened"
    ]

    julian.post(f"/api/activity/rows/{row.pk}/mine/", {"mine": False}, format="json")
    shown = timeline.links("https://app.test/")["shared_videos"][0]
    assert (shown["opens"], shown["seen"][0]["mine"]) == (1, False)
    assert "shared_opened" in {
        one["kind"] for one in timeline.person_timeline(shop_owner())["rows"]
    }


def test_this_was_me_on_a_row_with_a_viewer_id_hides_all_its_rows_and_its_later_views() -> None:
    first, second = link(), link()
    open_from(first, HOME)
    open_from(second, "198.51.100.9")
    open_from(second, "198.51.100.9", viewer="a-shop")
    julian = APIClient()
    julian.force_login(staff())

    julian.post(
        f"/api/activity/rows/{Row.objects.filter(viewer=VIEWER).first().pk}/mine/",  # type: ignore[union-attr]
        {"mine": True},
        format="json",
    )
    open_from(first, "192.0.2.50")

    counts = {
        one["link"]: (one["opens"], one["people"])
        for one in timeline.links("https://a.test/")["shared_videos"]
    }
    assert counts == {
        f"https://a.test/watch/{first.token}": (0, 0),
        f"https://a.test/watch/{second.token}": (1, 1),
    }
    assert Row.objects.filter(viewer=VIEWER).count() == 2


def test_a_shop_account_cannot_hide_a_row() -> None:
    shared = link()
    open_from(shared, HOME)
    opened = Row.objects.get()
    owner = APIClient()
    owner.force_login(shop_owner())

    answer = owner.post(f"/api/activity/rows/{opened.pk}/mine/", {"mine": True}, format="json")

    assert answer.status_code == 403
    opened.refresh_from_db()
    assert opened.hidden_at is None


def test_undo_on_a_row_with_a_viewer_id_shows_all_that_viewers_rows_again() -> None:
    shared = link()
    open_from(shared, "198.51.100.9")
    open_from(shared, "198.51.100.10")
    first, second = Row.objects.order_by("pk")
    julian = staff()

    staff_looks.hide(first, julian, True)
    assert StaffViewer.objects.filter(viewer=VIEWER).exists()
    staff_looks.hide(second, julian, False)

    assert not StaffViewer.objects.exists()
    assert list(Row.objects.filter(hidden_at__isnull=False)) == []


def test_marking_a_row_needs_true_or_false() -> None:
    shared = link()
    open_from(shared, HOME)
    julian = APIClient()
    julian.force_login(staff())

    answer = julian.post(
        f"/api/activity/rows/{Row.objects.get().pk}/mine/", {"mine": "yes"}, format="json"
    )

    assert answer.status_code == 400
