"""Another product asked about in a chat: the app looks at its link and opens a chat of its own
for it, so no shop is told to start one (ADR 0072)."""

import ast
import re
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from django.conf import settings as django_settings
from django.contrib.auth.models import User
from django.db import connection
from django.utils import timezone
from pytest_django import Settings

from activity import timeline
from agents import loop, other_products, own_chats, page_reads, producer_page, send_now, tasks
from agents.models import AUTOMATIC_PAGE_CALL, STILL_READING, ReadProgress, ToolCall
from agents.other_products import FindProduct, LookAtLinks, OpenProductChat
from agents.owner_links import every_link, with_only
from agents.producer import PRODUCER
from chat import ideas_wait, messages
from chat.models import Attachment, Message, OtherProduct, Session
from gateway.types import ChatTooLong
from jobs import notices, page, product_page_finder
from jobs.models import Job, PlanCard, Product, Scene
from jobs.product_page_finder import FoundProduct, LookedAt, NotOpened

from .conftest import signed_in_client

pytestmark = pytest.mark.django_db

SHOP = "https://poultry.example"
ROD = f"{SHOP}/products/steel-rod"
TALON = f"{SHOP}/products/chicken-talon"
PERCH = f"{SHOP}/products/wide-perch"
PHOTO = "https://cdn.poultry.example/talon.jpg"
NAMES = {TALON: "Chicken Talon", PERCH: "Wide Perch"}
State = OtherProduct.State


@pytest.fixture(autouse=True)
def woken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The chats the Producer was started in; it never runs here."""
    sent: list[str] = []
    monkeypatch.setattr(tasks.run_producer, "delay", sent.append)
    return sent


@pytest.fixture(autouse=True)
def pages(monkeypatch: pytest.MonkeyPatch) -> dict[str, LookedAt | NotOpened]:
    """What each link leads to; a product of this shop unless a test says otherwise."""
    known: dict[str, LookedAt | NotOpened] = {}

    def look(link: str) -> LookedAt:
        seen = known.get(link)
        if isinstance(seen, NotOpened):
            raise seen
        return seen or LookedAt(FoundProduct(link, NAMES.get(link, ""), PHOTO), (link,))

    monkeypatch.setattr(other_products, "look_at", look)
    return known


@pytest.fixture
def owner() -> User:
    return User.objects.create_user("shop", "shop@poultry.example")


def a_chat(owner: User, link: str = ROD, *, read: bool = True) -> Session:
    """A chat about one product, its first message answered."""
    session = Session.objects.create(owner=owner, producer_read_up_to=1)
    messages.add(session, role=Message.Role.USER, text=link, sent_by=owner)
    job = Job.start(session, product_url=link, target_seconds=None)
    if read:
        Product.objects.filter(pk=job.product_id).update(page_html_key="page", page_final_url=link)
    return session


def says(session: Session, text: str) -> Message:
    return messages.add(session, role=Message.Role.USER, text=text, sent_by=session.owner)


def read_by_the_producer(session: Session) -> None:
    last = session.messages.order_by("seq").last()
    Session.objects.filter(pk=session.pk).update(producer_read_up_to=last.seq if last else 0)
    session.refresh_from_db()


def look(session: Session) -> ToolCall | None:
    """The app's look at the new links, run as the loop runs it."""
    session.refresh_from_db()
    call = other_products.look_at_new_links(session)
    if call is not None:
        loop.settle(PRODUCER, call, counted=False)
        call.refresh_from_db()
    return call


def a_call(session: Session, **more: Any) -> ToolCall:
    number = session.tool_calls.count()
    read = session.messages.order_by("-seq").values_list("seq", flat=True).first()
    given: dict[str, Any] = {
        "agent": "producer",
        "tool": "t",
        "arguments": {},
        "call_id": f"c{number}",
        "read_up_to": read,
    }
    return ToolCall.objects.create(session=session, **(given | more))


def lines(session: Session) -> list[str]:
    return list(session.messages.exclude(role="user").values_list("text", flat=True))


def started_an_ad(session: Session) -> None:
    Scene.objects.create(job=session.jobs.get(), number=1, kind=Scene.Kind.SILENT)


def test_a_pasted_link_opens_its_own_chat_with_the_owners_message(
    owner: User, woken: list[str]
) -> None:
    session = a_chat(owner)
    said = says(session, f"Do this one instead, 20 seconds {TALON}")
    Attachment.objects.create(message=said, position=1, kind="picture", file="photos/a.jpg")

    call = look(session)
    assert call is not None and "Chicken Talon" in call.result
    # Not before the Producer has read the words: they may want both in one ad.
    assert own_chats.open_waiting(session) is False
    read_by_the_producer(session)
    assert own_chats.open_waiting(session) is True

    row = session.other_products.get()
    assert row.opened_chat is not None
    new = Session.objects.get(pk=row.opened_chat)
    first = new.messages.get()
    assert (new.owner, first.text) == (owner, f"Do this one instead, 20 seconds {TALON}")
    assert [file.file for file in first.attachments.all()] == ["photos/a.jpg"]
    assert lines(session) == ["Your Chicken Talon ad is in a new chat. I moved you there."]
    # Nothing was made in the old one, so it stops and holds no place.
    session.refresh_from_db()
    assert (session.paused_at is not None, session.producer_running) == (True, False)
    # Nothing opens twice.
    assert own_chats.open_waiting(session) is False
    assert Session.objects.count() == 2


def test_a_chat_that_is_making_an_ad_goes_on(owner: User) -> None:
    session = a_chat(owner)
    started_an_ad(session)
    says(session, TALON)
    look(session)
    read_by_the_producer(session)

    assert own_chats.open_waiting(session)
    session.refresh_from_db()
    assert session.paused_at is None


@pytest.mark.parametrize(
    ("link", "addresses"),
    [
        (f"{ROD}?utm_source=mail", ()),
        (f"{SHOP}/collections/perches/products/steel-rod", ()),
        (f"{SHOP}/r/12", (ROD,)),
    ],
)
def test_the_chats_own_product_written_another_way_opens_nothing(
    owner: User, pages: dict[str, Any], link: str, addresses: tuple[str, ...]
) -> None:
    session = a_chat(owner)
    pages[link] = LookedAt(FoundProduct(ROD, "Steel Rod", ""), (link, *addresses))
    says(session, link)
    look(session)
    assert not session.other_products.exists()


def test_the_first_page_never_read_leaves_the_next_link_to_the_page_read(owner: User) -> None:
    session = a_chat(owner, read=False)
    says(session, TALON)
    assert look(session) is None


def test_a_link_that_opens_no_product_asks_for_one_and_opens_nothing(
    owner: User, pages: dict[str, Any]
) -> None:
    session = a_chat(owner)
    pages[f"{SHOP}/collections/all"] = LookedAt(None, (f"{SHOP}/collections/all",))
    pages[f"{SHOP}/products/gone"] = NotOpened("answered 404")
    says(session, f"{SHOP}/collections/all {SHOP}/products/gone")

    call = look(session)
    assert call is not None
    assert "isn't one product's own page" in call.result
    assert "ask them for a link that works" in call.result
    read_by_the_producer(session)
    assert not own_chats.open_waiting(session)


def test_a_blocked_page_with_no_products_address_waits_for_the_producers_word(
    owner: User, pages: dict[str, Any]
) -> None:
    session = a_chat(owner)
    link = f"{SHOP}/x/1"
    pages[link] = LookedAt(None, (link,), told=False)
    says(session, link)
    look(session)
    read_by_the_producer(session)
    assert not own_chats.open_waiting(session)

    OpenProductChat(links=[link]).run(a_call(session))
    assert own_chats.open_waiting(session)


def test_both_in_one_ad_opens_nothing(owner: User) -> None:
    session = a_chat(owner)
    says(session, f"Show this with it {TALON}")
    look(session)
    read_by_the_producer(session)
    other_products.settled_here(session, [TALON])
    assert not own_chats.open_waiting(session)

    says(session, f"And {PERCH} too")
    look(session)
    read_by_the_producer(session)
    LookAtLinks(links=[PERCH], use="keep_here").run(a_call(session))
    assert not own_chats.open_waiting(session)


def test_an_owner_who_writes_again_is_read_before_anything_opens(owner: User) -> None:
    session = a_chat(owner)
    says(session, TALON)
    look(session)
    read_by_the_producer(session)
    says(session, "Wait, I mean both together")
    assert not own_chats.open_waiting(session)
    # The same when the message came while the opening waited for its lock.
    row = session.other_products.get()
    with pytest.raises(own_chats.OwnerWroteOrPaused):
        own_chats.open_chat(session, row.pk)
    # A press opens it, and the message left here is still read.
    own_chats.open_chat(session, row.pk, pressed_by=owner)
    session.refresh_from_db()
    assert session.paused_at is None


def test_several_products_get_a_chat_each_up_to_two_and_a_button_after_that(
    owner: User, settings: Settings
) -> None:
    settings.ONE_AD_AT_A_TIME = False
    session = a_chat(owner)
    third = f"{SHOP}/products/feeder"
    says(session, f"{TALON} {PERCH} {third}")
    look(session)
    read_by_the_producer(session)
    own_chats.open_waiting(session)

    rows = list(session.other_products.all())
    assert [row.state for row in rows] == [State.OPENED, State.OPENED, State.OFFERED]
    firsts = [Message.objects.get(session_id=cast(UUID, row.opened_chat)).text for row in rows[:2]]
    assert firsts == [TALON, PERCH]


def test_with_two_chats_working_the_product_gets_a_button_and_nothing_changes(
    owner: User, settings: Settings
) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(hours=1)).isoformat()
    settings.ONE_AD_AT_A_TIME = False
    session = a_chat(owner)
    for _ in range(2):
        Session.objects.create(owner=owner, producer_running=True)
    says(session, TALON)
    look(session)
    read_by_the_producer(session)

    assert not own_chats.open_waiting(session)
    session.refresh_from_db()
    assert session.paused_at is None
    assert session.other_products.get().state == State.OFFERED
    assert "Two of your chats" in lines(session)[-1]
    assert Session.objects.count() == 3


def test_the_stopped_chat_frees_its_place_for_the_new_one(owner: User, settings: Settings) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(hours=1)).isoformat()
    settings.ONE_AD_AT_A_TIME = False
    session = a_chat(owner)
    Session.objects.filter(pk=session.pk).update(producer_running=True)
    Session.objects.create(owner=owner, producer_running=True)
    says(session, TALON)
    look(session)
    read_by_the_producer(session)
    assert own_chats.open_waiting(session)


@pytest.mark.parametrize("link", [TALON, f"{TALON}?variant=42"])
def test_a_product_that_has_a_chat_goes_to_that_chat(owner: User, link: str) -> None:
    talon = a_chat(owner, TALON)
    session = a_chat(owner)
    says(session, link)
    look(session)
    read_by_the_producer(session)
    own_chats.open_waiting(session)

    row = session.other_products.get()
    assert (row.opened_chat, row.app_opened) == (talon.pk, False)
    assert lines(session)[-1].endswith("ad already has a chat. I moved you there.")
    assert Session.objects.count() == 2


def test_going_back_to_a_chat_the_app_stopped_starts_it_again_with_the_owners_words(
    owner: User,
) -> None:
    rod = a_chat(owner)
    session = a_chat(owner, TALON)
    Session.objects.filter(pk=rod.pk).update(paused_at=timezone.now())
    said = says(session, f"Back to this one {ROD}")
    Attachment.objects.create(message=said, position=1, kind="picture", file="photos/a.jpg")
    look(session)
    read_by_the_producer(session)
    assert own_chats.open_waiting(session)

    rod.refresh_from_db()
    last = rod.messages.order_by("seq").last()
    assert last is not None and last.text == f"Back to this one {ROD}"
    assert [file.file for file in last.attachments.all()] == ["photos/a.jpg"]
    assert (rod.paused_at, rod.producer_running) == (None, True)


def test_a_named_product_is_shown_and_one_press_opens_its_chat_once(
    owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = a_chat(owner)
    says(session, "Do the chicken talon instead")
    read_by_the_producer(session)
    asked: dict[str, str] = {}

    def find(**given: str) -> FoundProduct:
        asked.update(given)
        return FoundProduct(TALON, "Chicken Talon", PHOTO)

    monkeypatch.setattr(other_products, "find_product_page", find)
    FindProduct(product="chicken talon").run(a_call(session))
    assert (asked["website"], asked["product"]) == (ROD, "chicken talon")
    assert not own_chats.open_waiting(session)

    client = signed_in_client(owner)
    path = f"/api/sessions/{session.pk}/"
    shown = client.get(f"{path}messages/").json()[-1]["other_product"]
    assert (shown["name"], shown["photo"], shown["opened"]) == ("Chicken Talon", PHOTO, None)

    press = f"{path}other-products/{shown['id']}/open/"
    first, second = client.post(press), client.post(press)
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    new = Session.objects.get(pk=first.json()["session"])
    assert new.messages.get().text == f"Do the chicken talon instead\n{TALON}"
    again = client.get(f"{path}messages/").json()[-1]
    assert again["other_product"]["opened"] == str(new.pk)
    assert again["change"] > 0
    # Another shop can't press it.
    stranger = signed_in_client(User.objects.create_user("other"))
    assert stranger.post(press).status_code == 404


def test_a_name_not_found_asks_for_the_link(owner: User, monkeypatch: pytest.MonkeyPatch) -> None:
    session = a_chat(owner)
    says(session, "Do the talon")
    monkeypatch.setattr(other_products, "find_product_page", lambda **_: None)
    with pytest.raises(loop.Refused, match="paste its link here"):
        FindProduct(product="talon").run(a_call(session))
    assert session.other_products.get().state == State.NEEDS_LINK


@pytest.mark.parametrize("state", [State.OFFERED, State.NEEDS_LINK, State.OPENED])
def test_nothing_is_pushed_on_after_the_product_was_handed_over(
    owner: User, settings: Settings, state: str
) -> None:
    settings.PRODUCER_MOST_NUDGES = 2
    session = a_chat(owner)
    says(session, "Do the talon")
    assert tasks._nudge(session)
    says(session, "Do the talon!")
    OtherProduct.objects.create(session=session, name="talon", state=state)
    assert not tasks._nudge(session)


def test_a_link_after_a_filter_stop_opens_the_new_chat_without_the_producer(owner: User) -> None:
    session = a_chat(owner)
    notices.post_notice(
        session.jobs.get(), notices.AD_BLOCKED_BY_FILTER, "Stopped.", Message.Level.PROBLEM
    )
    says(session, "ok")
    assert own_chats.open_after_a_filter_stop(session) is None
    said = says(session, TALON)
    assert own_chats.open_after_a_filter_stop(session) == said.seq
    assert session.other_products.get().state == State.OPENED


def test_a_full_chat_keeps_its_words_and_gets_the_button(
    owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = a_chat(owner)
    says(session, "Another one")
    Session.objects.filter(pk=session.pk).update(producer_running=True)

    def full(*_: object) -> None:
        raise ChatTooLong("full", tokens=2, limit=1)

    monkeypatch.setattr(tasks, "_work_until_it_stops", full)
    tasks.run_producer(str(session.pk))

    last = session.messages.order_by("seq").last()
    assert last is not None and last.text == loop.CHAT_FULL
    assert last.other_product is not None and last.other_product.full_chat
    new = own_chats.open_chat(session, last.other_product.pk, pressed_by=owner)
    assert Message.objects.get(session=new).text == ROD


def test_a_message_before_the_first_ideas_cuts_the_turn_and_one_after_them_waits(
    owner: User,
) -> None:
    session = a_chat(owner)
    Session.objects.filter(pk=session.pk).update(
        producer_running=True, producer_gathered_at=timezone.now()
    )
    client = signed_in_client(owner)
    path = f"/api/sessions/{session.pk}/messages/"
    assert client.post(path, {"text": "Make it warm"}, format="json").status_code == 201
    session.refresh_from_db()
    assert session.cut_stamp == 1
    cut = session.messages.get(text="Make it warm").send_now_cut
    assert send_now.READ_AT_ONCE_OPENS in send_now.line(cast(Any, cut))

    # The owner pressed nothing, so Activity says nothing of it.
    rows = timeline.person_timeline(owner)["rows"]
    assert "Make it warm" in str(rows) and "Pressed Send now" not in str(rows)
    # Not a second time while that new turn hasn't started, but once it has.
    client.post(path, {"text": "And calm"}, format="json")
    session.refresh_from_db()
    assert session.cut_stamp == 1
    read_by_the_producer(session)
    client.post(path, {"text": "No music"}, format="json")
    session.refresh_from_db()
    assert session.cut_stamp == 2
    read_by_the_producer(session)
    card = a_call(session, tool="show_plan_card")
    PlanCard.objects.create(session=session, tool_call=card, card={})
    assert client.post(path, {"text": "And short"}, format="json").status_code == 201
    session.refresh_from_db()
    assert session.cut_stamp == 2


@pytest.mark.django_db(transaction=True)
def test_a_message_while_the_page_is_read_is_answered_first_and_the_page_comes_after(
    settings: Settings,
) -> None:
    settings.CUT_POLL_SECONDS = 0.01
    session = a_chat(User.objects.create_user("shop"), read=False)
    call = a_call(
        session, tool="read_page", call_id=f"{AUTOMATIC_PAGE_CALL}1", arguments={"link": ROD}
    )
    release = threading.Event()
    reads = []

    def read() -> str:
        reads.append(1)
        assert release.wait(10)
        connection.close()
        return "The page."

    says(session, "Do the talon instead")
    told = page_reads.unless_the_owner_writes(call, ROD, read)
    assert (told, call.asked_about) == (page_reads.NOT_READ_YET, STILL_READING)
    call.result, call.answer, call.finished_at = page_reads.NOT_READ_YET, "made", timezone.now()
    call.save()
    assert page_reads.owed(session) == call
    assert not page_reads.ready(session)
    # Another link of the same chat isn't read over it.
    with pytest.raises(loop.Refused, match="still being read"):
        page_reads.unless_the_owner_writes(a_call(session), TALON, read)

    read_by_the_producer(session)
    release.set()
    later = page_reads.follow_up(session)
    assert later is not None
    assert page_reads.unless_the_owner_writes(later, ROD, read) == "The page."
    assert (len(reads), page_reads.owed(session)) == (1, None)


@pytest.mark.django_db(transaction=True)
def test_a_page_read_stops_once_its_chat_was_left(settings: Settings) -> None:
    settings.CUT_POLL_SECONDS = 0.01
    session = a_chat(User.objects.create_user("shop"), read=False)
    copy = "7b0e1f0a-5a0f-4d6e-9a53-0d0f5a3c1b11"
    Session.objects.filter(pk=session.pk).update(producer_copy=copy)
    past = []

    def read() -> str:
        Session.objects.filter(pk=session.pk).update(producer_copy=None)
        page_reads.stop_if_let_go()
        past.append(1)
        return "The page."

    told = page_reads.unless_the_owner_writes(a_call(session), ROD, read)
    assert (told, past) == (page_reads.NOT_READ_YET, [])


def test_activity_says_the_app_opened_the_chat(owner: User) -> None:
    session = a_chat(owner)
    says(session, TALON)
    look(session)
    read_by_the_producer(session)
    own_chats.open_waiting(session)
    said = {
        row["label"]: row["by"]
        for row in timeline.person_timeline(owner)["rows"]
        if row["kind"] in ("chat_opened", "app_opened_chat")
    }
    assert said == {
        "Started a chat": "owner",
        "The app opened a new chat for another product: Chicken Talon": "app",
    }


def test_the_producer_is_never_told_of_starting_a_new_chat() -> None:
    wrong = re.compile(r"new (?:chat|session)\b", re.IGNORECASE)
    told = [PRODUCER.instructions]
    for spec in PRODUCER.tool_specs():
        told += [spec.description, str(spec.arguments.model_json_schema())]
    agents = Path(django_settings.BASE_DIR) / "agents"
    told += [file.read_text() for file in agents.rglob("*.md")]
    for file in agents.glob("*.py"):
        # These two hold what the app itself says to the owner.
        if file.name not in ("own_chats.py", "loop.py"):
            told += _strings(file)
    assert [text for text in told if wrong.search(text)] == []


def _strings(file: Path) -> list[str]:
    """Every string in the code, its docstrings aside: a tool's own is in its spec."""
    tree = ast.parse(file.read_text())
    docs = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
    ]


@pytest.mark.parametrize(
    ("text", "links"),
    [
        (
            f"see {TALON}, and shop.example/products/cap.",
            [TALON, "https://shop.example/products/cap"],
        ),
        ("mail me at a@shop.example/x or see shop.example", []),
        (f"[this]({TALON})", [TALON]),
    ],
)
def test_every_link_is_found_with_or_without_https(text: str, links: list[str]) -> None:
    assert every_link(text) == links


def test_a_new_chat_starts_with_the_words_and_only_its_link() -> None:
    text = f"Make these\n{TALON} and poultry.example/products/wide-perch"
    assert with_only(text, TALON) == f"Make these\n{TALON} and"
    assert with_only(text, PERCH) == f"Make these\nand {PERCH}"
    assert with_only("Do the talon", TALON) == f"Do the talon\n{TALON}"


def test_the_ideas_wait_goes_on_while_an_early_answered_page_is_read(owner: User) -> None:
    session = a_chat(owner, read=False)
    read = a_call(
        session,
        tool="read_page",
        call_id=f"{AUTOMATIC_PAGE_CALL}1",
        arguments={"link": ROD},
        asked_about=STILL_READING,
        answer="made",
        finished_at=timezone.now(),
    )
    ReadProgress.objects.create(call=read, facts={"page_done": True, "name": "Steel Rod"})
    for _ in range(2):  # Answered early, then taken up by the app's later call.
        told = ideas_wait.for_session(session)
        assert told is not None
        assert (told["page"]["name"], told["photos"]["state"]) == ("Steel Rod", "active")
        page_reads.follow_up(session)


@pytest.mark.parametrize(
    ("link", "is_one"),
    [
        ("https://www.instagram.com/p/C1a2b3/", False),
        ("https://www.tiktok.com/t/ZTabc/", False),
        ("https://someshop.example/p/abc", None),
        ("https://www.amazon.co.uk/Mug/dp/B0ABC", True),
        (TALON, True),
    ],
)
def test_a_page_that_turns_the_app_away_is_a_products_only_by_its_shops_address(
    link: str, is_one: bool | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*_: object, **__: object) -> None:
        raise page.PageRefused("answered 401")

    monkeypatch.setattr(page, "download", refused)
    seen = product_page_finder.look_at(link)
    assert (seen.product is not None, seen.told) == (bool(is_one), is_one is not None)


def test_links_sent_while_the_first_page_is_read_are_not_compared(owner: User) -> None:
    session = a_chat(owner, read=False)
    a_call(
        session,
        tool="read_page",
        call_id=f"{AUTOMATIC_PAGE_CALL}1",
        arguments={"link": ROD},
        asked_about=STILL_READING,
        answer="made",
        finished_at=timezone.now(),
    )
    says(session, f"{TALON} {PERCH}")
    assert look(session) is not None
    assert producer_page.start_owner_link(session) is None


def test_a_link_that_starts_another_leaves_it_whole() -> None:
    longer = f"{ROD}-2"
    assert with_only(f"{ROD}, {longer} please", longer) == f", {longer} please"


@pytest.mark.parametrize(("link_was_read", "state"), [(False, State.UNSURE), (True, State.OPENS)])
def test_after_a_pasted_page_only_the_producer_can_tell_another_product(
    owner: User, link_was_read: bool, state: str
) -> None:
    session = a_chat(owner)
    messages.add(session, role=Message.Role.USER, text="The page.", pasted_page=True)
    session.messages.filter(pasted_page=True).update(pasted_page_result=messages.PASTE_ACCEPTED)
    if link_was_read:  # What was pasted was a link, which the app then read.
        a_call(session, tool="read_page", answer="made", finished_at=timezone.now())
    says(session, TALON)
    look(session)
    assert session.other_products.get().state == state
