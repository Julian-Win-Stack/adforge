"""Accounts by invite (spec #1211): signing in, invites, each shop owner seeing only their
own chats, staff seeing all, the machine key, and the media check."""

from collections.abc import Iterator
from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management import call_command
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts.models import Invite, SignUp
from chat.models import Folder, Session
from jobs.models import Job

from .conftest import signed_in_client

pytestmark = pytest.mark.django_db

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
    assert chosen.json() == {"email": "aryi@shop.test", "is_staff": False}
    assert newcomer.get("/api/auth/me/").json() == {"email": "aryi@shop.test", "is_staff": False}
    assert newcomer.get("/api/sessions/").status_code == 200

    # Used once: the link is gone.
    assert APIClient().get(f"/api/auth/invites/{token}/").status_code == 404
    again = APIClient().post(f"/api/auth/invites/{token}/", {"password": "another one 123"})
    assert again.status_code == 404

    # The password chosen signs in from anywhere.
    signing_in = APIClient().post(
        "/api/auth/sign-in/", {"email": "ARYI@shop.test", "password": PASSWORD}, format="json"
    )
    assert signing_in.json() == {"email": "aryi@shop.test", "is_staff": False}


def test_a_new_invite_for_an_account_sets_a_new_password() -> None:
    account("aryi@shop.test")
    invite = Invite.objects.create(email="aryi@shop.test")
    chosen = APIClient().post(
        f"/api/auth/invites/{invite.token}/", {"password": "a brand new password"}
    )
    assert chosen.status_code == 200
    assert User.objects.get(username="aryi@shop.test").check_password("a brand new password")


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
    assert status_code == 200, body
    assert body == {"email": "hilla@shop.test", "is_staff": False}
    assert first.get("/api/auth/me/").json() == {"email": "hilla@shop.test", "is_staff": False}

    second, status_code, body = sign_up(token, "aryi@shop.test")
    assert status_code == 200, body
    assert second.get("/api/auth/me/").json() == {"email": "aryi@shop.test", "is_staff": False}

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
    assert status_code == 200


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
    assert (status_code, body) == (200, {"email": "aryi@shop.test", "is_staff": False})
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
    assert script.get("/api/auth/me/").json() == {"email": "", "is_staff": True}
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
    assert chosen.json() == {"email": "julian@adforge.test", "is_staff": True}


def test_an_invite_is_open_for_fourteen_days_and_once() -> None:
    made = timezone.now()
    invite = Invite(email="a@b.test", made_at=made)
    assert invite.is_open(made + timedelta(days=13, hours=23))
    assert not invite.is_open(made + timedelta(days=14))
    invite.used_at = made
    assert not invite.is_open(made + timedelta(minutes=1))
