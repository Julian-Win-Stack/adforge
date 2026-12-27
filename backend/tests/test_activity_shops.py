"""Staff's Shops tab (activity/shops.py): one row per shop with how far it got with the videos
it was sent, the count of shops at each step, and everything about one shop. Each case is a
made-up shop, read by calling the functions directly."""

import itertools
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test.utils import CaptureQueriesContext
from pytest_django import Settings

from activity import shops, staff_looks
from activity.models import Row, SharedAnswer, StaffViewer, Visit
from chat import messages
from chat.models import Attachment, Message, Session, SharedVideo
from jobs.models import Product
from outreach.models import Draft, Mailbox, OutreachThread, ShopLink

from .conftest import signed_in_client

pytestmark = pytest.mark.django_db

BEGAN = datetime(2026, 12, 16, 20, 0, tzinfo=UTC)
SHOP, WHO, LAPTOP = "shop:tom@oakridge.example", "viewer-phone", "viewer-laptop"
YES = SharedAnswer.Answer.YES
OPENED, PLAY = Row.Kind.SHARED_OPENED, Row.Kind.SHARED_PLAY
_number = itertools.count(1)


@pytest.fixture(autouse=True)
def julian() -> User:
    """Everything was recorded from BEGAN on."""
    MigrationRecorder.Migration.objects.filter(app="activity").update(applied=BEGAN)
    return User.objects.create_user("julian@example.com", "julian@example.com", is_staff=True)


def at(minutes: float) -> datetime:
    return BEGAN + timedelta(minutes=minutes)


def thread(
    name: str = "Oakridge Boards", email: str = "tom@oakridge.example", **given: Any
) -> OutreachThread:
    box, _ = Mailbox.objects.get_or_create(kind=given.pop("box", Mailbox.Kind.INSTANTLY))
    return OutreachThread.objects.create(
        mailbox=box,
        external_id=f"t{next(_number)}",
        shop_email=email,
        shop_name=name,
        website=email.split("@")[1],
        open_url="https://mail.example/t",
    )


def video(owner: User, *sent_in: OutreachThread, by: User | None = None, **given: Any) -> Any:
    """A shared link to an ad of a chat of `owner`'s, emailed in these threads."""
    session = given.get("session") or Session.objects.create(owner=owner, name="Glazed planter")
    ad = given.get("ad", 1)
    message = messages.add(
        session,
        role=Message.Role.AGENT,
        text="Here is your ad.",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, f"ads/{ad}.mp4")],
    )
    Attachment.objects.filter(message=message).update(ad=ad)
    made = SharedVideo.objects.create(
        attachment=message.attachments.get(), made_by=by or owner, made_at=at(given.get("made", 1))
    )
    for one in sent_in:
        text = f"https://app.example/watch/{made.token}"
        one.messages.create(
            external_id=f"m{next(_number)}", sender="julian", text=text, at=at(given.get("sent", 2))
        )
    return made


def on_its_site(owner: User) -> Session:
    """A chat about a product on oakridge.example."""
    session = Session.objects.create(owner=owner, name="Maple board")
    Product.objects.create(session=session, product_url="https://oakridge.example/products/maple")
    return session


def did(kind: Row.Kind, link: SharedVideo, minutes: float, viewer: str = WHO, **said: Any) -> Row:
    return Row.objects.create(
        kind=kind,
        at=at(minutes),
        shared_video=link,
        session=link.attachment.message.session,
        viewer=viewer,
        page=said.pop("page", ""),
        details={"device": "phone", "browser": "Safari"} | said,
    )


def played(link: SharedVideo, to: float, minutes: float = 4, viewer: str = WHO, **said: Any) -> Row:
    return did(PLAY, link, minutes, viewer, **({"furthest": to, "length": 20.0} | said))


def answered(link: SharedVideo, text: str = "", viewer: str = WHO) -> SharedAnswer:
    return SharedAnswer.objects.create(
        shared_video=link, viewer=viewer, answer=YES, text=text, answered_at=at(6)
    )


def account(email: str) -> User:
    return User.objects.create_user(email, email)


def rows() -> dict[str, dict[str, Any]]:
    return {row["key"]: row for row in shops.everything()["shops"]}


def row(key: str = SHOP) -> dict[str, Any]:
    return rows()[key]


def opened(key: str = SHOP) -> dict[str, Any]:
    found = shops.one(key, "https://app.example/")
    assert found is not None
    return found


def video_words(key: str = SHOP) -> str:
    line = row(key)["video"]
    return " · ".join([line["words"], *line["more"]])


def test_a_shop_that_did_it_all_is_in_every_group_of_it(julian: User) -> None:
    link = video(julian, thread())
    video(julian, OutreachThread.objects.get(), ad=2)
    did(OPENED, link, 3)
    played(link, 20, ended=True)
    did(Row.Kind.SHARED_DOWNLOAD, link, 5)
    answered(link, "Can the logo be bigger?")
    account("Tom@oakridge.example")

    found = shops.everything()

    (one,) = found["shops"]
    assert one["groups"] == [
        *("sent", "opened", "watched", "end", "downloaded"),
        *("saw_question", "answered", "watched_in_app", "in_app"),
    ]
    assert found["counts"] == dict.fromkeys(one["groups"], 1) | {
        "all": 1,
        "part": 0,
        "watched_no_app": 0,
    }
    assert one["facts"] == ["tom@oakridge.example", "2 videos", "sent Dec 16"]
    assert video_words() == "Watched to the end · 1 of 2 videos · downloaded"
    assert one["note"]["words"] == "Answered: Yes, I'd post it · “Can the logo be bigger?”"
    assert one["app"] == {"words": "In the app · stopped at ", "bold": "Signed up"}
    assert "glazed planter" in one["search"] and "oakridge.example" in one["search"]


def test_two_people_who_stopped_partway_say_the_furthest(julian: User) -> None:
    link = video(julian, thread())
    played(link, 4, 4)
    played(link, 9, 5, LAPTOP)
    did(Row.Kind.SHARED_ASKED, link, 6, LAPTOP)

    one = row()

    assert one["groups"] == ["sent", "opened", "watched", "part", "saw_question", "watched_no_app"]
    assert video_words() == "Watched 0:09 of 0:20 · 2 people"
    assert (one["video"]["furthest"], one["video"]["length"]) == (9, 20)
    assert one["note"]["words"] == "Saw the question, didn't answer"
    assert one["app"]["words"] == "Not in the app"


def test_a_step_in_the_feedback_box_is_a_line_and_not_the_question_seen(julian: User) -> None:
    link = video(julian, thread())
    did(OPENED, link, 3)
    did(Row.Kind.SHARED_ASKED, link, 4, step="unpicked", **{"from": "yes"})
    did(Row.Kind.SHARED_ASKED, link, 5, step="writing", box="own_words", video_at=7)

    assert "saw_question" not in row()["groups"]
    (person,) = opened()["videos"][0]["people"]
    assert [one["what"] for one in person["rows"]] == [
        "Started writing, didn't send (0:07 into the video)",
        "Unpicked: Yes, I'd post it",
        "opened",
    ]
    states = {one["key"]: one["state"] for one in person["steps"]}
    assert "reached" not in (states["saw_question"], states["answered"])


@pytest.mark.parametrize(("furthest", "group"), [(19.5, "end"), (18.5, "part")])
def test_a_play_that_stops_within_a_second_of_the_end_reached_it(
    julian: User, furthest: float, group: str
) -> None:
    played(video(julian, thread()), furthest, ended=False)
    assert group in row()["groups"]


def test_a_video_that_would_not_play_says_so_until_it_plays(julian: User) -> None:
    link = video(julian, thread())
    did(OPENED, link, 3, page="p1")
    assert (row()["groups"], video_words()) == (["sent", "opened"], "Opened, didn't press play")
    assert row()["note"] is None
    did(Row.Kind.SHARED_PRESSED, link, 4, page="p1")
    assert row()["note"] == {
        "words": "Pressed play on Ad 1, but it never started",
        "warn": True,
    }
    did(Row.Kind.SHARED_FAILED, link, 5, page="p1")
    assert row()["note"]["words"] == "Ad 1 wouldn't load for them"
    (watched,) = [
        one for one in opened()["videos"][0]["people"][0]["steps"] if one["key"] == "watched"
    ]
    assert (watched["state"], watched["words"], watched["warn"]) == (
        "no",
        "The video wouldn't load",
        True,
    )
    played(link, 3, 6, page="p2")
    assert row()["note"] is None


def test_a_video_nobody_opened_says_so_unless_opens_were_not_recorded_yet(julian: User) -> None:
    link = video(julian, thread())
    assert (row()["groups"], video_words()) == (["sent"], "Not opened yet")
    SharedVideo.objects.update(made_at=at(-60))
    assert video_words() == "No open since Dec 16"
    whole = opened()
    assert whole["videos"][0]["not_recorded"] == "Not recorded before Dec 16, 12:00 PM PT."
    assert "Opens before Dec 16, 12:00 PM PT were never recorded." in whole["cant_know"]
    assert whole["videos"][0]["page"] == f"https://app.example/watch/{link.token}"


def test_a_video_emailed_to_two_shops_is_a_row_of_its_own(julian: User) -> None:
    link = video(
        julian,
        thread("Moss Garden Pots", "kai@moss.example"),
        thread("Fern & Clay", "mia@fern.example"),
    )
    played(link, 14)
    key = f"chat:{link.attachment.message.session_id}"

    found = rows()

    assert set(found) == {key}
    assert found[key]["name"] == "Chat “Glazed planter”"
    assert found[key]["reason"] == "Sent to 2 shops: Moss Garden Pots, Fern & Clay"
    assert found[key]["groups"] == ["sent", "opened", "watched", "part"]
    assert found[key]["app"]["words"] == "Not known"
    assert "fits more than one shop" in opened(key)["no_person"]


def test_a_watcher_of_two_shops_video_who_is_one_of_them_is_no_other_shop(julian: User) -> None:
    link = video(julian, thread(), thread("Fern", "mia@fern.example"))
    did(OPENED, link, 3)
    tom = account("tom@oakridge.example")
    Visit.objects.create(user=tom, page="p1", device="phone", browser="Safari", viewer=WHO)

    whole = opened(f"chat:{link.attachment.message.session_id}")

    (person,) = whole["videos"][0]["people"]
    assert person["who"]["words"] == "is tom@oakridge.example in the app"


def test_a_video_from_a_shops_own_chat_emailed_to_another_too_is_neithers(julian: User) -> None:
    tom = account("tom@oakridge.example")
    link = video(tom, thread(), thread("Fern", "mia@fern.example"), by=julian)
    played(link, 20, ended=True)

    found = rows()

    assert found[f"chat:{link.attachment.message.session_id}"]["groups"][0] == "sent"
    assert found[SHOP]["groups"] == ["in_app"]


def test_a_chat_that_fits_two_shops_but_was_emailed_to_neither_says_so(julian: User) -> None:
    thread()
    thread("Oak Two", "ann@oakridge.example")
    named = on_its_site(julian)
    did(OPENED, video(julian, session=named), 3)
    assert row(f"chat:{named.pk}")["reason"] == "Fits 2 shops: Oakridge Boards, Oak Two"


def test_a_video_only_a_draft_holds_is_not_sent(julian: User) -> None:
    of = thread()
    named = on_its_site(julian)
    link = video(julian, session=named)
    draft = Draft.objects.create(
        thread=of,
        kind=Draft.Kind.VIDEO_READY,
        videos=[{"file": "ads/1.mp4", "link": f"https://app.example/watch/{link.token}"}],
    )
    assert rows() == {}
    did(OPENED, link, 3)
    assert row()["groups"] == ["sent", "opened"]
    Row.objects.all().delete()
    Draft.objects.filter(pk=draft.pk).update(state=Draft.State.SENT)
    assert row()["groups"] == ["sent"]


def test_marking_a_chats_only_viewer_takes_its_row_but_can_be_undone(julian: User) -> None:
    link = video(julian)
    looked = did(OPENED, link, 3)
    key = f"chat:{link.attachment.message.session_id}"
    staff_looks.hide(looked, julian, True)

    found = shops.everything()

    assert (found["shops"], found["left_out"], found["counts"]["sent"]) == ([], 1, 0)
    assert [one["id"] for one in opened(key)["videos"][0]["mine"]] == [looked.pk]
    staff_looks.hide(looked, julian, False)
    assert row(key)["groups"] == ["sent", "opened"]


def test_two_addresses_of_one_account_are_one_shop(julian: User) -> None:
    video(julian, thread("Oakridge Office", "info@oakridge.example"))
    of = thread()
    tom = account("tom@oakridge.example")
    ShopLink.objects.create(
        thread=OutreachThread.objects.get(shop_email="info@oakridge.example"),
        shop_name="Oakridge Office",
        email="info@oakridge.example",
        account=tom,
    )
    played(video(julian, of, ad=2), 9)

    found = shops.everything()

    (one,) = found["shops"]
    assert (one["key"], one["account"]) == ("shop:info@oakridge.example", tom.pk)
    assert (found["counts"]["in_app"], found["counts"]["watched_no_app"]) == (1, 0)
    assert one["facts"][1] == "2 videos" and "tom@oakridge.example" in one["search"]


def test_an_own_link_with_no_thread_and_no_account_has_its_own_row() -> None:
    own = ShopLink.objects.create(shop_name="Fern", email="mia@fern.example", sent_at=at(1))
    one = row(f"link:{own.pk}")
    assert (one["name"], one["app"]["bold"]) == ("Fern", "sent")


def test_videos_of_no_shop_that_nobody_opened_are_only_counted(julian: User) -> None:
    seen, _ = video(julian), video(julian)
    did(OPENED, seen, 3)

    found = shops.everything()

    (one,) = found["shops"]
    assert one["reason"] == "No email thread found for this chat"
    assert (found["left_out"], found["counts"]["sent"]) == (1, 1)
    assert found["notes"][0] == "1 link with no shop and no views is not shown."


def test_two_threads_with_one_email_are_one_shop(julian: User) -> None:
    gmail = Mailbox.objects.create(kind=Mailbox.Kind.GMAIL, address="julian@mail.example")
    video(julian, thread())
    second = thread(email="TOM@oakridge.example")
    OutreachThread.objects.filter(pk=second.pk).update(mailbox=gmail)
    video(julian, second, sent=30)
    # Emailed in neither: its product's site fits both threads, which are one shop.
    named = on_its_site(julian)
    video(julian, session=named)

    found = rows()

    assert list(found)[0] == SHOP and found[SHOP]["facts"][1] == "3 videos"
    # The thread the last video went in is the one its row opens.
    assert found[SHOP]["shop"]["thread"]["from"] == "Gmail, julian@mail.example"
    assert [one["from"] for one in opened()["threads"]] == [
        "Instantly",
        "Gmail, julian@mail.example",
    ]


def test_an_account_no_one_wrote_to_has_its_own_row() -> None:
    dana = account("dana@northfork.example")
    one = row(f"account:{dana.pk}")
    assert (one["name"], one["groups"]) == ("dana@northfork.example", ["in_app"])
    assert video_words(f"account:{dana.pk}") == "No video sent"


def test_a_link_the_shop_made_itself_is_no_video_we_sent(julian: User) -> None:
    of = thread()
    tom = account("tom@oakridge.example")
    own = video(tom)
    played(own, 20, ended=True)
    assert row()["groups"] == ["in_app"]
    # One staff made in the shop's own chat is.
    video(tom, by=julian, ad=2)
    assert row()["groups"] == ["sent", "in_app"]

    whole = opened(f"account:{tom.pk}")

    assert whole["key"] == SHOP
    assert [one["name"] for one in whole["videos"]] == ["Ad 2"]
    (mine,) = whole["own_videos"]
    assert (mine["name"], mine["people"], mine["watched"]) == ("Ad 1", 1, "To the end")
    # Emailed later, as its link is used again: a video we sent.
    text = f"https://app.example/watch/{own.token}"
    of.messages.create(external_id="v", sender="julian", text=text, at=at(8))
    assert row()["groups"] == ["sent", "opened", "watched", "end", "watched_in_app", "in_app"]


def test_staffs_own_looks_count_nowhere_and_wait_for_undo(julian: User) -> None:
    link = video(julian, thread())
    looked = did(OPENED, link, 3, "julians-browser")
    played(link, 20, 4, "julians-browser", ended=True)
    answered(link, viewer="julians-browser")
    StaffViewer.objects.create(viewer="julians-browser")
    pressed = did(OPENED, link, 5, "")
    staff_looks.hide(pressed, julian, True)

    assert row()["groups"] == ["sent"]
    (shown,) = opened()["videos"]
    assert (shown["people"], shown["not_told_apart"], shown["said"]) == ([], None, "not opened yet")
    assert {one["id"] for one in shown["mine"]} >= {looked.pk, pressed.pk}
    assert len(shown["mine"]) == 3


def test_rows_from_before_people_were_told_apart_are_no_person(julian: User) -> None:
    link = video(julian, thread())
    did(OPENED, link, 3, "")
    did(OPENED, link, 4, "")
    assert "opened" in row()["groups"]
    (shown,) = opened()["videos"]
    assert (shown["people"], len(shown["not_told_apart"]["rows"])) == ([], 2)
    assert shown["not_told_apart"]["words"] == "Before Dec 16, people were not told apart"


def test_a_shop_opens_with_each_persons_steps(julian: User) -> None:
    link = video(julian, thread(), ad=2)
    video(julian, OutreachThread.objects.get(), ad=1)
    saw = BEGAN + timedelta(minutes=10)
    MigrationRecorder.Migration.objects.filter(name="0010_shared_asked").update(applied=saw)
    did(OPENED, link, 3)
    played(link, 20, 4, ended=True)
    played(link, 5, 5)
    answered(link)
    did(OPENED, link, 7, LAPTOP)
    did(OPENED, link, 12, "late")

    whole = opened()

    # Both went in one email, so in their ads' order.
    first, second = whole["videos"]
    assert (first["name"], first["said"]) == ("Ad 1", "not opened yet")
    assert (second["name"], second["said"]) == ("Ad 2", "3 people opened it")
    one, laptop, late = second["people"]
    assert [step["state"] for step in one["steps"]] == [
        *("reached", "reached", "no", "reached", "reached")
    ]
    assert one["steps"][1]["words"] == "To the end · 2 plays"
    assert one["answer"] == {"words": "Yes, I'd post it", "text": ""}
    assert one["rows"][0]["what"] == "played to 0:05 of 0:20"
    assert [laptop["steps"][3]["state"], late["steps"][3]["state"]] == ["unknown", "no"]
    assert any(said.startswith("Whether they saw the question") for said in whole["cant_know"])
    assert whole["no_person"] == "No account and no link of their own yet."


def test_a_person_is_named_only_by_what_proves_it(julian: User) -> None:
    link = video(julian, thread())
    did(OPENED, link, 3)

    def who() -> list[str | None]:
        people = opened()["videos"][0]["people"]
        return [one["who"]["words"] if one["who"] else None for one in people]

    unproven = (
        "The shop has an account, but nothing proves the person who watched is the one who uses it."
    )
    assert who() == [None]
    did(OPENED, link, 5, LAPTOP)
    cant_tell = "can't tell who: a second device, or someone it was forwarded to"
    assert who() == [None, cant_tell]
    own = ShopLink.objects.create(thread=OutreachThread.objects.get(), shop_name="Oakridge Boards")
    Row.objects.create(kind=Row.Kind.LINK_OPENED, at=at(6), shop_link=own, viewer=LAPTOP)
    assert who() == [None, "opened Oakridge Boards' own link"]
    tom, mia = account("tom@oakridge.example"), account("mia@fern.example")
    assert unproven in opened()["cant_know"]
    Visit.objects.create(user=tom, page="p1", device="phone", browser="Safari", viewer=WHO)
    Visit.objects.create(user=mia, page="p2", device="phone", browser="Safari", viewer=LAPTOP)
    assert who() == [
        "is tom@oakridge.example in the app",
        "is mia@fern.example in the app, another shop's account",
    ]


def test_a_shop_is_its_account_else_the_link_it_was_sent() -> None:
    of = thread()
    own = ShopLink.objects.create(thread=of, shop_name="Oakridge", email="x@y.example")
    held = {"sent_at": None, "opened_at": None}

    assert row()["app"] == {"words": "Not in the app · own link ", "bold": "sent"}
    # Another shop typed this shop's address on its own link: that is not this shop.
    typed = User.objects.create_user(username=of.shop_email)
    other = ShopLink.objects.create(
        shop_name="Fern", email=of.shop_email, email_typed=True, account=typed
    )
    assert row()["account"] is None and row(f"account:{typed.pk}")["name"] == "Fern"
    other.delete()
    typed.delete()
    ShopLink.objects.update(opened_at=at(3))
    assert row()["app"]["bold"] == "opened"
    # A link only a draft holds has not reached it, so there is nothing to list yet.
    ShopLink.objects.update(**held)
    assert rows() == {}
    # An account made without the link, on the address Julian wrote to.
    plain = User.objects.create_user(username=of.shop_email.upper())
    assert row()["account"] == plain.pk
    by_link = User.objects.create_user("by-the-link")
    ShopLink.objects.filter(pk=own.pk).update(account=by_link)
    # Nobody drops off the list: the other account is a row of its own.
    assert (row()["account"], set(rows())) == (by_link.pk, {SHOP, f"account:{plain.pk}"})


def test_a_shop_that_only_answered_with_a_letter_is_listed() -> None:
    of = thread()
    of.messages.create(
        external_id="b",
        sender="shop",
        text="B",
        pile="other",
        at=at(9),
        letter="B",
        letter_says="No",
    )
    one = row()
    assert (one["groups"], one["shop"]["thread"]["letter"]["letter"], one["when"]) == (
        [],
        "B",
        at(9),
    )


def test_the_list_asks_no_more_for_more_shops(julian: User) -> None:
    def a_shop(name: str) -> None:
        mail = f"hi@{name}.example"
        link = video(julian, thread(name, mail), ad=1)
        played(link, 9)
        answered(link)
        tom = account(mail)
        played(video(tom), 9)
        did(OPENED, video(julian), 3)

    def asked() -> int:
        with CaptureQueriesContext(
            connection,
        ) as made:
            shops.everything()
        return len(made)

    a_shop("one")
    before = asked()
    a_shop("two")
    a_shop("three")
    assert asked() == before


def test_only_staff_read_the_shops(julian: User, settings: Settings) -> None:
    settings.PUBLIC_APP_URL = "https://app.example/"
    video(julian, thread())
    paths = ["/api/activity/shops/", f"/api/activity/shops/one/?key={SHOP}"]
    staff, shop = signed_in_client(julian), signed_in_client(account("kim@else.example"))
    assert [staff.get(path).status_code for path in paths] == [200, 200]
    assert [shop.get(path).status_code for path in paths] == [403, 403]
    assert staff.get("/api/activity/shops/one/?key=shop:nobody").status_code == 404


def test_a_play_that_never_started_counts_as_its_press(julian: User) -> None:
    sent = video(julian, thread())
    did(Row.Kind.SHARED_OPENED, sent, 3)
    did(Row.Kind.SHARED_PRESSED, sent, 4)
    played(sent, 0, started=False)

    assert "watched" not in row()["groups"]
    assert "never started" in row()["note"]["words"]


def test_a_stay_and_a_press_on_a_shared_page_show_with_the_persons_rows(julian: User) -> None:
    sent = video(julian, thread())
    did(Row.Kind.SHARED_OPENED, sent, 3)
    did(Row.Kind.SHARED_STAY, sent, 4, seconds=20)
    did(Row.Kind.SHARED_CLICK, sent, 5, name="Make an ad", role="link")

    (person,) = opened()["videos"][0]["people"]
    assert [one["what"] for one in person["rows"]] == [
        "pressed “Make an ad”",
        "stayed 20 s on the page",
        "opened",
    ]


def test_a_shop_with_no_account_shows_what_it_did_on_its_own_links_page(julian: User) -> None:
    own = ShopLink.objects.create(shop_name="Oakridge", email="hi@oak.test", opened_at=at(1))
    for minutes in (2, 2.05):
        Row.objects.create(
            kind=Row.Kind.CLICK,
            at=at(minutes),
            shop_link=own,
            page="p",
            details={"name": "Make my ad", "role": "button"},
        )

    (pressed,) = opened(f"link:{own.pk}")["link_page_rows"]

    assert (pressed["label"], pressed["count"], pressed["group"]) == (
        "Before signing in: Pressed “Make my ad” twice, over 3 s",
        2,
        "visitors",
    )
