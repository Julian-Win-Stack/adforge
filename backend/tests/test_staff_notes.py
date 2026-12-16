"""Staff notes (#1749): one private text per chat, read and written by staff only."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from chat.api import SessionSerializer
from chat.models import Session, StaffNote
from jobs.models import Job, ProducedItem, Product

from .conftest import shop_owner, signed_in_client

pytestmark = pytest.mark.django_db


def staff() -> User:
    return User.objects.create_user(username="julian@adforge.test", is_staff=True)


def chat(name: str = "Copper cuff", owner: User | None = None) -> Session:
    return Session.objects.create(name=name, owner=owner)


def test_staff_save_a_note_and_read_it_back() -> None:
    julian = staff()
    client = signed_in_client(julian)
    one = chat(owner=shop_owner())

    empty = client.get(f"/api/sessions/{one.pk}/notes/")
    assert empty.status_code == 200
    assert empty.json() == {"text": "", "status": "", "updated_at": None}

    saved = client.put(
        f"/api/sessions/{one.pk}/notes/", {"text": "Ad 2: clasp wrong."}, format="json"
    )
    assert saved.status_code == 200
    assert saved.json()["text"] == "Ad 2: clasp wrong."
    assert saved.json()["updated_at"] is not None

    read = client.get(f"/api/sessions/{one.pk}/notes/").json()
    assert read["text"] == "Ad 2: clasp wrong."
    assert StaffNote.objects.get(session=one).updated_by == julian

    client.put(f"/api/sessions/{one.pk}/notes/", {"text": "Fixed wording."}, format="json")
    assert StaffNote.objects.filter(session=one).count() == 1


def test_an_account_that_is_not_staff_is_refused_everywhere() -> None:
    owner = shop_owner()
    one = chat(owner=owner)
    client = signed_in_client(owner)

    assert client.get(f"/api/sessions/{one.pk}/notes/").status_code == 403
    put = client.put(f"/api/sessions/{one.pk}/notes/", {"text": "mine"}, format="json")
    assert put.status_code == 403
    assert client.get("/api/notes/").status_code == 403
    assert not StaffNote.objects.exists()


def test_a_hidden_chat_has_no_notes() -> None:
    one = chat()
    one.deleted_at = timezone.now()
    one.save()

    assert signed_in_client(staff()).get(f"/api/sessions/{one.pk}/notes/").status_code == 404


def test_a_save_with_neither_text_nor_status_is_refused() -> None:
    one = chat()

    answer = signed_in_client(staff()).put(f"/api/sessions/{one.pk}/notes/", {}, format="json")

    assert answer.status_code == 400


def test_the_list_skips_blank_notes_and_puts_the_newest_first() -> None:
    owner = shop_owner()
    older, newer, blank, unowned = (
        chat("Older", owner),
        chat("Newer", owner),
        chat("Blank", owner),
        chat("Nobody's"),
    )
    now = timezone.now()
    StaffNote.objects.create(session=older, text="old fault")
    StaffNote.objects.create(session=newer, text="new fault")
    StaffNote.objects.create(session=blank, text="  \n ")
    StaffNote.objects.create(session=unowned, text="no owner")
    # auto_now sets the time on save; set it apart by hand.
    StaffNote.objects.filter(session=older).update(updated_at=now - timedelta(hours=2))
    StaffNote.objects.filter(session=unowned).update(updated_at=now - timedelta(hours=1))
    StaffNote.objects.filter(session=newer).update(updated_at=now)

    listed = signed_in_client(staff()).get("/api/notes/").json()

    assert [row["name"] for row in listed] == ["Newer", "Nobody's", "Older"]
    assert listed[0] == {
        "session": str(newer.pk),
        "name": "Newer",
        "owner_email": "owner@shop.test",
        "text": "new fault",
        "status": "",
        "updated_at": listed[0]["updated_at"],
    }
    assert listed[1]["owner_email"] is None


def test_the_list_leaves_out_hidden_chats() -> None:
    gone = chat()
    gone.deleted_at = timezone.now()
    gone.save()
    StaffNote.objects.create(session=gone, text="fault")

    assert signed_in_client(staff()).get("/api/notes/").json() == []


def test_the_machine_key_reads_the_list(settings: Settings) -> None:
    StaffNote.objects.create(session=chat(), text="fault")
    settings.ADFORGE_MACHINE_KEY = "the-right-key"

    listed = APIClient(HTTP_AUTHORIZATION="Bearer the-right-key").get("/api/notes/")

    assert listed.status_code == 200
    assert [row["text"] for row in listed.json()] == ["fault"]


def test_a_chat_never_carries_its_note() -> None:
    one = chat()
    StaffNote.objects.create(session=one, text="private")

    assert "private" not in str(SessionSerializer(one).data)
    assert not {"note", "notes", "staff_note"} & set(SessionSerializer(one).data)


def test_staff_see_each_chats_fix_status_in_the_list_and_an_owner_sees_no_key() -> None:
    owner = shop_owner()
    fixing, plain, fixed = chat("Fixing", owner), chat("Plain", owner), chat("Fixed", owner)
    StaffNote.objects.create(session=fixing, text="clasp", status=StaffNote.Status.FIXING)
    StaffNote.objects.create(session=fixed, status=StaffNote.Status.FIXED)
    ProducedItem.objects.create(
        job=Job.objects.create(
            session=fixed, product=Product.objects.create(product_url="https://s.test/p")
        ),
        kind=ProducedItem.Kind.FINISHED_AD,
        file="ad_fixed.mp4",
    )

    listed = signed_in_client(staff()).get("/api/sessions/").json()

    assert {row["name"]: row["fix_status"] for row in listed} == {
        "Fixing": "fixing",
        "Plain": None,
        "Fixed": "fixed",
    }
    # How many ads staff can copy share links of from the row (#1755).
    assert {row["name"]: row["copyable_ads"] for row in listed} == {
        "Fixing": 0,
        "Plain": 0,
        "Fixed": 1,
    }
    assert "clasp" not in str(listed)
    for row in signed_in_client(owner).get("/api/sessions/").json():
        assert "fix_status" not in row
        assert "copyable_ads" not in row
    assert StaffNote.objects.filter(session=plain).count() == 0


def test_the_list_asks_for_notes_in_the_same_query() -> None:
    owner = shop_owner()
    julian = signed_in_client(staff())
    for number in range(3):
        StaffNote.objects.create(session=chat(f"Chat {number}", owner), status="fixing")
    with CaptureQueriesContext(connection) as three:
        julian.get("/api/sessions/")
    for number in range(3):
        StaffNote.objects.create(session=chat(f"More {number}", owner), status="fixed")
    with CaptureQueriesContext(connection) as six:
        julian.get("/api/sessions/")

    assert len(six) == len(three)


def test_a_status_alone_keeps_the_text_and_text_alone_keeps_the_status() -> None:
    one = chat()
    client = signed_in_client(staff())
    url = f"/api/sessions/{one.pk}/notes/"
    client.put(url, {"text": "clasp wrong"}, format="json")

    answer = client.put(url, {"status": "fixing"}, format="json").json()
    assert (answer["text"], answer["status"]) == ("clasp wrong", "fixing")

    answer = client.put(url, {"text": "clasp fixed"}, format="json").json()
    assert (answer["text"], answer["status"]) == ("clasp fixed", "fixing")
    assert client.get(url).json()["status"] == "fixing"


def test_a_status_that_is_not_one_of_the_three_is_refused() -> None:
    one = chat()

    answer = signed_in_client(staff()).put(
        f"/api/sessions/{one.pk}/notes/", {"status": "done"}, format="json"
    )

    assert answer.status_code == 400
    assert not StaffNote.objects.exists()


def test_the_notes_list_carries_a_chat_with_only_a_status() -> None:
    StaffNote.objects.create(session=chat("Only status"), status=StaffNote.Status.FIXED)

    listed = signed_in_client(staff()).get("/api/notes/").json()

    assert [(row["name"], row["text"], row["status"]) for row in listed] == [
        ("Only status", "", "fixed")
    ]


def test_a_blank_status_clears_it() -> None:
    one = chat()
    StaffNote.objects.create(session=one, text="clasp", status=StaffNote.Status.FIXED)
    client = signed_in_client(staff())

    answer = client.put(f"/api/sessions/{one.pk}/notes/", {"status": ""}, format="json").json()

    assert (answer["text"], answer["status"]) == ("clasp", "")
    assert client.get("/api/sessions/").json()[0]["fix_status"] is None
