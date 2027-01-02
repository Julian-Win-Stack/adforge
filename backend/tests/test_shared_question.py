"""The question under a shared video (ticket #2015): "Is it good enough to post?", asked of
whoever opens a link made from a staff account's session. Who is asked, what is kept, and the
one email staff get about each answer."""

import io
from datetime import timedelta
from typing import Any

import PIL.Image
import pytest
from django.contrib.auth.models import AnonymousUser, User
from django.core import mail
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks, Settings
from rest_framework.test import APIClient

from accounts import emails
from activity import (
    answer_mail,
    box_steps,
    mailed_video,
    shared_question,
    staff_looks,
    tasks,
    timeline,
)
from activity.models import Row, SharedAnswer, StaffViewer
from adforge import file_store
from chat import messages
from chat.models import Attachment, Message, Session, SharedVideo
from jobs.models import Job, Product
from outreach import chats
from outreach import tasks as outreach_tasks
from outreach.models import Mailbox, OutreachThread, ShopChat, ShopLink

from .conftest import a_video

pytestmark = pytest.mark.django_db

VIEWER = "4b0c6f0e-7d1a-4f0e-9a51-2f7c3e1d9a10"
STAFF_ADDRESS = "203.0.113.7"
WRONG = SharedAnswer.Answer.PRODUCT_WRONG
OWN_WORDS = SharedAnswer.Answer.OWN_WORDS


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


def says(
    answer: str | None, *, sent: bool = False, seen: bool = False, own_words: str = ""
) -> dict[str, object]:
    return {
        "answer": answer,
        "text_sent": sent,
        "own_words": own_words,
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
    assert opened(shared) == says(
        "product_wrong", sent=True, seen=True, own_words="The clasp is too big."
    )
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
    assert state == says("product_wrong", sent=True, seen=True, own_words="Too big.") | button
    _, state = answered(shared, {"answer": "no_video_ads", "text": " "})
    assert state == says("no_video_ads", seen=True)
    _, state = answered(shared, {"answer": "own_words", "text": " Too loud. "})
    assert state == says("own_words", sent=True, seen=True, own_words="Too loud.") | button
    _, state = answered(shared, {"answer": None})
    assert state == says(None)

    assert opened(shared, address=STAFF_ADDRESS) == says(None)  # Asked afresh each time.
    assert not SharedAnswer.objects.exists()
    assert not Row.objects.exists()
    assert queued == []


def steps(shared: SharedVideo) -> list[str]:
    """What the feedback box's steps say in Activity, oldest first."""
    (video,) = timeline.links("https://app.example.com/")["shared_videos"]
    return [one["what"] for one in reversed(video["seen"])]


def test_an_answer_taken_off_is_not_kept_or_mailed_and_every_step_is(
    julian: User,
    queued: list[int],
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    shared = link(julian)
    look = {"page": "p1", "video_at": 12.4}
    # Its own address, as an address may answer 20 times a minute.
    own = "198.51.100.20"
    with django_capture_on_commit_callbacks(execute=True):
        answered(shared, {"answer": "product_wrong"} | look, own)
        answered(shared, {"answer": "yes"} | look, own)
        answered(shared, {"answer": "yes"} | look, own)  # Nothing new, so no step.
    (first, _) = queued
    with django_capture_on_commit_callbacks(execute=True):
        status, state = answered(shared, {"answer": None} | look, own)
        answered(shared, {"answer": None} | look, own)
    answer_mail.send(first)

    assert (status, state) == (200, says(None))
    assert not SharedAnswer.objects.exists()
    assert (len(queued), mail.outbox) == (2, [])
    assert steps(shared) == [
        "Picked: Not yet, the product looks wrong (0:12 into the video)",
        "Switched: Not yet, the product looks wrong → Yes, I'd post it (0:12 into the video)",
        "Unpicked: Yes, I'd post it (0:12 into the video)",
    ]
    assert {(row.page, row.viewer) for row in Row.objects.all()} == {("p1", VIEWER)}
    # Taken off, they read as not answered, and no step reads as the question seen.
    (video,) = timeline.links("https://app.example.com/")["shared_videos"]
    assert (video["saw_question"], video["answers"]) == (0, [])
    (person,) = video["people_steps"]
    assert [one["at"] for one in person["steps"]] == [None] * 4


def test_an_answer_taken_off_with_words_left_becomes_the_words(julian: User) -> None:
    shared = link(julian)
    shared_question.save(shared, VIEWER, WRONG)
    kept, new = shared_question.save(shared, VIEWER, OWN_WORDS, "Too loud.")

    assert (new, kept.answer, kept.text) == (True, OWN_WORDS, "Too loud.")
    shared_question.save(shared, VIEWER, WRONG, "Too loud.")
    assert steps(shared) == [
        "Picked: Not yet, the product looks wrong",
        "Unpicked: Not yet, the product looks wrong",
        "Sent words: “Too loud.”",
        "Picked: Not yet, the product looks wrong",
    ]


def reported(shared: SharedVideo, page: str, *rows: dict[str, object]) -> None:
    APIClient(REMOTE_ADDR="198.51.100.9").post(
        f"/api/shared/{shared.token}/seen/",
        {"page": page, "viewer": VIEWER, "rows": [{"kind": "box_step"} | row for row in rows]},
        format="json",
    )


def test_sent_words_taken_back_leave_the_answer_and_stay_on_the_staff_side(
    julian: User,
    queued: list[int],
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    shared = link(julian)
    kept, _ = shared_question.save(shared, VIEWER, WRONG, "Too big.")
    answer_mail.send(kept.pk)

    look = {"page": "p1", "video_at": 12.4, "box": "own_words"}
    with django_capture_on_commit_callbacks(execute=True):
        status, state = answered(
            shared, {"answer": "product_wrong", "text": ""} | look, "198.51.100.21"
        )
    # Neither a lost email's minute check nor a late worker has anything to tell.
    answer_mail.send_missed(now=timezone.now() + timedelta(minutes=5))

    assert (status, state) == (200, says("product_wrong", seen=True))
    assert (queued, len(mail.outbox)) == ([], 1)
    assert steps(shared) == [
        "Picked: Not yet, the product looks wrong",
        "Sent words: “Too big.”",
        "Took back their words: “Too big.” (0:12 into the video)",
    ]

    # The same words sent again are new words.
    again, new = shared_question.save(shared, VIEWER, WRONG, "Too big.")
    answer_mail.send(again.pk)
    assert (new, len(mail.outbox)) == (True, 2)
    assert "“Too big.”" in mail.outbox[1].body


def test_words_that_were_the_answer_are_taken_back_with_it(julian: User) -> None:
    shared = link(julian)
    kept, _ = shared_question.save(shared, VIEWER, OWN_WORDS, "Too loud.")
    answer_mail.send(kept.pk)

    shared_question.take_off(shared, VIEWER)

    assert not SharedAnswer.objects.exists()
    assert len(mail.outbox) == 1
    assert steps(shared) == ["Sent words: “Too loud.”", "Took back their words: “Too loud.”"]
    kept, new = shared_question.save(shared, VIEWER, OWN_WORDS, "Too loud.")
    answer_mail.send(kept.pk)
    assert (new, len(mail.outbox)) == (True, 2)


def test_words_erased_before_another_pick_read_as_taken_back(julian: User) -> None:
    shared = link(julian)
    shared_question.save(shared, VIEWER, OWN_WORDS, "Too loud.")
    reported(shared, "p1", {"step": "writing", "box": "own_words"})

    shared_question.save(shared, VIEWER, WRONG, None, box_steps.Look(page="p1"))

    # What they wrote on this page was the erasing, and that was sent.
    assert steps(shared) == [
        "Sent words: “Too loud.”",
        "Started writing",
        "Picked: Not yet, the product looks wrong",
        "Took back their words: “Too loud.”",
    ]


def test_the_pages_own_steps_are_kept_but_never_words_not_sent(julian: User) -> None:
    shared = link(julian)
    reported(
        shared,
        "p1",
        {"step": "opened", "video_at": 65, "ago_ms": 9000},
        {"step": "writing", "box": "own_words", "text": "secret", "ago_ms": 8000},
        {"step": "sent", "text": "secret", "ago_ms": 7000},  # Only a saved answer says this.
        {"step": "watch_again", "video_at": -3, "ago_ms": 6000},
        {"step": "writing", "box": "follow_up", "ago_ms": 5000},
    )
    shared_question.save(
        shared, VIEWER, OWN_WORDS, "Too loud.", box_steps.Look(page="p1", box="own_words")
    )
    reported(shared, "p2", {"step": "writing", "box": "own_words"})

    assert steps(shared) == [
        "Feedback box opened (1:05 into the video)",
        "Started writing",
        "Pressed Watch again",
        "Started writing, didn't send",
        "Sent words: “Too loud.”",
        "Started writing, didn't send",
    ]
    assert "secret" not in str(list(Row.objects.values_list("details", flat=True)))


def test_a_shops_timeline_says_the_steps_on_its_video(julian: User) -> None:
    shared = link(julian)
    shop = User.objects.create_user("shop@example.com", "shop@example.com")
    Session.objects.update(owner=shop)
    shared_question.save(shared, VIEWER, WRONG)

    assert "Person 1 under the shared ad 2 · Picked: Not yet, the product looks wrong" in [
        one["label"] for one in timeline.person_timeline(shop)["rows"]
    ]


def test_a_stopped_link_takes_no_answer(julian: User) -> None:
    shared = link(julian)
    SharedVideo.objects.update(stopped_at=timezone.now())

    assert answered(shared, {"answer": "yes"})[0] == 404


@pytest.mark.parametrize(
    "said",
    [
        {"answer": "maybe"},
        {},
        {"answer": "yes", "viewer": ""},
        {"answer": "yes", "text": 3},
        {"answer": "own_words"},
        {"answer": "own_words", "text": " \x00\n"},
    ],
)
def test_an_answer_that_is_not_one_is_refused(julian: User, said: dict[str, object]) -> None:
    assert answered(link(julian), said)[0] == 400


def test_a_different_answer_replaces_the_first_and_takes_text_again(julian: User) -> None:
    shared = link(julian)
    kept, new = shared_question.save(shared, VIEWER, WRONG, "\x00" + "x" * 2100)
    assert (new, kept.text) == (True, "x" * shared_question.TEXT_LIMIT)
    kept, new = shared_question.save(shared, VIEWER, WRONG, "x" * 2100)
    assert (new, kept.text) == (False, "x" * shared_question.TEXT_LIMIT)
    kept, new = shared_question.save(shared, VIEWER, WRONG, "Again")
    assert (new, kept.text) == (True, "Again")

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


def test_words_with_no_pick_are_kept_shown_back_and_mailed(julian: User) -> None:
    shared = link(julian)

    status, state = answered(shared, {"answer": "own_words", "text": " The music is too loud. "})

    assert (status, state) == (
        200,
        says("own_words", sent=True, seen=True, own_words="The music is too loud."),
    )
    assert opened(shared) == state
    answer_mail.send(SharedAnswer.objects.get().pk)
    assert mail.outbox[0].subject == "Cuban link bracelet answered: In their own words"
    assert "“The music is too loud.”" in mail.outbox[0].body


def test_new_words_replace_the_earlier_ones_and_are_mailed_again(julian: User) -> None:
    shared = link(julian)
    first, _ = shared_question.save(shared, VIEWER, OWN_WORDS, "Too loud.")
    answer_mail.send(first.pk)

    _, new = shared_question.save(shared, VIEWER, OWN_WORDS, " Too loud. ")
    answer_mail.send(first.pk)
    assert (new, len(mail.outbox)) == (False, 1)

    kept, new = shared_question.save(shared, VIEWER, OWN_WORDS, "Too dark.")
    answer_mail.send(kept.pk)
    assert (new, kept.pk, kept.text) == (True, first.pk, "Too dark.")
    assert kept.answered_at > first.answered_at
    assert len(mail.outbox) == 2
    assert "“Too dark.”" in mail.outbox[1].body


def test_a_tap_replaces_words_with_no_pick_and_clears_them(julian: User) -> None:
    shared = link(julian)
    shared_question.save(shared, VIEWER, OWN_WORDS, "Too loud.")

    kept, new = shared_question.save(shared, VIEWER, WRONG)

    assert (new, kept.answer, kept.text, kept.text_sent_at) == (True, WRONG, "", None)
    assert opened(shared) == says("product_wrong", seen=True)


def test_a_tap_with_words_keeps_and_mails_both(julian: User) -> None:
    shared = link(julian)
    shared_question.save(shared, VIEWER, OWN_WORDS, "Too loud.")

    kept, new = shared_question.save(shared, VIEWER, WRONG, "Too loud.")
    answer_mail.send(kept.pk)

    assert (new, kept.answer, kept.text) == (True, WRONG, "Too loud.")
    assert opened(shared) == says("product_wrong", sent=True, seen=True, own_words="Too loud.")
    (only,) = mail.outbox
    assert only.subject == "Cuban link bracelet answered: Not yet, the product looks wrong"
    assert "“Too loud.”" in only.body


def test_words_with_no_pick_lead_to_the_shops_own_link(julian: User) -> None:
    shared, thread = shops_video(julian)
    shared_question.save(shared, VIEWER, OWN_WORDS, "Too loud.")

    address, _ = leads_to(shared, AnonymousUser())

    own = ShopLink.objects.get(thread=thread)
    assert address == f"https://app.example.com/start/{own.token}"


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


def test_the_email_shows_the_video_and_carries_it(julian: User) -> None:
    shared = link(julian)
    ad = a_video(90, 160, sound=True)
    file_store.keep_as(shared.attachment.file, ad)
    kept, _ = shared_question.save(shared, VIEWER, WRONG)
    answer_mail.send(kept.pk)

    (sent,) = mail.outbox
    still, video = sent.message().iter_attachments()
    html = sent.message().get_body(("html",))
    assert html is not None
    assert still["Content-ID"] == "<still>"
    assert 'src="cid:still"' in html.get_content()
    assert PIL.Image.open(io.BytesIO(still.get_content())).size == (90, 160)
    assert (video.get_filename(), video.get_content_type()) == ("Ad 2.mp4", "video/mp4")
    assert video.get_content() == ad
    assert "The video is attached. Tap it to play." in sent.body


def test_a_video_too_big_to_attach_is_only_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    file_store.keep_as("ads/ad.mp4", a_video(90, 160, sound=True))
    monkeypatch.setattr(mailed_video, "MOST_BYTES", 10)

    shown = mailed_video.of(Attachment(file="ads/ad.mp4", ad=2))

    assert shown is not None
    assert (shown.data, shown.still[:2]) == (None, b"\xff\xd8")
    assert "too big to attach" in shown.line


@pytest.mark.parametrize("kept_file", [None, b"not a video"])
def test_a_video_that_cannot_be_read_is_left_out(kept_file: bytes | None) -> None:
    if kept_file is not None:
        file_store.keep_as("ads/ad.mp4", kept_file)

    assert mailed_video.of(Attachment(file="ads/ad.mp4", ad=2)) is None


def test_an_email_refused_with_its_video_goes_without(monkeypatch: pytest.MonkeyPatch) -> None:
    send, tried = mail.EmailMultiAlternatives.send, []

    def refuses_videos(message: Any, *args: Any, using: str | None = None, **kw: Any) -> int:
        tried.append(using)
        if using == "with_video":
            raise OSError("too slow")
        return send(message, *args, using=using, **kw)

    monkeypatch.setattr(mail.EmailMultiAlternatives, "send", refuses_videos)
    emails.send_to_staff(
        subject="s", lines=["l"], video=emails.EmailVideo("Ad 1.mp4", b"video", b"still")
    )

    (sent,) = mail.outbox
    assert tried == ["with_video", None]
    assert (sent.body, sent.attachments) == ("l\n", [])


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

    staff_looks.hide(Row.objects.earliest("at"), julian, True)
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
