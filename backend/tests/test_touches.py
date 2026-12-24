"""Who used the app in the last 5 minutes (activity/touches.py), which deploy/deploy.sh waits
out: signed-in people, staff included, and visitors on public pages."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from activity import touches
from activity.models import Row, Touch, Visit

pytestmark = pytest.mark.django_db

NOW = timezone.now()


@pytest.fixture(autouse=True)
def no_throttle_carried_over() -> None:
    cache.clear()


def ago(**given: float) -> timedelta:
    return timedelta(**given)


def touch(client: Client, page: object = "page-one") -> int:
    return client.post("/api/touch/", {"page": page}, content_type="application/json").status_code


def test_a_touch_by_staff_counts_and_stays_out_of_the_activity_records() -> None:
    staff = User.objects.create_user("julian", email="julian@adforge.test", is_staff=True)
    # As a browser does it: a POST with a sign-in cookie and no CSRF token.
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(staff)

    assert touch(browser) == 204

    count, said = touches.lately()
    assert count == 1
    assert "staff" in said
    assert "julian" not in said
    assert not Visit.objects.exists() and not Row.objects.exists()


def test_a_visitor_with_no_account_counts() -> None:
    assert touch(Client()) == 204

    count, said = touches.lately()
    assert count == 1
    assert "a visitor on a public page" in said


def test_one_account_on_two_tabs_is_one_person_and_two_visitors_are_two() -> None:
    owner = User.objects.create_user("owner@shop.test")
    touches.touched(owner, "tab-one", now=NOW - ago(seconds=20))
    touches.touched(owner, "tab-two", now=NOW - ago(seconds=10))
    touches.touched(None, "visitor-one", now=NOW - ago(minutes=2))
    touches.touched(None, "visitor-two", now=NOW - ago(minutes=3))

    assert touches.lately(now=NOW) == (
        3,
        "3 people used the app in the last 5 minutes (a shop 10 s ago, a visitor on a public "
        "page 2 min ago, a visitor on a public page 3 min ago)",
    )


def test_a_person_stops_counting_5_minutes_after_their_last_touch() -> None:
    touches.touched(None, "visitor", now=NOW)

    assert touches.lately(now=NOW + ago(minutes=4, seconds=59))[0] == 1
    assert touches.lately(now=NOW + ago(minutes=5, seconds=1)) == (
        0,
        "nobody used the app in the last 5 minutes",
    )


@pytest.mark.parametrize("page", ["", None, 5, "x" * 65, "<script>"])
def test_a_visitor_with_no_plain_page_id_is_not_kept(page: object) -> None:
    assert touch(Client(), page) == 204
    assert not Touch.objects.exists()


def test_touches_older_than_a_day_are_removed() -> None:
    touches.touched(None, "old", now=NOW - ago(days=2))
    touches.touched(None, "new", now=NOW)

    assert [one.who for one in Touch.objects.all()] == ["page:new"]


@pytest.mark.parametrize(
    ("path", "answer"),
    [
        ("quiet", "1 0 producers and 0 steps are working; 1 person used the app"),
        ("beside", "0 0 producers and 0 steps are working; nobody using the app is waited for"),
    ],
)
def test_the_deploy_scripts_own_question_counts_people_on_the_quiet_path_only(
    capsys: pytest.CaptureFixture[str], path: str, answer: str
) -> None:
    """The Python inside deploy.sh, which its own tests answer with a fake docker."""
    script = (Path(__file__).resolve().parents[2] / "deploy/deploy.sh").read_text()
    [asked] = re.findall(r'shell --no-imports -c "\n(.*?)\n" \| tail', script, re.DOTALL)
    quiet, beside = re.findall(r'people="(people, who = .*)"', script)
    touches.touched(None, "visitor")

    exec(asked.replace("$people", quiet if path == "quiet" else beside), {})

    said = capsys.readouterr().out
    assert said.startswith(answer)
    # And AdForge starts no ad by itself while the deploy waits.
    assert touches.deploy_waits()
    cache.clear()
