"""Accounts by invite (spec #1211): signing in, invites, each shop owner seeing only their
own chats, staff seeing all, the machine key, and the media check."""

import re
import time
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from smtplib import SMTPException
from typing import Any
from unittest import mock

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.core.mail import EmailMessage, EmailMultiAlternatives
from django.core.management import call_command
from django.db import transaction
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import ad_limit, emails
from accounts.models import Invite, MoreAdsAsk, PendingSignUp, SignUp
from activity.models import Row
from chat.models import Folder, Session
from jobs.models import Job

from .conftest import signed_in_client

pytestmark = [pytest.mark.usefixtures("three_free_ads"), pytest.mark.django_db]

PASSWORD = "a long enough password"


@pytest.fixture(autouse=True)
def no_earlier_tries() -> Iterator[None]:
    # The sign-in limit counts tries in the cache, which outlives a test.
    cache.clear()
    yield
    cache.clear()


def account(email: str, *, staff: bool = False) -> User:
    return User.objects.create_user(username=email, email=email, password=PASSWORD, is_staff=staff)


def new_chat(client: APIClient) -> str:
    made = client.post("/api/sessions/", {}, format="json")
    assert made.status_code == 201, made.json()
    chat: str = made.json()["id"]
    return chat


def token_of(link: str) -> str:
    return link.rsplit("/invite/", 1)[1]


def test_an_invite_link_makes_an_account_once_and_signs_the_person_in() -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    made = staff.post("/api/auth/invites/", {"email": "Aryi@Shop.test"}, format="json")
    assert made.status_code == 201
    link = made.json()["link"]
    assert link.startswith("http://testserver/invite/")
    token = token_of(link)
    assert len(token) >= 32

    newcomer = APIClient()
    assert newcomer.get(f"/api/auth/invites/{token}/").json() == {"email": "aryi@shop.test"}
    chosen = newcomer.post(f"/api/auth/invites/{token}/", {"password": PASSWORD}, format="json")
    assert chosen.status_code == 200
    assert chosen.json() == {
        "email": "aryi@shop.test",
        "is_staff": False,
        "ad_limit": None,
        "records_activity": True,
        "records_screen": True,
    }
    assert newcomer.get("/api/auth/me/").json() == {
        "email": "aryi@shop.test",
        "is_staff": False,
        "ad_limit": None,
        "records_activity": True,
        "records_screen": True,
    }
    assert newcomer.get("/api/sessions/").status_code == 200

    # Used once: the link is gone.
    assert APIClient().get(f"/api/auth/invites/{token}/").status_code == 404
    again = APIClient().post(f"/api/auth/invites/{token}/", {"password": "another one 123"})
    assert again.status_code == 404

    # The password chosen signs in from anywhere.
    signing_in = APIClient().post(
        "/api/auth/sign-in/", {"email": "ARYI@shop.test", "password": PASSWORD}, format="json"
    )
    assert signing_in.json() == {
        "email": "aryi@shop.test",
        "is_staff": False,
        "ad_limit": None,
        "records_activity": True,
        "records_screen": True,
    }


def test_a_new_invite_for_an_account_sets_a_new_password() -> None:
    account("aryi@shop.test")
    invite = Invite.objects.create(email="aryi@shop.test")
    chosen = APIClient().post(
        f"/api/auth/invites/{invite.token}/", {"password": "a brand new password"}
    )
    assert chosen.status_code == 200
    assert User.objects.get(username="aryi@shop.test").check_password("a brand new password")
    assert Row.objects.get(kind=Row.Kind.PASSWORD_SET).details == {"how": "changed"}


def test_an_invite_that_gives_an_account_its_first_password_says_so() -> None:
    user = User(username="aryi@shop.test", email="aryi@shop.test")
    user.set_unusable_password()
    user.save()
    invite = Invite.objects.create(email="aryi@shop.test")
    APIClient().post(f"/api/auth/invites/{invite.token}/", {"password": "a brand new password"})
    assert Row.objects.get(kind=Row.Kind.PASSWORD_SET).details == {"how": "first"}


def test_an_expired_invite_is_refused() -> None:
    invite = Invite.objects.create(
        email="late@shop.test", made_at=timezone.now() - timedelta(days=15)
    )
    assert APIClient().get(f"/api/auth/invites/{invite.token}/").status_code == 404
    refused = APIClient().post(f"/api/auth/invites/{invite.token}/", {"password": PASSWORD})
    assert refused.status_code == 404
    assert not User.objects.filter(username="late@shop.test").exists()


def test_a_short_password_is_refused_and_the_invite_kept() -> None:
    invite = Invite.objects.create(email="new@shop.test")
    refused = APIClient().post(f"/api/auth/invites/{invite.token}/", {"password": "short"})
    assert refused.status_code == 400
    assert "password" in refused.json()
    assert APIClient().get(f"/api/auth/invites/{invite.token}/").status_code == 200


def test_only_staff_make_invites() -> None:
    owner = signed_in_client(account("owner@shop.test"))
    assert owner.post("/api/auth/invites/", {"email": "x@shop.test"}).status_code == 403


TAKEN = "That email already has an account. Sign in instead."


def shared_link(staff: APIClient) -> str:
    answer = staff.get("/api/auth/sign-up-link/")
    assert answer.status_code == 200, answer.json()
    link: str = answer.json()["link"]
    return link


def link_in(sent: EmailMessage, path: str) -> str:
    """The one link to `path` in an email, the same in its text and HTML parts."""
    found = rf"http://testserver/{path}/[^\s\"<]+"
    links: set[str] = set(re.findall(found, str(sent.body)))
    assert isinstance(sent, EmailMultiAlternatives)
    assert set(re.findall(found, str(sent.alternatives[0][0]))) == links
    assert len(links) == 1, sent.body
    return links.pop()


def mails_to(email: str) -> list[EmailMessage]:
    return [sent for sent in mail.outbox if sent.to == [email]]


def confirm(browser: APIClient, link: str) -> Any:
    token = link.split("/confirm/", 1)[1]
    return browser.post(f"/api/auth/confirm/{token}/", format="json")


def confirmed(browser: APIClient, email: str) -> APIClient:
    """Opens the newest confirm link mailed to `email` in `browser`, which is signed in."""
    answer = confirm(browser, link_in(mails_to(email)[-1], "confirm"))
    assert answer.status_code == 200, answer.json()
    return browser


def sign_up(token: str, email: str, password: str = PASSWORD) -> tuple[APIClient, int, object]:
    browser = APIClient()
    answer = browser.post(
        f"/api/auth/invites/{token}/", {"email": email, "password": password}, format="json"
    )
    return browser, answer.status_code, answer.json()


def test_many_people_sign_up_through_the_one_shared_link() -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    link = shared_link(staff)
    assert link.startswith("http://testserver/invite/")
    assert shared_link(staff) == link  # Reading it again gives the same live link.
    token = token_of(link)
    assert len(token) >= 32
    assert APIClient().get(f"/api/auth/invites/{token}/").json() == {"email": None}

    first, status_code, body = sign_up(token, "Hilla@Shop.test")
    assert status_code == 201, body
    assert body == {"email": "hilla@shop.test", "confirm": True}
    first = confirmed(first, "hilla@shop.test")
    assert first.get("/api/auth/me/").json() == {
        "email": "hilla@shop.test",
        "is_staff": False,
        "ad_limit": None,
        "records_activity": True,
        "records_screen": True,
    }

    second, status_code, body = sign_up(token, "aryi@shop.test")
    assert status_code == 201, body
    second = confirmed(second, "aryi@shop.test")
    assert second.get("/api/auth/me/").json() == {
        "email": "aryi@shop.test",
        "is_staff": False,
        "ad_limit": None,
        "records_activity": True,
        "records_screen": True,
    }

    hers = new_chat(first)
    theirs = new_chat(second)
    assert [chat["id"] for chat in first.get("/api/sessions/").json()] == [hers]
    assert [chat["id"] for chat in second.get("/api/sessions/").json()] == [theirs]

    # The link stays live, and each account records the link that made it.
    assert APIClient().get(f"/api/auth/invites/{token}/").json() == {"email": None}
    made = SignUp.objects.filter(link__token=token).order_by("at")
    assert [s.user.username for s in made] == ["hilla@shop.test", "aryi@shop.test"]
    assert not User.objects.get(username="hilla@shop.test").is_staff


def test_a_new_shared_link_turns_the_old_one_off() -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    old = token_of(shared_link(staff))
    made = staff.post("/api/auth/sign-up-link/")
    assert made.status_code == 201
    new = token_of(made.json()["link"])
    assert new != old
    assert token_of(shared_link(staff)) == new

    assert APIClient().get(f"/api/auth/invites/{old}/").status_code == 404
    _, status_code, _ = sign_up(old, "late@shop.test")
    assert status_code == 404
    assert not User.objects.filter(username="late@shop.test").exists()

    _, status_code, _ = sign_up(new, "new@shop.test")
    assert status_code == 201


def one_person_link(staff: APIClient) -> str:
    made = staff.post("/api/auth/one-person-links/")
    assert made.status_code == 201, made.json()
    link: str = made.json()["link"]
    return link


def test_each_one_person_link_is_new_and_leaves_the_shared_link_alone() -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    shared = shared_link(staff)
    first, second = one_person_link(staff), one_person_link(staff)
    assert first.startswith("http://testserver/invite/")
    assert len({first, second, shared}) == 3
    assert shared_link(staff) == shared
    for link in (first, second, shared):
        assert APIClient().get(f"/api/auth/invites/{token_of(link)}/").json() == {"email": None}


def test_a_one_person_link_makes_one_account_and_is_then_used_up() -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    token = token_of(one_person_link(staff))
    other, status_code, _ = sign_up(token, "friend@shop.test")
    assert status_code == 201
    browser, status_code, body = sign_up(token, "Hilla@Shop.test")
    assert (status_code, body) == (201, CHECK_EMAIL)
    assert not User.objects.filter(username="hilla@shop.test").exists()

    browser = confirmed(browser, "hilla@shop.test")
    assert browser.get("/api/auth/me/").json() == {
        "email": "hilla@shop.test",
        "is_staff": False,
        "ad_limit": None,
        "records_activity": True,
        "records_screen": True,
    }
    assert SignUp.objects.get(user__username="hilla@shop.test").link.token == token

    # Used up: the link is dead, and so is every other sign-up waiting on it.
    assert APIClient().get(f"/api/auth/invites/{token}/").status_code == 404
    _, status_code, _ = sign_up(token, "late@shop.test")
    assert status_code == 404
    assert confirm(other, link_in(mails_to("friend@shop.test")[0], "confirm")).status_code == 404
    assert not User.objects.filter(username="friend@shop.test").exists()
    # The shared link still works.
    _, status_code, _ = sign_up(token_of(shared_link(staff)), "aryi@shop.test")
    assert status_code == 201


def test_a_one_person_link_can_be_filled_in_again_to_fix_a_typo() -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    token = token_of(one_person_link(staff))
    _, status_code, _ = sign_up(token, "hila@shop.test")
    assert status_code == 201
    browser, status_code, _ = sign_up(token, "hilla@shop.test")
    assert status_code == 201
    confirmed(browser, "hilla@shop.test")
    assert User.objects.filter(username="hilla@shop.test").exists()
    assert not User.objects.filter(username="hila@shop.test").exists()


def test_a_one_person_link_works_for_fourteen_days() -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    token = token_of(one_person_link(staff))
    almost = timezone.now() + timedelta(days=14) - timedelta(minutes=1)
    with mock.patch("django.utils.timezone.now", return_value=almost):
        assert APIClient().get(f"/api/auth/invites/{token}/").status_code == 200
    later = timezone.now() + timedelta(days=14, minutes=1)
    with mock.patch("django.utils.timezone.now", return_value=later):
        assert APIClient().get(f"/api/auth/invites/{token}/").status_code == 404
        _, status_code, _ = sign_up(token, "hilla@shop.test")
        assert status_code == 404


def test_a_new_shared_link_leaves_one_person_links_working() -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    token = token_of(one_person_link(staff))
    browser, status_code, _ = sign_up(token, "hilla@shop.test")
    assert status_code == 201
    assert staff.post("/api/auth/sign-up-link/").status_code == 201
    assert APIClient().get(f"/api/auth/invites/{token}/").status_code == 200
    confirmed(browser, "hilla@shop.test")


def test_only_staff_make_one_person_links() -> None:
    owner = signed_in_client(account("aryi@shop.test"))
    assert owner.post("/api/auth/one-person-links/").status_code == 403
    assert APIClient().post("/api/auth/one-person-links/").status_code == 401


def test_the_shared_link_refuses_an_email_that_already_has_an_account() -> None:
    account("aryi@shop.test")
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    token = token_of(shared_link(staff))

    browser, status_code, body = sign_up(token, "ARYI@shop.test", "a takeover password")
    assert status_code == 400
    assert body == {"email": [TAKEN]}
    assert browser.get("/api/auth/me/").status_code == 401
    assert User.objects.get(username="aryi@shop.test").check_password(PASSWORD)
    # Not even a staff account can be taken over this way.
    _, status_code, body = sign_up(token, "julian@adforge.test", "a takeover password")
    assert (status_code, body) == (400, {"email": [TAKEN]})


@pytest.mark.parametrize("email", [None, "", "not an email", f"{'a' * 150}@shop.test"])
def test_the_shared_link_needs_a_real_email(email: str | None) -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    token = token_of(shared_link(staff))
    sent: dict[str, str] = {"password": PASSWORD}
    if email is not None:
        sent["email"] = email
    refused = APIClient().post(f"/api/auth/invites/{token}/", sent, format="json")
    assert refused.status_code == 400
    assert "email" in refused.json()
    assert User.objects.count() == 1


def test_the_shared_link_checks_the_password() -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    token = token_of(shared_link(staff))
    _, status_code, body = sign_up(token, "new@shop.test", "short")
    assert status_code == 400
    assert "password" in body  # type: ignore[operator]
    assert not User.objects.filter(username="new@shop.test").exists()


def test_an_emailed_link_ignores_a_sent_email() -> None:
    invite = Invite.objects.create(email="aryi@shop.test")
    _, status_code, body = sign_up(invite.token, "someone@else.test")
    assert (status_code, body) == (
        200,
        {
            "email": "aryi@shop.test",
            "is_staff": False,
            "ad_limit": None,
            "records_activity": True,
            "records_screen": True,
        },
    )
    assert not User.objects.filter(username="someone@else.test").exists()


def test_only_staff_read_or_replace_the_shared_link() -> None:
    owner = signed_in_client(account("owner@shop.test"))
    assert owner.get("/api/auth/sign-up-link/").status_code == 403
    assert owner.post("/api/auth/sign-up-link/").status_code == 403
    assert APIClient().get("/api/auth/sign-up-link/").status_code == 401


def test_tries_on_an_invite_link_are_limited() -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    token = token_of(shared_link(staff))
    answers = [sign_up(token, "x@shop.test", "short")[1] for _ in range(11)]
    assert answers[:10] == [400] * 10
    assert answers[10] == 429


def test_each_shop_owner_sees_and_changes_only_their_own_chats_and_folders() -> None:
    first = signed_in_client(account("first@shop.test"))
    second = signed_in_client(account("second@shop.test"))
    mine = new_chat(first)
    theirs = new_chat(second)
    assert first.post("/api/folders/", {"name": "Tees"}, format="json").status_code == 201
    # The same folder name works for each owner, but not twice for one.
    assert second.post("/api/folders/", {"name": "tees"}, format="json").status_code == 201
    assert first.post("/api/folders/", {"name": "TEES"}, format="json").status_code == 400

    assert [chat["id"] for chat in first.get("/api/sessions/").json()] == [mine]
    assert [folder["name"] for folder in first.get("/api/folders/").json()] == ["Tees"]
    their_folder = second.get("/api/folders/").json()[0]["id"]

    base = f"/api/sessions/{theirs}"
    assert first.get(f"{base}/").status_code == 404
    assert first.get(f"{base}/messages/").status_code == 404
    assert first.post(f"{base}/messages/", {"text": "hello"}, format="json").status_code == 404
    assert first.post(f"{base}/pause/").status_code == 404
    assert first.post(f"{base}/copy/").status_code == 404
    assert first.get(f"{base}/scenes/").status_code == 404
    assert first.get(f"{base}/warnings/").status_code == 404
    assert first.get(f"{base}/ideas-wait/").status_code == 404
    assert APIClient().get(f"{base}/ideas-wait/").status_code == 401
    assert first.patch(f"{base}/", {"name": "Mine now"}, format="json").status_code == 404
    assert first.delete(f"{base}/").status_code == 404
    assert first.post(f"{base}/plan-cards/1/answer/", {}, format="json").status_code == 404
    assert first.post(f"{base}/plan-cards/1/gift-box/").status_code == 404
    assert first.delete(f"{base}/plan-cards/1/gift-box/").status_code == 404
    assert first.post(f"{base}/messages/1/send-now/").status_code == 404
    assert first.post(f"{base}/scenes/1/use/", {"version": 1}, format="json").status_code == 404
    checking = {"clip": 1, "choice": "right"}
    assert first.post(f"{base}/scenes/1/check/", checking, format="json").status_code == 404
    assert first.patch(f"/api/folders/{their_folder}/", {"name": "x"}).status_code == 404
    assert first.delete(f"/api/folders/{their_folder}/").status_code == 404
    # Nor can one's own chat be filed in someone else's folder.
    filed = first.patch(f"/api/sessions/{mine}/", {"folder": their_folder}, format="json")
    assert filed.status_code == 400

    assert Session.objects.get(pk=theirs).deleted_at is None
    assert second.get(f"{base}/").status_code == 200


def test_staff_see_every_chat_with_whose_it_is_and_can_read_it() -> None:
    owner = signed_in_client(account("owner@shop.test"))
    staff_account = account("julian@adforge.test", staff=True)
    staff = signed_in_client(staff_account)
    theirs = new_chat(owner)
    own = new_chat(staff)
    old = Session.objects.create(name="Before accounts")

    listed = {chat["id"]: chat["owner_email"] for chat in staff.get("/api/sessions/").json()}
    assert listed == {theirs: "owner@shop.test", own: None, str(old.pk): None}
    assert staff.get(f"/api/sessions/{theirs}/").status_code == 200
    # Chats from before accounts are staff's alone.
    assert [chat["id"] for chat in owner.get("/api/sessions/").json()] == [theirs]
    assert owner.get(f"/api/sessions/{old.pk}/").status_code == 404


def test_a_job_is_seen_only_by_its_owner_and_staff() -> None:
    owner_account = account("owner@shop.test")
    session = Session.objects.create(owner=owner_account)
    job = Job.start(session, product_url="https://shop.test/products/mug")
    path = f"/api/jobs/{job.pk}/"
    assert signed_in_client(owner_account).get(path).status_code == 200
    assert signed_in_client(account("other@shop.test")).get(path).status_code == 404
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    assert staff.get(path).status_code == 200


def test_staff_keep_the_folders_made_before_accounts() -> None:
    old = Folder.objects.create(name="Round 15")
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    owner = signed_in_client(account("owner@shop.test"))
    assert [folder["name"] for folder in staff.get("/api/folders/").json()] == ["Round 15"]
    assert owner.get("/api/folders/").json() == []
    # Staff still file into it, and its name stays taken for them.
    filed = staff.patch(f"/api/sessions/{new_chat(staff)}/", {"folder": str(old.pk)}, format="json")
    assert filed.status_code == 200
    assert staff.post("/api/folders/", {"name": "round 15"}, format="json").status_code == 400
    assert staff.patch(f"/api/folders/{old.pk}/", {"name": "R15"}, format="json").status_code == 200
    assert owner.patch(f"/api/folders/{old.pk}/", {"name": "x"}, format="json").status_code == 404


def test_staff_cannot_file_an_owners_chat_in_a_staff_folder() -> None:
    owner = signed_in_client(account("owner@shop.test"))
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    theirs = new_chat(owner)
    staff_folder = staff.post("/api/folders/", {"name": "Mine"}, format="json").json()["id"]
    filed = staff.patch(f"/api/sessions/{theirs}/", {"folder": staff_folder}, format="json")
    assert filed.status_code == 400
    # Their own folder is fine.
    their_folder = owner.post("/api/folders/", {"name": "Tees"}, format="json").json()["id"]
    filed = staff.patch(f"/api/sessions/{theirs}/", {"folder": their_folder}, format="json")
    assert filed.status_code == 200


def test_a_copy_belongs_to_whoever_made_it() -> None:
    owner = signed_in_client(account("owner@shop.test"))
    staff_account = account("julian@adforge.test", staff=True)
    theirs = new_chat(owner)
    copied = signed_in_client(staff_account).post(f"/api/sessions/{theirs}/copy/")
    assert copied.status_code == 201
    copy = Session.objects.get(pk=copied.json()["id"])
    assert copy.owner == staff_account
    assert len(owner.get("/api/sessions/").json()) == 1

    # A copy of a chat filed in the owner's folder leaves that folder; the owner's own copy
    # keeps it.
    folder = owner.post("/api/folders/", {"name": "Tees"}, format="json").json()["id"]
    owner.patch(f"/api/sessions/{theirs}/", {"folder": folder}, format="json")
    by_staff = signed_in_client(staff_account).post(f"/api/sessions/{theirs}/copy/").json()
    assert by_staff["folder"] is None
    assert owner.post(f"/api/sessions/{theirs}/copy/").json()["folder"] == folder


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/sessions/"),
        ("post", "/api/sessions/"),
        ("get", "/api/folders/"),
        ("get", "/api/sessions/00000000-0000-0000-0000-000000000000/"),
        ("get", "/api/sessions/00000000-0000-0000-0000-000000000000/messages/"),
        ("get", "/api/jobs/00000000-0000-0000-0000-000000000000/"),
        ("post", "/api/auth/sign-out/"),
        ("post", "/api/auth/invites/"),
        ("get", "/api/auth/me/"),
        ("get", "/api/auth/check/"),
    ],
)
def test_without_signing_in_the_api_answers_401(method: str, path: str) -> None:
    answer = getattr(APIClient(), method)(path)
    assert answer.status_code == 401


def test_the_media_check_lets_a_signed_in_person_through() -> None:
    account("owner@shop.test")
    browser = APIClient()
    assert browser.get("/api/auth/check/").status_code == 401
    signed = browser.post(
        "/api/auth/sign-in/", {"email": "owner@shop.test", "password": PASSWORD}, format="json"
    )
    assert signed.status_code == 200
    assert browser.get("/api/auth/check/").status_code == 204
    assert browser.post("/api/auth/sign-out/").status_code == 204
    assert browser.get("/api/auth/check/").status_code == 401


def test_a_wrong_password_and_an_unknown_email_get_the_same_answer_and_tries_are_limited() -> None:
    account("owner@shop.test")
    wrong = APIClient().post(
        "/api/auth/sign-in/", {"email": "owner@shop.test", "password": "nope"}, format="json"
    )
    unknown = APIClient().post(
        "/api/auth/sign-in/", {"email": "who@shop.test", "password": "nope"}, format="json"
    )
    assert wrong.status_code == unknown.status_code == 400
    assert wrong.json() == unknown.json() == {"detail": "That email and password don't match."}
    for _ in range(8):
        APIClient().post("/api/auth/sign-in/", {"email": "a@b.test", "password": "x"})
    eleventh = APIClient().post(
        "/api/auth/sign-in/", {"email": "owner@shop.test", "password": PASSWORD}
    )
    assert eleventh.status_code == 429


def test_the_machine_key_acts_as_staff_and_a_wrong_or_unset_key_is_refused(
    settings: Settings,
) -> None:
    owner = signed_in_client(account("owner@shop.test"))
    theirs = new_chat(owner)
    settings.ADFORGE_MACHINE_KEY = "the-right-key"
    script = APIClient(HTTP_AUTHORIZATION="Bearer the-right-key")
    assert script.get("/api/auth/me/").json() == {
        "email": "",
        "is_staff": True,
        "ad_limit": None,
        "records_activity": False,
        "records_screen": False,
    }
    assert [chat["id"] for chat in script.get("/api/sessions/").json()] == [theirs]
    assert script.get("/api/auth/check/").status_code == 204
    assert User.objects.get(username="machine").has_usable_password() is False

    wrong = APIClient(HTTP_AUTHORIZATION="Bearer not-it")
    assert wrong.get("/api/sessions/").status_code == 401
    settings.ADFORGE_MACHINE_KEY = ""
    assert script.get("/api/sessions/").status_code == 401


def test_behind_the_https_proxy_a_post_needs_the_csrf_header(settings: Settings) -> None:
    settings.DEBUG = False
    settings.ALLOWED_HOSTS = ["adforge.example"]
    settings.CSRF_TRUSTED_ORIGINS = ["https://adforge.example"]
    settings.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    account("owner@shop.test")
    browser = APIClient(
        enforce_csrf_checks=True,
        HTTP_HOST="adforge.example",
        HTTP_X_FORWARDED_PROTO="https",
        HTTP_ORIGIN="https://adforge.example",
    )
    assert browser.get("/api/auth/me/").status_code == 401
    # Signing in is CSRF-checked too.
    refused = browser.post(
        "/api/auth/sign-in/", {"email": "owner@shop.test", "password": PASSWORD}, format="json"
    )
    assert refused.status_code == 403
    signed = browser.post(
        "/api/auth/sign-in/",
        {"email": "owner@shop.test", "password": PASSWORD},
        format="json",
        HTTP_X_CSRFTOKEN=browser.cookies["csrftoken"].value,
    )
    assert signed.status_code == 200
    # Signing in turns the token over.
    token = browser.cookies["csrftoken"].value
    assert browser.post("/api/sessions/", {}, format="json").status_code == 403
    made = browser.post("/api/sessions/", {}, format="json", HTTP_X_CSRFTOKEN=token)
    assert made.status_code == 201


def test_the_invite_command_prints_a_link_that_makes_a_staff_account(
    settings: Settings,
) -> None:
    settings.ALLOWED_HOSTS = ["adforge.example", "testserver"]
    printed = StringIO()
    call_command("invite", "Julian@AdForge.test", "--staff", stdout=printed)
    link = printed.getvalue().strip()
    assert link.startswith("https://adforge.example/invite/")
    chosen = APIClient().post(f"/api/auth/invites/{token_of(link)}/", {"password": PASSWORD})
    assert chosen.json() == {
        "email": "julian@adforge.test",
        "is_staff": True,
        "ad_limit": None,
        "records_activity": False,
        "records_screen": False,
    }


def test_an_invite_is_open_for_fourteen_days_and_once() -> None:
    made = timezone.now()
    invite = Invite(email="a@b.test", made_at=made)
    assert invite.is_open(made + timedelta(days=13, hours=23))
    assert not invite.is_open(made + timedelta(days=14))
    invite.used_at = made
    assert not invite.is_open(made + timedelta(minutes=1))


# Email confirm and forgot password (ticket #1493).

CHECK_EMAIL = {"email": "hilla@shop.test", "confirm": True}
CONFIRM_FIRST = "Confirm your email first. We sent a link to hilla@shop.test."
COULD_NOT_SEND = "Couldn't send the email. Try again in a minute."


def a_minute_later() -> None:
    """At most one email a minute goes to an address, counted in the cache; the throttle
    counts there too."""
    cache.clear()


def signed_up_through_the_shared_link(email: str = "Hilla@Shop.test") -> APIClient:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    browser, status_code, body = sign_up(token_of(shared_link(staff)), email)
    assert (status_code, body) == (201, CHECK_EMAIL)
    return browser


def sign_in(email: str, password: str = PASSWORD) -> tuple[APIClient, Any]:
    browser = APIClient()
    answer = browser.post(
        "/api/auth/sign-in/", {"email": email, "password": password}, format="json"
    )
    return browser, answer


def test_a_shared_link_sign_up_makes_no_account_until_its_email_is_confirmed() -> None:
    browser = signed_up_through_the_shared_link()

    # Nothing is made yet but the waiting sign-up: no account, no sign-in.
    assert not User.objects.filter(username="hilla@shop.test").exists()
    [sent] = mails_to("hilla@shop.test")
    assert sent.subject == "Confirm your email for AdForge"
    assert sent.from_email == "AdForge <hello@adforge.media>"
    assert "If this wasn't you, ignore this email." in str(sent.body)
    link = link_in(sent, "confirm")
    assert browser.get("/api/auth/me/").status_code == 401
    assert browser.get("/api/sessions/").status_code == 401

    # Signing in with the password typed says to confirm first, and mails a fresh link.
    a_minute_later()
    elsewhere, answer = sign_in("hilla@shop.test")
    assert answer.status_code == 403
    assert answer.json() == {"detail": CONFIRM_FIRST, "confirm": True}
    assert elsewhere.get("/api/auth/me/").status_code == 401
    assert len(mails_to("hilla@shop.test")) == 2
    # A wrong password says nothing about the sign-up and sends nothing.
    _, wrong = sign_in("hilla@shop.test", "not the password")
    assert wrong.json() == {"detail": "That email and password don't match."}
    assert len(mails_to("hilla@shop.test")) == 2

    # Either link makes the account, signs the person in and opens the app.
    opened = confirm(browser, link)
    assert opened.status_code == 200
    assert opened.json() == {
        "email": "hilla@shop.test",
        "is_staff": False,
        "ad_limit": None,
        "records_activity": True,
        "records_screen": True,
    }
    assert browser.get("/api/auth/me/").status_code == 200
    assert browser.get("/api/sessions/").status_code == 200
    assert User.objects.filter(username="hilla@shop.test").count() == 1
    assert not PendingSignUp.objects.exists()

    # Done: the links stop signing anyone in, and the password works.
    again = confirm(APIClient(), link_in(mails_to("hilla@shop.test")[1], "confirm"))
    assert again.status_code == 404
    _, signed = sign_in("hilla@shop.test")
    assert signed.status_code == 200


def test_an_old_mangled_or_replaced_confirm_link_is_refused() -> None:
    browser = signed_up_through_the_shared_link()
    link = link_in(mails_to("hilla@shop.test")[0], "confirm")
    three_days_on = time.time() + 3 * 24 * 60 * 60 + 5
    with mock.patch("django.core.signing.time.time", return_value=three_days_on):
        assert confirm(browser, link).status_code == 404
    assert confirm(browser, link + "x").status_code == 404
    assert confirm(browser, "http://testserver/confirm/nonsense").status_code == 404
    # Staff replacing the sign-up link shuts the sign-ups made through it too.
    staff = APIClient()
    staff.force_authenticate(User.objects.get(username="julian@adforge.test"))
    assert staff.post("/api/auth/sign-up-link/").status_code == 201
    assert confirm(browser, link).status_code == 404
    assert browser.get("/api/auth/me/").status_code == 401
    assert not User.objects.filter(username="hilla@shop.test").exists()


def test_two_sign_ups_for_one_email_make_one_account_from_the_link_clicked() -> None:
    # Someone signs up first with an email that isn't theirs; the owner signs up after.
    signed_up_through_the_shared_link()
    staff = APIClient()
    staff.force_authenticate(User.objects.get(username="julian@adforge.test"))
    token = token_of(shared_link(staff))
    browser, status_code, body = sign_up(token, "hilla@shop.test", "the owner's password")
    assert (status_code, body) == (201, CHECK_EMAIL)
    # A fresh link goes at once, even within the minute: it is this sign-up's only way in.
    first_link, owners_link = (link_in(m, "confirm") for m in mails_to("hilla@shop.test"))

    confirmed(browser, "hilla@shop.test")
    [hilla] = User.objects.filter(username="hilla@shop.test")
    assert hilla.check_password("the owner's password")
    assert not hilla.check_password(PASSWORD)
    assert SignUp.objects.get(user=hilla).link.token == token
    # The other sign-up is gone: its link and password make nothing.
    assert confirm(APIClient(), first_link).status_code == 404
    _, answer = sign_in("hilla@shop.test")
    assert answer.json() == {"detail": "That email and password don't match."}
    assert confirm(APIClient(), owners_link).status_code == 404

    # The email is taken like any other now.
    _, status_code, body = sign_up(token, "hilla@shop.test")
    assert (status_code, body) == (400, {"email": [TAKEN]})


def test_send_again_mails_only_a_waiting_sign_up_at_most_once_a_minute() -> None:
    signed_up_through_the_shared_link()
    account("owner@shop.test")

    def send_again(email: str) -> int:
        answer = APIClient().post("/api/auth/confirm/resend/", {"email": email}, format="json")
        return int(answer.status_code)

    assert send_again("hilla@shop.test") == 204  # Within the minute of the sign-up mail.
    assert len(mails_to("hilla@shop.test")) == 1
    a_minute_later()
    assert send_again("HILLA@shop.test") == 204
    assert len(mails_to("hilla@shop.test")) == 2
    a_minute_later()
    assert send_again("owner@shop.test") == 204
    assert send_again("nobody@shop.test") == 204
    assert send_again("not an email") == 204
    assert mails_to("owner@shop.test") == mails_to("nobody@shop.test") == []


def test_send_again_and_forgot_password_are_throttled() -> None:
    for path in ["/api/auth/confirm/resend/", "/api/auth/password-reset/"]:
        cache.clear()
        answers = [
            APIClient().post(path, {"email": "who@shop.test"}, format="json").status_code
            for _ in range(11)
        ]
        assert answers == [204] * 10 + [429], path


def test_accounts_staff_made_need_no_email_confirm() -> None:
    # Made before confirming existed, from an emailed invite, or by the invite command.
    account("before@shop.test")
    invite = Invite.objects.create(email="emailed@shop.test")
    used = APIClient().post(f"/api/auth/invites/{invite.token}/", {"password": PASSWORD})
    assert used.status_code == 200
    printed = StringIO()
    call_command("invite", "command@shop.test", site="http://testserver", stdout=printed)
    command = token_of(printed.getvalue().strip())
    assert (
        APIClient().post(f"/api/auth/invites/{command}/", {"password": PASSWORD}).status_code == 200
    )
    for email in ["before@shop.test", "emailed@shop.test", "command@shop.test"]:
        _, answer = sign_in(email)
        assert answer.status_code == 200, (email, answer.json())
    assert mail.outbox == []


def test_a_staff_link_made_account_wins_over_a_waiting_sign_up() -> None:
    signed_up_through_the_shared_link()
    link = link_in(mails_to("hilla@shop.test")[0], "confirm")
    invite = Invite.objects.create(email="hilla@shop.test")
    chosen = APIClient().post(f"/api/auth/invites/{invite.token}/", {"password": "a fresh one 123"})
    assert chosen.status_code == 200
    assert confirm(APIClient(), link).status_code == 404
    [hilla] = User.objects.filter(username="hilla@shop.test")
    assert hilla.check_password("a fresh one 123")


def reset_link_for(email: str) -> str:
    return link_in(mails_to(email)[-1], "reset")


def reset_path(link: str) -> str:
    return "/api/auth/password-reset/" + link.split("/reset/", 1)[1].rstrip("/") + "/"


def test_forgot_password_mails_a_link_that_sets_a_new_password_once() -> None:
    account("aryi@shop.test")
    asked = APIClient().post(
        "/api/auth/password-reset/", {"email": "Aryi@Shop.test"}, format="json"
    )
    assert asked.status_code == 204
    unknown = APIClient().post(
        "/api/auth/password-reset/", {"email": "nobody@shop.test"}, format="json"
    )
    assert unknown.status_code == 204
    assert len(mail.outbox) == 1
    [sent] = mails_to("aryi@shop.test")
    assert sent.subject == "Reset your AdForge password"
    assert "If this wasn't you, ignore this email." in str(sent.body)
    path = reset_path(reset_link_for("aryi@shop.test"))

    browser = APIClient()
    assert browser.get(path).json() == {"email": "aryi@shop.test", "first": False}
    short = browser.post(path, {"password": "short"}, format="json")
    assert short.status_code == 400
    assert "password" in short.json()
    chosen = browser.post(path, {"password": "a brand new password"}, format="json")
    assert chosen.status_code == 200
    assert chosen.json() == {
        "email": "aryi@shop.test",
        "is_staff": False,
        "ad_limit": None,
        "records_activity": True,
        "records_screen": True,
    }
    assert browser.get("/api/auth/me/").status_code == 200
    assert User.objects.get(username="aryi@shop.test").check_password("a brand new password")

    # Used once.
    assert APIClient().get(path).status_code == 404
    again = APIClient().post(path, {"password": "yet another password"}, format="json")
    assert again.status_code == 404
    assert APIClient().get("/api/auth/password-reset/xx/bad-token/").status_code == 404


def test_a_reset_link_runs_out_after_a_day(settings: Settings) -> None:
    assert settings.PASSWORD_RESET_TIMEOUT == 24 * 60 * 60
    account("aryi@shop.test")
    APIClient().post("/api/auth/password-reset/", {"email": "aryi@shop.test"}, format="json")
    path = reset_path(reset_link_for("aryi@shop.test"))
    a_day_on = timezone.now() + timedelta(days=1, minutes=1)
    with mock.patch("django.contrib.auth.tokens.PasswordResetTokenGenerator._now") as now:
        now.return_value = a_day_on.replace(tzinfo=None)
        assert APIClient().get(path).status_code == 404


def test_forgot_password_mails_nothing_for_a_sign_up_still_waiting() -> None:
    signed_up_through_the_shared_link()
    APIClient().post("/api/auth/password-reset/", {"email": "hilla@shop.test"}, format="json")
    assert [m.subject for m in mails_to("hilla@shop.test")] == ["Confirm your email for AdForge"]


def test_a_mail_that_cannot_be_sent_says_so_and_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    account("aryi@shop.test")
    with mock.patch(
        "django.core.mail.backends.locmem.EmailBackend.send_messages",
        side_effect=SMTPException("Resend is down"),
    ):
        browser = signed_in_client(account("julian@adforge.test", staff=True))
        _, status_code, body = sign_up(token_of(shared_link(browser)), "hilla@shop.test")
        reset = APIClient().post(
            "/api/auth/password-reset/", {"email": "aryi@shop.test"}, format="json"
        )
        signing_in = APIClient().post(
            "/api/auth/sign-in/", {"email": "hilla@shop.test", "password": PASSWORD}, format="json"
        )
        again = APIClient().post(
            "/api/auth/confirm/resend/", {"email": "hilla@shop.test"}, format="json"
        )
    assert (status_code, body) == (503, {"detail": COULD_NOT_SEND})
    assert signing_in.status_code == 503
    assert signing_in.json() == {"detail": COULD_NOT_SEND, "confirm": True}
    # These never say whether the account exists, even when the mail fails.
    assert reset.status_code == again.status_code == 204
    failures = [r for r in caplog.records if r.levelname == "ERROR" and r.exc_info]
    assert len(failures) == 4

    # The minute's limit doesn't count a mail that never went: trying again sends it.
    _, status_code, body = sign_up(token_of(shared_link(browser)), "hilla@shop.test")
    assert (status_code, body) == (201, CHECK_EMAIL)
    assert len(mails_to("hilla@shop.test")) == 1


def test_the_app_mails_at_most_its_daily_limit(caplog: pytest.LogCaptureFixture) -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    token = token_of(shared_link(staff))
    with mock.patch("accounts.emails.DAILY_LIMIT", 2):
        answers = [sign_up(token, f"shop{n}@shop.test")[1:] for n in range(3)]
    assert answers[:2] == [
        (201, {"email": f"shop{n}@shop.test", "confirm": True}) for n in range(2)
    ]
    assert answers[2] == (503, {"detail": COULD_NOT_SEND})
    assert len(mail.outbox) == 2
    assert any("limit of 2 emails" in r.getMessage() for r in caplog.records)


def test_one_address_gets_at_most_its_daily_limit_of_both_kinds() -> None:
    account("aryi@shop.test")
    with mock.patch("accounts.emails.DAILY_LIMIT_PER_ADDRESS", 1):
        browser = signed_up_through_the_shared_link()
        _, status_code, _ = sign_up(
            token_of(
                shared_link(signed_in_client(User.objects.get(username="julian@adforge.test")))
            ),
            "hilla@shop.test",
        )
        asked = [
            APIClient()
            .post("/api/auth/password-reset/", {"email": "aryi@shop.test"}, format="json")
            .status_code
            for _ in range(2)
        ]
    assert status_code == 503
    assert asked == [204, 204]
    assert len(mails_to("hilla@shop.test")) == len(mails_to("aryi@shop.test")) == 1
    assert browser.get("/api/auth/me/").status_code == 401


# Ask for more ads and the staff People page (spec #1535, ticket #1538).


@pytest.fixture
def limit_on(settings: Settings) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(hours=1)).isoformat()


def used_up_chat(owner: User, *, name: str = "Copper bracelet", ads: int = 3) -> Session:
    """A chat of `owner`'s whose ads all count under the free ad limit."""
    chat = Session.objects.create(owner=owner, name=name)
    for _ in range(ads):
        Job.objects.filter(pk=Job.start(chat).pk).update(counted_at=timezone.now())
    return chat


def ask_more(client: APIClient, chat: Session) -> Any:
    return client.post("/api/auth/more-ads/", {"session": str(chat.pk)}, format="json")


def people(client: APIClient) -> Any:
    return client.get("/api/auth/people/")


@pytest.mark.usefixtures("limit_on")
def test_a_shop_out_of_ads_asks_once_and_each_staff_account_gets_one_email() -> None:
    account("julian@adforge.test", staff=True)
    account("helper@adforge.test", staff=True)
    User.objects.create(
        username="old@adforge.test", email="old@x.test", is_staff=True, is_active=False
    )
    User.objects.create(username="noemail", email="", is_staff=True)
    shop = account("aryi@shop.test")
    chat = used_up_chat(shop)
    client = signed_in_client(shop)

    asked = ask_more(client, chat)

    assert asked.status_code == 201, asked.json()
    assert asked.json()["ad_limit"]["asked"] is True
    assert asked.json()["ad_limit"]["left"] == 0
    assert sorted(sent.to[0] for sent in mail.outbox) == [
        "helper@adforge.test",
        "julian@adforge.test",
    ]
    sent = mail.outbox[0]
    assert sent.reply_to == ["aryi@shop.test"]
    assert sent.subject == "aryi@shop.test asked for more ads"
    body = str(sent.body)
    for said in (
        "aryi@shop.test",
        "Ads started: 3",
        "Ads left in this chat: 0",
        "Spent: $0.00 of $60.00",
        "Copper bracelet",
        f"http://testserver/chats/{chat.pk}",
        "http://testserver/people",
    ):
        assert said in body, body
    assert client.get(f"/api/sessions/{chat.pk}/").json()["ad_limit"]["asked"] is True

    again = ask_more(client, chat)

    assert again.status_code == 200
    assert again.json()["ad_limit"]["asked"] is True
    assert len(mail.outbox) == 2


def test_staff_emails_go_to_the_one_address_the_machine_names(settings: Settings) -> None:
    settings.STAFF_ALERTS_TO = "julian@adforge.test"
    account("julian@adforge.test", staff=True)
    account("helper@adforge.test", staff=True)
    shop = account("aryi@shop.test")
    ask = MoreAdsAsk.objects.create(user=shop)

    emails.send_to_staff(subject="A shop is stuck", lines=["Look"])
    emails.send_more_ads_email("http://testserver", ask, ad_limit.person(shop), 0)

    assert [(sent.subject, sent.to) for sent in mail.outbox] == [
        ("A shop is stuck", ["julian@adforge.test"]),
        ("aryi@shop.test asked for more ads", ["julian@adforge.test"]),
    ]


def test_a_machines_address_that_is_not_one_address_still_reaches_staff(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    settings.STAFF_ALERTS_TO = "julian@adforge.test,helper@adforge.test"
    account("julian@adforge.test", staff=True)

    emails.send_to_staff(subject="A shop is stuck", lines=["Look"])

    assert [sent.to for sent in mail.outbox] == [["julian@adforge.test"]]
    assert "STAFF_ALERTS_TO" in caplog.text


def test_an_account_that_is_not_limited_cannot_ask(settings: Settings) -> None:
    account("julian@adforge.test", staff=True)
    shop = account("aryi@shop.test")
    chat = used_up_chat(shop)
    assert ask_more(signed_in_client(shop), chat).status_code == 403

    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(hours=1)).isoformat()
    staff = account("helper@adforge.test", staff=True)
    assert ask_more(signed_in_client(staff), used_up_chat(staff)).status_code == 403
    # Someone else's chat is not theirs to ask from.
    other = account("hilla@shop.test")
    assert ask_more(signed_in_client(other), chat).status_code == 404
    assert ask_more(APIClient(), chat).status_code in (401, 403)
    assert mail.outbox == []


@pytest.mark.usefixtures("limit_on")
def test_an_ask_whose_email_fails_is_still_saved_and_shows_on_people(
    caplog: pytest.LogCaptureFixture,
) -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    shop = account("aryi@shop.test")
    with mock.patch(
        "django.core.mail.backends.locmem.EmailBackend.send_messages",
        side_effect=SMTPException("Resend is down"),
    ):
        asked = ask_more(signed_in_client(shop), used_up_chat(shop))

    assert asked.status_code == 201
    assert asked.json()["ad_limit"]["asked"] is True
    assert [r for r in caplog.records if r.levelname == "ERROR" and r.exc_info]
    row = people(staff).json()[0]
    assert row["email"] == "aryi@shop.test"
    assert row["asked_at"] is not None


@pytest.mark.usefixtures("limit_on")
def test_the_daily_limits_never_stop_asks_reaching_staff_but_still_count_them() -> None:
    staff = signed_in_client(account("julian@adforge.test", staff=True))
    with (
        mock.patch("accounts.emails.DAILY_LIMIT_PER_ADDRESS", 0),
        mock.patch("accounts.emails.DAILY_LIMIT", 2),
    ):
        for n in range(2):
            shop = account(f"shop{n}@shop.test")
            assert ask_more(signed_in_client(shop), used_up_chat(shop)).status_code == 201
        # The asks used up the day's emails, so a confirm email is refused.
        _, status_code, _ = sign_up(token_of(shared_link(staff)), "hilla@shop.test")
    assert len(mails_to("julian@adforge.test")) == 2
    assert status_code == 503


@pytest.mark.usefixtures("limit_on")
def test_people_is_for_staff_and_lists_open_asks_first_with_the_limit_numbers() -> None:
    from gateway.models import ModelCall

    staff = signed_in_client(account("julian@adforge.test", staff=True))
    asker = account("aryi@shop.test")
    User.objects.filter(pk=asker.pk).update(date_joined=timezone.now() - timedelta(days=3))
    chat = used_up_chat(asker, ads=2)
    ModelCall.objects.create(
        session=chat,
        cost_usd=Decimal("12.40"),
        purpose="produce",
        handoff={},
        attempt=1,
        duration_ms=1,
    )
    account("hilla@shop.test")
    assert ask_more(signed_in_client(asker), chat).status_code == 201

    assert people(signed_in_client(asker)).status_code == 403
    assert (
        signed_in_client(asker)
        .post(f"/api/auth/people/{asker.pk}/free-ads/", {"by": 1}, format="json")
        .status_code
        == 403
    )
    listed = people(staff)

    assert listed.status_code == 200
    rows = listed.json()
    assert [row["email"] for row in rows] == ["aryi@shop.test", "hilla@shop.test"]
    first = rows[0]
    assert first["asked_at"] is not None
    assert {key: first[key] for key in first if key not in ("joined_at", "asked_at")} == {
        "id": asker.pk,
        "email": "aryi@shop.test",
        "shop": "",
        "ads_started": 2,
        "ads_left": 1,
        "free_ads": 3,
        "free_used": 2,
        "spent_usd": "12.40",
        "ceiling_usd": "60.00",
        "paused": False,
    }
    assert rows[1]["asked_at"] is None
    assert rows[1]["ads_left"] == 3


@pytest.mark.usefixtures("limit_on")
def test_a_plus_on_people_adds_1_ad_closes_the_ask_and_lets_a_second_chat_start_it() -> None:
    from accounts import ad_limit

    staff = signed_in_client(account("julian@adforge.test", staff=True))
    shop = account("aryi@shop.test")
    client = signed_in_client(shop)
    used_up_chat(shop)
    second = Session.objects.create(owner=shop, name="Cross necklace")
    assert client.get(f"/api/sessions/{second.pk}/").json()["ad_limit"]["left"] == 0
    assert ask_more(client, second).status_code == 201

    added = staff.post(f"/api/auth/people/{shop.pk}/free-ads/", {"by": 1}, format="json")

    assert added.status_code == 200, added.json()
    assert (added.json()["free_ads"], added.json()["free_used"]) == (4, 3)
    assert added.json()["ads_left"] == 1
    assert added.json()["asked_at"] is None
    assert added.json()["ceiling_usd"] == "80.00"
    limit = client.get(f"/api/sessions/{second.pk}/").json()["ad_limit"]
    assert (limit["left"], limit["free_ads"]) == (1, 4)
    assert limit["asked"] is False
    with transaction.atomic():
        ad_limit.count(Job.start(second))
    assert client.get(f"/api/sessions/{second.pk}/").json()["ad_limit"]["left"] == 0
    # Asking again after an answer is a new ask, and emails again.
    before = len(mail.outbox)
    assert ask_more(client, second).status_code == 201
    assert len(mail.outbox) == before + 1
    assert (
        staff.post("/api/auth/people/999999/free-ads/", {"by": 1}, format="json").status_code == 404
    )


@pytest.mark.usefixtures("limit_on")
def test_once_raised_free_ads_are_used_up_the_stop_says_how_many() -> None:
    from accounts.models import AdAllowance

    shop = account("aryi@shop.test")
    used_up_chat(shop)
    AdAllowance.objects.create(user=shop, free_ads=6)
    second = used_up_chat(shop, name="Cross necklace")
    client = signed_in_client(shop)

    limit = client.get(f"/api/sessions/{second.pk}/").json()["ad_limit"]

    assert (limit["left"], limit["free_ads"]) == (0, 6)
    from accounts import ad_limit

    state = ad_limit.state(second)
    assert state is not None
    assert state.sentence() == "You've used your 6 free ads. Want to make more?"


def test_me_answers_the_accounts_ad_limit_only_for_a_limited_account(settings: Settings) -> None:
    shop = signed_in_client(account("hilla@shop.test"))
    julian = signed_in_client(account("julian@adforge.test", staff=True))
    assert shop.get("/api/auth/me/").json()["ad_limit"] is None

    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(days=1)).isoformat()
    chat = Session.objects.get(pk=new_chat(shop))
    job = Job.start(chat)
    with transaction.atomic():
        ad_limit.count(job)

    limit = shop.get("/api/auth/me/").json()["ad_limit"]
    assert (limit["left"], limit["free_left"], limit["free_ads"]) == (2, 2, 3)
    assert limit == shop.get(f"/api/sessions/{chat.pk}/").json()["ad_limit"]
    assert julian.get("/api/auth/me/").json()["ad_limit"] is None
    settings.ADFORGE_MACHINE_KEY = "the-right-key"
    script = APIClient(HTTP_AUTHORIZATION="Bearer the-right-key")
    assert script.get("/api/auth/me/").json()["ad_limit"] is None
