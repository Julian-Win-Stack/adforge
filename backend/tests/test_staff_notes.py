"""Staff notes (#1749): one private text and any number of statuses per chat, read and written
by staff only."""

import importlib
from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from chat.api import SessionSerializer
from chat.models import Folder, Session, StaffNote, StaffStatus
from jobs.models import Job, ProducedItem, Product

from .conftest import shop_owner, signed_in_client

pytestmark = pytest.mark.django_db

starting = importlib.import_module("chat.migrations.0056_staff_status").STARTING


@pytest.fixture(autouse=True)
def starting_statuses() -> None:
    """The four statuses migration 0056 makes. A test that commits to the database empties
    every table after it, so a test run after one on the same worker makes them again."""
    for position, (_, name, tone) in enumerate(starting):
        StaffStatus.objects.get_or_create(name=name, defaults={"tone": tone, "position": position})


def test_a_new_status_is_grey_once_every_colour_is_taken() -> None:
    for name, tone in [("A", "pink"), ("B", "teal"), ("C", "grey")]:
        StaffStatus.objects.create(name=name, tone=tone, position=9)

    made = signed_in_client(staff()).post("/api/staff-statuses/", {"name": "D"}, format="json")

    assert made.json()["tone"] == "grey"


def staff() -> User:
    return User.objects.create_user(username="julian@adforge.test", is_staff=True)


def chat(name: str = "Copper cuff", owner: User | None = None) -> Session:
    return Session.objects.create(name=name, owner=owner)


def noted(session: Session, *statuses: str, text: str = "") -> StaffNote:
    note = StaffNote.objects.create(session=session, text=text)
    note.statuses.set([named(name) for name in statuses])
    return note


def test_staff_save_a_note_and_read_it_back() -> None:
    julian = staff()
    client = signed_in_client(julian)
    one = chat(owner=shop_owner())

    empty = client.get(f"/api/sessions/{one.pk}/notes/")
    assert empty.status_code == 200
    assert empty.json() == {"text": "", "statuses": [], "updated_at": None}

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
        "statuses": [],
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


def named(name: str) -> StaffStatus:
    return StaffStatus.objects.get(name=name)


def test_the_app_starts_with_four_statuses_in_order() -> None:
    listed = signed_in_client(staff()).get("/api/staff-statuses/").json()

    assert [(row["name"], row["tone"]) for row in listed] == [
        ("Fixing", "amber"),
        ("Fixed", "green"),
        ("Ready to send", "blue"),
        ("Already sent", "violet"),
    ]


def test_staff_add_rename_recolour_and_remove_a_status() -> None:
    client = signed_in_client(staff())

    added = client.post("/api/staff-statuses/", {"name": " Waiting on shop "}, format="json")
    assert added.status_code == 201
    made = added.json()
    assert made["name"] == "Waiting on shop"
    # A new status takes the first colour no other status has, and goes last.
    assert made["tone"] == "pink"
    assert [row["name"] for row in client.get("/api/staff-statuses/").json()][-1] == (
        "Waiting on shop"
    )

    changed = client.patch(
        f"/api/staff-statuses/{made['id']}/", {"name": "Asked shop", "tone": "teal"}, format="json"
    )
    assert changed.status_code == 200
    assert (changed.json()["name"], changed.json()["tone"]) == ("Asked shop", "teal")

    assert client.delete(f"/api/staff-statuses/{made['id']}/").status_code == 204
    assert not StaffStatus.objects.filter(pk=made["id"]).exists()


def test_a_blank_name_an_unknown_colour_or_a_name_taken_is_refused() -> None:
    client = signed_in_client(staff())
    fixed = named("Fixed")

    assert client.post("/api/staff-statuses/", {"name": "  "}, format="json").status_code == 400
    assert client.post("/api/staff-statuses/", {"name": "fixing"}, format="json").status_code == 400
    assert (
        client.post("/api/staff-statuses/", {"name": "New", "tone": "gold"}, format="json")
    ).status_code == 400
    assert (
        client.patch(f"/api/staff-statuses/{fixed.pk}/", {"name": "FIXING"}, format="json")
    ).status_code == 400
    # Renaming a status to its own name in other letters is fine.
    assert (
        client.patch(f"/api/staff-statuses/{fixed.pk}/", {"name": "FIXED"}, format="json")
    ).status_code == 200


def test_an_account_that_is_not_staff_cannot_read_or_change_statuses() -> None:
    client = signed_in_client(shop_owner())
    fixed = named("Fixed")

    assert client.get("/api/staff-statuses/").status_code == 403
    assert client.post("/api/staff-statuses/", {"name": "Mine"}, format="json").status_code == 403
    assert (
        client.patch(f"/api/staff-statuses/{fixed.pk}/", {"name": "x"}, format="json")
    ).status_code == 403
    assert client.delete(f"/api/staff-statuses/{fixed.pk}/").status_code == 403
    assert StaffStatus.objects.count() == 4


def test_removing_a_status_leaves_its_chats_their_text_and_other_statuses() -> None:
    one = chat()
    noted(one, "Fixing", "Fixed", text="clasp")

    signed_in_client(staff()).delete(f"/api/staff-statuses/{named('Fixed').pk}/")

    note = StaffNote.objects.get(session=one)
    assert (note.text, [one.name for one in note.ordered_statuses()]) == ("clasp", ["Fixing"])


def test_staff_see_each_chats_statuses_in_the_list_and_an_owner_sees_no_key() -> None:
    owner = shop_owner()
    fixing, plain, sent = chat("Fixing", owner), chat("Plain", owner), chat("Sent", owner)
    noted(fixing, "Fixing", text="clasp")
    # Given out of the menu's order: the list still follows the menu.
    noted(sent, "Already sent", "Ready to send")
    ProducedItem.objects.create(
        job=Job.objects.create(
            session=sent, product=Product.objects.create(product_url="https://s.test/p")
        ),
        kind=ProducedItem.Kind.FINISHED_AD,
        file="ad_fixed.mp4",
    )

    listed = signed_in_client(staff()).get("/api/sessions/").json()

    assert {row["name"]: row["staff_statuses"] for row in listed} == {
        "Fixing": [named("Fixing").pk],
        "Plain": [],
        "Sent": [named("Ready to send").pk, named("Already sent").pk],
    }
    # How many ads staff can copy share links of from the row (#1755).
    assert {row["name"]: row["copyable_ads"] for row in listed} == {
        "Fixing": 0,
        "Plain": 0,
        "Sent": 1,
    }
    assert "clasp" not in str(listed)
    for row in signed_in_client(owner).get("/api/sessions/").json():
        assert "staff_statuses" not in row
        assert "copyable_ads" not in row
    assert StaffNote.objects.filter(session=plain).count() == 0


def test_the_list_asks_for_notes_in_the_same_query() -> None:
    owner = shop_owner()
    julian = signed_in_client(staff())
    for number in range(3):
        noted(chat(f"Chat {number}", owner), "Fixing")
    with CaptureQueriesContext(connection) as three:
        julian.get("/api/sessions/")
    for number in range(3):
        noted(chat(f"More {number}", owner), "Fixed", "Ready to send")
    with CaptureQueriesContext(connection) as six:
        julian.get("/api/sessions/")

    assert len(six) == len(three)


def test_statuses_alone_keep_the_text_and_text_alone_keeps_the_statuses() -> None:
    one = chat()
    both = [named("Fixing").pk, named("Ready to send").pk]
    client = signed_in_client(staff())
    url = f"/api/sessions/{one.pk}/notes/"
    client.put(url, {"text": "clasp wrong"}, format="json")

    answer = client.put(url, {"statuses": both}, format="json").json()
    assert (answer["text"], answer["statuses"]) == ("clasp wrong", both)

    answer = client.put(url, {"text": "clasp fixed"}, format="json").json()
    assert (answer["text"], answer["statuses"]) == ("clasp fixed", both)
    assert client.get(url).json()["statuses"] == both


def test_a_status_that_was_removed_is_dropped_and_the_rest_saved() -> None:
    one = chat()
    fixing = named("Fixing").pk

    answer = signed_in_client(staff()).put(
        f"/api/sessions/{one.pk}/notes/", {"statuses": [999_999, fixing]}, format="json"
    )

    assert (answer.status_code, answer.json()["statuses"]) == (200, [fixing])


def test_the_notes_list_names_a_chats_statuses() -> None:
    noted(chat("Only status"), "Already sent", "Fixing")

    listed = signed_in_client(staff()).get("/api/notes/").json()

    assert [(row["name"], row["text"], row["statuses"]) for row in listed] == [
        ("Only status", "", ["Fixing", "Already sent"])
    ]


def test_an_empty_list_clears_the_statuses() -> None:
    one = chat()
    noted(one, "Fixing", "Fixed", text="clasp")
    client = signed_in_client(staff())

    answer = client.put(f"/api/sessions/{one.pk}/notes/", {"statuses": []}, format="json").json()

    assert (answer["text"], answer["statuses"]) == ("clasp", [])
    assert client.get("/api/sessions/").json()[0]["staff_statuses"] == []


def test_staff_put_several_statuses_on_a_folder_and_see_them_in_the_list() -> None:
    julian = staff()
    client = signed_in_client(julian)
    round_one = Folder.objects.create(name="Round 1", owner=julian)
    Folder.objects.create(name="Round 2", owner=julian)
    url = f"/api/folders/{round_one.pk}/staff-statuses/"
    # Given out of the menu's order, with an id another page removed.
    sent = [named("Already sent").pk, 999_999, named("Fixing").pk]

    answer = client.put(url, {"statuses": sent}, format="json")

    both = [named("Fixing").pk, named("Already sent").pk]
    assert (answer.status_code, answer.json()) == (200, {"statuses": both})
    listed = client.get("/api/folders/").json()
    assert {row["name"]: row["staff_statuses"] for row in listed} == {
        "Round 1": both,
        "Round 2": [],
    }
    assert client.put(url, {"statuses": []}, format="json").json() == {"statuses": []}


def test_an_owner_cannot_set_or_see_a_folders_statuses() -> None:
    owner = shop_owner()
    theirs = Folder.objects.create(name="Mine", owner=owner)
    theirs.staff_statuses.set([named("Fixing")])
    client = signed_in_client(owner)

    answer = client.put(
        f"/api/folders/{theirs.pk}/staff-statuses/", {"statuses": []}, format="json"
    )

    assert answer.status_code == 403
    assert "staff_statuses" not in client.get("/api/folders/").json()[0]


def test_staff_cannot_set_statuses_on_a_folder_they_cannot_see() -> None:
    theirs = Folder.objects.create(name="Shop's", owner=shop_owner())

    answer = signed_in_client(staff()).put(
        f"/api/folders/{theirs.pk}/staff-statuses/", {"statuses": []}, format="json"
    )

    assert answer.status_code == 404
