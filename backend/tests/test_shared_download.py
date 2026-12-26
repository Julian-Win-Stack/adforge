"""Shared links are watch only (spec #2083, ticket #2085), except an ad staff sent to one shop:
its page offers Download once the shop has a card and asks for the card until then. Stripe is
faked at accounts/payments.py."""

from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser, User
from django.core.cache import cache
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import founding_offer, payments
from accounts.models import Card, CardPage, OfferSettings
from activity import shared_download, shops, timeline
from activity.models import Row, SharedAnswer, StaffViewer
from chat.models import Attachment, Message, Session, SharedVideo
from outreach import shop_links
from outreach.models import Mailbox, OutreachThread, ShopChat, ShopLink

from .test_pay_in_app import FakeStripeWithPay

pytestmark = pytest.mark.django_db

SITE = "https://app.example.test"
SHOP = "hello@shop.test"
VIEWER = "4b0c6f0e-7d1a-4f0e-9a51-2f7c3e1d9a10"


@pytest.fixture(autouse=True)
def stripe(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> FakeStripeWithPay:
    cache.clear()  # The card page's limit counts tries there, and it outlives a test.
    fake = FakeStripeWithPay()
    for name in ("open_card_page", "saved_card", "open_pay_page", "payment", "close_page"):
        monkeypatch.setattr(payments, name, getattr(fake, name))
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(days=90)).isoformat()
    settings.STRIPE_SECRET_KEY = "sk_test_fake"
    settings.PUBLIC_APP_URL = SITE
    return fake


@pytest.fixture
def julian() -> User:
    return User.objects.create_user("julian@app.test", "julian@app.test", is_staff=True)


def _link(owner: User) -> SharedVideo:
    session = Session.objects.create(owner=owner, name="Cuban link bracelet")
    message = Message.objects.create(session=session, seq=1, role=Message.Role.AGENT)
    video = Attachment.objects.create(
        message=message, position=1, kind=Attachment.Kind.VIDEO, file="ad.mp4", ad=1
    )
    return SharedVideo.objects.create(attachment=video, made_by=owner)


def _thread(link: SharedVideo, email: str = SHOP) -> OutreachThread:
    """The email thread of the shop the link's chat is for."""
    mailbox, _ = Mailbox.objects.get_or_create(kind=Mailbox.Kind.INSTANTLY)
    thread = OutreachThread.objects.create(
        mailbox=mailbox, external_id=f"thread-{email}", shop_email=email, shop_name="Shop"
    )
    ShopChat.objects.create(session=link.attachment.message.session, thread=thread)
    return thread


@pytest.fixture
def sent(julian: User) -> SharedVideo:
    """A link to an ad Julian made and sent to SHOP."""
    link = _link(julian)
    _thread(link)
    return link


def _client(user: User | None = None) -> APIClient:
    client = APIClient()
    if user is not None:
        client.force_login(user)
    return client


def _download(link: SharedVideo, user: User | None = None, **query: str) -> dict[str, Any]:
    page = _client(user).get(f"/api/shared/{link.token}/", {"viewer": VIEWER} | query)
    assert page.status_code == 200
    said: dict[str, Any] = page.json()["download"]
    return said


def _press(link: SharedVideo, user: User | None = None) -> Any:
    return _client(user).post(f"/api/shared/{link.token}/card/", {"viewer": VIEWER}, format="json")


def _card(email: str = SHOP, **given: Any) -> Card:
    return Card.objects.create(
        email=email,
        stripe_customer_id="cus_kept",
        terms_version=founding_offer.current_terms(),
        price=20,
        ads_a_month=30,
        **given,
    )


def test_a_link_the_shop_made_is_watch_only_for_everyone_and_leads_to_the_app(
    julian: User,
) -> None:
    owner = User.objects.create_user(SHOP, SHOP, "a-password")
    link = _link(owner)

    for viewer in (None, owner, julian):
        assert _download(link, viewer) == {"state": "none", "app_link": f"{SITE}/"}
    assert _press(link).status_code == 404


def test_a_shop_with_no_password_is_led_to_the_app_only_while_signed_in(
    settings: Settings,
) -> None:
    owner = User.objects.create_user(SHOP, SHOP)  # It came in by its own link.
    link = _link(owner)

    assert shared_download.state(link, AnonymousUser()) == {"state": "none"}
    assert shared_download.state(link, owner) == {"state": "none", "app_link": f"{SITE}/"}
    settings.STRIPE_SECRET_KEY = ""  # The offer is off.
    assert shared_download.state(link, owner) == {"state": "open"}


def test_a_staff_link_that_fits_no_single_shop_is_watch_only(julian: User) -> None:
    link = _link(julian)
    assert _download(link) == {"state": "none"}
    assert _press(link).status_code == 404


def test_an_ad_sent_to_a_shop_with_no_card_asks_for_it(sent: SharedVideo, julian: User) -> None:
    said = _download(sent)

    own = ShopLink.objects.get()
    assert said["state"] == "ask"
    assert said["box"]["kind"] == "card"
    assert said["shop_link"] == f"{SITE}/start/{own.token}"
    assert own.sent_at is None  # Only looking at the page doesn't count as sending it.
    assert _download(sent, julian) == said
    ShopLink.objects.update(switched_off_at=timezone.now())
    assert _download(sent)["shop_link"] is None


def test_a_waiting_card_a_card_on_file_and_a_payment_open_it_and_a_failed_charge_asks_again(
    sent: SharedVideo,
) -> None:
    card = _card()
    assert _download(sent) == {"state": "open"}
    assert _press(sent).status_code == 404

    card.user = User.objects.create_user(SHOP, SHOP)
    card.save()
    assert _download(sent) == {"state": "open"}

    card.failed_at = timezone.now()
    card.save()
    said = _download(sent)
    assert (said["state"], said["box"]["kind"]) == ("ask", "retry")

    card.failed_at, card.paid_at = None, timezone.now()
    card.save()
    assert _download(sent) == {"state": "open"}


def test_a_card_on_the_account_the_shops_link_made_with_another_email_opens_it(
    sent: SharedVideo,
) -> None:
    account = User.objects.create_user("owner@home.test", "owner@home.test")
    ShopLink.objects.create(
        thread=OutreachThread.objects.get(), email=account.email, account=account, email_typed=True
    )
    assert _download(sent)["state"] == "ask"
    _card(account.email, user=account)
    assert _download(sent) == {"state": "open"}


def test_with_the_offer_off_every_link_keeps_download(
    sent: SharedVideo, settings: Settings
) -> None:
    settings.STRIPE_SECRET_KEY = ""
    own = _link(User.objects.create_user("other@shop.test"))
    assert _download(sent) == _download(own) == {"state": "open"}
    assert _press(sent).status_code == 404


def test_the_card_page_is_the_shops_and_its_card_opens_download(
    sent: SharedVideo, stripe: FakeStripeWithPay
) -> None:
    answer = _client().post(
        f"/api/shared/{sent.token}/card/", {"viewer": VIEWER, "email": "x@y.test"}, format="json"
    )

    assert answer.status_code == 201
    [(page_id, page)] = stripe.pages.items()
    assert answer.json() == {"url": f"https://stripe.test/{page_id}"}
    assert page["email"] == SHOP
    assert page["success_url"] == page["cancel_url"]
    address, token = page["success_url"].split("?card=")
    assert address == f"{SITE}/watch/{sent.token}"

    left = _download(sent, card=token)
    assert (left["state"], left["card"]) == ("ask", "not_finished")
    stripe.finish(page_id)
    saved = _download(sent, card=token)
    assert (saved["state"], saved["card"]) == ("open", "saved")
    assert saved["line"].startswith("Your card is saved")

    # It waits for the shop's account, here made by the shop's own link.
    assert Card.objects.get().user is None
    own = ShopLink.objects.get()
    ShopLink.objects.update(product_page="https://shop.test/p")
    started = shop_links.start(own.token, email=SHOP, product_page="https://shop.test/p")
    assert Card.objects.get().user == started.account


def test_a_shop_with_an_account_of_its_own_link_pays_as_it_signed_in_or_not(
    sent: SharedVideo, stripe: FakeStripeWithPay
) -> None:
    account = User.objects.create_user("owner@home.test", "owner@home.test")
    ShopLink.objects.create(
        thread=OutreachThread.objects.get(), email=account.email, account=account, email_typed=True
    )
    stranger = User.objects.create_user("other@shop.test", "other@shop.test")
    in_the_app = founding_offer.open_card_page(account, None, SITE).rsplit("/", 1)[1]

    assert _press(sent, account).status_code == 201
    assert _press(sent, stranger).status_code == 201

    # Anyone else's page is that account's too, but shows only the email Julian wrote to, on a
    # Stripe Customer of its own.
    first, signed_in, forwarded = stripe.pages.values()
    assert [signed_in["email"], forwarded["email"]] == [account.email, SHOP]
    assert signed_in["customer"] == first["customer"] != forwarded["customer"]
    forwarded_id = list(stripe.pages)[-1]
    stripe.finish(forwarded_id)
    founding_offer.record(forwarded_id)
    assert Card.objects.get().user == account
    assert founding_offer.offer_for(account) is None  # The app stops asking.
    assert _download(sent)["state"] == "open"
    stripe.finish(in_the_app)  # A page left open in the app adds no second card.
    founding_offer.record(in_the_app)
    assert founding_offer.charge_preview()["cards"] == 1
    Card.objects.all().delete()
    # Its own link signs whoever opens it in, so only the shop's account gets it.
    assert _download(sent, account)["shop_link"] is not None
    assert _download(sent, stranger)["shop_link"] is None


def test_a_failed_charge_paid_signed_out_shows_no_other_email(
    sent: SharedVideo, stripe: FakeStripeWithPay
) -> None:
    account = User.objects.create_user("owner@home.test", "owner@home.test")
    ShopLink.objects.create(
        thread=OutreachThread.objects.get(), email=account.email, account=account, email_typed=True
    )
    card = _card(account.email, user=account, failed_at=timezone.now())
    assert _download(sent)["box"]["kind"] == "retry"
    assert _press(sent).status_code == 201
    [(page_id, page)] = stripe.pay_pages.items()
    assert (page["email"], page["customer"] == card.stripe_customer_id) == (SHOP, False)
    stripe.pay(page_id)
    founding_offer.record(page_id)
    assert Card.objects.get().paid_at is not None
    assert _download(sent) == {"state": "open"}


def test_after_launch_the_page_takes_the_payment(
    sent: SharedVideo, stripe: FakeStripeWithPay
) -> None:
    founding_offer.current()
    OfferSettings.objects.update(launched_at=timezone.now())
    assert _press(sent).status_code == 201
    [(page_id, page)] = stripe.pay_pages.items()
    stripe.pay(page_id)
    saved = _download(sent, card=page["success_url"].split("?card=")[1])
    assert (saved["state"], saved["card"]) == ("open", "saved")
    assert saved["line"] == (
        "Your payment went through. You have unlimited video ads for one month."
    )


def test_stripe_being_down_is_said_and_the_video_still_opens(
    sent: SharedVideo, stripe: FakeStripeWithPay, monkeypatch: pytest.MonkeyPatch
) -> None:
    _press(sent)
    token = stripe.pages["cs_1"]["success_url"].split("?card=")[1]

    def down(page_id: str) -> None:
        raise payments.StripeFailed("Stripe is down")

    monkeypatch.setattr(payments, "saved_card", down)
    assert _download(sent, card=token)["card"] == "unknown"
    stripe.open_fails = True
    assert _press(sent).status_code == 503


def test_a_stopped_or_hidden_link_opens_no_card_page(sent: SharedVideo) -> None:
    SharedVideo.objects.update(stopped_at=timezone.now())
    assert _press(sent).status_code == 404
    SharedVideo.objects.update(stopped_at=None)
    Session.objects.update(deleted_at=timezone.now())
    assert _press(sent).status_code == 404


def test_the_card_page_needs_the_csrf_token(sent: SharedVideo) -> None:
    client = APIClient(enforce_csrf_checks=True)
    assert client.post(f"/api/shared/{sent.token}/card/", {}, format="json").status_code == 403


def _press_download(link: SharedVideo, user: User | None = None) -> None:
    report = {"page": "p", "viewer": VIEWER, "rows": [{"kind": "download_locked", "ago_ms": 0}]}
    seen = _client(user).post(f"/api/shared/{link.token}/seen/", report, format="json")
    assert seen.status_code == 204


def test_a_locked_press_and_the_card_page_are_steps_of_the_shop(sent: SharedVideo) -> None:
    _download(sent)
    _press_download(sent)

    def shown() -> tuple[list[str], list[tuple[str, str]], list[str]]:
        [row] = shops.everything()["shops"]
        whole = shops.one(row["key"], SITE)
        assert whole is not None
        [video] = whole["videos"]
        [person] = video["people"]
        steps = [(step["key"], step["state"]) for step in person["steps"]]
        return row["video"]["more"], steps, [one["what"] for one in person["rows"]]

    more, steps, rows = shown()
    assert more == ["pressed Download, no card"]
    assert steps[2:5] == [
        ("asked_for_card", "reached"),
        ("card_page", "no"),
        ("downloaded", "no"),
    ]
    assert rows == ["pressed Download, asked for a card", "opened"]

    _press(sent)
    more, steps, rows = shown()
    assert more == ["opened the card page"]
    assert steps[3] == ("card_page", "reached")
    assert rows[0] == "opened the card page"


def test_the_shops_timeline_words_a_locked_press_and_the_card_page(sent: SharedVideo) -> None:
    def words(kind: Row.Kind) -> str:
        return timeline.row_words(Row(kind=kind, shared_video=sent))

    assert words(Row.Kind.SHARED_LOCKED) == (
        "Someone pressed Download on the shared ad 1 and was asked for a card"
    )
    assert words(Row.Kind.SHARED_CARD) == "Someone opened the card page from the shared ad 1"


def test_closing_the_card_box_is_a_step_on_the_shops_timeline(sent: SharedVideo) -> None:
    report = {"page": "p", "viewer": VIEWER, "rows": [{"kind": "box_step", "step": "card_closed"}]}
    _client().post(f"/api/shared/{sent.token}/seen/", report, format="json")

    row = Row.objects.get()
    assert timeline.row_words(row) == "Someone under the shared ad 1 · Closed the card box"
    assert timeline.shared_words(row) == "Closed the card box"


def test_a_locked_press_after_an_old_download_still_shows(sent: SharedVideo) -> None:
    session = sent.attachment.message.session
    Row.objects.create(
        kind=Row.Kind.SHARED_DOWNLOAD,
        at=timezone.now(),
        shared_video=sent,
        session=session,
        viewer=VIEWER,
    )
    _press_download(sent)
    [row] = shops.everything()["shops"]
    assert row["video"]["more"] == ["downloaded", "pressed Download, no card"]


def test_staffs_own_presses_are_not_recorded(sent: SharedVideo, julian: User) -> None:
    _press_download(sent, julian)
    assert _press(sent, julian).status_code == 201
    assert not Row.objects.filter(shared_video=sent).exists()
    assert StaffViewer.objects.filter(viewer=VIEWER).exists()
    assert not SharedAnswer.objects.exists()


def test_a_look_at_the_box_and_the_card_it_led_to_are_the_viewers(
    sent: SharedVideo, stripe: FakeStripeWithPay
) -> None:
    look = {"kind": "offer_seen", "play": "a", "founder_video": 7, "silent": 5, "ago_ms": 0}

    _client().post(
        f"/api/shared/{sent.token}/seen/", {"viewer": VIEWER, "rows": [look]}, format="json"
    )
    _press(sent)

    row = Row.objects.get(kind=Row.Kind.SHARED_OFFER)
    assert (row.shared_video, row.viewer, row.details["where"]) == (sent, VIEWER, "sent_ad")
    assert timeline.shared_words(row) == (
        "saw the founding offer · Julian's video played with no sound for 5 s"
    )
    assert CardPage.objects.get().viewer == VIEWER
