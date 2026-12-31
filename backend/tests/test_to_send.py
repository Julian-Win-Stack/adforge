"""The emails to shops that wait on To send (ticket #2020): which chat is for which shop, which
drafts there are, what the model may write, and what Julian's buttons do. The mailbox and the
model are fakes."""

import importlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.apps import apps
from django.contrib.auth.models import User
from django.utils import timezone
from pytest_django import Settings as SettingsWrapper
from rest_framework.test import APIClient

from activity import timeline
from agents.models import ToolCall
from chat import messages
from chat.models import Attachment, Message, Session, StaffNote, StaffStatus
from gateway.fake import FakeModel
from gateway.types import ModelRequest
from jobs.models import Job, ProducedItem, Product, Scene, SceneStep
from outreach import chats, draft_writing, drafts, mailboxes, tasks, to_send_api, writing
from outreach.draft_writing import wrong_with
from outreach.errors import MailboxDown, NotSent
from outreach.models import (
    Draft,
    Mailbox,
    OutreachMessage,
    OutreachThread,
    ShopLink,
    WritingRules,
)
from outreach.newest_words import newest_words

from .conftest import shop_owner, signed_in_client

pytestmark = pytest.mark.django_db

NOW = timezone.now()
THREAD_ID = "kX3vT0sample-Thread_1"
UNIBOX = f"https://app.instantly.ai/app/unibox/{THREAD_ID}?mode=emode_focused"
VIDEO_EMAIL = "Hi Tom,\n\nHere it is: [video link]\n\nCould you try the app? [their link]\n\nJulian"
ANSWER = "Hi,\n\nYou can make your first ad for free.\n\n[their link]\n\nJulian"

starting = importlib.import_module("chat.migrations.0056_staff_status").STARTING


class FakeMail:
    """A mailbox that keeps what is sent through it."""

    def __init__(self) -> None:
        self.sent: list[tuple[OutreachThread, str]] = []
        self.answered: OutreachMessage | None = None
        self.fails: Exception | None = None
        self.while_sending: Callable[[], object] = lambda: None
        self.on_refresh: Callable[[OutreachThread], object] = lambda thread: None

    def check(self, mailbox: Mailbox) -> None: ...

    def refresh(self, thread: OutreachThread) -> None:
        self.on_refresh(thread)

    def sent_since(self, thread: OutreachThread, since: datetime) -> tuple[int, int]:
        return 0, 0

    def reply(
        self, thread: OutreachThread, text: str, to: OutreachMessage | None = None
    ) -> OutreachMessage:
        self.while_sending()
        if self.fails:
            raise self.fails
        self.sent.append((thread, text))
        self.answered = to
        return thread.messages.create(
            external_id=f"sent-{len(self.sent)}", sender="julian", text=text, at=timezone.now()
        )


@pytest.fixture(autouse=True)
def mail(
    monkeypatch: pytest.MonkeyPatch, settings: SettingsWrapper, fake_model: FakeModel
) -> FakeMail:
    settings.PUBLIC_APP_URL = "https://app.example"
    settings.INSTANTLY_API_KEY = ""
    fake = FakeMail()
    monkeypatch.setitem(mailboxes._MAIL, Mailbox.Kind.INSTANTLY, fake)
    monkeypatch.setitem(mailboxes._MAIL, Mailbox.Kind.GMAIL, fake)
    # What is queued runs only when a test calls it.
    for task in (tasks.keep_drafts, tasks.write_draft, tasks.find_shop_link_product):
        monkeypatch.setattr(task, "delay", lambda *given: None)
        monkeypatch.setattr(task, "apply_async", lambda *given, **more: None)
    for position, (_, name, tone) in enumerate(starting):
        StaffStatus.objects.get_or_create(name=name, defaults={"tone": tone, "position": position})
    return fake


@pytest.fixture
def julian() -> User:
    return User.objects.create_user(username="julian@adforge.test", is_staff=True)


@pytest.fixture
def client(julian: User) -> APIClient:
    return signed_in_client(julian)


def a_thread(id: str = THREAD_ID, *, said: str = "Yes please", **more: Any) -> OutreachThread:
    """A shop that answered Julian's first email a day ago."""
    facts = {
        "mailbox": more.pop("mailbox", None) or mailboxes.instantly_mailbox(),
        "shop_name": "Oakridge Boards",
        "shop_email": "tom@oakridge.example",
        "website": "oakridge.example",
        "product_name": "Walnut Serving Board",
        "pile": "yes",
    }
    thread = OutreachThread.objects.create(external_id=id, **{**facts, **more})
    wrote(thread, "I made a video ad of your board. Reply yes", at=NOW - timedelta(days=2))
    thread.messages.create(
        external_id="reply",
        sender="shop",
        text=said,
        at=NOW - timedelta(days=1),
        pile=thread.pile,
    )
    return thread


def wrote(thread: OutreachThread, text: str, at: datetime = NOW) -> OutreachMessage:
    return thread.messages.create(
        external_id=f"julian-{thread.messages.count()}", sender="julian", text=text, at=at
    )


def status(session: Session, *names: str, note: str = "") -> None:
    row, _ = StaffNote.objects.get_or_create(session=session, defaults={"text": note})
    row.statuses.set(StaffStatus.objects.filter(name__in=names))


def a_chat(
    *names: str,
    name: str = f"Oakridge {UNIBOX}",
    ads: int = 1,
    days_ago: int = 0,
    owner: User | None = None,
    page: str = "",
) -> Session:
    """A chat Julian made, with its finished ads and its statuses."""
    session = Session.objects.create(name=name, owner=owner)
    Session.objects.filter(pk=session.pk).update(created_at=NOW - timedelta(days=days_ago))
    if page:
        Product.objects.create(session=session, product_url=page)
    for number in range(1, ads + 1):
        finish(session, number)
    if names:
        status(session, *names)
    return session


def finish(session: Session, number: int, version: int = 1, **more: Any) -> str:
    """An ad of the chat gets a finished video, shown in the chat."""
    job = Job.objects.filter(session=session, number=number).first() or Job.objects.create(
        session=session,
        number=number,
        product=Product.objects.create(product_url="https://unrelated.example/p"),
        **more,
    )
    key = f"{str(session.pk)[:8]}_{number}_v{version}.mp4"
    ProducedItem.objects.create(
        job=job, kind=ProducedItem.Kind.FINISHED_AD, version=version, file=key
    )
    messages.add(
        session,
        role=Message.Role.AGENT,
        text="Here is your ad.",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, key)],
    )
    return key


def the_draft(kind: str = "video_ready") -> Draft | None:
    return Draft.objects.filter(state="waiting", kind=kind).first()


def kept_and_written(
    fake_model: FakeModel,
    *emails: str,
    asked: list[draft_writing.ShopEmailHandoff] | None = None,
) -> Draft:
    """The one draft there should be now, written with what the model says. `asked` gets what
    the model was given."""
    drafts.keep()
    says = iter(emails)

    def answer(request: ModelRequest[Any]) -> dict[str, Any]:
        if asked is not None and isinstance(request.handoff, draft_writing.ShopEmailHandoff):
            asked.append(request.handoff)
        return {"email": next(says)}

    fake_model.answer_unscripted(draft_writing.PURPOSE, answer)
    draft = drafts.due().get()
    draft_writing.write(draft.pk)
    draft.refresh_from_db()
    return draft


def edited(draft: Draft, text: str) -> None:
    """Julian changes the draft as it is now, once it is written."""
    Draft.objects.filter(pk=draft.pk).update(write_due_since=None)
    draft.refresh_from_db()
    drafts.edit(draft.pk, text, shown=draft.text, problem=draft.problem)
    draft.refresh_from_db()


def the_shop_writes(
    thread: OutreachThread, text: str = "And how long?", pile: str = "not_sorted"
) -> OutreachMessage:
    """An email from the shop this moment, not sorted yet."""
    return thread.messages.create(
        external_id=f"shop-{thread.messages.count()}",
        sender="shop",
        text=text,
        at=timezone.now(),
        pile=pile,
    )


def files_of(draft: Draft | None) -> list[str]:
    return [video["file"] for video in draft.videos] if draft else []


def rows(client: APIClient) -> list[dict[str, Any]]:
    answer = client.get("/api/outreach/to-send/")
    assert answer.status_code == 200
    found: list[dict[str, Any]] = answer.json()["rows"]
    return found


# --- The whole way: Ready to send, the draft, Send ---


def test_ready_to_send_writes_the_shops_email_and_send_sends_it_once(
    client: APIClient, julian: User, mail: FakeMail, fake_model: FakeModel
) -> None:
    thread = a_thread()
    session = a_chat("Fixed", ads=2, owner=julian)
    ready = [StaffStatus.objects.get(name=name).pk for name in ("Fixed", "Ready to send")]
    client.put(f"/api/sessions/{session.pk}/notes/", {"statuses": ready}, format="json")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)

    link = ShopLink.objects.get(thread=thread)
    first, second = (video["link"] for video in draft.videos)
    assert first.startswith("https://app.example/watch/") and first != second
    assert draft.text == (
        f"Hi Tom,\n\nHere it is:\n{first}\n{second}\n\n"
        f"Could you try the app? https://app.example/start/{link.token}\n\nJulian"
    )
    [row] = rows(client)
    assert (row["shop"], row["kind"], row["goes_out_on"]) == (
        "Oakridge Boards",
        "video_ready",
        "Instantly",
    )
    assert (row["said"]["text"], row["text"], row["problem"]) == ("Yes please", draft.text, "")
    assert [video["number"] for video in row["chats"][0]["videos"]] == [1, 2]
    # Nobody has the link yet, so Activity shows no "Link sent".
    assert timeline.not_started(timeline.recorded_from()) == []

    address = f"/api/outreach/drafts/{draft.pk}/send/"
    changed = client.post(address, {"text": "something older"}, format="json")
    assert (changed.status_code, mail.sent) == (409, [])
    twice = []
    mail.while_sending = lambda: twice.append(
        client.post(address, {"text": draft.text}, format="json").status_code
    )
    assert client.post(address, {"text": draft.text}, format="json").status_code == 204
    again = client.post(address, {"text": draft.text}, format="json")
    assert (twice, again.status_code) == ([409], 409)
    assert mail.sent == [(thread, draft.text)]

    note = StaffNote.objects.get(session=session)
    assert [one.name for one in note.ordered_statuses()] == ["Fixed", "Already sent"]
    assert len(timeline.not_started(timeline.recorded_from())) == 1
    drafts.keep()
    assert rows(client) == []


# --- Which videos ---


def test_the_newest_video_of_each_ad_that_is_left_goes_in(fake_model: FakeModel) -> None:
    a_thread()
    session = a_chat("Ready to send", ads=0)
    finish(session, 1)
    newest = finish(session, 1, version=2)
    finish(session, 2, dropped_at=NOW)
    other = finish(session, 3)
    assert files_of(kept_and_written(fake_model, VIDEO_EMAIL)) == [newest, other]


def test_a_video_finished_again_only_changes_its_link(fake_model: FakeModel) -> None:
    a_thread()
    session = a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    [before] = draft.videos
    edited(draft, draft.text + "\nPS")
    newest = finish(session, 1, version=2)
    drafts.keep()

    draft.refresh_from_db()
    [after] = draft.videos
    assert after["file"] == newest
    assert after["link"] in draft.text and before["link"] not in draft.text
    assert draft.text.endswith("PS")

    Draft.objects.update(edited_at=None)
    finish(session, 2)  # One more ad changes the words too.
    drafts.keep()
    assert drafts.due().get() == draft


def test_already_sent_or_already_emailed_ads_get_no_draft(fake_model: FakeModel) -> None:
    thread = a_thread()
    session = a_chat("Ready to send", ads=2)
    a_chat("Already sent", days_ago=1, name="No link", page="https://oakridge.example/p")
    one, two = drafts.with_links(chats.of_thread(thread, chats.Shops())[0:1])
    wrote(thread, f"Here is one: {one['link']}.")
    drafts.keep()
    assert files_of(the_draft()) == [two["file"]]
    wrote(thread, f"And two: {two['link']}")
    drafts.keep()
    assert the_draft() is None
    assert StaffNote.objects.get(session=session).statuses.get().name == "Ready to send"


# --- Which shop ---


def gmail_thread(address: str = "julian@inbox.example", **more: Any) -> OutreachThread:
    mailbox, _ = Mailbox.objects.get_or_create(kind="gmail", address=address)
    # Gmail's number for 18c5f0a1b2c3d4e5.
    return a_thread(str(int("18c5f0a1b2c3d4e5", 16)), mailbox=mailbox, **more)


GMAIL_LINK = "https://mail.google.com/mail/?authuser={}#all/18c5f0a1b2c3d4e5"


def matched(session: Session) -> chats.Match:
    return chats.Shops().of(chats.made_by_staff().get(pk=session.pk))


def test_a_chat_is_matched_by_the_link_in_its_name_or_note() -> None:
    instantly, gmail = a_thread(), gmail_thread()
    gmail_thread("other@inbox.example")
    assert matched(a_chat(name=f"redo dark board {UNIBOX}")).thread == instantly.pk
    assert matched(a_chat(name=f"redo dark board {UNIBOX}")).thread == instantly.pk
    named = a_chat(name=f"g3 {GMAIL_LINK.format('julian@inbox.example')}")
    assert matched(named).thread == gmail.pk
    noted = a_chat(name="Board")
    status(noted, note=f"for {UNIBOX}")
    assert matched(noted).thread == instantly.pk
    assert [one.session for one in chats.of_thread(gmail, chats.Shops())] == [named]
    # A link to a thread AdForge hasn't read is never overruled by the product's site.
    unread = a_chat(
        name=UNIBOX.replace("sample", "unread"), page="https://oakridge.example/products/board"
    )
    assert matched(unread) == chats.Match(named=True)


def test_without_a_link_the_products_site_decides_unless_two_shops_fit() -> None:
    thread = a_thread(website="", shop_email="tom@oakridge.example")
    a_thread("public", website="", shop_email="x@gmail.com")
    page = "https://www.shop.oakridge.example/products/board"
    session = a_chat(name="Walnut board", page=page)
    assert matched(session).thread == thread.pk
    assert matched(a_chat(name="Mail", page="https://gmail.com/p")).threads == ()
    assert matched(a_chat(name="Other", page="https://notoakridge.example/p")).threads == ()
    second = a_thread("second")
    assert set(matched(session).threads) == {thread.pk, second.pk}


def test_a_waiting_draft_stays_when_another_thread_with_the_shop_comes_in(
    fake_model: FakeModel, julian: User
) -> None:
    a_thread()
    page = "https://oakridge.example/products/board"
    session = a_chat("Ready to send", name="Oakridge board", owner=julian, page=page)
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    edited(draft, f"{draft.text}\nPS my own words")
    second = gmail_thread()
    drafts.keep()
    kept = the_draft()
    assert kept is not None and (kept.pk, kept.text) == (draft.pk, draft.text)
    # He can still say the ad is for the other one.
    chats.pick_shop(session, second)
    drafts.keep()
    assert [one.thread for one in Draft.objects.filter(state="waiting")] == [second]


def test_an_unmatched_chat_gets_its_draft_once_its_shop_is_picked(client: APIClient) -> None:
    thread = a_thread()
    session = a_chat("Ready to send", name="Walnut board")
    address = f"/api/outreach/chats/{session.pk}/"
    drafts.keep()
    assert client.get(address).json()["chat"]["state"] == "no_shop"
    assert the_draft() is None

    [choice] = client.get("/api/outreach/shops/?q=oakr board").json()["shops"]
    assert client.get("/api/outreach/shops/?q=nobody").json()["shops"] == []
    picked = client.put(address, {"thread": choice["thread"]}, format="json").json()["chat"]
    assert picked["shop"]["thread"] == thread.pk
    drafts.keep()
    assert files_of(the_draft())
    assert client.get(address).json()["chat"]["why"] == "Its email waits on To send."


def test_a_shops_own_chat_is_never_sent_to_it() -> None:
    a_thread()
    a_chat("Ready to send", name="Mine", owner=shop_owner(), page="https://oakridge.example/p")
    drafts.keep()
    assert the_draft() is None


# --- More than one chat ---


def test_an_older_ready_chat_waits_for_a_newer_one_and_then_julian_picks(
    client: APIClient, fake_model: FakeModel
) -> None:
    thread = a_thread()
    older = a_chat("Ready to send", days_ago=3)
    newer = a_chat("Fixing", days_ago=1)
    drafts.keep()
    assert (the_draft(), rows(client)) == (None, [])
    held = client.get(f"/api/outreach/chats/{older.pk}/").json()["chat"]
    assert (held["state"], held["newer"]) == ("held", str(newer.pk))

    status(newer, "Ready to send")
    drafts.keep()
    [row] = rows(client)
    assert (the_draft(), row["kind"]) == (None, "pick")
    shown = [one["session"] for one in row["chats"]]
    assert shown == [str(newer.pk), str(older.pk)]

    address = f"/api/outreach/threads/{thread.pk}/pick/"
    stale = client.post(address, {"chosen": shown[:1], "shown": shown[:1]}, format="json")
    assert stale.status_code == 409
    client.post(address, {"chosen": [str(older.pk)], "shown": shown}, format="json")
    drafts.keep()
    draft = the_draft()
    assert draft and files_of(draft) == [f"{str(older.pk)[:8]}_1_v1.mp4"]
    assert [one["kind"] for one in rows(client)] == ["video_ready"]
    left = client.get(f"/api/outreach/chats/{newer.pk}/").json()["chat"]
    assert left["why"] == "Left out of this shop's email: you picked another chat."

    # Put on afresh, the chat left out counts again: the draft goes and he is asked once more.
    for names in ((), ("Ready to send",)):
        ids = [one.pk for one in StaffStatus.objects.filter(name__in=names)]
        client.put(f"/api/sessions/{newer.pk}/notes/", {"statuses": ids}, format="json")
    drafts.keep()
    assert (the_draft(), [one["kind"] for one in rows(client)]) == (None, ["pick"])


def test_both_chats_go_in_one_email_and_both_are_already_sent(
    client: APIClient, julian: User, mail: FakeMail, fake_model: FakeModel
) -> None:
    thread = a_thread()
    older, newer = a_chat("Ready to send", days_ago=2), a_chat("Ready to send", ads=2)
    both = [newer.pk, older.pk]
    drafts.pick(thread.pk, both, both)
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    assert files_of(draft) == [
        f"{str(newer.pk)[:8]}_1_v1.mp4",
        f"{str(newer.pk)[:8]}_2_v1.mp4",
        f"{str(older.pk)[:8]}_1_v1.mp4",
    ]
    drafts.send(draft.pk, draft.text, julian)
    names = {note.statuses.get().name for note in StaffNote.objects.all()}
    assert (names, len(mail.sent)) == ({"Already sent"}, 1)


def test_each_video_link_is_in_the_email_once(fake_model: FakeModel) -> None:
    a_thread()
    a_chat("Ready to send", ads=2)
    draft = kept_and_written(fake_model, "Two ads:\n[video link]\n[video link]\n\n[their link]")
    one, two = (video["link"] for video in draft.videos)
    assert (draft.problem, draft.text.startswith(f"Two ads:\n{one}\n{two}\n\n")) == ("", True)
    assert draft.text.count("/watch/") == 2


@pytest.mark.parametrize(
    ("written", "links", "shown"),
    [
        ("Ads: [video link] [Video link]", "12", "Ads:\n1\n2"),
        ("a. [video link]\nb. [video link]", "12", "a. 1\nb. 2"),
        ("Main: [video link]\nShorter: [video link][video link]", "123", "Main: 1\nShorter: 2\n3"),
        ("Both: [video link] [video link]\nAgain: [video link]", "12", None),
    ],
)
def test_where_the_video_links_go(written: str, links: str, shown: str | None) -> None:
    text = draft_writing.one_place(written)
    problem = draft_writing.wrong_with(text, [draft_writing.VIDEO_LINK], len(links))
    assert problem == ("" if shown else "The draft has the video link more than once.")
    if shown:
        assert draft_writing._with_links(text, list(links), "", "") == shown


def test_a_video_that_stays_keeps_its_place_when_another_is_swapped(
    fake_model: FakeModel,
) -> None:
    a_thread()
    session = a_chat("Ready to send", ads=2)
    draft = kept_and_written(fake_model, "a. [video link]\nb. [video link]\n[their link]")
    kitchen = draft.videos[1]["link"]
    Job.objects.filter(session=session, number=1).update(dropped_at=NOW)
    finish(session, 3)
    drafts.keep()
    draft.refresh_from_db()
    assert [file[-8:] for file in files_of(draft)] == ["2_v1.mp4", "3_v1.mp4"]
    assert draft.videos[0]["link"] == kitchen
    assert draft.text.startswith(f"a. {draft.videos[1]['link']}\nb. {kitchen}\n")


def test_send_is_locked_while_the_ad_is_being_changed(
    client: APIClient, fake_model: FakeModel, mail: FakeMail
) -> None:
    a_thread()
    session = a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)

    def lock() -> str:
        draft.refresh_from_db()
        says: str = rows(client)[0]["being_changed"]
        return says

    def works(on: bool) -> None:
        Session.objects.filter(pk=session.pk).update(producer_running=on)

    assert lock() == ""
    works(True)
    assert lock() == drafts.BEING_CHANGED
    answer = client.post(
        f"/api/outreach/drafts/{draft.pk}/send/", {"text": draft.text}, format="json"
    )
    assert (answer.status_code, answer.json()["detail"]) == (409, drafts.BEING_CHANGED)
    works(False)  # The change failed, or was paused.
    assert lock() == ""
    newest = finish(session, 1, version=2)  # Its link is not in the email yet.
    assert lock() == drafts.BEING_CHANGED
    drafts.keep()
    assert (lock(), files_of(draft), mail.sent) == ("", [newest], [])

    # `keep` leaves an email that may have gone as it is, so its old video locks nothing.
    finish(session, 1, version=3)
    Draft.objects.update(send_began_at=NOW, send_problem="Instantly didn't say.")
    assert lock() == ""


def test_a_step_that_waits_for_a_worker_locks_send_but_a_lost_one_does_not() -> None:
    session = a_chat("Ready to send")
    draft = Draft.objects.create(thread=a_thread(), kind="video_ready")
    draft.sessions.set([session])
    job = Job.objects.get(session=session)
    step = SceneStep.objects.create(
        scene=Scene.objects.create(job=job, number=1),
        kind=SceneStep.Kind.FILM_SCENE,
        tool_call=ToolCall.objects.create(
            session=session, call_id="film", tool="film_scene", arguments={}
        ),
    )
    locked = []
    for minutes in (4, 61):
        SceneStep.objects.update(seen_at=timezone.now() - timedelta(minutes=minutes))
        locked.append(drafts.being_changed([draft]) == {draft.pk})
    assert locked == [True, False]
    SceneStep.objects.filter(pk=step.pk).update(status="failed", seen_at=timezone.now())
    assert drafts.being_changed([draft]) == set()


def test_video_emails_ready_to_send_are_on_top(client: APIClient) -> None:
    def row(id: str, **more: Any) -> None:
        thread = a_thread(id, shop_name=id, shop_email=f"{id}@shop.example")
        Draft.objects.create(thread=thread, **{"text": "Hi", "kind": "video_ready", **more})

    row("sent-wrong", send_problem="Instantly is down.")
    row("ready")
    row("reply", kind="unclear_reply")
    row("held", problem="The ads changed since you edited this.")
    # Only written again: it keeps its place, as it is ready again within seconds.
    row("writing-again", write_due_since=NOW)
    row("no-words-yet", text="", write_due_since=NOW)
    row("changing", videos=[{"file": "old.mp4", "link": "old"}])
    a_thread("two-chats", shop_name="pick")
    for _ in range(2):
        a_chat("Ready to send", name=UNIBOX.replace(THREAD_ID, "two-chats"))
    shown = [one["shop"] for one in rows(client)]
    ready = ["writing-again", "ready", "sent-wrong"]
    assert shown == [*ready, "pick", "changing", "no-words-yet", "held", "reply"]


def test_drafts_with_a_doubled_link_are_written_again() -> None:
    held = {"problem": "The draft has the video link more than once."}
    swapped = {"text": "C C", "videos": [{"file": "b", "link": "B"}, {"file": "c", "link": "C"}]}

    def draft(id: str, **more: Any) -> int:
        return Draft.objects.create(thread=a_thread(id), kind="video_ready", **more).pk

    again = {draft("held", **held), draft("swapped", **swapped)}
    draft("edited", **held, edited_at=NOW)
    draft("swapped and edited", **swapped, edited_at=NOW)
    draft("may have gone", **swapped, send_began_at=NOW)
    draft("right", **{**swapped, "text": "B C"})
    migration = importlib.import_module("outreach.migrations.0011_doubled_video_links")
    migration.write_again(apps, None)
    assert set(Draft.objects.exclude(write_due_since=None).values_list("pk", flat=True)) == again


def test_a_waiting_draft_goes_when_a_second_chat_becomes_ready(client: APIClient) -> None:
    a_thread()
    a_chat("Ready to send", days_ago=2)
    drafts.keep()
    assert the_draft()
    a_chat("Ready to send")
    drafts.keep()
    assert (the_draft(), rows(client)[0]["kind"]) == (None, "pick")


def ready_and_edited() -> tuple[Session, Draft]:
    """A ready chat whose video email holds Julian's own words, with its link."""
    session = a_chat("Ready to send")
    drafts.keep()
    draft = the_draft()
    assert draft
    videos = drafts.with_links(chats.of_thread(draft.thread, chats.Shops()))
    Draft.objects.filter(pk=draft.pk).update(videos=videos)
    edited(draft, " ".join(["My own words", *(video["link"] for video in videos)]))
    return session, draft


def ready(session: Session, on: bool) -> None:
    status(session, *(["Ready to send"] if on else []))
    drafts.keep()


def test_julians_words_come_back_with_ready_to_send(client: APIClient) -> None:
    a_thread()
    session, draft = ready_and_edited()
    before = rows(client)
    ready(session, False)
    assert rows(client) == []
    assert client.get("/api/outreach/summary/").json()["to_send"] == 0
    assert not drafts.due().exists()
    ready(session, True)
    assert rows(client) == before
    draft.refresh_from_db()
    assert (draft.problem, draft.write_due_since) == ("", None) and draft.edited_at


def test_julians_words_come_back_for_the_ads_as_they_are_now() -> None:
    a_thread()
    session, draft = ready_and_edited()
    ready(session, False)
    newest = finish(session, 1, version=2)
    ready(session, True)
    draft.refresh_from_db()
    [video] = draft.videos
    # The same number of videos: only the link in his words changes.
    assert (video["file"], draft.text) == (newest, f"My own words {video['link']}")
    ready(session, False)
    finish(session, 2)
    ready(session, True)
    draft.refresh_from_db()
    assert draft.text == f"My own words {video['link']}"
    assert (draft.state, draft.problem) == ("waiting", drafts.ADS_CHANGED)


def test_julians_words_say_so_when_he_wrote_to_the_shop_while_they_were_away() -> None:
    thread = a_thread()
    session, draft = ready_and_edited()
    ready(session, False)
    wrote(thread, "One moment", at=timezone.now())
    ready(session, True)
    draft.refresh_from_db()
    assert (draft.state, draft.problem) == ("waiting", drafts.WROTE_SINCE)


def test_words_adforge_wrote_dont_come_back() -> None:
    a_thread()
    session = a_chat("Ready to send")
    drafts.keep()
    Draft.objects.update(text="By AdForge", write_due_since=None)
    ready(session, False)
    assert not Draft.objects.exists()
    ready(session, True)
    assert drafts.due().get().text == ""


def test_julians_words_come_back_when_he_picks_their_chat() -> None:
    thread = a_thread()
    first, draft = ready_and_edited()
    second = a_chat("Ready to send")
    drafts.keep()
    assert the_draft() is None
    drafts.pick(thread.pk, [first.pk], [first.pk, second.pk])
    drafts.keep()
    kept = the_draft()
    assert kept == draft and kept.picked and kept.text == draft.text


def test_julians_words_stay_away_while_another_chat_goes() -> None:
    a_thread()
    first, draft = ready_and_edited()
    Session.objects.filter(pk=first.pk).update(created_at=NOW - timedelta(days=1))
    status(first)
    second = a_chat("Ready to send")
    drafts.keep()
    other = the_draft()
    assert other and other != draft and not other.edited_at
    status(second, "Already sent")
    ready(first, True)
    assert the_draft() == draft


def test_julians_words_come_back_in_another_thread_with_the_same_person() -> None:
    a_thread()
    session, draft = ready_and_edited()
    ready(session, False)
    second = a_thread("second")
    chats.pick_shop(session, second)
    ready(session, True)
    kept = the_draft()
    assert kept == draft and kept.thread == second


@pytest.mark.parametrize("to_older", [False, True])
def test_julians_words_follow_a_ready_chat_to_another_thread(to_older: bool) -> None:
    older = a_thread("second") if to_older else None
    first = a_thread()
    session, draft = ready_and_edited()
    assert draft.thread == first
    target = older or a_thread("second")
    chats.pick_shop(session, target)
    for _ in range(2):
        drafts.keep()
    kept = Draft.objects.get(state="waiting", kind="video_ready")
    assert (kept.pk, kept.thread, kept.text) == (draft.pk, target, draft.text)


def test_julians_words_say_so_in_another_thread_when_he_wrote_in_the_old_one() -> None:
    thread = a_thread()
    session, draft = ready_and_edited()
    ready(session, False)
    wrote(thread, "One moment", at=timezone.now())
    chats.pick_shop(session, a_thread("second"))
    ready(session, True)
    draft.refresh_from_db()
    assert (draft.state, draft.problem) == ("waiting", drafts.WROTE_SINCE)


def test_words_put_away_go_when_the_shop_says_no() -> None:
    a_thread()
    session, _ = ready_and_edited()
    ready(session, False)
    assert Draft.objects.exists()
    a_thread("second", never_write=True, shop_email="Tom@Oakridge.example")
    drafts.keep()
    assert not Draft.objects.exists()


def test_a_newer_ready_chat_goes_past_an_older_failed_one() -> None:
    a_thread()
    StaffStatus.objects.create(name="Fail", tone="pink", position=9)
    a_chat("Fail", days_ago=2)
    newer = a_chat("Ready to send")
    drafts.keep()
    draft = the_draft()
    assert draft and draft.sessions.get() == newer


def test_skipping_the_pick_or_the_draft_is_not_asked_again(client: APIClient) -> None:
    thread = a_thread()
    ids = [a_chat("Ready to send").pk, a_chat("Ready to send").pk]
    drafts.pick(thread.pk, [], ids)
    a_chat("Ready to send")
    drafts.keep()
    draft = the_draft()
    assert draft
    client.post(f"/api/outreach/drafts/{draft.pk}/skip/")
    drafts.keep()
    assert rows(client) == []


def test_a_skip_is_undone_with_the_same_words(client: APIClient) -> None:
    a_thread()
    a_chat("Ready to send")
    drafts.keep()
    draft = the_draft()
    assert draft
    edited(draft, "My own words")
    before = rows(client)
    client.post(f"/api/outreach/drafts/{draft.pk}/skip/")
    drafts.keep()
    assert rows(client) == []
    assert client.post(f"/api/outreach/drafts/{draft.pk}/unskip/").status_code == 204
    drafts.keep()
    assert rows(client) == before
    with pytest.raises(drafts.Refused, match="no longer skipped"):
        drafts.unskip(draft.pk)


def test_a_draft_skipped_before_it_was_written_is_written_after_an_undo() -> None:
    a_thread()
    a_chat("Ready to send")
    drafts.keep()
    draft = drafts.due().get()
    drafts.skip(draft.pk)
    assert not drafts.due().exists()
    drafts.unskip(draft.pk)
    assert drafts.due().get() == draft


@pytest.mark.parametrize("edited", [False, True])
def test_words_from_before_the_newest_email_dont_look_current_after_skip_and_undo(
    edited: bool,
) -> None:
    thread = a_thread(pile="other")
    drafts.keep()
    draft = the_draft("unclear_reply")
    assert draft
    Draft.objects.filter(pk=draft.pk).update(
        text="Old words",
        write_due_since=None,
        edited_at=NOW if edited else None,
        last_message=drafts.newest_message(thread),
    )
    if edited:
        thread.messages.create(external_id="by-hand", sender="julian", at=timezone.now(), text="Hm")
    else:
        the_shop_writes(thread)
    drafts.skip(draft.pk)
    drafts.unskip(draft.pk)
    draft.refresh_from_db()
    if edited:
        assert (draft.problem, draft.write_due_since) == (drafts.WROTE_SINCE, None)
    else:
        assert drafts.due().get() == draft


def test_a_skip_is_not_undone_over_a_newer_email_or_a_no() -> None:
    thread = a_thread(pile="other")
    drafts.keep()
    old = the_draft("unclear_reply")
    assert old
    drafts.skip(old.pk)
    the_shop_writes(thread, pile="other")
    drafts.keep()
    with pytest.raises(drafts.Refused, match="newer email waiting"):
        drafts.unskip(old.pk)
    Draft.objects.filter(state="waiting").delete()
    OutreachThread.objects.update(never_write=True)
    with pytest.raises(drafts.Refused, match="said no"):
        drafts.unskip(old.pk)


def test_a_skipped_pick_is_asked_again_after_an_undo(client: APIClient) -> None:
    thread = a_thread()
    ids = [str(a_chat("Ready to send").pk) for _ in range(2)]
    path = f"/api/outreach/threads/{thread.pk}"
    client.post(f"{path}/pick/", {"chosen": [], "shown": ids}, format="json")
    assert rows(client) == []
    undone = client.post(f"{path}/unskip/", {"shown": ids}, format="json")
    assert undone.status_code == 204
    assert {one["session"] for one in rows(client)[0]["chats"]} == set(ids)


# --- What the chat list and the top bar show of it ---


def test_the_summary_counts_the_rows_and_names_a_mailbox_not_read(client: APIClient) -> None:
    a_thread()
    a_chat("Ready to send")
    a_chat("Ready to send")
    a_thread("other", pile="other", shop_email="mia@fern.example", website="fern.example")
    works = Mailbox(kind="gmail", address="fine@mail.example")
    refused = Mailbox(kind="gmail", address="hello@mail.example", problem="Gmail said no.")
    for box in (works, refused):
        box.set_app_password("a" * 16)
        box.save()
    drafts.keep()

    summary = client.get("/api/outreach/summary/").json()

    assert summary["to_send"] == len(rows(client)) == 2
    assert summary["not_read"] == ["hello@mail.example is not being read. Gmail said no."]


def test_a_chat_says_which_shop_it_is_about(client: APIClient, julian: User) -> None:
    thread = a_thread(open_url="https://mail.example/thread")
    shop = shop_owner()
    ShopLink.objects.create(
        thread=thread, shop_name="Oakridge", email="tom@oakridge.example", account=shop
    )

    def about(chat: Session) -> Any:
        said = client.get(f"/api/outreach/chats/{chat.pk}/").json()
        assert said["chat"] is None
        return said["about"]

    known = {"open_url": "https://mail.example/thread", "person": shop.pk}
    assert about(a_chat(owner=shop)) == {
        **known,
        "shop": "Oakridge",
        "email": shop.email or shop.username,
        "own": True,
    }
    assert about(a_chat(owner=julian)) == {
        **known,
        "shop": "Oakridge Boards",
        "email": "tom@oakridge.example",
        "own": False,
    }
    assert about(a_chat(name="A test", owner=julian)) is None


# --- An unclear reply ---


def test_an_unclear_reply_gets_an_answer_until_it_is_answered_or_moved(
    client: APIClient, fake_model: FakeModel
) -> None:
    thread = a_thread(said="How much?\n\nOn Dec 20, 2026, Julian wrote:\n> Reply yes", pile="other")
    draft = kept_and_written(fake_model, ANSWER)
    [row] = rows(client)
    assert (row["kind"], row["said"]["text"]) == ("unclear_reply", "How much?")

    # Another email from the shop: the draft is written again, unless Julian changed it.
    thread.messages.create(
        external_id="more", sender="shop", text="And how long?", at=NOW, pile="other"
    )
    drafts.keep()
    assert drafts.due().get() == draft
    edited(draft, "My own words")
    thread.messages.create(external_id="third", sender="shop", text="?", at=NOW, pile="other")
    drafts.keep()
    assert not drafts.due().exists()

    newest = thread.messages.get(external_id="third")
    client.post(f"/api/outreach/messages/{newest.pk}/pile/", {"pile": "yes"}, format="json")
    drafts.keep()
    assert rows(client) == []
    client.post(f"/api/outreach/messages/{newest.pk}/pile/", {"pile": "other"}, format="json")
    drafts.keep()
    assert the_draft("unclear_reply")
    wrote(thread, "Answered by hand", at=NOW + timedelta(seconds=1))
    drafts.keep()
    assert the_draft("unclear_reply") is None


def test_a_skipped_answer_comes_back_only_for_a_new_email() -> None:
    thread = a_thread(said="Maybe", pile="other")
    drafts.keep()
    draft = the_draft("unclear_reply")
    assert draft
    drafts.skip(draft.pk)
    drafts.keep()
    assert the_draft("unclear_reply") is None
    thread.messages.create(
        external_id="more", sender="shop", text="Well?", at=timezone.now(), pile="other"
    )
    drafts.keep()
    assert the_draft("unclear_reply")


def test_a_shop_that_said_no_has_no_draft_in_any_thread(mail: FakeMail, julian: User) -> None:
    a_thread(pile="other")
    a_chat("Ready to send")
    drafts.keep()
    assert Draft.objects.count() == 2
    draft = Draft.objects.filter(kind="video_ready").get()
    edited(draft, "Here it is")
    a_thread("second", never_write=True, shop_email="Tom@Oakridge.example")
    with pytest.raises(drafts.Refused):
        drafts.send(draft.pk, "Here it is", julian)
    drafts.keep()
    assert (Draft.objects.count(), mail.sent) == (0, [])


# --- What the model writes ---


@pytest.mark.parametrize(
    ("text", "fine"),
    [
        ("Here: [video link] and [their link]", True),
        ("Here: [Video link] and [their link], e.g. for your [product], $3.50 off", True),
        ("Here: [video link], [their link] or https://app.example/watch/abc", False),
        ("Here: [video link], [their link], or see oakridge.com", False),
        *(
            (f"Here: [video link] and [their link], or {link}", False)
            for link in (
                "evil.xyz",
                "shop.online/abc",
                "goo.gl/x",
                "ftp://10.0.0.1/a",
                "\u0435vil.com",
                "evil\u3002com",
                "a@evil.co",
            )
        ),
        ("Hi [name], here: [video link] and [their link]", False),
        ("Here: [video link]", False),
        ("Here: [their link]", False),
        ("Here: [video link] [video link] [their link]", False),
        ("", False),
    ],
)
def test_only_the_links_code_puts_in_are_let_through(text: str, fine: bool) -> None:
    assert (wrong_with(text, ["[video link]", "[their link]"]) == "") is fine


def test_a_wrong_link_is_written_again_once_and_then_only_julian_can_send_it(
    client: APIClient, mail: FakeMail, fake_model: FakeModel
) -> None:
    a_thread()
    a_chat("Ready to send")
    bad = "See https://elsewhere.example [video link] [their link]"
    draft = kept_and_written(fake_model, bad, bad)
    [row] = rows(client)
    assert "elsewhere.example" in row["problem"]
    address = f"/api/outreach/drafts/{draft.pk}/"
    refused = client.post(f"{address}send/", {"text": draft.text}, format="json")
    assert (refused.status_code, mail.sent) == (409, [])

    mine = "Two for you: https://elsewhere.example/second"
    assert (
        client.put(address, {"text": " ", "shown": "", "problem": ""}, format="json").status_code
        == 409
    )
    as_shown = {"shown": draft.text, "problem": row["problem"]}
    client.put(address, {"text": mine, **as_shown}, format="json")
    assert client.post(f"{address}send/", {"text": mine}, format="json").status_code == 204
    assert [text for _, text in mail.sent] == [mine]


def test_a_second_try_that_is_right_is_kept(fake_model: FakeModel) -> None:
    a_thread()
    a_chat("Ready to send")
    asked: list[draft_writing.ShopEmailHandoff] = []
    draft = kept_and_written(fake_model, "No links", VIDEO_EMAIL, asked=asked)
    assert (draft.problem, "/watch/" in draft.text) == ("", True)
    assert [bool(one.fix) for one in asked] == [False, True]


def test_the_model_reads_the_thread_the_rules_and_how_julian_answers(
    fake_model: FakeModel,
) -> None:
    other = a_thread("other", shop_email="x@other.example", website="other.example")
    wrote(other, "Here: https://app.example/watch/tok_1 or https://app.example/start/tok2")
    thread = a_thread(said="Sure, Tom", pile="other")
    rules = writing.writing_rules(WritingRules.Kind.UNCLEAR_REPLY)
    asked: list[draft_writing.ShopEmailHandoff] = []
    draft_text = kept_and_written(fake_model, ANSWER, asked=asked).text
    assert ShopLink.objects.get(thread=thread).token in draft_text
    [given] = asked
    assert [(one.who, one.text) for one in given.thread][-1] == ("the shop", "Sure, Tom")
    assert (given.rules, given.links_needed) == (rules.text, ["[their link]"])
    # What he typed in his own mailbox is no example of this kind of email.
    assert given.emails_he_sent == []


def test_a_model_that_fails_leaves_the_draft_for_julian(fake_model: FakeModel) -> None:
    a_thread()
    a_chat("Ready to send")
    drafts.keep()
    fake_model.respond(draft_writing.PURPOSE, RuntimeError("down"))
    draft = drafts.due().get()
    draft_writing.write(draft.pk)
    draft.refresh_from_db()
    assert (draft.text, draft.problem) == ("", draft_writing.FAILED)


def test_words_for_a_draft_written_again_meanwhile_are_dropped(
    fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    a_thread()
    a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    drafts.write_again(draft.pk)

    def pressed_again_meanwhile(*args: Any) -> draft_writing.Written:
        drafts.write_again(draft.pk)
        return draft_writing.Written("Written with the old rules", "")

    monkeypatch.setattr(draft_writing, "_written", pressed_again_meanwhile)
    draft_writing.write(draft.pk)
    assert drafts.due().get().text == draft.text


# --- Send that fails, Write again ---


def test_a_failed_send_keeps_the_row_and_the_status(
    client: APIClient, mail: FakeMail, fake_model: FakeModel
) -> None:
    a_thread()
    session = a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    mail.fails = NotSent("Instantly couldn't be reached.", may_have_gone=False)
    address = f"/api/outreach/drafts/{draft.pk}/send/"
    refused = client.post(address, {"text": draft.text}, format="json")
    assert refused.json() == {"detail": "Instantly couldn't be reached."}
    drafts.keep()
    [row] = rows(client)
    assert (row["send_problem"], row["sending"]) == ("Instantly couldn't be reached.", False)
    assert StaffNote.objects.get(session=session).statuses.get().name == "Ready to send"

    mail.fails = None
    assert client.post(address, {"text": draft.text}, format="json").status_code == 204


def test_an_email_that_went_after_all_is_found_in_the_thread(
    mail: FakeMail, julian: User, fake_model: FakeModel
) -> None:
    thread = a_thread()
    session = a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    mail.fails = NotSent("Instantly didn't say if the email went.", may_have_gone=True)
    with pytest.raises(drafts.Refused, match="Look in the thread"):
        drafts.send(draft.pk, draft.text, julian)
    drafts.keep()
    assert the_draft() == draft
    wrote(thread, draft.text.replace("\n", "\r\n") + "\n\nOn Dec 21 Tom wrote:", at=timezone.now())
    drafts.keep()
    assert the_draft() is None
    assert StaffNote.objects.get(session=session).statuses.get().name == "Already sent"


def test_a_send_that_died_with_its_worker_says_so(fake_model: FakeModel) -> None:
    a_thread()
    a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    Draft.objects.update(send_began_at=NOW - timedelta(minutes=6))
    drafts.keep()
    draft.refresh_from_db()
    assert draft.send_problem == drafts.STOPPED


# --- What must never happen: a second email, a wrong one, or his words lost ---


def unsure_send(draft: Draft, mail: FakeMail, julian: User) -> None:
    mail.fails = NotSent("Instantly didn't say.", may_have_gone=True)
    with pytest.raises(drafts.Refused, match="Look in the thread"):
        drafts.send(draft.pk, draft.text, julian)
    mail.fails = None
    draft.refresh_from_db()


@pytest.mark.parametrize("then", ["nothing", "edit", "write again"])
def test_an_email_that_may_have_gone_goes_again_only_when_julian_was_asked(
    then: str, client: APIClient, julian: User, mail: FakeMail, fake_model: FakeModel
) -> None:
    thread = a_thread(pile="other")
    draft = kept_and_written(fake_model, ANSWER)
    first = draft.text
    unsure_send(draft, mail, julian)
    assert drafts.write_kinds_again(["unclear_reply"]) == (0, 0)
    assert not drafts.due().exists()
    if then == "edit":
        edited(draft, "Mine")
    elif then == "write again":
        drafts.write_again(draft.pk)
        monkey = {"email": ANSWER.replace("free", "on me")}
        fake_model.answer_unscripted(draft_writing.PURPOSE, lambda request: monkey)
        draft_writing.write(draft.pk)
        draft.refresh_from_db()
    assert (then == "nothing") is (draft.text == first)
    address = f"/api/outreach/drafts/{draft.pk}/send/"
    assert client.post(address, {"text": draft.text}, format="json").status_code == 409
    assert rows(client)[0]["may_have_gone"]
    assert mail.sent == []

    # One that surely failed says nothing of the one before it.
    mail.fails = NotSent("Instantly is down.", may_have_gone=False)
    again = {"text": draft.text, "again": True}
    assert client.post(address, again, format="json").status_code == 409
    assert rows(client)[0]["may_have_gone"]
    mail.fails = None

    # The first one turns up in the thread: this row is done, whatever its text says now.
    wrote(thread, first, at=timezone.now())
    assert client.post(address, again, format="json").status_code == 409
    assert (rows(client), mail.sent) == ([], [])


def test_send_again_sends_what_julian_said_yes_to(
    julian: User, mail: FakeMail, fake_model: FakeModel
) -> None:
    a_thread(pile="other")
    draft = kept_and_written(fake_model, ANSWER)
    unsure_send(draft, mail, julian)
    drafts.send(draft.pk, draft.text, julian, again=True)
    assert len(mail.sent) == 1


def test_a_draft_that_may_have_gone_stays_for_a_second_chat_and_leaves_on_a_no(
    mail: FakeMail, julian: User, fake_model: FakeModel
) -> None:
    thread = a_thread()
    a_chat("Ready to send", days_ago=2)
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    unsure_send(draft, mail, julian)
    a_chat("Ready to send")
    drafts.keep()
    assert the_draft() == draft
    OutreachThread.objects.filter(pk=thread.pk).update(never_write=True)
    drafts.keep()
    assert the_draft() is None


def test_nothing_goes_on_top_of_what_just_came_into_the_thread(
    mail: FakeMail, julian: User, fake_model: FakeModel
) -> None:
    thread = a_thread(pile="other")
    twin = a_thread("twin", shop_email="Tom@Oakridge.example")
    draft = kept_and_written(fake_model, ANSWER)
    edited(draft, "Mine")

    def refused(why: str) -> None:
        with pytest.raises(drafts.Refused, match=why):
            drafts.send(draft.pk, "Mine", julian)
        assert mail.sent == []

    def down(thread: OutreachThread) -> None:
        raise MailboxDown("Instantly is down.")

    mail.on_refresh = down
    refused("Nothing was sent.*Instantly is down")
    mail.on_refresh = lambda thread: None
    unread = the_shop_writes(twin, "Stop")
    refused("just wrote")
    unread.delete()
    # The answer Julian typed in his own mailbox seconds ago.
    mail.on_refresh = lambda thread: wrote(thread, "By hand", at=timezone.now())
    refused("no longer waiting")
    assert not thread.drafts.exists()


def test_an_edited_video_email_waits_when_another_email_went(
    client: APIClient, mail: FakeMail, julian: User, fake_model: FakeModel
) -> None:
    thread = a_thread()
    a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    edited(draft, "Mine")
    wrote(thread, "By hand", at=timezone.now())
    with pytest.raises(drafts.Refused, match="since you edited"):
        drafts.send(draft.pk, "Mine", julian)
    assert rows(client)[0]["problem"] == drafts.WROTE_SINCE
    edited(draft, "Mine, then")
    drafts.send(draft.pk, "Mine, then", julian)
    assert len(mail.sent) == 1


def test_words_julian_typed_stay_while_the_shops_new_email_is_read(
    fake_model: FakeModel,
) -> None:
    thread = a_thread(pile="other")
    draft = kept_and_written(fake_model, ANSWER)
    new = the_shop_writes(thread)
    drafts.keep()
    assert not drafts.due().exists()
    edited(draft, "Mine")
    drafts.keep()
    assert the_draft("unclear_reply") == draft
    # A ticket robot's email changes nothing either, once it is sorted.
    new.pile = "machine"
    new.save()
    drafts.keep()
    draft.refresh_from_db()
    assert (draft.text, draft.write_due_since) == ("Mine", None)


def test_an_open_edit_box_never_writes_over_a_draft_that_changed(
    client: APIClient, fake_model: FakeModel
) -> None:
    a_thread()
    session = a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    address = f"/api/outreach/drafts/{draft.pk}/"
    before = {"text": f"{draft.text} Bye", "shown": draft.text, "problem": ""}
    finish(session, 1, version=2)
    drafts.keep()
    draft.refresh_from_db()
    assert client.put(address, before, format="json").status_code == 409
    [video] = draft.videos
    assert (draft.edited_at, video["link"] in draft.text) == (None, True)


def test_his_own_words_win_over_a_draft_that_waits_to_be_written_again(
    fake_model: FakeModel,
) -> None:
    """He changed his rules, and edits a draft before it was written again (Dec 30 2026)."""
    a_thread()
    a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    shown = draft.text
    assert drafts.write_kinds_again(["video_ready"]) == (1, 0)
    drafts.edit(draft.pk, f"{shown} Bye", shown=shown)
    draft.refresh_from_db()
    assert (draft.text, draft.write_due_since) == (f"{shown} Bye", None)
    assert draft.edited_at is not None
    # It is his now: nothing writes it again, and the next change of his rules leaves it.
    drafts.keep()
    assert not drafts.due().exists()
    assert drafts.write_kinds_again(["video_ready"]) == (0, 1)


def test_words_a_model_is_writing_never_replace_the_ones_he_saved_meanwhile(
    fake_model: FakeModel,
) -> None:
    a_thread()
    a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    shown = draft.text
    drafts.write_kinds_again(["video_ready"])

    def he_saves_first(request: ModelRequest[Any]) -> dict[str, Any]:
        drafts.edit(draft.pk, "Mine", shown=shown)
        return {"email": VIDEO_EMAIL}

    fake_model.answer_unscripted(draft_writing.PURPOSE, he_saves_first)
    draft_writing.write(draft.pk)
    draft.refresh_from_db()
    assert (draft.text, draft.write_due_since) == ("Mine", None)


@pytest.mark.parametrize("with_basis", [True, False])
def test_words_he_typed_while_it_was_written_again_are_saved_over_the_new_ones(
    fake_model: FakeModel, with_basis: bool
) -> None:
    """He opened Edit, and the writing of other words ended before he pressed Save. A page from
    before the basis is refused, as it can't say what its words are for."""
    a_thread()
    a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    shown, basis = draft.text, drafts.basis_of(draft)
    drafts.write_kinds_again(["video_ready"])
    kept_and_written(fake_model, f"{VIDEO_EMAIL} Cheers")
    draft.refresh_from_db()
    assert draft.text != shown
    if with_basis:
        drafts.edit(draft.pk, "Mine", shown=shown, basis=basis)
        draft.refresh_from_db()
        assert draft.text == "Mine"
        # A script that read the draft before he saved never writes over his words.
        with pytest.raises(drafts.Refused, match="changed while you were editing"):
            drafts.edit(draft.pk, "A thread's words", shown=shown)
    else:
        with pytest.raises(drafts.Refused, match="changed while you were editing"):
            drafts.edit(draft.pk, "Mine", shown=shown)


def test_his_save_wins_over_words_put_in_over_the_api_while_his_box_was_open(
    fake_model: FakeModel,
) -> None:
    """One of our threads wrote the draft with the machine key while he typed (Dec 30 2026)."""
    a_thread()
    a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    shown, basis = draft.text, drafts.basis_of(draft)
    drafts.edit(draft.pk, "A thread's words", shown=shown)
    drafts.edit(draft.pk, "Mine", shown=shown, basis=basis)
    draft.refresh_from_db()
    assert draft.text == "Mine"


def test_a_draft_whose_ads_or_thread_changed_still_refuses_his_edit(
    fake_model: FakeModel,
) -> None:
    thread = a_thread()
    session = a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    shown, basis = draft.text, drafts.basis_of(draft)
    # A second ad was finished: the email is written again with other links.
    finish(session, 2)
    drafts.keep()
    assert drafts.due().filter(pk=draft.pk).exists()
    [waits] = to_send_api._draft_rows()
    assert not waits["may_edit"]
    with pytest.raises(drafts.Refused, match="changed while you were editing"):
        drafts.edit(draft.pk, "Mine", shown=shown, basis=basis)
    draft_writing.write(draft.pk)
    # Nor from a page that had the row while its new links were being made.
    for old in (basis, waits["basis"]):
        with pytest.raises(drafts.Refused, match="changed while you were editing"):
            drafts.edit(draft.pk, "Mine", shown=shown, basis=old)
    # The shop wrote again: what he typed before he saw it is not saved over the new answer.
    draft.refresh_from_db()
    shown, basis = draft.text, drafts.basis_of(draft)
    the_shop_writes(thread, pile="yes")
    drafts.keep()
    assert drafts.due().filter(pk=draft.pk).exists()
    with pytest.raises(drafts.Refused, match="changed while you were editing"):
        drafts.edit(draft.pk, "Mine", shown=shown, basis=basis)
    draft_writing.write(draft.pk)
    with pytest.raises(drafts.Refused, match="changed while you were editing"):
        drafts.edit(draft.pk, "Mine", shown=shown, basis=basis)


def test_after_skip_and_undo_words_from_before_the_shops_email_never_answer_it(
    fake_model: FakeModel,
) -> None:
    thread = a_thread()
    a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    the_shop_writes(thread, pile="yes")
    drafts.skip(draft.pk)
    drafts.unskip(draft.pk)
    [row] = to_send_api._draft_rows()
    assert not row["may_edit"]
    for _ in range(2):
        with pytest.raises(drafts.Refused, match="changed while you were editing"):
            drafts.edit(draft.pk, "Mine", shown=row["text"], basis=row["basis"])
        draft_writing.write(draft.pk)


def test_the_pages_save_lands_after_a_rewrite_and_twice_is_once(
    client: APIClient, fake_model: FakeModel
) -> None:
    a_thread()
    a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    drafts.write_kinds_again(["video_ready"])
    [row] = rows(client)
    assert (row["writing"], row["may_edit"]) == (True, True)
    kept_and_written(fake_model, f"{VIDEO_EMAIL} Cheers")
    address = f"/api/outreach/drafts/{draft.pk}/"
    body = {"text": "Mine", "shown": row["text"], "problem": "", "basis": row["basis"]}
    # The answer to the first press may never reach the page.
    for _ in range(2):
        answer = client.put(address, body, format="json")
        assert answer.status_code == 200
        assert answer.json() == {"basis": rows(client)[0]["basis"]}
    draft.refresh_from_db()
    assert draft.text == "Mine"


def test_a_script_never_writes_over_words_julian_saved_since_it_read_them(
    client: APIClient, fake_model: FakeModel, settings: SettingsWrapper
) -> None:
    a_thread()
    a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    [row] = rows(client)
    edited(draft, "Mine")
    settings.ADFORGE_MACHINE_KEY = "the-right-key"
    script = APIClient()
    script.credentials(HTTP_AUTHORIZATION="Bearer the-right-key")
    body = {"text": "A script's", "shown": row["text"], "problem": "", "basis": row["basis"]}
    address = f"/api/outreach/drafts/{draft.pk}/"
    assert script.put(address, body, format="json").status_code == 409
    draft.refresh_from_db()
    assert draft.text == "Mine"
    assert script.put(address, {**body, "shown": "Mine"}, format="json").status_code == 200


def test_a_save_never_clears_that_julian_wrote_to_the_shop_meanwhile(
    fake_model: FakeModel,
) -> None:
    thread = a_thread()
    a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    edited(draft, "Mine")
    basis = drafts.basis_of(draft)
    wrote(thread, "By hand", at=timezone.now())
    drafts.keep()
    with pytest.raises(drafts.Refused, match="changed while you were editing"):
        drafts.edit(draft.pk, "Mine too", shown="Mine", basis=basis)
    draft.refresh_from_db()
    assert draft.problem == drafts.WROTE_SINCE


def test_an_edited_video_email_waits_for_julian_when_the_ads_change(
    client: APIClient, mail: FakeMail, julian: User, fake_model: FakeModel
) -> None:
    a_thread()
    session = a_chat("Ready to send")
    draft = kept_and_written(fake_model, VIDEO_EMAIL)
    edited(draft, "Mine")
    before = {"text": "Mine too", "shown": "Mine", "problem": ""}
    finish(session, 2)
    for _ in range(2):
        drafts.keep()
        [row] = rows(client)
        assert (row["text"], row["problem"], row["writing"]) == ("Mine", drafts.ADS_CHANGED, False)
    with pytest.raises(drafts.Refused, match="ads changed"):
        drafts.send(draft.pk, "Mine", julian)
    # A box opened before the line came can't take it away.
    address = f"/api/outreach/drafts/{draft.pk}/"
    assert client.put(address, before, format="json").status_code == 409
    client.put(address, {**before, "problem": drafts.ADS_CHANGED}, format="json")
    drafts.keep()
    drafts.send(draft.pk, "Mine too", julian)
    assert len(mail.sent) == 1


def test_a_few_drafts_are_written_at_a_time_the_newest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for number in range(7):
        a_thread(f"thread-{number}", pile="other", shop_email=f"{number}@shop.example")
    queued: list[int] = []
    monkeypatch.setattr(
        tasks.write_draft, "apply_async", lambda given, **more: queued.append(given[0])
    )
    for _ in range(2):
        tasks.keep_drafts()
    newest = list(drafts.due().order_by("-write_due_since").values_list("pk", flat=True))
    assert (len(newest), queued) == (7, newest[:5] * 2)


class Queue:
    """Runs the queued writing in turn, as five free workers would, and takes the locks as
    separate workers do: a lock held is held for all."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.waiting: list[tuple[Any, ...]] = []
        self.written: list[int] = []
        self.held: set[tuple[int, str]] = set()
        self.most_at_once = self.at_once = 0
        # Drafts whose writing stops with an error, or ends with nothing written.
        self.breaks: set[int] = set()
        self.stays_due: set[int] = set()
        monkeypatch.setattr(
            tasks.write_draft, "apply_async", lambda given, **more: self.waiting.append(given)
        )
        monkeypatch.setattr(tasks, "try_one_at_a_time", self.lock)
        monkeypatch.setattr(draft_writing, "write", self.write)

    @contextmanager
    def lock(self, lock: int, key: str) -> Iterator[bool]:
        free = (lock, key) not in self.held
        self.held.add((lock, key))
        try:
            yield free
        finally:
            if free:
                self.held.remove((lock, key))

    def write(self, draft_id: int) -> None:
        self.at_once += 1
        self.most_at_once = max(self.most_at_once, self.at_once)
        # While this one is written, the others that are queued begin.
        while self.waiting:
            self.begin()
        self.at_once -= 1
        self.written.append(draft_id)
        if draft_id in self.breaks:
            raise RuntimeError("The database went away")
        if draft_id not in self.stays_due:
            Draft.objects.filter(pk=draft_id).update(write_due_since=None)

    def begin(self) -> None:
        with suppress(RuntimeError):
            tasks.write_draft(*self.waiting.pop(0))

    def run(self) -> None:
        for _ in range(200):
            if not self.waiting:
                return
            self.begin()
        raise AssertionError("The writing never ends")


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> Queue:
    return Queue(monkeypatch)


def drafts_due(count: int) -> list[int]:
    """So many drafts that wait to be written, the newest first."""
    thread = a_thread()
    made = [
        OutreachThread.objects.create(
            external_id=f"due-{number}", mailbox=thread.mailbox, shop_email=f"{number}@a.example"
        ).drafts.create(kind="unclear_reply", write_due_since=NOW - timedelta(seconds=number))
        for number in range(count)
    ]
    return [draft.pk for draft in made]


def test_five_drafts_are_being_written_until_none_wait(queue: Queue) -> None:
    due = drafts_due(12)
    for pk in due[:5]:
        tasks.write_draft.apply_async((pk,))
    queue.run()
    assert sorted(queue.written) == sorted(due)
    assert queue.most_at_once == 5
    # Also when more are queued than there are places.
    Draft.objects.update(write_due_since=NOW)
    queue.waiting = [(pk,) for pk in due]
    queue.run()
    assert (len(queue.written), queue.most_at_once) == (24, 5)


def test_a_writing_with_no_free_place_ends_and_queues_nothing(queue: Queue) -> None:
    first, _ = drafts_due(2)
    queue.held = {(tasks._WRITE_PLACE_LOCK, str(number)) for number in range(5)}
    tasks.write_draft(first)
    assert (queue.written, queue.waiting) == ([], [])


def test_a_draft_being_written_already_leaves_the_place_to_the_next(queue: Queue) -> None:
    first, second = drafts_due(2)
    with queue.lock(tasks._WRITE_LOCK, str(first)):
        tasks.write_draft(first)
        queue.run()
    assert queue.written == [second]


def test_drafts_that_cant_be_written_dont_stop_the_others_or_run_in_a_loop(queue: Queue) -> None:
    due = drafts_due(6)
    queue.breaks, queue.stays_due = {due[0]}, {due[1]}
    queue.waiting = [(due[0],)]
    queue.run()
    assert queue.written == due
    # The next check tries them again.
    assert set(drafts.due().values_list("pk", flat=True)) == set(due[:2])


def test_a_links_product_is_searched_for_once(monkeypatch: pytest.MonkeyPatch) -> None:
    link = ShopLink.objects.create(thread=a_thread(), email="tom@oakridge.example")
    searched: list[int] = []

    def search(link: ShopLink) -> None:
        searched.append(link.pk)
        ShopLink.objects.filter(pk=link.pk).update(product_search="not_found")

    monkeypatch.setattr("outreach.shop_links.find_product", search)
    for _ in range(2):
        tasks.find_shop_link_product(link.pk)
    assert searched == [link.pk]


@pytest.mark.parametrize(
    ("website", "page", "fits"),
    [
        ("etsy.com/shop/oakridge", "https://www.etsy.com/listing/1", False),
        ("https://www.amazon.co.uk/stores/x", "https://amazon.co.uk/dp/1", False),
        ("oakridge.myshopify.com", "https://fern.myshopify.com/products/a", False),
        ("oakridge.myshopify.com", "https://oakridge.myshopify.com/products/a", True),
    ],
)
def test_a_site_many_shops_share_says_nothing_of_the_shop(
    website: str, page: str, fits: bool
) -> None:
    thread = a_thread(website=website, shop_email="x@gmail.com")
    session = a_chat("Ready to send", name="Board", page=page)
    assert matched(session).thread == (thread.pk if fits else None)


def test_a_thread_id_written_the_way_a_link_writes_it_is_found() -> None:
    a_thread("kX3v/T0=")
    a_chat("Ready to send", name="https://app.instantly.ai/app/unibox/kX3v%2FT0%3D")
    drafts.keep()
    assert the_draft()


def test_a_newer_chat_holds_an_older_one_until_it_is_sent(client: APIClient) -> None:
    a_thread()
    older = a_chat("Ready to send", days_ago=2)
    newer = a_chat("Ready to send", ads=0)
    said = client.get(f"/api/outreach/chats/{newer.pk}/").json()["chat"]["why"]
    assert said == "No email yet: this chat has no finished ad."
    held = client.get(f"/api/outreach/chats/{older.pk}/").json()["chat"]["why"]
    assert held.endswith("a newer chat with no finished ad.")
    drafts.keep()
    assert the_draft() is None
    status(newer, "Already sent")
    drafts.keep()
    draft = the_draft()
    assert draft and draft.sessions.get() == older


def test_no_link_to_give_leaves_the_draft_for_julian(settings: SettingsWrapper) -> None:
    thread = a_thread(pile="other")
    ShopLink.objects.create(thread=thread, email="x@oakridge.example", switched_off_at=NOW)
    drafts.keep()
    draft_writing.write(drafts.due().get().pk)
    draft = the_draft("unclear_reply")
    assert draft and draft.problem == draft_writing.LINK_OFF
    drafts.write_again(draft.pk)
    settings.PUBLIC_APP_URL = ""
    draft_writing.write(draft.pk)
    draft.refresh_from_db()
    assert draft.problem == draft_writing.NO_ADDRESS


# --- The rest ---


def test_empty_boxes_get_the_starting_words_and_saved_ones_stay() -> None:
    link = ShopLink.objects.create(thread=a_thread(), made_at=NOW - timedelta(days=9))
    migration = importlib.import_module("outreach.migrations.0007_starting_words")
    boxes = {kind: writing.writing_rules(kind) for kind in WritingRules.Kind}
    WritingRules.objects.update(text="")
    WritingRules.objects.filter(kind="unclear_reply").update(text="My rules")
    migration.fill(apps, None)
    importlib.import_module("outreach.migrations.0016_first_ad_for_free").reword(apps, None)
    importlib.import_module("outreach.migrations.0017_charged_once").reword(apps, None)
    fourteen_days = importlib.import_module("outreach.migrations.0023_fourteen_days_words")
    fourteen_days.new_machine_starts_with_them(apps, None)
    link.refresh_from_db()
    assert link.sent_at == link.made_at  # Activity shows when an old link really went.
    texts = dict(WritingRules.objects.values_list("kind", "text"))
    assert texts["video_ready"] == boxes[WritingRules.Kind.VIDEO_READY].text == writing.VIDEO_READY
    assert (texts["unclear_reply"], texts["follow_up"]) == ("My rules", "")


def test_saved_boxes_say_the_offer_is_charged_once() -> None:
    """The migration changes the price sentence in Julian's own box, and nothing around it."""
    then = NOW - timedelta(days=9)
    WritingRules.objects.update(changed_at=then)
    WritingRules.objects.filter(kind="unclear_reply").update(
        text="Mine\n- If they ask the price: you can make your first ad for free, then $20 a month"
        " for unlimited use.\nBye"
    )
    WritingRules.objects.filter(kind="asked_for").update(text="If they ask the price: ask me.")
    [answer] = [line for line in writing.FOLLOW_UP.split("\n") if line.startswith("D:")]
    WritingRules.objects.update_or_create(
        kind="follow_up",
        defaults={
            "text": f"Mine\n{answer.replace('$20 for one month of', '$20 a month for')}\nBye"
        },
    )
    drafts: list[dict[str, Any]] = [{}, {"edited_at": then}, {"send_began_at": then}]
    waiting, *_ = [
        Draft.objects.create(
            thread=a_thread(f"{n}@s.test"), kind="unclear_reply", text="Hi", **more
        )
        for n, more in enumerate(drafts)
    ]
    migration = importlib.import_module("outreach.migrations.0017_charged_once")
    migration.reword(apps, None)
    box = WritingRules.objects.get(kind="unclear_reply")
    price = writing.ASKED_FOR.split("\n")[2]
    assert box.text == f"Mine\n{price}\n{migration.DOWNLOADING}\nBye"
    assert box.changed_at > then
    asked = WritingRules.objects.get(kind="follow_up")
    assert asked.text == f"Mine\n{answer}\nBye"
    assert WritingRules.objects.get(kind="video_ready").changed_at == then
    reworded = WritingRules.objects.get(kind="asked_for")
    assert (reworded.text, reworded.changed_at) == ("If they ask the price: ask me.", then)
    assert Draft.objects.exclude(write_due_since=None).get() == waiting
    texts = list(WritingRules.objects.order_by("kind").values())
    migration.reword(apps, None)
    assert list(WritingRules.objects.order_by("kind").values()) == texts


def test_saved_boxes_say_you_can_make_your_first_ad_for_free() -> None:
    """The migration changes only the words that promised a free ad, in Julian's own boxes too."""
    then = NOW - timedelta(days=9)
    writing.writing_rules(WritingRules.Kind.AUTOMATIC_REPLY)
    WritingRules.objects.update(changed_at=then)
    WritingRules.objects.filter(kind="unclear_reply").update(
        text="Mine. If they ask the price: the first ad is free, then $20 a month. Bye."
    )
    drafts_now: dict[str, dict[str, Any]] = {
        "old": {"kind": "unclear_reply"},
        "edited": {"kind": "unclear_reply", "edited_at": then},
        "going": {"kind": "unclear_reply", "send_began_at": then},
        "sent": {"kind": "unclear_reply", "state": Draft.State.SENT},
        "other": {"kind": "follow_up"},
    }
    waiting = {
        name: Draft.objects.create(thread=a_thread(f"{name}@shop.test"), text="Hi", **more)
        for name, more in drafts_now.items()
    }
    importlib.import_module("outreach.migrations.0016_first_ad_for_free").reword(apps, None)
    again = Draft.objects.exclude(write_due_since=None)
    assert [draft.pk for draft in again] == [waiting["old"].pk]
    price = WritingRules.objects.get(kind="unclear_reply")
    assert price.text == (
        "Mine. If they ask the price: you can make your first ad for free, then $20 a month. Bye."
    )
    assert price.changed_at > then
    untouched = WritingRules.objects.get(kind="automatic_reply")
    assert (untouched.text, untouched.changed_at) == (writing.AUTOMATIC_REPLY, then)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "to-send/"),
        ("get", "summary/"),
        ("put", "drafts/1/"),
        ("post", "drafts/1/send/"),
        ("post", "drafts/1/notes/"),
        ("delete", "drafts/1/notes/1/"),
        ("post", "threads/1/ask/"),
        ("post", "threads/1/pick/"),
        ("post", "threads/1/unskip/"),
        ("get", "shops/"),
        ("get", "chats/6b0c0c3e-8a9c-4f0e-9c39-0a4a4b9f7a10/"),
    ],
)
def test_only_staff_may_ask(method: str, path: str) -> None:
    shop = signed_in_client(shop_owner())
    assert getattr(shop, method)(f"/api/outreach/{path}").status_code == 403


@pytest.mark.parametrize(
    "text",
    [
        "Yes please\n\nOn Mon, Dec 21, 2026 at 9:02 AM Julian <j@x.example>\nwrote:\n\n> Reply yes",
        "Yes please\n\n-----Original Message-----\nFrom: Julian",
        "Yes please\n\nFrom: Julian <j@x.example>\nSent: Monday\nTo: Tom\n\nReply yes",
        "Yes please\n\nAm Mo., 21. Dez. 2026 schrieb Julian <j@x.example>:\n> Reply yes",
        "Yes please",
        "> Yes please",
    ],
)
def test_the_quoted_emails_are_left_out(text: str) -> None:
    assert newest_words(text).lstrip("> ") == "Yes please"


def test_a_draft_answers_the_person_and_not_the_ticket_robot_after_them(
    fake_model: FakeModel, julian: User, mail: FakeMail
) -> None:
    thread = a_thread(said="How much is it?", pile="other")
    person = thread.messages.get(sender="shop")
    thread.messages.create(
        external_id="robot", sender="shop", text="Ticket #4", at=NOW, pile="machine"
    )
    draft = kept_and_written(fake_model, ANSWER)
    drafts.send(draft.pk, draft.text, julian)
    assert mail.answered == person
