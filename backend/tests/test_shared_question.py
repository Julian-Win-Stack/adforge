"""The question under a shared video (ticket #2015): "Is it good enough to post?", asked of
whoever opens a link made from a staff account's session. Who is asked, what is kept, and the
one email staff get about each answer."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks, Settings
from rest_framework.test import APIClient

from activity import answer_mail, shared_question, staff_looks, tasks, timeline
from activity.models import Row, SharedAnswer, StaffViewer
from chat import messages
from chat.models import Attachment, Message, Session, SharedVideo
from jobs.models import Job, Product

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
    return {"answer": answer, "text_sent": sent, "shop_link": None, "seen_before": seen}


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


def test_a_staff_viewer_is_never_asked_and_never_recorded(julian: User) -> None:
    shared = link(julian)
    signed_in = APIClient(REMOTE_ADDR=STAFF_ADDRESS)
    signed_in.force_login(julian)
    signed_in.get("/api/activity/links/")

    assert opened(shared, address=STAFF_ADDRESS) is None
    assert answered(shared, {"answer": "yes"})[0] == 404
    assert not SharedAnswer.objects.exists()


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
