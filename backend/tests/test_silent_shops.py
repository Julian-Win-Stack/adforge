"""The rows time puts on To send, the letter a shop answers with, and the email that says drafts
wait (ticket #2021). The mailbox and the model are fakes; nothing is sent to a shop."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail as outbox
from django.utils import timezone
from rest_framework.test import APIClient

from activity import timeline
from activity.models import Row, SharedAnswer, StaffViewer
from chat.models import Attachment, SharedVideo
from gateway.fake import FakeModel
from outreach import (
    chats,
    draft_writing,
    drafts,
    letters,
    silence,
    sorting,
    tasks,
    waiting_mail,
    writing,
)
from outreach.models import (
    Draft,
    Mailbox,
    OutreachMessage,
    OutreachThread,
    ShopLink,
    WritingRules,
)

from .test_to_send import (
    FakeMail,
    a_chat,
    a_thread,
    client,
    edited,
    julian,
    kept_and_written,
    mail,
    rows,
    status,
    the_draft,
    wrote,
)

__all__ = ["client", "julian", "mail"]  # Fixtures.

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)
ASKED = """Hi,

Which is closest?

A: It's good, I just haven't posted it yet
B: I watched it, but the ad wasn't good enough
C: The ad was fine, I just don't need more video ads

One letter is all I need. Thank you!
Julian"""


@pytest.fixture(autouse=True)
def looked_into(mail: FakeMail, julian: User, settings: Any) -> None:
    settings.ACTIVITY_ALERTS = True
    User.objects.filter(pk=julian.pk).update(email=julian.username)
    Mailbox.objects.update_or_create(
        kind="instantly", address="", defaults={"last_checked_at": timezone.now()}
    )


def silent(days: float = 3.1, **more: Any) -> tuple[OutreachThread, SharedVideo]:
    """A shop whose video Julian emailed so long ago, with nothing since."""
    thread = a_thread(**more)
    thread.messages.update(at=timezone.now() - (days + 1) * DAY)
    a_chat("Already sent", days_ago=1)
    [chat] = chats.of_thread(thread, chats.Shops())
    [video] = drafts.with_links([chat])
    wrote(thread, f"Here it is: {video['link']}", at=timezone.now() - days * DAY)
    return thread, SharedVideo.objects.get()


def said(thread: OutreachThread, text: str, pile: str = "not_sorted") -> OutreachMessage:
    return thread.messages.create(
        external_id=f"shop-{thread.messages.count()}",
        sender="shop",
        text=text,
        at=timezone.now(),
        pile=pile,
    )


def played(link: SharedVideo, viewer: str = "someone", **details: Any) -> None:
    Row.objects.create(
        kind=Row.Kind.SHARED_PLAY,
        at=timezone.now() - DAY,
        shared_video=link,
        viewer=viewer,
        details={"furthest": 22.0, "length": 22.0, "ended": True, **details},
    )


def another_video() -> SharedVideo:
    """A second ad with a shared link."""
    session = a_chat("Already sent", days_ago=1)
    video = Attachment.objects.get(message__session=session)
    return SharedVideo.objects.create(attachment=video)


def follow_up() -> Draft | None:
    drafts.keep()
    return the_draft("follow_up")


def owed() -> Draft | None:
    drafts.keep()
    return the_draft("video_owed")


# --- No answer for 3 days ---


def test_a_shop_silent_for_3_days_gets_one_follow_up(
    client: APIClient, mail: FakeMail, fake_model: FakeModel
) -> None:
    thread, link = silent(days=2.9)
    assert follow_up() is None
    thread.messages.filter(text__contains="/watch/").update(at=timezone.now() - 3.1 * DAY)
    played(link)

    asked: list[draft_writing.ShopEmailHandoff] = []
    draft = kept_and_written(fake_model, ASKED, asked=asked)
    assert (draft.kind, draft.text, draft.problem) == ("follow_up", ASKED, "")
    assert asked[0].links_needed == []
    assert silence.NOT_WATCHED not in asked[0].facts
    assert not ShopLink.objects.exists()  # An email with no link in it makes none.
    [row] = rows(client)
    day = silence.day(timezone.now() - DAY)
    assert row["known"] == {
        "words": f"Watched the video {day}, to the end.",
        "end": "No reply, no tap.",
    }

    address = f"/api/outreach/drafts/{draft.pk}/send/"
    assert client.post(address, {"text": ASKED}, format="json").status_code == 204
    assert mail.sent == [(thread, ASKED)]
    thread.messages.update(at=timezone.now() - 9 * DAY)
    assert follow_up() is None


def test_an_unwatched_video_offers_no_time_to_look(fake_model: FakeModel) -> None:
    silent()
    asked: list[draft_writing.ShopEmailHandoff] = []
    kept_and_written(fake_model, ASKED, asked=asked)
    assert silence.NOT_WATCHED in asked[0].facts


def test_a_follow_up_that_offers_no_time_to_a_shop_that_watched_is_held_back(
    fake_model: FakeModel,
) -> None:
    _, link = silent()
    played(link)
    late = ASKED.replace("It's good, I just haven't posted it yet", "Haven’t had time to look yet")
    draft = kept_and_written(fake_model, late, late)
    assert "watched the video" in draft.problem


def test_a_follow_up_the_model_gave_a_link_is_held_back(fake_model: FakeModel) -> None:
    silent()
    draft = kept_and_written(fake_model, f"{ASKED}\n[their link]", f"{ASKED}\n[their link]")
    assert "no link" in draft.problem


def test_a_shop_that_answered_is_not_silent() -> None:
    thread, link = silent()
    assert follow_up()
    bounce = said(thread, "Out of office", pile="machine")
    assert follow_up()
    bounce.delete()
    reply = said(thread, "Nice!", pile="other")
    assert follow_up() is None
    reply.delete()
    assert follow_up()
    StaffViewer.objects.create(viewer="staff")
    answer = SharedAnswer.objects.create(shared_video=link, viewer="staff", answer="yes")
    assert follow_up()
    SharedAnswer.objects.filter(pk=answer.pk).update(viewer="someone")
    assert follow_up() is None


def test_what_else_keeps_a_follow_up_away() -> None:
    thread, _ = silent()
    # Julian wrote again himself, quoting the video's email.
    again = wrote(thread, "Did you see it?\n\nOn Mon, Dec 14, 2026, J wrote:\n> /watch/abc")
    OutreachMessage.objects.filter(pk=again.pk).update(at=timezone.now() - 3.05 * DAY)
    assert follow_up() is None
    again.delete()
    # The mailbox can't be read, so nobody knows if the shop answered.
    Mailbox.objects.update(last_checked_at=timezone.now() - DAY)
    assert follow_up() is None
    Mailbox.objects.update(last_checked_at=timezone.now())
    # The shop answered in another thread with it, or said no there.
    other = a_thread("other", shop_email="Tom@oakridge.example")
    other.messages.update(at=timezone.now())
    assert follow_up() is None
    other.messages.update(at=timezone.now() - 30 * DAY)
    assert follow_up()
    OutreachThread.objects.filter(pk=other.pk).update(never_write=True)
    assert follow_up() is None


def test_a_skipped_follow_up_never_comes_back() -> None:
    silent()
    draft = follow_up()
    assert draft
    drafts.skip(draft.pk)
    assert follow_up() is None


def test_a_video_sent_before_there_were_shared_links_is_followed_up() -> None:
    thread = a_thread()
    thread.messages.update(at=timezone.now() - 20 * DAY)
    wrote(thread, "Here: https://drive.google.com/file/d/1", at=timezone.now() - 10 * DAY)
    assert follow_up()
    video = silence.unanswered_video(thread)
    assert video and silence.watched_words(video) == f"You sent the video {silence.day(video.at)}."


# --- How long the shop has waited ---


def waited(thread: OutreachThread, kind: str = "video_ready") -> float | None:
    """For how many days the shop has waited for this kind of email."""
    since = silence.waits_since(Draft(thread=thread, kind=kind))
    return round((timezone.now() - since) / DAY, 1) if since else None


def asks(thread: OutreachThread, days: float, pile: str = "yes") -> None:
    email = said(thread, "Hello", pile)
    OutreachMessage.objects.filter(pk=email.pk).update(at=timezone.now() - days * DAY)


def answers(thread: OutreachThread, days: float, text: str = "One moment") -> None:
    wrote(thread, text, at=timezone.now() - days * DAY)


def test_since_when_a_shop_waits() -> None:
    thread = a_thread()
    thread.messages.all().delete()
    answers(thread, 20, "I made a video ad of your board. Reply yes")
    assert waited(thread) is None
    asks(thread, 9)
    answers(thread, 8.9)  # The automatic reply, or a note: the shop still waits for its video.
    assert (waited(thread), waited(thread, "unclear_reply")) == (9, None)
    # A robot's email asks nothing, and a second question waits as long as the first.
    asks(thread, 8, "machine")
    asks(thread, 7, "other")
    asks(thread, 1, "other")
    assert (waited(thread), waited(thread, "unclear_reply")) == (9, 7)
    # The video went, from another thread with the shop; then it wanted another one.
    twin = a_thread("twin", shop_email="Tom@Oakridge.example")
    twin.messages.all().delete()
    answers(twin, 0.5, "Here: https://app.example/watch/abc")
    assert (waited(thread), waited(thread, "unclear_reply")) == (None, 7)
    asks(twin, 0.1)
    assert (waited(thread), waited(thread, "follow_up")) == (0.1, None)


def test_an_email_that_needs_no_answer_starts_no_wait() -> None:
    thread = a_thread()
    thread.messages.all().delete()
    answers(thread, 20, "How was it?\n\nA: Haven't had time\nB: Not good\nC: I posted it")
    asks(thread, 12, "other")
    letter = thread.messages.last()
    assert letter
    letter.text, letter.letter = "C", "C"
    letter.save()
    assert waited(thread, "unclear_reply") is None
    asks(thread, 10, "other")
    assert waited(thread, "unclear_reply") == 10
    draft = Draft.objects.create(thread=thread, kind="unclear_reply")
    drafts.skip(draft.pk)
    assert waited(thread, "unclear_reply") is None
    asks(thread, 0.1, "other")
    assert (waited(thread), waited(thread, "unclear_reply")) == (0.1, 0.1)


@pytest.mark.parametrize("how", ["its own ad", "a skipped answer", "a skipped video"])
def test_how_the_wait_for_a_video_ends_without_one(how: str) -> None:
    thread = a_thread()
    thread.messages.all().delete()
    asks(thread, 10)
    answers(thread, 9.9)
    if how == "its own ad":
        ShopLink.objects.create(thread=thread, started_at=timezone.now() - 9 * DAY)
    else:
        kind = "unclear_reply" if how == "a skipped answer" else "video_owed"
        drafts.skip(Draft.objects.create(thread=thread, kind=kind).pk)
    # Skipping one answer says nothing of the video.
    assert waited(thread) == (10 if how == "a skipped answer" else None)
    asks(thread, 1)
    assert waited(thread) == (10 if how == "a skipped answer" else 1)


@pytest.mark.parametrize(("days", "late"), [(2.9, False), (3.1, True)])
def test_an_answer_is_late_after_three_days(days: float, late: bool) -> None:
    thread = a_thread()
    thread.messages.all().delete()
    asks(thread, days)
    assert silence.is_late(Draft(thread=thread, kind="video_ready")) is late


def test_the_writer_reads_each_email_with_julians_own_date() -> None:
    thread = a_thread()
    thread.messages.update(at=datetime(2026, 12, 20, 2, tzinfo=UTC))
    assert {one.date for one in draft_writing._said(thread)} == {"Dec 19, 2026"}


def test_a_draft_is_written_again_once_it_is_late_and_only_then(fake_model: FakeModel) -> None:
    thread = a_thread(pile="other")
    asked: list[draft_writing.ShopEmailHandoff] = []
    draft = kept_and_written(fake_model, "Hi, [their link]", asked=asked)
    drafts.keep()
    assert not drafts.due().exists()

    thread.messages.filter(sender="julian").update(at=timezone.now() - 9 * DAY)
    thread.messages.filter(sender="shop").update(at=timezone.now() - 3.1 * DAY)
    draft = kept_and_written(fake_model, "Sorry, [their link]", asked=asked)
    drafts.keep()
    assert not drafts.due().exists()
    assert [silence.LATE in " ".join(one.facts) for one in asked] == [False, True]

    # Julian's own words stay, however long the shop waits.
    Draft.objects.filter(pk=draft.pk).update(written_late=False, edited_at=timezone.now())
    drafts.keep()
    assert not drafts.due().exists()


# --- A video owed ---


def test_a_shop_that_never_used_its_link_is_owed_its_video(client: APIClient, julian: User) -> None:
    thread = a_thread()
    yes = timezone.now() - 2.1 * DAY
    thread.messages.filter(sender="shop").update(at=yes)
    OutreachThread.objects.update(auto_replied_at=timezone.now() - 1.9 * DAY)
    link = ShopLink.objects.create(thread=thread, shop_name="Oakridge", email="t@o.example")
    assert owed() is None
    OutreachThread.objects.update(auto_replied_at=yes)
    draft = owed()
    assert draft
    [row] = rows(client)
    assert row["known"]["words"].endswith("days ago, got the automatic reply,")
    assert row["known"]["end"] == "hasn't used its link."
    assert row["page"] == {"url": "https://oakridge.example", "words": "Open its site"}
    ShopLink.objects.update(product_page="https://oakridge.example/board", opened_at=yes)
    [row] = rows(client)
    assert row["page"]["words"] == "Open its product page"
    assert row["known"]["end"] == "opened its link but made no ad."

    # There is no email to send, change or write.
    for button in ("send", "write-again"):
        answer = client.post(
            f"/api/outreach/drafts/{draft.pk}/{button}/", {"text": ""}, format="json"
        )
        assert answer.status_code == 409
    address = f"/api/outreach/drafts/{draft.pk}/"
    new = {"text": "Hi", "shown": "", "problem": ""}
    assert client.put(address, new, format="json").status_code == 409

    session = a_chat("Ready to send", owner=julian)
    drafts.keep()
    assert [one["kind"] for one in rows(client)] == ["video_ready"]
    status(session, "Fixing")
    assert owed()
    ShopLink.objects.filter(pk=link.pk).update(started_at=timezone.now())
    assert owed() is None


def test_an_old_yes_with_no_video_is_owed_one_until_skipped(
    client: APIClient, mail: FakeMail
) -> None:
    thread = a_thread()
    when = timezone.now() - 12 * DAY
    thread.messages.update(at=when)
    draft = owed()
    assert draft
    [row] = rows(client)
    assert row["known"] == {
        "words": f"Said yes {silence.day(when)}.",
        "end": "No video was sent.",
    }
    a_thread("again", shop_email=thread.shop_email).messages.update(at=when)
    drafts.keep()
    assert Draft.objects.count() == 1  # One shop, one video owed.
    drafts.skip(draft.pk)
    assert owed() is None
    assert mail.sent == []


def test_no_video_is_owed_after_one_was_sent_or_without_a_yes() -> None:
    silent()
    a_thread("maybe", shop_email="a@b.example", pile="other").messages.update(
        at=timezone.now() - 9 * DAY
    )
    assert owed() is None


# --- The letter ---


@pytest.mark.parametrize(
    ("text", "letter", "more"),
    [
        ("B", "B", ""),
        ("b.\n\nThanks,\nTom", "B", "Tom"),
        ("Option C\n\nSent from my iPhone", "C", ""),
        ("B: I watched it but the ad wasn’t good enough", "B", ""),
        ("A!\n\nOn Mon, Dec 21, 2026, Julian wrote:\n> A: It's good", "A", ""),
        ("B\nThe board looks too dark", "B", "The board looks too dark"),
        ("B, too dark", "B", "too dark"),
        ("D", None, ""),
        ("A video would be great", None, ""),
        ("I'd say B", None, ""),
        ("Hi Julian,\n\nB", "B", ""),
        ("Hello Julian, B", "B", ""),
        ("B thanks", "B", ""),
        ("B thank you!", "B", ""),
        ("It's B", "B", ""),
        ("C for me", "C", ""),
        ("C\nUnsubscribe", "C", "Unsubscribe"),
        ("B\nThanks,\nTom Miller\nOwner, Oakridge", "B", "Tom Miller\nOwner, Oakridge"),
        ("C: need more video ads", "C", "need more video ads"),
        ("C: The ad was fine", "C", ""),
        ("A - great, thanks", "A", "great, thanks"),
        ("A-line dresses are what we sell", None, ""),
        ("A and C", None, ""),
        ("A, C", None, ""),
        ("", None, ""),
    ],
)
def test_the_letter_is_read(text: str, letter: str | None, more: str) -> None:
    thread, _ = silent()
    wrote(thread, ASKED, at=timezone.now() - DAY)
    found = letters.read(said(thread, text))
    assert (found.letter, found.more) == (letter, more) if found else letter is None


def test_a_letter_is_kept_shown_and_emailed_with_no_draft(
    client: APIClient, fake_model: FakeModel
) -> None:
    thread, _ = silent(open_url="https://mail.example/t")
    ShopLink.objects.create(thread=thread, shop_name="Oakridge", email="t@o.example")
    wrote(thread, ASKED, at=timezone.now() - DAY)
    reply = said(thread, "b")
    sorting.sort(reply)  # No model is asked: the fake has no answer for one.

    reply.refresh_from_db()
    assert (reply.pile, reply.letter) == ("other", "B")
    drafts.keep()
    assert rows(client) == []
    [person] = timeline.not_started(timeline.recorded_from())
    assert person["shop"]["thread"]["letter"]["says"] == (
        "I watched it, but the ad wasn't good enough"
    )
    [email] = outbox.outbox
    assert email.subject == (
        "Oakridge Boards answered: I watched it, but the ad wasn't good enough"
    )
    assert "Open thread: https://mail.example/t" in email.body


def test_a_letter_with_more_words_is_sorted_too(fake_model: FakeModel) -> None:
    thread, _ = silent()
    wrote(thread, ASKED, at=timezone.now() - DAY)
    reply = said(thread, "B\nCan you make it brighter?")
    fake_model.answer_unscripted(sorting.PURPOSE, lambda request: {"pile": "other"})
    sorting.sort(reply)
    drafts.keep()
    assert the_draft("unclear_reply")
    assert "“Can you make it brighter?”" in outbox.outbox[0].body


def test_a_letter_from_before_the_mailbox_was_connected_is_not_emailed() -> None:
    thread, _ = silent()
    wrote(thread, ASKED, at=timezone.now() - 3.5 * DAY)
    reply = said(thread, "B")
    OutreachMessage.objects.filter(pk=reply.pk).update(at=timezone.now() - 3.2 * DAY)
    reply.refresh_from_db()
    assert letters.keep(reply)
    assert outbox.outbox == []


# --- Drafts are waiting ---


def test_one_email_for_a_batch_and_none_until_something_new(fake_model: FakeModel) -> None:
    silent()
    a_thread("yes", shop_name="Fern & Clay", shop_email="mia@fern.example").messages.update(
        at=timezone.now() - 9 * DAY
    )
    kept_and_written(fake_model, ASKED)
    waiting_mail.send_due()
    assert outbox.outbox == []  # More of the batch may still come.
    Draft.objects.update(made_at=timezone.now() - timedelta(minutes=3))
    for _ in range(2):
        waiting_mail.send_due()
    [email] = outbox.outbox
    assert email.subject == "2 rows wait on To send"
    assert "Oakridge Boards · no answer for 3 days" in email.body
    assert "Fern & Clay · video owed" in email.body
    assert "https://app.example/to-send" in email.body

    # A batch that keeps growing is told of after 10 minutes.
    Draft.objects.all().delete()
    thread = OutreachThread.objects.first()
    assert thread
    old = Draft.objects.create(thread=thread, kind="video_ready", text="Hi")
    Draft.objects.create(thread=thread, kind="unclear_reply", text="Hi")
    waiting_mail.send_due()
    assert len(outbox.outbox) == 1
    Draft.objects.filter(pk=old.pk).update(made_at=timezone.now() - timedelta(minutes=11))
    waiting_mail.send_due()
    assert outbox.outbox[1].subject == "2 drafts are ready to send"


def test_the_question_whose_ads_go_in_is_in_the_email_and_his_pick_is_no_news(
    client: APIClient, monkeypatch: pytest.MonkeyPatch, fake_model: FakeModel
) -> None:
    thread = a_thread()
    both = [a_chat("Ready to send", days_ago=1), a_chat("Ready to send")]
    monkeypatch.setattr(waiting_mail, "QUIET", timedelta(0))
    waiting_mail.send_due()
    [email] = outbox.outbox
    assert "Oakridge Boards · pick the ads" in email.body
    ids = [one.pk for one in both]
    drafts.pick(thread.pk, ids, ids)
    Draft.objects.update(write_due_since=None, text="Hi")
    waiting_mail.send_due()
    assert len(outbox.outbox) == 1


# --- The box's starting words ---


def test_box_3_starts_with_the_answers_julian_wrote() -> None:
    words = writing.writing_rules(WritingRules.Kind.FOLLOW_UP).text
    assert words == writing.FOLLOW_UP
    assert list(letters.answers(words)) == ["A", "B", "C", "D", "E"]


# --- What the review found ---


def sorted_as(fake_model: FakeModel, pile: str) -> None:
    fake_model.answer_unscripted(sorting.PURPOSE, lambda request: {"pile": pile})


def test_unsubscribe_under_a_letter_is_a_no(fake_model: FakeModel) -> None:
    thread, _ = silent()
    wrote(thread, ASKED, at=timezone.now() - DAY)
    sorted_as(fake_model, "no")
    sorting.sort(said(thread, "C\nUnsubscribe"))
    thread.refresh_from_db()
    assert thread.never_write
    assert "“Unsubscribe”" in outbox.outbox[0].body


def test_a_signature_under_a_letter_makes_no_draft(fake_model: FakeModel) -> None:
    thread, _ = silent()
    wrote(thread, ASKED, at=timezone.now() - DAY)
    sorted_as(fake_model, "other")
    sorting.sort(said(thread, "B\n\nThanks,\nTom Miller\nOwner, Oakridge Boards"))
    drafts.keep()
    assert the_draft("unclear_reply") is None


def test_a_letter_shows_on_activity_for_a_shop_never_sent_a_link() -> None:
    thread, _ = silent()
    wrote(thread, ASKED, at=timezone.now() - DAY)
    sorting.sort(said(thread, "B"))
    [person] = timeline.not_started(timeline.recorded_from())
    assert (person["link"], person["steps"], person["thread"]) == (None, [], thread.pk)
    assert person["shop"]["name"] == "Oakridge Boards"
    assert person["shop"]["thread"]["letter"]["letter"] == "B"
    assert not ShopLink.objects.exists()
    # Once its link went out, the link's row shows it, and only that one.
    link = ShopLink.objects.create(thread=thread, shop_name="Oakridge", email="t@o.example")
    assert len(timeline.not_started(timeline.recorded_from())) == 1
    ShopLink.objects.filter(pk=link.pk).update(sent_at=timezone.now())
    [person] = timeline.not_started(timeline.recorded_from())
    assert person["link"] == link.pk


def test_a_batch_written_slowly_is_one_email() -> None:
    made = []
    for number in range(6):
        thread = a_thread(f"t{number}", shop_email=f"a@s{number}.example", pile="other")
        made.append(
            Draft.objects.create(
                thread=thread, kind="unclear_reply", write_due_since=timezone.now()
            )
        )
    Draft.objects.update(made_at=timezone.now() - timedelta(minutes=20))
    for draft in made:
        assert outbox.outbox == []
        Draft.objects.filter(pk=draft.pk).update(write_due_since=None, text="Hi")
        waiting_mail.send_due()
    [email] = outbox.outbox
    assert email.subject == "6 drafts are ready to send"


def test_one_draft_that_never_gets_its_words_holds_the_email_an_hour() -> None:
    written = Draft.objects.create(thread=a_thread(), kind="unclear_reply", text="Hi")
    Draft.objects.create(
        thread=a_thread("stuck", shop_email="a@b.example"),
        kind="unclear_reply",
        write_due_since=timezone.now(),
    )
    Draft.objects.filter(pk=written.pk).update(made_at=timezone.now() - timedelta(minutes=50))
    waiting_mail.send_due()
    assert outbox.outbox == []
    Draft.objects.filter(pk=written.pk).update(made_at=timezone.now() - timedelta(minutes=61))
    waiting_mail.send_due()
    assert len(outbox.outbox) == 1


def test_an_edited_follow_up_outlives_a_robots_email_and_waits_for_its_sorting(
    client: APIClient, mail: FakeMail, fake_model: FakeModel
) -> None:
    thread, _ = silent()
    draft = kept_and_written(fake_model, ASKED)
    edited(draft, "My own words")
    robot = said(thread, "Ticket #12 was opened")
    kept = follow_up()
    assert kept and (kept.pk, kept.text) == (draft.pk, "My own words")
    address = f"/api/outreach/drafts/{draft.pk}/send/"
    assert client.post(address, {"text": "My own words"}, format="json").status_code == 409
    assert mail.sent == []
    OutreachMessage.objects.filter(pk=robot.pk).update(pile="machine")
    assert client.post(address, {"text": "My own words"}, format="json").status_code == 204


def test_no_follow_up_after_an_answer_under_an_earlier_video() -> None:
    thread, first = silent(days=8)
    second = another_video()
    wrote(thread, f"Another: https://app.example/watch/{second.token}", timezone.now() - 4 * DAY)
    assert follow_up()
    SharedAnswer.objects.create(shared_video=first, viewer="someone", answer="yes")
    assert follow_up() is None


def test_the_same_link_again_was_the_follow_up() -> None:
    thread, link = silent(days=8)
    wrote(thread, f"See it? https://app.example/watch/{link.token}", timezone.now() - 4 * DAY)
    assert follow_up() is None


def test_a_shop_that_watches_later_gets_new_words_unless_julian_wrote_them(
    fake_model: FakeModel,
) -> None:
    _, link = silent()
    late = ASKED.replace("It's good, I just haven't posted it yet", "Haven't had time to look yet")
    draft = kept_and_written(fake_model, late)
    edited(draft, late)
    played(link)
    drafts.keep()
    draft.refresh_from_db()
    assert draft.write_due_since is None
    Draft.objects.update(edited_at=None)
    drafts.keep()
    draft.refresh_from_db()
    assert draft.write_due_since is not None


@pytest.mark.parametrize(
    ("words", "fits"),
    [
        ("Haven't had time to look yet", False),
        ("Haven’t had a chance to look yet", False),
        ("I haven't watched it", False),
        ("I just haven't had time to post yet", True),
        ("It's good, I just haven't posted it yet", True),
    ],
)
def test_words_that_do_not_fit_a_shop_that_watched(words: str, fits: bool) -> None:
    thread, link = silent()
    played(link)
    video = silence.unanswered_video(thread)
    assert video
    assert (silence.wrong_with(words, video) == "") == fits


def test_a_follow_up_without_lettered_answers_is_held_back(fake_model: FakeModel) -> None:
    silent()
    assert "letter" in kept_and_written(fake_model, "Did you see it?", "Did you see it?").problem


def test_answers_with_a_dash_are_read() -> None:
    assert letters.answers("A - Good\nB - Bad") == {"A": "Good", "B": "Bad"}


def test_the_owed_row_stays_while_an_older_chat_is_held_back(
    client: APIClient, julian: User
) -> None:
    thread = a_thread()
    thread.messages.update(at=timezone.now() - 9 * DAY)
    a_chat("Ready to send", days_ago=2, owner=julian)
    newer = a_chat("Fixing", owner=julian)
    drafts.keep()
    assert [row["kind"] for row in rows(client)] == ["video_owed"]
    status(newer, "Ready to send")  # Both ready: he is asked whose ads go in.
    assert owed() is None


def test_a_draft_in_one_thread_ends_what_is_owed_in_another() -> None:
    a_thread().messages.update(at=timezone.now() - 9 * DAY)
    assert owed()
    other = a_thread("other", shop_email="Tom@oakridge.example")
    ready = Draft.objects.create(thread=other, kind="video_ready", text="Hi")
    Draft.objects.filter(kind="video_owed").delete()
    thread = OutreachThread.objects.exclude(pk=other.pk).get()
    Draft.objects.filter(pk=ready.pk).update(state="sent")
    assert not silence.is_owed(thread)


def test_an_owed_yes_is_the_one_before_the_automatic_reply() -> None:
    thread = a_thread()
    yes = timezone.now() - 5 * DAY
    thread.messages.update(at=yes)
    thread.auto_replied_at = yes
    said(thread, "Yes!", pile="yes")
    assert silence.owed_words(thread)[0].startswith("Said yes 5 days ago")


def test_a_video_on_its_way_comes_before_the_follow_up(julian: User) -> None:
    silent()
    assert follow_up()
    a_chat("Ready to send", owner=julian)
    drafts.keep()
    assert the_draft("video_ready")
    assert follow_up() is None


def test_how_far_the_shop_watched() -> None:
    thread, first = silent(days=8)
    second = another_video()
    both = " and ".join(f"https://app.example/watch/{one.token}" for one in (first, second))
    video = wrote(thread, both, at=timezone.now() - 4 * DAY)
    StaffViewer.objects.create(viewer="staff")
    played(first, viewer="staff")
    assert silence.watched(video).last_at is None  # Staff looked, not the shop.
    played(first, furthest=12.0, ended=False)
    words = silence.watched_words(video)
    assert words.startswith("Watched 1 of the 2 videos ")
    assert words.endswith(", up to 0:12 of 0:22.")


def test_with_alerts_off_nothing_is_emailed_now_or_later(settings: Any) -> None:
    settings.ACTIVITY_ALERTS = False
    Draft.objects.create(thread=a_thread(), kind="unclear_reply", text="Hi")
    Draft.objects.update(made_at=timezone.now() - timedelta(minutes=3))
    tasks.mail_waiting_drafts()
    settings.ACTIVITY_ALERTS = True
    tasks.mail_waiting_drafts()
    assert outbox.outbox == []
