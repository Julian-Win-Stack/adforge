"""A shop whose own link made its account sets the account's first password (ticket #2026): in
the app when the account is on the email the link was sent to, from an emailed link when the
email was typed on the start page (ADR 0055)."""

from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from rest_framework.test import APIClient

from outreach.models import ShopLink

pytestmark = pytest.mark.django_db

EMAIL = "hello@copperline.example"
PASSWORD = "chain-links-4-ever"


@pytest.fixture(autouse=True)
def no_earlier_tries() -> None:
    cache.clear()  # The limits on tries and on emails are counted there.


def shop_account(*, typed: bool = False, **more: Any) -> tuple[User, ShopLink]:
    """The account a shop's own link made, with no password."""
    user = User(username=EMAIL, email=EMAIL, **more)
    user.set_unusable_password()
    user.save()
    link = ShopLink.objects.create(
        shop_name="Copperline", email=EMAIL, email_typed=typed, account=user
    )
    return user, link


def browser_of(user: User) -> APIClient:
    client = APIClient()
    client.force_login(user)
    return client


def opened(link: ShopLink) -> Any:
    return APIClient().post(f"/api/shop-links/{link.token}/open/").json()


def me(client: APIClient) -> Any:
    return client.get("/api/auth/me/").json()


def set_password(client: APIClient, password: str = PASSWORD) -> Any:
    return client.post("/api/auth/password/", {"password": password}, format="json")


def test_a_shop_sets_its_password_in_the_app_and_keeps_its_link() -> None:
    user, link = shop_account()
    app = browser_of(user)
    assert me(app)["set_password"] == "here"

    refused = set_password(app, "short")
    assert refused.status_code == 400 and refused.json()["password"]
    assert me(app)["set_password"] == "here"

    saved = set_password(app)
    assert saved.status_code == 200, saved.json()
    assert "set_password" not in saved.json()
    assert "set_password" not in me(app)  # Still signed in here, with nothing left to set.

    elsewhere = APIClient()
    signed_in = elsewhere.post("/api/auth/sign-in/", {"email": EMAIL, "password": PASSWORD})
    assert signed_in.status_code == 200
    assert opened(link)["state"] == "in"
    assert mail.outbox == []


def test_a_typed_email_gets_its_password_only_from_the_emailed_link() -> None:
    user, link = shop_account(typed=True)
    app = browser_of(user)
    assert me(app)["set_password"] == "by_email"

    answer = set_password(app)
    assert (answer.status_code, answer.json()) == (200, {"mailed_to": EMAIL})
    user.refresh_from_db()
    assert not user.has_usable_password()
    assert opened(link)["state"] == "in"

    (sent,) = mail.outbox
    assert sent.to == [EMAIL]
    assert sent.subject == "Set your AdForge password"
    path = next(word for word in str(sent.body).split() if "/reset/" in word).split("/reset/")[1]
    inbox = APIClient()
    address = f"/api/auth/password-reset/{path}/"
    assert inbox.get(address).json() == {"email": EMAIL, "first": True}
    assert inbox.post(address, {"password": PASSWORD}, format="json").status_code == 200
    assert "set_password" not in me(inbox)
    assert opened(link)["state"] == "sign_in"


@pytest.mark.parametrize("who", ["has a password", "staff", "no shop link"])
def test_no_other_account_can_set_one_this_way(who: str) -> None:
    user, link = shop_account(is_staff=who == "staff")
    if who == "has a password":
        user.set_password("the-first-one-stays")
        user.save()
    if who == "no shop link":
        link.delete()
    app = browser_of(User.objects.get(pk=user.pk))
    assert "set_password" not in me(app)
    before = User.objects.get(pk=user.pk).password

    assert set_password(app).status_code == 409
    assert User.objects.get(pk=user.pk).password == before
    assert mail.outbox == []


def test_signed_out_nobody_sets_one() -> None:
    shop_account()
    assert set_password(APIClient()).status_code == 401


def test_a_call_from_another_site_sets_nothing() -> None:
    user, _ = shop_account()
    app = APIClient(enforce_csrf_checks=True)
    app.force_login(user)
    assert set_password(app).status_code == 403
