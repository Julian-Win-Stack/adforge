"""One shop's link in an email to another (ADR 0067): the catch, the line on To send and its
buttons, the lock on the link, and To send's own stop. Nothing locks or sends without a press."""

from datetime import timedelta
from functools import partial
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from pytest_django import Settings as SettingsWrapper
from rest_framework.test import APIClient

from accounts import first_password
from activity.models import Row, StaffViewer
from chat import messages
from chat.models import Attachment, Message, Session, SharedVideo
from gateway.fake import FakeModel
from outreach import draft_writing, drafts, mailboxes, shop_links, tasks, wrong_links
from outreach.models import (
    Draft,
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    ShopChat,
    ShopLink,
    WrongLink,
)

from .conftest import signed_in_client

pytestmark = pytest.mark.django_db

SITE = "https://app.example"


@pytest.fixture(autouse=True)
def set_up(settings: SettingsWrapper, monkeypatch: pytest.MonkeyPatch) -> None:
    cache.clear()
    settings.PUBLIC_APP_URL = SITE
    settings.STAFF_ALERTS_TO = "julian@adforge.test"
    monkeypatch.setattr(tasks.keep_drafts, "delay", lambda: None)
    OutreachSettings.current()
    OutreachSettings.objects.update(links_checked_from=timezone.now() - timedelta(days=2))


@pytest.fixture
def staff() -> APIClient:
    return signed_in_client(User.objects.create_user(username="julian", is_staff=True))


def a_shop(name: str, **more: Any) -> OutreachThread:
    facts = {"shop_name": name, "shop_email": f"hello@{name.lower()}.example", **more}
    return OutreachThread.objects.create(
        mailbox=mailboxes.instantly_mailbox(), external_id=f"thread {name} {more}", **facts
    )


def its_link(thread: OutreachThread, **more: Any) -> ShopLink:
    link = shop_links.for_thread(thread)
    ShopLink.objects.filter(pk=link.pk).update(
        product_page="https://pearls.example/p", product_search="found", **more
    )
    link.refresh_from_db()
    return link


def start(link: ShopLink) -> str:
    return f"{SITE}/start/{link.token}"


def julian_wrote(thread: OutreachThread, text: str, *, days_ago: float = 0) -> OutreachMessage:
    return thread.messages.create(
        external_id=f"m{OutreachMessage.objects.count()}",
        sender="julian",
        text=text,
        at=timezone.now() - timedelta(days=days_ago),
    )


def caught() -> list[tuple[str, str]]:
    """Who got a wrong link, and whose it is."""
    wrong_links.catch()
    return [(str(one.message.thread), one.shop) for one in WrongLink.objects.order_by("pk")]


# --- The catch ---


def test_another_shops_start_link_is_caught_and_told_once_and_nothing_else_happens(
    staff: APIClient,
) -> None:
    pearls, libas = a_shop("Pearls"), a_shop("Libas")
    link = its_link(pearls)
    julian_wrote(libas, f"Try the app here: {start(link)}.\n\nJulian")

    assert caught() == [("Libas", "Pearls")]
    assert caught() == [("Libas", "Pearls")]

    [told] = mail.outbox
    assert told.to == ["julian@adforge.test"]
    said = "Your email to Libas carries Pearls' link."
    assert said in told.body
    page = staff.get("/api/outreach/to-send/").json()
    [line] = page["wrong_links"]
    assert (line["words"], line["can_lock"], line["locked"]) == (said, True, False)
    assert staff.get("/api/outreach/summary/").json()["to_send"] == 1
    link.refresh_from_db()
    assert link.locked_at is None and not Draft.objects.exists()


def test_every_look_at_the_mailboxes_looks_for_wrong_links(
    settings: SettingsWrapper, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.INSTANTLY_API_KEY = ""
    monkeypatch.setattr(tasks.keep_drafts, "apply_async", lambda **_: None)
    monkeypatch.setattr(
        tasks.catch_wrong_links, "apply_async", lambda **_: tasks.catch_wrong_links()
    )
    julian_wrote(a_shop("Libas"), start(its_link(a_shop("Pearls"))))
    tasks.check_mailboxes()
    assert WrongLink.objects.count() == 1


def test_a_shops_own_link_in_any_of_its_threads_is_right() -> None:
    first = a_shop("Pearls", shop_email="Hello@Pearls.example")
    second = a_shop("Pearls again", shop_email="hello@pearls.example")
    typed = a_shop("Pearls owner", shop_email="owner@home.example")
    link = its_link(first, email="owner@home.example", email_typed=True)
    for thread in (first, second, typed):
        julian_wrote(thread, start(link))
    assert caught() == []


def test_a_link_nobody_has_and_a_shops_own_email_are_left_alone() -> None:
    pearls, libas = a_shop("Pearls"), a_shop("Libas")
    link = its_link(pearls)
    julian_wrote(libas, f"{SITE}/start/not-a-link {start(link)[:-1]}")
    libas.messages.create(
        external_id="shop", sender="shop", pile="other", text=start(link), at=timezone.now()
    )
    assert caught() == []


def test_emails_from_before_the_catch_are_not_looked_at() -> None:
    link = its_link(a_shop("Pearls"))
    libas = a_shop("Libas")
    julian_wrote(libas, start(link), days_ago=3)
    # Nor is the old email when a new one only has it quoted below.
    quoted = f"Sorry, here is yours.\n\nOn Mon, Dec 28, 2026, Julian wrote:\n> {start(link)}"
    julian_wrote(libas, quoted)
    assert caught() == []


def test_a_wrong_link_below_a_quote_mark_is_still_caught_when_it_is_new() -> None:
    link = its_link(a_shop("Pearls"))
    julian_wrote(a_shop("Libas"), f"Hi\n\n-----Original message-----\n{start(link)}")
    assert caught() == [("Libas", "Pearls")]


def test_one_email_that_cannot_be_looked_at_holds_up_no_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    link = its_link(a_shop("Pearls"))
    broken = julian_wrote(a_shop("Libas"), start(link))
    julian_wrote(a_shop("Molly"), start(link))
    really = wrong_links._look

    def look(message: OutreachMessage, shops: Any) -> Any:
        if message == broken:
            raise RuntimeError
        return really(message, shops)

    monkeypatch.setattr(wrong_links, "_look", look)
    assert caught() == [("Molly", "Pearls")]


# --- A wrong video ---


def a_video(name: str, thread: OutreachThread | None = None) -> str:
    """The link of a video in a chat staff made, for this shop."""
    staff = User.objects.get_or_create(username="maker", is_staff=True)[0]
    session = Session.objects.create(name=name, owner=staff)
    if thread:
        ShopChat.objects.create(session=session, thread=thread)
    messages.add(
        session,
        role=Message.Role.AGENT,
        text="Here is your ad.",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, f"{name}.mp4")],
    )
    attachment = Attachment.objects.get(file=f"{name}.mp4")
    return f"{SITE}/watch/{SharedVideo.objects.create(attachment=attachment).token}"


def test_a_video_of_another_shops_chat_is_caught_and_cannot_be_locked(staff: APIClient) -> None:
    pearls, libas = a_shop("Pearls"), a_shop("Libas")
    video = a_video("jeans", pearls)
    julian_wrote(pearls, video)
    julian_wrote(libas, video)
    assert caught() == [("Libas", "Pearls")]
    [line] = staff.get("/api/outreach/to-send/").json()["wrong_links"]
    assert line["words"] == "Your email to Libas carries the link to Pearls' video."
    assert not line["can_lock"]
    assert staff.post(f"/api/outreach/wrong-links/{line['id']}/lock/").status_code == 409


def test_a_video_whose_shop_is_only_known_from_an_earlier_email_is_that_shops() -> None:
    pearls, libas = a_shop("Pearls"), a_shop("Libas")
    video = a_video("no shop in its name")
    julian_wrote(pearls, video, days_ago=1)
    julian_wrote(libas, video)
    assert caught() == [("Libas", "Pearls")]


def test_a_video_emailed_to_another_address_of_its_shop_is_right() -> None:
    hello = a_shop("Pearls", website="pearls.example")
    jo = a_shop("Pearls", shop_email="jo@pearls.example", website="pearls.example")
    julian_wrote(jo, a_video("jeans", hello))
    assert caught() == []


def test_the_same_wrong_video_emailed_again_is_caught_again() -> None:
    pearls, libas = a_shop("Pearls"), a_shop("Libas")
    video = a_video("jeans", pearls)
    julian_wrote(libas, video, days_ago=1)
    julian_wrote(libas, f"Did you see it? {video}")
    assert caught() == [("Libas", "Pearls")] * 2


def test_a_video_nobody_can_say_the_shop_of_is_left_alone() -> None:
    video = a_video("no shop in its name")
    first, second, third = a_shop("One"), a_shop("Two"), a_shop("Three")
    # Its first email says nothing of whose it was before; two earlier shops say no one shop.
    julian_wrote(first, video, days_ago=1.5)
    OutreachMessage.objects.update(links_checked_at=timezone.now())
    julian_wrote(second, video, days_ago=1)
    OutreachMessage.objects.update(links_checked_at=timezone.now())
    julian_wrote(third, video)
    julian_wrote(second, f"{video} again")
    assert caught() == []


# --- His buttons ---


def a_wrong_link() -> tuple[WrongLink, ShopLink]:
    account = User.objects.create(username="hello@pearls.example", email="hello@pearls.example")
    link = its_link(a_shop("Pearls"), account=account)
    message = julian_wrote(a_shop("Libas"), start(link), days_ago=0.5)
    wrong_links.catch()
    return WrongLink.objects.get(message=message), link


def press(staff: APIClient, wrong: WrongLink, button: str) -> Any:
    return staff.post(f"/api/outreach/wrong-links/{wrong.pk}/{button}/")


def test_the_right_link_email_waits_on_to_send_and_says_why_when_it_cannot(
    staff: APIClient,
) -> None:
    wrong, _ = a_wrong_link()
    assert press(staff, wrong, "write").status_code == 204
    draft = Draft.objects.get()
    assert (str(draft.thread), draft.kind, draft.state) == ("Libas", "asked_for", "waiting")
    refused = press(staff, wrong, "write")
    assert (refused.status_code, refused.json()["detail"]) == (409, drafts.EMAIL_WAITS)


def _says(words: str, _: object) -> dict[str, str]:
    return {"email": words}


def test_the_right_link_email_is_held_back_without_the_shops_own_link(
    staff: APIClient, fake_model: FakeModel
) -> None:
    wrong, _ = a_wrong_link()
    press(staff, wrong, "write")
    draft = Draft.objects.get()
    for says, fine in (("Sorry about that!", False), ("Sorry! Yours: [their link]", True)):
        fake_model.answer_unscripted(draft_writing.PURPOSE, partial(_says, says))
        Draft.objects.update(write_due_since=timezone.now())
        draft_writing.write(draft.pk)
        draft.refresh_from_db()
        assert (draft.problem == "") is fine
    own = ShopLink.objects.get(thread=draft.thread)
    assert draft.text == f"Sorry! Yours: {start(own)}"


def test_a_dismissed_line_is_gone_and_stays_gone(staff: APIClient) -> None:
    wrong, _ = a_wrong_link()
    assert press(staff, wrong, "dismiss").status_code == 204
    wrong_links.catch()
    assert staff.get("/api/outreach/to-send/").json()["wrong_links"] == []


def test_a_locked_links_line_is_counted_only_for_an_email_after_the_lock(
    staff: APIClient,
) -> None:
    wrong, link = a_wrong_link()

    def counted() -> int:
        count: int = staff.get("/api/outreach/summary/").json()["to_send"]
        return count

    assert counted() == 1
    press(staff, wrong, "lock")
    assert counted() == 0
    julian_wrote(a_shop("Molly"), start(link))
    wrong_links.catch()
    assert counted() == 1


def test_staff_can_unlock_a_link_in_the_admin(staff: APIClient) -> None:
    wrong, link = a_wrong_link()
    press(staff, wrong, "lock")
    admin = Client()
    admin.force_login(User.objects.create(username="s", is_staff=True, is_superuser=True))
    admin.post("/admin/outreach/shoplink/", {"action": "unlock", "_selected_action": link.pk})
    link.refresh_from_db()
    assert (link.locked_at, link.lock_from) == (None, None)


def test_a_browser_signed_in_to_a_locked_links_account_cannot_set_its_password_in_the_app(
    staff: APIClient,
) -> None:
    wrong, link = a_wrong_link()
    assert link.account is not None
    link.account.set_unusable_password()
    link.account.save()
    assert first_password.way(link.account) == "here"
    press(staff, wrong, "lock")
    assert first_password.way(User.objects.get(pk=link.account.pk)) == "by_email"


def test_only_staff_may_press() -> None:
    wrong, _ = a_wrong_link()
    assert press(APIClient(), wrong, "lock").status_code == 401


# --- Who gets in while it is locked ---


def opens(link: ShopLink, who: APIClient | None = None, **given: str) -> Any:
    return (who or APIClient()).post(
        f"/api/shop-links/{link.token}/open/", {"viewer": "someone", **given}, format="json"
    )


def opened_before(link: ShopLink, viewer: str, *, days_ago: float) -> None:
    at = timezone.now() - timedelta(days=days_ago)
    Row.objects.create(kind=Row.Kind.LINK_OPENED, shop_link=link, viewer=viewer, at=at)


def test_a_locked_link_tells_a_stranger_nothing_until_the_links_own_email_is_typed(
    staff: APIClient,
) -> None:
    wrong, link = a_wrong_link()
    assert opens(link).json()["state"] == "in"  # As today, until he presses.
    assert press(staff, wrong, "lock").status_code == 204
    mail.outbox.clear()

    visitor = APIClient()
    assert opens(link, visitor).json() == {"state": "locked", "detail": ""}
    assert visitor.get(f"/api/shop-links/{link.token}/").json() == {"state": "locked", "detail": ""}
    refused = opens(link, visitor, email="info@libas.example").json()
    assert refused == {"state": "locked", "detail": "This link isn't yours."}
    assert visitor.get("/api/auth/me/").status_code == 401
    [told] = mail.outbox
    assert "info@libas.example" in told.body and "Pearls" in told.body

    assert opens(link, visitor, email=" Hello@Pearls.example ").json()["state"] == "in"
    assert opens(link, visitor).json()["state"] == "in"

    assert press(staff, wrong, "unlock").status_code == 204
    assert opens(link).json()["state"] == "in"


def test_a_browser_that_used_the_link_before_the_wrong_email_gets_in(staff: APIClient) -> None:
    wrong, link = a_wrong_link()
    opened_before(link, "the-shop", days_ago=1)
    opened_before(link, "the-stranger", days_ago=0.4)
    press(staff, wrong, "lock")
    assert opens(link, viewer="the-shop").json()["state"] == "in"
    assert opens(link, viewer="the-stranger").json()["state"] == "locked"
    assert opens(link, viewer="").json()["state"] == "locked"


def test_the_first_wrong_email_counts_when_the_link_went_to_two_shops(staff: APIClient) -> None:
    _, link = a_wrong_link()
    opened_before(link, "the-stranger", days_ago=0.4)
    julian_wrote(a_shop("Molly"), start(link))
    wrong_links.catch()
    press(staff, WrongLink.objects.latest("pk"), "lock")
    assert opens(link, viewer="the-stranger").json()["state"] == "locked"


def test_a_browser_signed_in_to_the_links_account_gets_in_and_another_account_does_not(
    staff: APIClient,
) -> None:
    wrong, link = a_wrong_link()
    press(staff, wrong, "lock")
    shop, other = APIClient(), APIClient()
    assert link.account is not None
    shop.force_login(link.account)
    other.force_login(User.objects.create(username="other"))
    assert opens(link, shop).json()["state"] == "in"
    assert opens(link, other).json()["state"] == "locked"


def test_staff_browsers_see_a_locked_link_as_before_but_not_whoever_says_the_robots_name(
    staff: APIClient,
) -> None:
    wrong, link = a_wrong_link()
    press(staff, wrong, "lock")
    signed_in = APIClient()
    signed_in.force_login(User.objects.get(username="julian"))
    assert opens(link, signed_in).json()["state"] == "staff"
    StaffViewer.objects.create(viewer="julians-phone", at=timezone.now())
    assert opens(link, viewer="julians-phone").json()["state"] == "in"
    # Its id is in this public repo.
    assert opens(link, viewer="deploy-check-robot").json()["state"] == "locked"


def test_a_locked_link_not_started_yet_starts_only_for_someone_let_in(staff: APIClient) -> None:
    link = its_link(a_shop("Pearls"))
    julian_wrote(a_shop("Libas"), start(link))
    wrong_links.catch()
    press(staff, WrongLink.objects.get(), "lock")
    visitor = APIClient()

    def tries(what: str) -> Any:
        body = {"page": "x.example", "email": "me@x.example", "product_page": link.product_page}
        return visitor.post(f"/api/shop-links/{link.token}/{what}/", body, format="json")

    for what in ("product", "start"):
        assert tries(what).json()["code"] == "locked"
    link.refresh_from_db()
    assert link.account is None and link.opened_at is None
    assert not Row.objects.filter(kind=Row.Kind.LINK_OPENED).exists()

    assert opens(link, visitor, email="hello@pearls.example").json()["state"] == "ready"
    page = visitor.get(f"/api/shop-links/{link.token}/").json()
    assert (page["state"], page["shop"]) == ("ready", "Pearls")


def test_wrong_emails_bring_the_line_back_and_staff_get_a_few_emails_a_day(
    staff: APIClient,
) -> None:
    wrong, link = a_wrong_link()
    press(staff, wrong, "lock")
    press(staff, wrong, "dismiss")
    mail.outbox.clear()
    for number in range(8):
        opens(link, email=f"{number}@x.example")
        opens(link, email=f"{number}@x.example")
    assert len(mail.outbox) == 5
    assert len(staff.get("/api/outreach/to-send/").json()["wrong_links"]) == 1


# --- To send stops his own Send ---


def test_an_email_he_edited_with_another_shops_link_cannot_go(
    staff: APIClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []
    monkeypatch.setattr(mailboxes, "refresh", lambda thread: None)
    monkeypatch.setattr(mailboxes, "reply", lambda thread, text, to=None: sent.append(text))
    link, libas = its_link(a_shop("Pearls")), a_shop("Libas")
    own = its_link(libas)
    draft = Draft.objects.create(
        thread=libas, kind="asked_for", text="Hi", written_at=timezone.now()
    )
    path = f"/api/outreach/drafts/{draft.pk}/"

    def saves(text: str, shown: str, problem: str = "") -> Any:
        body = {"text": text, "shown": shown, "problem": problem}
        assert staff.put(path, body, format="json").status_code == 204
        [row] = staff.get("/api/outreach/to-send/").json()["rows"]
        return row["problem"]

    wrong = f"Hi, try {start(link)}"
    problem = saves(wrong, "Hi")
    assert "Pearls' link" in problem
    refused = staff.post(f"{path}send/", {"text": wrong}, format="json")
    assert (refused.status_code, refused.json()["detail"]) == (409, problem)
    assert not sent

    right = f"Hi, try {start(own)}"
    assert saves(right, wrong, problem) == ""
    assert staff.post(f"{path}send/", {"text": right}, format="json").status_code == 204
    assert sent == [right]
