"""Screen recordings of shop owners (activity/screens.py): what is kept, who may watch."""

import gzip
import json
from collections.abc import Iterator
from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from activity import screens, tasks, timeline
from activity.models import ScreenPart, Visit
from adforge import monitoring

from .conftest import shop_owner, signed_in_client

pytestmark = pytest.mark.django_db

EVENTS = json.dumps([{"type": 4, "timestamp": 1}]).encode()


@pytest.fixture(autouse=True)
def failures(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    reported: list[str] = []
    monkeypatch.setattr(monitoring, "failed", lambda kind, text, **tags: reported.append(kind))
    yield reported
    assert reported == []


def send(client: APIClient, number: object, data: bytes = EVENTS, page: str = "page-one") -> int:
    return client.post(
        f"/api/seen/screen/?page={page}&number={number}",
        data,
        content_type="application/octet-stream",
    ).status_code


def staff_client() -> APIClient:
    client = APIClient()
    client.force_authenticate(User.objects.create(username="staff@adforge.test", is_staff=True))
    return client


def test_staff_read_a_recordings_parts_in_order_gzipped_or_not() -> None:
    shop = signed_in_client()
    assert send(shop, 1, gzip.compress(b"[2]")) == 204
    assert send(shop, 0) == 204
    # Sent again, after an answer that was lost: kept once, as it first came.
    assert send(shop, 0, b"[9]") == 204
    base = f"/api/activity/{shop_owner().pk}/recordings/page-one/"
    staff = staff_client()

    assert [part["number"] for part in staff.get(base).json()["parts"]] == [0, 1]
    first, second = staff.get(f"{base}0/"), staff.get(f"{base}1/")
    assert first["Content-Encoding"] == "gzip"
    assert gzip.decompress(first.content) == EVENTS
    assert gzip.decompress(second.content) == b"[2]"
    assert staff.get(f"/api/activity/{shop_owner().pk}/recordings/other/").status_code == 404
    for path in (base, f"{base}0/"):
        assert shop.get(path).status_code == 403


def test_the_pages_own_call_passes_the_csrf_check() -> None:
    client = APIClient(enforce_csrf_checks=True)
    client.force_login(shop_owner())
    client.cookies["csrftoken"] = token = "a" * 32
    address = "/api/seen/screen/?page=page-one&number=0"
    kind = "application/octet-stream"

    assert client.post(address, EVENTS, content_type=kind).status_code == 403
    sent = client.post(address, EVENTS, content_type=kind, headers={"X-CSRFToken": token})
    assert sent.status_code == 204
    assert ScreenPart.objects.count() == 1


def test_staff_a_switched_off_app_and_a_bad_address_keep_nothing(settings: Settings) -> None:
    shop = signed_in_client()
    assert send(staff_client(), 0) == 204
    assert send(shop, "x") == 204
    assert send(shop, 0, page="../up") == 204
    assert send(shop, 0, b"") == 204
    settings.SCREEN_RECORDINGS = False
    assert send(shop, 0) == 204
    assert not ScreenPart.objects.exists()


def test_a_part_too_big_or_past_the_days_most_is_dropped_and_reported(
    monkeypatch: pytest.MonkeyPatch, failures: list[str]
) -> None:
    shop = signed_in_client()
    monkeypatch.setattr(screens, "BIGGEST_PART", 100)
    assert send(shop, 0, b"x" * 101) == 204
    assert send(shop, 1) == 204
    monkeypatch.setattr(screens, "MOST_A_DAY", 10)
    assert send(shop, 2) == 204

    assert list(ScreenPart.objects.values_list("number", flat=True)) == [1]
    assert failures == ["screen_part_dropped"] * 2
    failures.clear()


def test_a_visit_with_a_recording_names_it_on_the_timeline() -> None:
    owner = shop_owner()
    for page in ("page-one", "page-two"):
        Visit.objects.create(user=owner, page=page, device="phone", browser="Safari")
    ScreenPart.objects.create(user=owner, page="page-one", number=0, data=b"x", size=1)

    rows = timeline.person_timeline(owner)["rows"]

    named = [row["details"].get("recording") for row in rows if row["kind"] == "visit_started"]
    assert named == ["page-one", None]


def test_recordings_past_30_days_are_deleted() -> None:
    now = timezone.now()
    for number, days in enumerate((31, 29)):
        ScreenPart.objects.create(
            user=shop_owner(),
            page="p",
            number=number,
            data=b"x",
            size=1,
            at=now - timedelta(days=days),
        )

    assert tasks.delete_old_screen_recordings() == 1
    assert ScreenPart.objects.get().number == 1
