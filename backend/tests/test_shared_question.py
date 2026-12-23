"""The question under a shared video (ticket #2015): "Is it good enough to post?", asked of
whoever opens a link made from a staff account's session. Who is asked, what is kept, and the
one email staff get about each answer."""

from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser, User
from django.core import mail
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks, Settings
from rest_framework.test import APIClient

from activity import answer_mail, feedback, shared_question, staff_looks, tasks, timeline
from activity.models import Row, SharedAnswer, StaffViewer
from chat import messages
from chat.models import Attachment, Message, Session, SharedVideo
from jobs.models import Job, Product
from outreach import chats
from outreach import tasks as outreach_tasks
from outreach.models import Mailbox, OutreachThread, ShopChat, ShopLink

pytestmark = pytest.mark.django_db

VIEWER = "4b0c6f0e-7d1a-4f0e-9a51-2f7c3e1d9a10"
STAFF_ADDRESS = "203.0.113.7"
WRONG = SharedAnswer.Answer.PRODUCT_WRONG


@pytest.fixture(autouse=True)
def julian(settings: Settings) -> User:
    settings.PUBLIC_APP_URL = "https://app.example.com"
    settings.ACTIVITY_ALERTS = True
    return User.objects.create_user("julian@example.com", "julian@example.com", is_staff=True)


@pytest.fixture(autouse=True)
def queued(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The answers whose email was queued."""
    asked: list[int] = []
    monkeypatch.setattr(
        tasks.mail_staff_shared_answer,
        "apply_async",
        lambda args, countdown: asked.append(args[0]),
    )
    return asked


def says(answer: str | None, *, sent: bool = False, seen: bool = False) -> dict[str, object]:
    return {
        "answer": answer,
        "text_sent": sent,
        "shop_link": None,
        "link_in_email": False,
        "seen_before": seen,
    }


def link(owner: User, ad: int = 2) -> SharedVideo:
    session = Session.objects.create(owner=owner, name="Cuban link bracelet")
    message = messages.add(
        session,
        role=Message.Role.AGENT,
        text="Here is your ad.",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, "ads/ad.mp4")],
    )
    Attachment.objects.filter(message=message).update(ad=ad)
    return SharedVideo.objects.create(attachment=message.attachments.get(), made_by=owner)


def opened(shared: SharedVideo, viewer: str = VIEWER, address: str = "198.51.100.9") -> object:
    page = APIClient(REMOTE_ADDR=address).get(f"/api/shared/{shared.token}/", {"viewer": viewer})
    assert page.status_code == 200
    return page.json().get("question")


def answered(
    shared: SharedVideo, said: dict[str, object], address: str = "198.51.100.9"
) -> tuple[int, object]:
    got = APIClient(REMOTE_ADDR=address).post(
        f"/api/shared/{shared.token}/answer/", {"viewer": VIEWER} | said, format="json"
    )
    return got.status_code, got.json() if got.content else None


def played(shared: SharedVideo, furthest: float, *, ended: bool, viewer: str = VIEWER) -> None:
    Row.objects.create(
        kind=Row.Kind.SHARED_PLAY,
        at=timezone.now(),
        shared_video=shared,
        session_id=shared.attachment.message.session_id,
        viewer=viewer,
        details={"furthest": furthest, "length": 22.0, "ended": ended},
    )


def test_a_viewer_is_asked_answers_and_later_sees_their_answer(
    julian: User,
    queued: list[int],
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    shared = link(julian)
    assert opened(shared) == says(None)

    status, state = answered(shared, {"answer": "product_wrong"})

    assert (status, state) == (
        200,
        says("product_wrong", seen=True),
    )
    assert opened(shared) == state
    assert opened(shared, viewer="someone-else") == says(None)

    with django_capture_on_commit_callbacks(execute=True):
        answered(shared, {"answer": "product_wrong", "text": "The clasp is too big."})
    kept = SharedAnswer.objects.get()
    assert (kept.shared_video, kept.viewer, kept.text) == (shared, VIEWER, "The clasp is too big.")
    assert opened(shared) == says("product_wrong", sent=True, seen=True)
    assert queued == [kept.pk]


def test_a_link_shared_and_watched_before_the_question_existed_asks_it_too(julian: User) -> None:
    shared = link(julian)
    before = timezone.now() - timedelta(days=30)
    SharedVideo.objects.update(made_at=before)
    played(shared, 22.0, ended=True)
    Row.objects.update(at=before)

    assert opened(shared) == says(None, seen=True)
    assert opened(shared, viewer="someone-new") == says(None)
    assert answered(shared, {"answer": "yes"})[0] == 200


def test_a_link_from_a_shops_own_session_asks_nothing(queued: list[int]) -> None:
    shared = link(User.objects.create_user("shop@example.com", "shop@example.com"))

    assert opened(shared) is None
    assert answered(shared, {"answer": "yes"})[0] == 404
    assert not SharedAnswer.objects.exists()
    assert queued == []


def test_staff_see_what_a_shop_sees_and_nothing_of_theirs_is_kept(
    julian: User,
    queued: list[int],
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    monkeypatch.setattr(outreach_tasks.find_shop_link_product, "delay", lambda pk: None)
    shared, thread = shops_video(julian)
    signed_in = APIClient(REMOTE_ADDR=STAFF_ADDRESS)
    signed_in.force_login(julian)
    signed_in.get("/api/activity/links/")

    assert opened(shared, address=STAFF_ADDRESS) == says(None)
    with django_capture_on_commit_callbacks(execute=True):
        status, state = answered(shared, {"answer": "yes"}, address=STAFF_ADDRESS)
    own = ShopLink.objects.get(thread=thread)
    button = {"shop_link": f"https://app.example.com/start/{own.token}"}
    assert (status, state) == (200, says("yes", seen=True) | button)
    assert own.sent_at is None  # The shop hasn't been given it.
    _, state = answered(shared, {"answer": "product_wrong", "text": "Too big."})
    assert state == says("product_wrong", sent=True, seen=True) | button
    _, state = answered(shared, {"answer": "no_video_ads", "text": " "})
    assert state == says("no_video_ads", seen=True)

    assert opened(shared, address=STAFF_ADDRESS) == says(None)  # Asked afresh each time.
    assert not SharedAnswer.objects.exists()
    assert not Row.objects.exists()
    assert queued == []


def test_a_stopped_link_takes_no_answer(julian: User) -> None:
    shared = link(julian)
    SharedVideo.objects.update(stopped_at=timezone.now())

    assert answered(shared, {"answer": "yes"})[0] == 404


@pytest.mark.parametrize(
    "said",
    [{"answer": "maybe"}, {}, {"answer": "yes", "viewer": ""}, {"answer": "yes", "text": 3}],
)
def test_an_answer_that_is_not_one_is_refused(julian: User, said: dict[str, object]) -> None:
    assert answered(link(julian), said)[0] == 400


def test_a_different_answer_replaces_the_first_and_takes_text_again(julian: User) -> None:
    shared = link(julian)
    kept, new = shared_question.save(shared, VIEWER, WRONG, "\x00" + "x" * 2100)
    assert (new, kept.text) == (True, "x" * shared_question.TEXT_LIMIT)
    kept, new = shared_question.save(shared, VIEWER, WRONG, "Again")
    assert (new, kept.text) == (False, "x" * shared_question.TEXT_LIMIT)

    kept, new = shared_question.save(shared, VIEWER, SharedAnswer.Answer.NOT_MY_STYLE)
    assert (new, kept.answer, kept.text_sent_at) == (True, "not_my_style", None)
    kept, new = shared_question.save(shared, VIEWER, SharedAnswer.Answer.NOT_MY_STYLE, "Too dark.")
    assert (new, kept.text) == (True, "Too dark.")
    assert SharedAnswer.objects.count() == 1


def test_a_changed_answer_is_mailed_once_naming_the_old_one_and_the_same_one_is_not(
    julian: User,
) -> None:
    shared = link(julian)
    kept, _ = shared_question.save(shared, VIEWER, WRONG, "Too big.")
    answer_mail.send(kept.pk)

    _, new = shared_question.save(shared, VIEWER, WRONG)
    answer_mail.send(kept.pk)
    assert (new, len(mail.outbox)) == (False, 1)

    shared_question.save(shared, VIEWER, SharedAnswer.Answer.YES)
    for _ in range(2):
        answer_mail.send(kept.pk)
    assert len(mail.outbox) == 2
    assert mail.outbox[1].subject == "Cuban link bracelet answered: Yes, I'd post it"
    assert "Before, they answered: Not yet, the product looks wrong" in mail.outbox[1].body
    assert "Too big." not in mail.outbox[1].body


def test_a_changed_answer_drops_the_old_words_and_takes_the_same_ones_again(julian: User) -> None:
    shared = link(julian)
    kept, _ = shared_question.save(shared, VIEWER, WRONG, "Too big.")

    # Changed before the first email went: the email holds only the answer.
    shared_question.save(shared, VIEWER, SharedAnswer.Answer.YES)
    answer_mail.send(kept.pk)
    assert "“" not in mail.outbox[0].body
    (video,) = timeline.links("https://app.example.com/")["shared_videos"]
    assert video["answers"][0]["text"] == ""

    shared_question.save(shared, VIEWER, WRONG, "Too big.")
    answer_mail.send(kept.pk)
    assert "“Too big.”" in mail.outbox[1].body
    shared_question.save(shared, VIEWER, SharedAnswer.Answer.NOT_MY_STYLE)
    shared_question.save(shared, VIEWER, SharedAnswer.Answer.NOT_MY_STYLE, "Too big.")
    answer_mail.send(kept.pk)
    assert "“Too big.”" in mail.outbox[2].body


def test_half_an_emoji_in_the_text_is_dropped(julian: User) -> None:
    kept, _ = shared_question.save(link(julian), VIEWER, WRONG, "Too\ud83d big")

    assert kept.text == "Too big"


@pytest.mark.parametrize("staff_made", [True, False])
def test_a_session_with_no_owner_goes_by_who_made_the_link(julian: User, staff_made: bool) -> None:
    shared = link(julian)
    Session.objects.update(owner=None)
    if not staff_made:
        SharedVideo.objects.update(made_by=None)

    assert (opened(shared) is not None) == staff_made


def test_the_email_says_how_far_and_that_they_downloaded(julian: User) -> None:
    shared = link(julian)
    played(shared, 9.0, ended=False)
    Row.objects.create(
        kind=Row.Kind.SHARED_DOWNLOAD, at=timezone.now(), shared_video=shared, viewer=VIEWER
    )
    kept, _ = shared_question.save(shared, VIEWER, WRONG)
    answer_mail.send(kept.pk)

    assert "Ad 2: watched 1 time, to 0:09 of 0:22. Downloaded: yes." in mail.outbox[0].body


def test_an_answer_over_a_day_old_is_never_mailed(julian: User) -> None:
    kept, _ = shared_question.save(link(julian), VIEWER, WRONG)

    answer_mail.send_missed(now=kept.answered_at + answer_mail.LOOK_BACK)

    assert mail.outbox == []


def test_blank_text_is_not_a_send(julian: User) -> None:
    shared = link(julian)

    kept, _ = shared_question.save(shared, VIEWER, WRONG, "  \n")

    assert (kept.text, kept.text_sent_at) == ("", None)


def test_staff_get_one_email_per_answer_and_one_more_when_text_comes_later(julian: User) -> None:
    shared = link(julian)
    Job.objects.create(
        session=shared.attachment.message.session,
        number=2,
        product=Product.objects.create(
            session=shared.attachment.message.session, brand="Copperline"
        ),
    )
    played(shared, 22.0, ended=True)
    played(shared, 9.0, ended=False)
    played(shared, 22.0, ended=True, viewer="someone-else")
    kept, _ = shared_question.save(shared, VIEWER, WRONG)

    for _ in range(2):
        tasks.mail_staff_shared_answer(kept.pk)

    (first,) = mail.outbox
    assert first.subject == "Copperline answered: Not yet, the product looks wrong"
    chat = shared.attachment.message.session_id
    assert first.body.strip().split("\n\n") == [
        "Ad 2: watched 2 times, to the end. Downloaded: no.",
        f"Open the chat: https://app.example.com/chats/{chat}",
        "Activity: https://app.example.com/activity",
    ]

    shared_question.save(shared, VIEWER, WRONG, "The clasp is too big.")
    for _ in range(2):
        tasks.mail_staff_shared_answer(kept.pk)

    assert len(mail.outbox) == 2
    assert mail.outbox[1].subject == first.subject
    assert "“The clasp is too big.”" in mail.outbox[1].body


def test_text_sent_before_the_first_email_goes_in_it(julian: User) -> None:
    kept, _ = shared_question.save(link(julian), VIEWER, WRONG, "Too big.")

    for _ in range(2):
        answer_mail.send(kept.pk)

    (only,) = mail.outbox
    assert only.subject == "Cuban link bracelet answered: Not yet, the product looks wrong"
    assert "“Too big.”" in only.body


def test_an_answer_whose_email_was_lost_goes_with_the_minute_check(julian: User) -> None:
    kept, _ = shared_question.save(link(julian), VIEWER, WRONG)

    answer_mail.send_missed(now=kept.answered_at)
    assert mail.outbox == []
    for _ in range(2):
        answer_mail.send_missed(now=kept.answered_at + 2 * answer_mail.MISSED_AFTER)

    assert len(mail.outbox) == 1


def test_with_alerts_off_nothing_is_sent_now_or_later(julian: User, settings: Settings) -> None:
    kept, _ = shared_question.save(link(julian), VIEWER, WRONG)
    settings.ACTIVITY_ALERTS = False
    answer_mail.send(kept.pk)
    settings.ACTIVITY_ALERTS = True
    answer_mail.send(kept.pk)

    assert mail.outbox == []


def test_the_links_tab_shows_the_answers_but_not_staffs_own(julian: User) -> None:
    shared = link(julian)
    opened(shared)
    kept, _ = shared_question.save(shared, VIEWER, WRONG, "Too big.")

    (video,) = timeline.links("https://app.example.com/")["shared_videos"]
    assert video["answers"] == [
        {
            "id": kept.pk,
            "at": kept.answered_at,
            "person": "Person 1",
            "answer": "Not yet, the product looks wrong",
            "text": "Too big.",
        }
    ]

    staff_looks.hide(Row.objects.get(), julian, True)
    assert StaffViewer.objects.filter(viewer=VIEWER).exists()
    (video,) = timeline.links("https://app.example.com/")["shared_videos"]
    assert video["answers"] == []


def shops_video(julian: User, **more: Any) -> tuple[SharedVideo, OutreachThread]:
    """A video Julian emailed a shop."""
    shared = link(julian)
    mailbox = Mailbox.objects.create(kind=Mailbox.Kind.INSTANTLY)
    thread = OutreachThread.objects.create(
        mailbox=mailbox, external_id="t1", shop_email="tom@oakridge.example", **more
    )
    thread.messages.create(
        external_id="m1",
        sender="julian",
        text=f"Here: https://app.example/watch/{shared.token}",
        at=timezone.now(),
    )
    return shared, thread


def leads_to(shared: SharedVideo, viewer: User | AnonymousUser) -> tuple[object, object]:
    said = shared_question.state(shared, VIEWER, viewer)
    return said["shop_link"], said["link_in_email"]


def test_the_shops_own_link_is_given_until_someone_starts_it(julian: User) -> None:
    shared, thread = shops_video(julian)
    nobody = AnonymousUser()
    assert leads_to(shared, nobody) == (None, False)  # Not answered yet.
    assert not ShopLink.objects.exists()

    shared_question.save(shared, VIEWER, WRONG)
    address, in_email = leads_to(shared, nobody)
    own = ShopLink.objects.get(thread=thread)
    assert (address, in_email) == (f"https://app.example.com/start/{own.token}", False)

    shop = User.objects.create_user(username="tom@oakridge.example")
    ShopLink.objects.update(account=shop, started_at=timezone.now())
    assert own.token not in str(opened(shared))
    assert leads_to(shared, nobody) == (None, True)
    assert leads_to(shared, User.objects.create_user(username="else@x.example")) == (None, True)
    assert leads_to(shared, shop) == (address, False)

    ShopLink.objects.update(switched_off_at=timezone.now())
    assert leads_to(shared, nobody) == (None, False)


def test_an_answer_that_leads_nowhere_or_a_video_of_no_known_shop_gives_no_link(
    julian: User,
) -> None:
    shared, thread = shops_video(julian)
    shared_question.save(shared, VIEWER, SharedAnswer.Answer.NO_VIDEO_ADS)
    assert leads_to(shared, AnonymousUser()) == (None, False)
    thread.delete()
    shared_question.save(shared, VIEWER, WRONG)
    assert leads_to(shared, AnonymousUser()) == (None, False)
    assert not ShopLink.objects.exists()


def test_only_the_shops_own_account_gets_a_started_link_from_the_page(julian: User) -> None:
    shared, thread = shops_video(julian)
    shared_question.save(shared, VIEWER, WRONG)
    leads_to(shared, AnonymousUser())
    shop = User.objects.create_user(username="tom@oakridge.example")
    ShopLink.objects.update(account=shop, started_at=timezone.now())
    token = ShopLink.objects.get(thread=thread).token
    answer = {"viewer": VIEWER, "answer": WRONG}
    for account, given in ((None, False), (shop, True)):
        browser = APIClient(REMOTE_ADDR="198.51.100.9")
        if account:
            browser.force_login(account)
        page = browser.get(f"/api/shared/{shared.token}/", {"viewer": VIEWER})
        tapped = browser.post(f"/api/shared/{shared.token}/answer/", answer, format="json")
        assert (token in page.content.decode()) == given
        assert (token in tapped.content.decode()) == given


def test_a_video_shown_to_two_shops_leads_to_neither(julian: User) -> None:
    shared, thread = shops_video(julian)
    # The same shop in a second thread is no other shop.
    again = OutreachThread.objects.create(
        mailbox=thread.mailbox, external_id="t2", shop_email="Tom@oakridge.example"
    )
    text = f"https://app.example/watch/{shared.token}"
    again.messages.create(external_id="m2", sender="julian", text=text, at=timezone.now())
    assert chats.thread_of_link(shared) == again
    other = OutreachThread.objects.create(
        mailbox=thread.mailbox, external_id="t3", shop_email="mia@fern.example"
    )
    sample = other.messages.create(external_id="m3", sender="julian", text=text, at=timezone.now())
    assert chats.thread_of_link(shared) is None
    sample.delete()
    # The chat it was made in is another shop's.
    ShopChat.objects.create(session=shared.attachment.message.session, thread=other)
    assert chats.thread_of_link(shared) is None
    thread.delete()
    again.delete()
    assert chats.thread_of_link(shared) == other  # Emailed nowhere: its chat says.


def test_a_link_made_from_the_page_starts_its_product_search(
    julian: User,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    searched: list[int] = []
    monkeypatch.setattr(outreach_tasks.find_shop_link_product, "delay", searched.append)
    shared, _ = shops_video(julian)
    shared_question.save(shared, VIEWER, WRONG)
    with django_capture_on_commit_callbacks(execute=True):
        leads_to(shared, AnonymousUser())
        leads_to(shared, AnonymousUser())
    assert searched == [ShopLink.objects.get().pk]


def test_the_answer_email_opens_the_shops_thread(julian: User) -> None:
    shared, _ = shops_video(julian, shop_name="Oakridge", open_url="https://mail.example/t1")
    kept, _ = shared_question.save(shared, VIEWER, WRONG)
    answer_mail.send(kept.pk)

    assert mail.outbox[0].subject.startswith("Oakridge answered: ")
    assert "Open thread: https://mail.example/t1" in mail.outbox[0].body


# --- Staff's Feedback tab (activity/feedback.py) ---------------------------------------------


def got(who: User, path: str = "") -> Any:
    browser = APIClient()
    browser.force_login(who)
    page = browser.get(f"/api/activity/feedback/{path}")
    return page.json() if page.status_code == 200 else page.status_code


def test_the_feedback_tab_lists_each_answer_with_the_way_to_the_shop(julian: User) -> None:
    shared, thread = shops_video(julian)
    OutreachThread.objects.update(open_url="https://mail.example/t1")
    unknown = link(julian, ad=1)
    played(shared, 22.0, ended=True)
    played(shared, 5.0, ended=False, viewer="left-early")
    played(shared, 22.0, ended=True, viewer="said-nothing")
    played(shared, 22.0, ended=True, viewer="julian")
    played(link(User.objects.create_user("shop")), 22.0, ended=True, viewer="never-asked")
    session = shared.attachment.message.session
    for viewer in ("said-nothing", "julian", VIEWER):
        Row.objects.create(
            kind=Row.Kind.SHARED_ASKED,
            at=timezone.now(),
            shared_video=shared,
            session=session,
            viewer=viewer,
        )
    StaffViewer.objects.create(viewer="julian")
    shared_question.save(shared, "julian", WRONG)
    first, _ = shared_question.save(shared, VIEWER, WRONG, "The clasp is too big.")
    newest, _ = shared_question.save(unknown, "someone", SharedAnswer.Answer.YES)

    tab = got(julian)

    counts = [tab[key] for key in ("watched_to_the_end", "saw_the_question", "answered")]
    assert counts == [2, 3, 2]
    assert [one["id"] for one in tab["answers"]] == [newest.pk, first.pk]
    no_shop, row = tab["answers"]
    assert (row["shop"], row["answer"], row["text"], row["watched"], row["thread_url"]) == (
        str(thread),
        "Not yet, the product looks wrong",
        "The clasp is too big.",
        "watched 1 time, to the end",
        "https://mail.example/t1",
    )
    assert row["session"]["id"] == str(shared.attachment.message.session_id)
    assert (no_shop["shop"], no_shop["thread_url"]) == ("Cuban link bracelet", None)
    shop = User.objects.get(username="shop")
    assert (got(shop), got(shop, f"{first.pk}/")) == (403, 403)


def test_an_answer_opens_everything_about_the_person(julian: User) -> None:
    shared, thread = shops_video(julian)
    other_video = link(julian, ad=1)
    ShopChat.objects.create(session=other_video.attachment.message.session, thread=thread)
    played(other_video, 5.0, ended=False)
    played(shared, 22.0, ended=True)
    played(shared, 22.0, ended=True, viewer="their-phone")
    answer, _ = shared_question.save(shared, VIEWER, WRONG)
    earlier, _ = shared_question.save(other_video, "their-phone", SharedAnswer.Answer.YES)

    person = got(julian, f"{answer.pk}/")

    assert [(one["video"], one["what"]) for one in person["seen"]] == [
        ("Ad 2", "played to 0:22 of 0:22, to the end"),
        ("Ad 1", "played to 0:05 of 0:22"),
    ]
    assert person["other_people"] == 1
    assert [one["id"] for one in person["other_answers"]] == [earlier.pk]
    assert person["wrote_to"] == thread.shop_email
    assert person["person"] is None  # No link was sent to it, and it has no account.
    assert person["video_file"] is None  # The file is not kept any more.


def test_the_person_of_a_thread_is_its_account_else_the_link_it_was_sent(julian: User) -> None:
    _, thread = shops_video(julian)
    own = ShopLink.objects.create(thread=thread, shop_name="Oakridge", email="x@y.example")
    held = {"sent_at": None, "opened_at": None}

    def person() -> dict[str, Any]:
        return timeline.of_thread(thread) or {}

    assert (person()["id"], person()["link"]) == (None, own.pk)
    # Another shop typed this shop's address on its own link: that is not this shop.
    typed = User.objects.create_user(username=thread.shop_email)
    other = ShopLink.objects.create(
        shop_name="Fern", email=thread.shop_email, email_typed=True, account=typed
    )
    assert (person()["id"], person()["link"]) == (None, own.pk)
    other.delete()
    typed.delete()
    ShopLink.objects.update(**held)
    assert person() == {}
    # An account made without the link, on the address Julian wrote to.
    plain = User.objects.create_user(username=thread.shop_email.upper())
    assert person()["id"] == plain.pk
    ShopLink.objects.update(account=User.objects.create_user("by-the-link"))
    assert person()["email"] == "by-the-link"


def test_a_video_of_two_shops_says_so_instead_of_no_account(julian: User) -> None:
    shared, thread = shops_video(julian)
    answer, _ = shared_question.save(shared, VIEWER, WRONG)
    whole = feedback.one(answer, "")
    assert (whole["no_thread"], whole["no_person"]) == (
        "Its email thread has no address to open",
        "No account and no link of their own yet.",
    )
    other = OutreachThread.objects.create(
        mailbox=thread.mailbox, external_id="t2", shop_email="mia@fern.example"
    )
    text = f"https://app.example/watch/{shared.token}"
    other.messages.create(external_id="m2", sender="julian", text=text, at=timezone.now())
    whole = feedback.one(answer, "")
    assert (whole["no_thread"], whole["no_person"]) == (
        "Fits more than one shop's thread",
        "This video fits more than one shop, so we can't tell whose steps to show.",
    )


def test_only_people_who_were_asked_count_as_watching_to_the_end(julian: User) -> None:
    from_before_accounts = link(julian)
    Session.objects.update(owner=None)
    played(from_before_accounts, 22.0, ended=True, viewer="counts")
    played(from_before_accounts, 22.0, ended=True, viewer="hidden")
    played(from_before_accounts, 22.0, ended=True, viewer="before-the-question")
    Row.objects.filter(viewer="hidden").update(hidden_at=timezone.now())
    early = timeline.recorded_from("0007_shared_answer") - timedelta(minutes=1)
    Row.objects.filter(viewer="before-the-question").update(at=early)
    assert feedback.everything()["watched_to_the_end"] == 1


def test_a_press_that_played_is_not_listed_as_never_started(julian: User) -> None:
    shared = link(julian)
    answer, _ = shared_question.save(shared, VIEWER, WRONG)
    for kind, page in (("shared_pressed", "p1"), ("shared_play", "p1"), ("shared_pressed", "p2")):
        Row.objects.create(
            kind=kind, at=timezone.now(), shared_video=shared, viewer=VIEWER, page=page
        )
    said = [one["what"] for one in feedback.one(answer, "")["seen"]]
    assert said == ["pressed play, but it never started", "played to 0:00"]
