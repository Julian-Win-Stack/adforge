"""The pointer at Mark a fix (ticket #1807): which ads of a shop owner's first batch show it,
and ending it for an ad, called directly or through the one endpoint."""

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from accounts.auth import MACHINE_USERNAME
from activity import fix_pointer
from activity.models import FixPointerEnd
from chat.models import Message
from jobs.models import Job

from .conftest import signed_in_client
from .test_activity_reading import (  # noqa: F401
    ad,
    at,
    chat,
    finished,
    recording_began,  # noqa: F401 (a fixture)
    shop,
    staff,
)

pytestmark = pytest.mark.django_db


def test_three_ads_picked_together_all_get_it_and_a_later_pick_does_not() -> None:
    owner = shop()
    session = chat(owner, 2)
    for number in (1, 2, 3):
        finished(session, 20 + number, number=number, picked=10)
    finished(session, 30, number=4, picked=25)

    assert fix_pointer.pointed(owner, session) == [1, 2, 3]


def test_ads_one_card_answer_picked_a_moment_apart_are_one_batch() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    finished(session, 21, number=2, picked=10.01)

    assert fix_pointer.pointed(owner, session) == [1, 2]


def test_a_pick_half_a_minute_later_is_not_the_first_batch_but_one_within_the_window_is() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    finished(session, 21, number=2, picked=10 + 4.9 / 60)
    finished(session, 22, number=3, picked=10.5)

    assert fix_pointer.pointed(owner, session) == [1, 2]


def test_a_copy_of_the_first_chat_never_takes_its_batch() -> None:
    owner = shop()
    first, copied = chat(owner, 2, "Ring"), chat(owner, 3, "Ring copy")
    finished(first, 20, number=1, picked=10)
    finished(copied, 30, number=1, picked=10)

    for _ in range(5):
        assert fix_pointer.pointed(owner, first) == [1]
        assert fix_pointer.pointed(owner, copied) == []


def test_one_ad_picked_alone_is_the_whole_batch_in_this_chat_and_every_other() -> None:
    owner = shop()
    first, second = chat(owner, 2, "Ring"), chat(owner, 3, "Mug")
    finished(first, 20, number=1, picked=10)
    finished(first, 21, number=2, picked=15)
    finished(second, 22, number=1, picked=10.5)

    assert fix_pointer.pointed(owner, first) == [1]
    assert fix_pointer.pointed(owner, second) == []


def test_a_dropped_ad_stays_in_the_batch_but_shows_nothing() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    finished(session, 21, number=2, picked=10)
    finished(session, 22, number=3, picked=30)
    Job.with_dropped.filter(session=session, number=1).update(dropped_at=at(40))

    assert fix_pointer.pointed(owner, session) == [2]


def test_an_ad_still_being_made_shows_nothing_yet() -> None:
    owner = shop()
    session = chat(owner, 2)
    ad(session, 1, picked=10)
    finished(session, 20, number=2, picked=10)

    assert fix_pointer.pointed(owner, session) == [2]


def test_ending_it_for_one_ad_leaves_the_rest_of_the_batch() -> None:
    owner = shop()
    session = chat(owner, 2)
    for number in (1, 2, 3):
        finished(session, 20 + number, number=number, picked=10)

    fix_pointer.end(owner, session, 1, "marked_fix")
    fix_pointer.end(owner, session, 3, "closed")
    fix_pointer.end(owner, session, 3, "marked_fix")

    assert fix_pointer.pointed(owner, session) == [2]
    assert sorted(FixPointerEnd.objects.values_list("job__number", "how")) == [
        (1, "marked_fix"),
        (3, "closed"),
    ]


def test_an_ad_outside_the_batch_cannot_be_ended() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    finished(session, 21, number=2, picked=20)

    with pytest.raises(fix_pointer.NotPointed):
        fix_pointer.end(owner, session, 2, "closed")
    with pytest.raises(fix_pointer.NotPointed):
        fix_pointer.end(owner, session, 9, "closed")
    with pytest.raises(fix_pointer.NotPointed):
        fix_pointer.end(shop("other@example.com"), session, 1, "closed")
    assert not FixPointerEnd.objects.exists()


def test_staff_the_machine_key_and_another_account_see_nothing() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    machine = User.objects.create_user(username=MACHINE_USERNAME)

    assert fix_pointer.pointed(staff(), session) == []
    assert fix_pointer.pointed(machine, session) == []
    assert fix_pointer.pointed(shop("other@example.com"), session) == []


def api(user: User | None = None) -> APIClient:
    return signed_in_client(user)


def test_the_endpoint_lists_and_ends_and_never_touches_the_chat() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    finished(session, 21, number=2, picked=10)
    messages_before = Message.objects.filter(session=session).count()
    address = f"/api/sessions/{session.pk}/fix-pointer/"

    assert api(owner).get(address).json() == {"ads": [1, 2]}
    ended = api(owner).post(address, {"ad": 1, "how": "closed"}, format="json")
    assert ended.status_code == 204
    assert api(owner).get(address).json() == {"ads": [2]}
    assert api(owner).post(address, {"ad": 1, "how": "closed"}, format="json").status_code == 204
    assert api(owner).post(address, {"ad": 7, "how": "closed"}, format="json").status_code == 404
    assert api(owner).post(address, {"ad": 2, "how": "maybe"}, format="json").status_code == 400
    assert api(owner).post(address, {"ad": "2", "how": "closed"}, format="json").status_code == 400
    assert api(staff()).get(address).json() == {"ads": []}
    assert Message.objects.filter(session=session).count() == messages_before
