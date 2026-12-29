"""What a shop did, told first on its panel (activity/story.py). Each rule is read from made-up
lines and visits, with no chat around it; only what joins tables asks the database."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db.migrations.recorder import MigrationRecorder

from activity import shops, story, timeline
from activity.lines import Line
from activity.models import Row, SharedAnswer, Visit
from chat import messages
from chat.models import Attachment, Message, Session, SharedVideo
from outreach.models import Mailbox, OutreachThread

BEGAN = datetime(2026, 12, 16, 20, 0, tzinfo=UTC)
CHAT = Session(pk=uuid.uuid4(), name="AVERY Wide Leg Jeans")
OTHER = Session(pk=uuid.uuid4(), name="Sky Blue Maxi Dress")
CHATS = {one.pk: one for one in (CHAT, OTHER)}


def at(seconds: float) -> datetime:
    return BEGAN + timedelta(seconds=seconds)


def line(seconds: float, kind: str, label: str = "", by: str = "owner", **more: Any) -> Line:
    return Line(at(seconds), kind, by, label or kind, id=f"{kind}-{seconds}", **more)


def visit(start: float, end: float, how: str = "closed", **more: Any) -> Visit:
    given = {"page": "p1", "device": "computer", "browser": "Chrome"} | more
    return Visit(
        started_at=at(start), last_seen_at=at(end), ended_at=at(end), ended_how=how, **given
    )


def blocks(lines: list[Line], visits: list[Visit] | None = None, **more: Any) -> list[Any]:
    lines = sorted(lines, key=lambda one: one.at)
    return story.blocks(lines, visits or [], chats=CHATS, pages_that_tell={"p1"}, **more)


def told(lines: list[Line], visits: list[Visit] | None = None, **more: Any) -> list[str]:
    """The rows of the only block, as a reader sees them."""
    (block,) = blocks(lines, visits, **more)
    return [
        " ".join(
            part
            for part in (
                one["what"],
                f"“{one['chat']['name']}”" if one["chat"] else "",
                f"“{one['said']}”" if one["said"] else "",
                one["after"],
            )
            if part
        )
        for one in block["rows"]
    ]


def test_a_block_ends_after_ten_minutes_away_and_the_next_says_how_long_that_was() -> None:
    lines = [line(0, "message"), line(60 * 9, "message"), line(60 * 19, "message")]
    newest, oldest = blocks(lines, [visit(60 * 19, 60 * 20)])
    assert (oldest["length_seconds"], oldest["away_seconds"]) == (540, None)
    assert (newest["length_seconds"], newest["away_seconds"]) == (60, 600)
    assert newest["devices"] == ["computer, Chrome"]


def test_how_they_came_and_the_chat_they_opened_are_one_row() -> None:
    lines = [
        line(0, "link_opened", "Opened their own link on a computer in Chrome"),
        line(0.1, "signed_in"),
        line(0.2, "page_loaded"),
        line(0.3, "visit_started"),
        line(0.4, "chat_shown", session=CHAT.pk),
        line(20, "chat_shown", session=CHAT.pk),
        line(30, "chat_shown", session=OTHER.pk),
    ]
    assert told(lines) == [
        "Came in by their own link, opened the chat “AVERY Wide Leg Jeans”",
        "Opened the chat “Sky Blue Maxi Dress”",
    ]


def test_what_was_said_is_told_with_its_words_and_files() -> None:
    long = "**Perfect!** " + "word " * 60
    lines = [
        line(0, "message", "Sent a message with 1 file", message=1),
        line(5, "message", "Sent a message with 2 files", message=2),
        line(10, "agent_said", by="app", message=3),
        line(20, "message", "Sent a message, written by julian@example.com", "staff", message=4),
        line(30, "fixes_sent", "Sent 2 fixes on Ad 1", message=5),
    ]
    said = {
        1: story.Said("video", photos=1),
        2: story.Said("", photos=1, videos=2),
        3: story.Said(long),
        4: story.Said("I fixed it", staff="julian@example.com"),
        5: story.Said("Slower"),
    }
    (block,) = blocks(lines, said=said)
    agent = block["rows"][2]
    assert len(agent["said"]) <= story.CUT and agent["said"].startswith("Perfect! word")
    assert agent["whole"] == long.replace("**", "").strip()
    del said[3]
    assert told(lines, said=said) == [
        "Shop wrote “video” with 1 photo",
        "Shop sent 1 photo and 2 videos",
        "Agent answered",
        "Staff (julian@example.com) wrote “I fixed it”",
        "Shop sent 2 fixes on Ad 1 “Slower”",
    ]


def test_what_staff_wrote_after_they_left_is_no_part_of_a_block() -> None:
    lines = [
        line(0, "message", message=1),
        line(100, "agent_said", by="app", message=2),
        line(4000, "message", by="staff", message=3),
        line(4010, "agent_said", by="app", message=4),
    ]
    said = {1: story.Said("hi"), 2: story.Said("done"), 3: story.Said("x"), 4: story.Said("y")}
    assert told(lines, said=said) == ["Shop wrote “hi”", "Agent answered “done”"]


def test_scrolls_taps_and_short_looks_away_are_left_out() -> None:
    lines = [line(0, "message", text="hi")]
    lines += [line(1, kind) for kind in ("scroll", "seen", "typing", "page_loaded", "files_picked")]
    lines.append(line(2, "click", details={"name": "Send", "area": "Message box"}))
    visits = [visit(0, 10, "hidden", pk=1), visit(20, 30, "hidden", pk=2), visit(95, 99, pk=3)]
    lines += [
        line_of
        for one in visits
        for line_of in (
            Line(
                one.started_at, "visit_started", "owner", "", id=f"visit-{one.pk}-start", page="p1"
            ),
            Line(
                one.ended_at or at(0),
                "visit_ended",
                "owner",
                "",
                id=f"visit-{one.pk}-end",
                page="p1",
            ),
        )
    ]
    # 10 s away, and then 1 min 5 s.
    assert told(lines, visits) == [
        "Shop wrote “hi”",
        "Came to the app",
        "Away from the tab twice, 1 min 15 s in all",
        "Left: closed the page or moved on",
    ]


def press(seconds: float, name: str, **details: Any) -> Line:
    return line(seconds, "click", f"Pressed “{name}”", details={"name": name, **details})


def test_a_press_is_told_only_when_nothing_else_tells_it() -> None:
    lines = [
        press(0, "New chat"),
        line(5, "chat_opened", session=OTHER.pk),
        press(10, "Mark a fix"),
        press(20, "Add your card", area="Offer box"),
        line(20.5, "card_tapped", "Tapped the offer's button"),
        press(30, "Close", area="Offer box"),
        press(40, "Photo you attached (1)", new_tab=True, to="/media/a.jpg"),
        press(50, "New chat"),
    ]
    assert told(lines) == [
        "Started the chat “Sky Blue Maxi Dress”",
        "Pressed “Mark a fix”",
        "Tapped the offer's button",
        "Pressed “Close”",
        "Opened the photo they attached in a new tab",
        "Pressed “New chat”, sent nothing in it",
    ]


def test_the_same_problem_is_one_row_in_a_block() -> None:
    def failed(seconds: float, status: int, times: int, long: float) -> Line:
        path = f"/api/sessions/{CHAT.pk}/{seconds}/"
        details = {"method": "GET", "path": path, "status": status, "times": times, "seconds": long}
        return line(seconds, "failed_call", details=details)

    lines = [
        line(0, "message", text="hi"),
        failed(1, 401, 9, 10),
        failed(2, 401, 15, 41),
        failed(50, 404, 1, 0),
        line(60, "app_error", details={"message": "x is undefined"}),
    ]
    assert told(lines)[1:] == [
        "Problem: the app refused to load the chat 24 times in 42 s (not signed in)",
        "Problem: the app refused to load the chat (not found)",
        "Problem: the app hit an error: x is undefined",
    ]


def test_a_play_says_how_far_it_got_and_an_old_one_reads_as_before() -> None:
    ad = {"what": "finished_ad", "ad": 1, "length": 20.0}
    lines = [
        line(0, "play", details=ad | {"started": True, "furthest": 20.0, "ended": True}),
        line(1, "play", details=ad | {"started": True, "furthest": 8.0, "sound": True}),
        line(2, "play", details=ad | {"started": False}),
        line(3, "play", details=ad | {"started": False, "auto": True}),
        line(4, "play", "Played finished ad 1 to 0:20 of 0:20", details=ad | {"furthest": 20.0}),
    ]
    assert told(lines) == [
        "Played finished ad 1 to the end",
        "Played finished ad 1 to 0:08 of 0:20",
        "Pressed play on finished ad 1, but it never started",
        "Played finished ad 1 to 0:20 of 0:20",
    ]


def test_how_a_block_ended() -> None:
    now = visit(0, 60, "")
    assert told([], [now], live=now) == ["Still here"]
    assert told([], [visit(0, 60, "hidden")]) == ["Left: switched away and didn't come back"]
    # They did something on the sign-in page after the app's page was gone.
    assert told([line(90, "page_shown")], [visit(0, 60, "hidden")]) == ["Left"]
    assert told([line(60, "signed_out")], [visit(0, 60, "signed_out")]) == ["Signed out and left"]


def test_a_block_is_probably_staffs_only_when_every_visit_is() -> None:
    mine = visit(0, 60, by_staff=True)
    assert blocks([], [mine])[0]["by_staff"]
    assert not blocks([], [mine, visit(60, 90)])[0]["by_staff"]


def test_a_block_says_which_other_shop_its_browser_is() -> None:
    known = {"email": "info@other.example", "did": []}
    also = {"b1": [known]}
    assert blocks([], [visit(0, 60, viewer="b1")], also=also)[0]["also"] == [known]
    assert blocks([], [visit(0, 60, viewer="b2")], also=also)[0]["also"] == []
    assert blocks([], [visit(0, 60, viewer="b1", by_staff=True)], also=also)[0]["also"] == []


def shared(kind: Row.Kind, seconds: float, viewer: str = "b1", **said: Any) -> Row:
    details = {"device": "phone"} | said
    return Row(kind=kind, at=at(seconds), viewer=viewer, details=details)


def test_a_sent_video_says_what_each_browser_did_with_it() -> None:
    ended: dict[str, Any] = {"furthest": 15.0, "length": 15.0, "ended": True}
    rows = [
        shared(Row.Kind.SHARED_LOCKED, 95, "b2"),
        shared(Row.Kind.SHARED_PLAY, 91, "b2", furthest=5.0, length=15.0),
        shared(Row.Kind.SHARED_OPENED, 90, "b2", device="computer"),
        shared(Row.Kind.SHARED_DOWNLOAD, 40),
        shared(Row.Kind.SHARED_PLAY, 20, **ended),
        shared(Row.Kind.SHARED_PLAY, 3, **ended),
        shared(Row.Kind.SHARED_OPENED, 1),
        shared(Row.Kind.SHARED_STAY, 0),
    ]
    answer = SharedAnswer(viewer="b1", answer="yes", text="so nice", answered_at=at(50))
    first, second = story.sent_video(rows, [answer], None)["people"]
    assert (first["opened_at"], first["device"], first["to_the_end"]) == (at(1), "phone", True)
    assert first["watched"] == "watched to the end"
    assert first["did"] == [
        "played twice",
        "downloaded",
        "answered “Yes, I'd post it”",
        "wrote “so nice”",
    ]
    assert second["watched"] == "watched to 0:05 of 0:15"
    assert second["did"] == ["pressed Download and was asked for a card"]


def test_a_sent_video_nobody_opened_says_so_only_when_it_can_be_known() -> None:
    assert story.sent_video([], [], None)["not_opened"] == "Not opened"
    unknown = story.sent_video([], [], "Not recorded before Dec 16, 12:00 PM PT.")
    assert unknown["not_opened"] == "No open known. Not recorded before Dec 16, 12:00 PM PT."


# --- What joins tables ----------------------------------------------------------------------


@pytest.fixture
def julian() -> User:
    MigrationRecorder.Migration.objects.filter(app="activity").update(applied=BEGAN)
    return User.objects.create_user("julian@example.com", "julian@example.com", is_staff=True)


def sent_to(email: str, by: User) -> SharedVideo:
    """An ad emailed to this shop."""
    box, _ = Mailbox.objects.get_or_create(kind=Mailbox.Kind.INSTANTLY)
    thread = OutreachThread.objects.create(
        mailbox=box, external_id=email, shop_email=email, shop_name=email.split("@")[1]
    )
    session = Session.objects.create(owner=by, name=email)
    shown = messages.add(
        session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, f"{email}.mp4", ad=1)],
    )
    link = SharedVideo.objects.create(attachment=shown.attachments.get(), made_by=by, made_at=at(1))
    text = f"https://app.example/watch/{link.token}"
    thread.messages.create(external_id=email, sender="julian", text=text, at=at(2))
    return link


@pytest.mark.django_db
def test_a_browser_of_two_shops_is_told_on_the_shops_own_page(julian: User) -> None:
    """The email of one shop carried another's start link."""
    link = sent_to("info@libas.example", julian)
    sent_to("hello@pearls.example", julian)
    pearls = User.objects.create_user("hello@pearls.example", date_joined=at(3))
    libas = User.objects.create_user("info@libas.example", date_joined=at(399))
    about = {"last_seen_at": at(400), "device": "computer", "browser": "Chrome", "viewer": "b1"}
    Visit.objects.create(user=pearls, page="p1", started_at=at(100), **about)
    Visit.objects.create(user=libas, page="p2", started_at=at(400), **about)
    Row.objects.create(
        kind=Row.Kind.SHARED_OPENED,
        at=at(50),
        shared_video=link,
        session=link.attachment.message.session,
        viewer="b1",
    )
    found = shops.one("shop:hello@pearls.example", "https://app.example/")
    assert found is not None
    (video,) = found["story"]["videos"]
    assert (video["sent_at"], video["emailed"], video["not_opened"]) == (at(2), True, "Not opened")
    assert found["story"]["blocks"][0]["also"] == [
        {
            "email": "info@libas.example",
            "did": [
                {"what": "opened the Ad 1 you sent that shop", "at": at(50)},
                {"what": "made that account", "at": at(399)},
            ],
        }
    ]


@pytest.mark.django_db
def test_a_message_staff_wrote_in_a_shops_chat_is_not_the_shops(julian: User) -> None:
    shop = User.objects.create_user("hello@pearls.example")
    session = Session.objects.create(owner=shop, name="Jeans")
    messages.add(session, role=Message.Role.USER, text="I fixed it", sent_by=julian)
    found = timeline.gathered(shop)
    (wrote,) = [one for one in found.lines if one.kind == "message"]
    assert (wrote.by, wrote.label) == (
        "staff",
        "Sent a message, written by julian@example.com",
    )
    first_message = next(one for one in found.person.steps if one.key == "first_message")
    assert first_message.at is None
