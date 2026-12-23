"""The shop's own link (ticket #2016): one press makes the shop's account and first session, any
later open lands in the same account, and it never opens an account it did not make."""

import threading
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection, transaction
from django.test import Client
from django.utils import timezone
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from accounts import founding_offer
from accounts.models import Card, Invite, PendingSignUp, SignUpLink, TermsVersion
from activity import timeline
from activity.models import Row, StaffAddress, StaffViewer
from agents import tasks
from chat.models import Message, Session
from jobs.product_page_finder import FoundProduct, NotOpened, product_at
from outreach import shop_links
from outreach.api import PastedLinkSerializer
from outreach.models import Mailbox, OutreachThread, ShopLink

from .conftest import signed_in_client

pytestmark = pytest.mark.django_db

PAGE = "https://copperline.example/products/copper-chain-bracelet"
EMAIL = "hello@copperline.example"


@pytest.fixture(autouse=True)
def no_earlier_tries() -> None:
    cache.clear()  # The limit on tries is counted there, which outlives a test.


@pytest.fixture(autouse=True)
def woken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The sessions the Producer was started in; it never runs here."""
    sent: list[str] = []
    monkeypatch.setattr(tasks.run_producer, "delay", sent.append)
    return sent


def a_thread() -> OutreachThread:
    mailbox, _ = Mailbox.objects.get_or_create(kind=Mailbox.Kind.INSTANTLY)
    return OutreachThread.objects.create(
        mailbox=mailbox,
        external_id="thread-1",
        shop_email=EMAIL,
        shop_name="Copperline",
        product_name="Copper Bracelet",
        open_url="https://app.instantly.example/thread-1",
    )


def a_link(**given: Any) -> ShopLink:
    found: dict[str, Any] = {
        "shop_name": "Copperline",
        "email": EMAIL,
        "product_page": PAGE,
        "product_name": "Copper Chain Bracelet",
        "product_photo": "https://cdn.copperline.example/bracelet.jpg",
        "product_search": ShopLink.Search.FOUND,
    }
    return ShopLink.objects.create(**(found | given))


def post(client: APIClient, link: ShopLink, what: str, **body: Any) -> Any:
    if what == "start":
        body = {"product_page": PAGE} | body
    return client.post(f"/api/shop-links/{link.token}/{what}/", body, format="json")


def nobody_signed_in(client: APIClient) -> bool:
    return "sessionid" not in client.cookies and client.get("/api/auth/me/").status_code == 401


def test_make_my_ad_makes_the_account_and_session_and_a_later_open_lands_in_it(
    woken: list[str], django_capture_on_commit_callbacks: Any
) -> None:
    link = a_link(thread=a_thread())
    phone = APIClient()
    opened = post(phone, link, "open", viewer="the-shop").json()
    assert Row.objects.get(kind=Row.Kind.LINK_OPENED).viewer == "the-shop"
    assert opened == {
        "state": "ready",
        "shop": "Copperline",
        "email": EMAIL,
        "product": {
            "search": "found",
            "page": PAGE,
            "name": "Copper Chain Bracelet",
            "photo": "https://cdn.copperline.example/bracelet.jpg",
        },
    }
    assert nobody_signed_in(phone)

    with django_capture_on_commit_callbacks(execute=True):
        started = post(phone, link, "start", email=EMAIL)
    assert started.status_code == 200, started.json()
    account = User.objects.get(username=EMAIL)
    session = Session.objects.get(owner=account)
    assert started.json()["state"] == "in"
    assert started.json()["session"] == str(session.pk)
    assert not account.is_staff and not account.has_usable_password()
    assert [(m.role, m.text) for m in session.messages.all()] == [(Message.Role.USER, PAGE)]
    assert woken == [str(session.pk)]
    assert phone.get("/api/auth/me/").json()["email"] == EMAIL

    # Another browser, and a second press: the same account, and no second session.
    laptop = APIClient()
    again = post(laptop, link, "open").json()
    assert (again["state"], again["session"]) == ("in", str(session.pk))
    assert laptop.get("/api/auth/me/").json()["email"] == EMAIL
    assert post(APIClient(), link, "start", email="else@x.example").json()["session"] == str(
        session.pk
    )
    assert Session.objects.count() == 1

    # Recorded once per open, and shown as the first three steps.
    assert Row.objects.filter(kind=Row.Kind.LINK_OPENED, shop_link=link).count() == 2
    (person,) = timeline.everyone()["people"]
    assert [step["key"] for step in person["steps"]][:4] == [
        "link_sent",
        "link_opened",
        "started",
        "first_message",
    ]
    assert all(step["at"] for step in person["steps"][:4])
    assert person["joined_by"] == "their own link"
    assert person["shop"]["name"] == "Copperline"
    labels = [row["label"] for row in timeline.person_timeline(account)["rows"]]
    assert labels[0] == "Their own link was made"
    assert sum(label.startswith("Opened their own link") for label in labels) == 2


@pytest.mark.parametrize("typed", ["Owner@Other.example", EMAIL])
def test_an_email_with_another_account_is_refused_and_signs_nobody_in(typed: str) -> None:
    User.objects.create_user(username=typed.lower(), email=typed.lower(), password="x")
    link = a_link()
    visitor = APIClient()
    refused = post(visitor, link, "start", email=typed)
    assert refused.status_code == 409
    assert refused.json()["code"] == "email_taken"
    assert nobody_signed_in(visitor)
    link.refresh_from_db()
    assert link.account is None and link.started_at is None
    assert not Session.objects.exists()


def test_a_switched_off_link_signs_nobody_in() -> None:
    link = a_link(account=User.objects.create(username=EMAIL), switched_off_at=timezone.now())
    visitor = APIClient()
    assert visitor.get(f"/api/shop-links/{link.token}/").status_code == 404
    for what in ("open", "product", "start"):
        assert post(visitor, link, what, email=EMAIL, page=PAGE).status_code == 404
    assert nobody_signed_in(visitor)


@pytest.mark.parametrize("made", [{"is_staff": True}, {"is_active": False}])
def test_an_account_made_staff_or_closed_since_is_not_opened(made: dict[str, bool]) -> None:
    link = a_link(account=User.objects.create(username=EMAIL, **made))
    visitor = APIClient()
    assert post(visitor, link, "open").status_code == 404
    assert nobody_signed_in(visitor)


def test_staff_are_not_counted_or_signed_out_and_cannot_start_for_the_shop() -> None:
    link = a_link()
    staff = Client()
    staff.force_login(User.objects.create(username="julian@adforge.test", is_staff=True))
    opened = staff.post(f"/api/shop-links/{link.token}/open/")
    assert opened.json()["state"] == "ready"
    refused = staff.post(f"/api/shop-links/{link.token}/start/", {"email": EMAIL})
    assert refused.json()["code"] == "staff"

    link.account = User.objects.create(username=EMAIL)
    link.save()
    assert staff.post(f"/api/shop-links/{link.token}/open/").json()["state"] == "staff"
    assert staff.get("/api/auth/me/").json()["is_staff"]
    link.refresh_from_db()
    assert link.opened_at is None and link.started_at is None
    assert not Row.objects.filter(kind=Row.Kind.LINK_OPENED).exists()


@pytest.mark.parametrize("other", ["sara@gmial.com", "sara@gmailcom"])
def test_a_mistyped_email_keeps_both_spellings(other: str) -> None:
    link = a_link()
    typed = {"email": "Sara@gmail.com", "other_email": other}
    assert post(APIClient(), link, "start", **typed).status_code == 200
    link.refresh_from_db()
    assert (link.email, link.other_email) == ("sara@gmail.com", other)


@pytest.mark.parametrize(("typed", "joins"), [(EMAIL, True), ("sara@else.example", False)])
def test_a_waiting_card_joins_only_the_email_the_link_was_sent_to(typed: str, joins: bool) -> None:
    card = Card.objects.create(
        email=typed,
        price=20,
        ads_a_month=30,
        stripe_customer_id="cus_1",
        terms_version=TermsVersion.objects.create(number=99, text="Terms"),
    )
    assert post(APIClient(), a_link(), "start", email=typed).status_code == 200
    card.refresh_from_db()
    assert (card.user is not None) is joins


def test_a_link_stops_opening_a_typed_emails_account_once_its_owner_sets_a_password() -> None:
    link = a_link()
    shop = APIClient()
    assert post(shop, link, "start", email="owner@else.example").status_code == 200
    # Nobody has shown the email is theirs yet, so a card added for it on /pay waits.
    assert founding_offer.account_with("owner@else.example") is None

    invite = Invite.objects.create(email="owner@else.example")
    owner = APIClient().post(f"/api/auth/invites/{invite.token}/", {"password": "their-own-91"})
    assert owner.status_code == 200, owner.content

    visitor = APIClient()
    assert post(visitor, link, "open").json()["state"] == "sign_in"
    assert post(visitor, link, "start", email=EMAIL).json()["code"] == "sign_in"
    assert nobody_signed_in(visitor)
    assert shop.get("/api/auth/me/").status_code == 401  # Its earlier sign-in ended too.
    assert founding_offer.account_with("owner@else.example") is not None


def test_a_link_used_with_the_email_it_was_sent_to_works_after_a_password() -> None:
    link = a_link()
    post(APIClient(), link, "start", email=EMAIL)
    account = User.objects.get(username=EMAIL)
    account.set_password("their-own-91")
    account.save()
    assert post(APIClient(), link, "open").json()["state"] == "in"


@pytest.mark.parametrize(("typed", "ends"), [(EMAIL, True), ("sara@else.example", False)])
def test_starting_ends_a_sign_up_left_unconfirmed(typed: str, ends: bool) -> None:
    # A typed email's stays: only its owner can confirm it.
    PendingSignUp.objects.create(email=typed, password="x", link=SignUpLink.objects.create())
    assert post(APIClient(), a_link(), "start", email=typed).status_code == 200
    assert PendingSignUp.objects.exists() is not ends


def test_a_product_changed_under_the_page_starts_nothing() -> None:
    link = a_link()
    shown = "https://copperline.example/products/copper-cuff"
    refused = post(APIClient(), link, "start", email=EMAIL, product_page=shown)
    assert refused.json()["code"] == "product_changed"
    assert not User.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("second", ["start", "paste"])
def test_a_press_that_waited_for_another_finds_what_it_made(second: str) -> None:
    link = a_link()
    locked, results = threading.Event(), []

    def first() -> None:
        try:
            with transaction.atomic():
                shop_links.start(link.token, email=EMAIL, product_page=PAGE)
                locked.set()
                threading.Event().wait(0.5)  # Hold the link until the second waits for it.
        finally:
            connection.close()

    def then() -> None:
        locked.wait(5)
        try:
            if second == "start":
                started = shop_links.start(link.token, email="b@x.example", product_page=PAGE)
                results.append(started.account.username)
            else:
                shop_links.set_product(
                    link.token, FoundProduct(link=f"{PAGE}-2", name="", photo="")
                )
        except shop_links.AlreadyStarted:
            results.append("already started")
        finally:
            connection.close()

    threads = [threading.Thread(target=first), threading.Thread(target=then)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert results == [EMAIL if second == "start" else "already started"]
    assert (User.objects.count(), Session.objects.count()) == (1, 1)
    link.refresh_from_db()
    assert link.product_page == PAGE


def test_a_page_with_an_address_too_long_to_keep_is_refused_and_a_nul_is_dropped() -> None:
    link = a_link()
    with pytest.raises(NotOpened):
        shop_links.set_product(link.token, FoundProduct(f"{PAGE}?{'a' * 2000}", "", ""))
    assert shop_links.set_product(link.token, FoundProduct(PAGE, "Cu\x00ff", "")).product_name == (
        "Cuff"
    )


@pytest.mark.parametrize("what", ["open", "product", "start"])
def test_a_call_from_another_site_is_refused(what: str) -> None:
    visitor = APIClient(enforce_csrf_checks=True)
    assert post(visitor, a_link(), what, email=EMAIL, page=PAGE).status_code == 403
    assert nobody_signed_in(visitor)


def test_a_refused_first_message_makes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("chat.api.another_session_is_busy", lambda session: True)
    link = a_link()
    visitor = APIClient()
    assert post(visitor, link, "start", email=EMAIL).json()["code"] == "not_sent"
    assert not User.objects.filter(username=EMAIL).exists()
    assert nobody_signed_in(visitor)


def test_the_page_follows_the_product_search() -> None:
    link = a_link(product_page="", product_search=ShopLink.Search.LOOKING)

    def shown() -> Any:
        return APIClient().get(f"/api/shop-links/{link.token}/").json()["product"]["search"]

    assert shown() == "looking"
    assert post(APIClient(), link, "start", email=EMAIL).json()["code"] == "no_product"
    # A search that died doesn't keep the shop waiting.
    ShopLink.objects.update(made_at=timezone.now() - shop_links.LOOKS_FOR - timedelta(seconds=1))
    assert shown() == "not_found"
    ShopLink.objects.update(product_page=PAGE, product_search=ShopLink.Search.FOUND)
    assert shown() == "found"


def test_a_pasted_product_takes_the_links_place(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/copper-cuff").respond_with_data(
        '<meta property="og:title" content="Copper Cuff">'
        '<meta property="og:image" content="/cuff.jpg"><p>A cuff.</p>',
        content_type="text/html",
    )
    cuff = httpserver.url_for("/copper-cuff")
    link = a_link()
    assert post(APIClient(), link, "product", page=f"{cuff}?utm_source=mail").json()["product"] == {
        "search": "found",
        "page": cuff,
        "name": "Copper Cuff",
        "photo": httpserver.url_for("/cuff.jpg"),
    }
    link.refresh_from_db()
    assert link.product_page == cuff


def test_a_link_typed_without_https_gets_it() -> None:
    typed = PastedLinkSerializer(data={"page": "copperline.example/products/copper-cuff"})
    typed.is_valid(raise_exception=True)
    assert typed.validated_data["page"] == "https://copperline.example/products/copper-cuff"


@pytest.mark.parametrize("answer", [403, 503])
def test_a_page_that_turns_us_away_is_still_taken(httpserver: HTTPServer, answer: int) -> None:
    httpserver.expect_request("/cuff").respond_with_data("", status=answer)
    cuff = httpserver.url_for("/cuff")
    assert product_at(cuff) == FoundProduct(link=cuff, name="", photo="")


def test_a_page_that_is_not_there_is_refused_and_the_product_kept(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/gone").respond_with_data("", status=404)
    link = a_link()
    for typed in ("not a link", httpserver.url_for("/gone")):
        assert post(APIClient(), link, "product", page=typed).json()["code"] == "no_page"
    link.refresh_from_db()
    assert link.product_name == "Copper Chain Bracelet"


def test_a_shop_shows_on_activity_before_it_has_an_account() -> None:
    a_link(thread=a_thread(), opened_at=timezone.now())
    (row,) = timeline.everyone()["people"]
    assert row["id"] is None and row["stopped_at"] == "link_opened"
    assert row["shop"] == {
        "name": "Copperline",
        "switched_off": False,
        "thread": {
            "url": "https://app.instantly.example/thread-1",
            "wrote_to": EMAIL,
            "from": "Instantly",
            "reply": None,
            "letter": None,
            "never_write": False,
        },
    }


def test_a_signed_out_staff_phone_is_not_counted_and_cannot_start_for_the_shop() -> None:
    link = a_link()
    StaffViewer.objects.create(viewer="julians-phone", at=timezone.now())
    phone = APIClient(REMOTE_ADDR="198.51.100.9")

    opened = post(phone, link, "open", viewer="julians-phone")
    refused = post(phone, link, "start", email=EMAIL, viewer="julians-phone")

    assert opened.json()["state"] == "ready"
    assert (refused.status_code, refused.json()["code"]) == (409, "staff")
    link.refresh_from_db()
    assert (link.opened_at, link.account) == (None, None)
    assert not Row.objects.exists()


def test_a_shop_on_an_address_staff_used_can_still_start() -> None:
    link = a_link()
    StaffAddress.objects.create(network="198.51.100.9", last_seen_at=timezone.now())
    shop = APIClient(REMOTE_ADDR="198.51.100.9")

    post(shop, link, "open", viewer="the-shop")

    assert not StaffViewer.objects.exists()
    assert post(shop, link, "start", email=EMAIL, viewer="the-shop").status_code == 200


def test_staff_make_a_threads_link_by_hand_once_and_switch_it_off_and_on() -> None:
    thread = a_thread()
    staff = Client()
    staff.force_login(User.objects.create(username="s", is_staff=True, is_superuser=True))

    def press(model: str, action: str, pk: int) -> str:
        body = {"action": action, "_selected_action": pk}
        return staff.post(f"/admin/outreach/{model}/", body, follow=True).content.decode()

    made = press("outreachthread", "make_shop_link", thread.pk)
    press("outreachthread", "make_shop_link", thread.pk)
    link = ShopLink.objects.get()
    assert f"/start/{link.token}" in made
    assert (link.shop_name, link.email) == ("Copperline", EMAIL)

    press("shoplink", "switch_off", link.pk)
    assert signed_in_client().get(f"/api/shop-links/{link.token}/").status_code == 404
    press("shoplink", "switch_on", link.pk)
    assert signed_in_client().get(f"/api/shop-links/{link.token}/").status_code == 200
