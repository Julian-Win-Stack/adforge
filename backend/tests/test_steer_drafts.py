"""How Julian steers the drafts on To send (spec #2052): his number of hours for late, a saved
rule that reaches the waiting drafts, a note for one shop, and an email he asks for. The mailbox
and the model are fakes."""

import importlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.apps import apps
from django.contrib.auth.models import User
from django.utils import timezone
from rest_framework.test import APIClient

from gateway.fake import FakeModel
from outreach import draft_writing, drafts, silence, writing
from outreach.draft_writing import wrong_with
from outreach.models import (
    Draft,
    Mailbox,
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    ShopLink,
    ShopNote,
    WritingRules,
)

from .conftest import shop_owner
from .test_silent_shops import silent
from .test_to_send import (
    ANSWER,
    VIDEO_EMAIL,
    FakeMail,
    a_chat,
    a_thread,
    client,
    edited,
    julian,
    kept_and_written,
    mail,
    rows,
    the_draft,
    the_shop_writes,
    wrote,
)

__all__ = ["client", "julian", "mail"]  # Fixtures.

pytestmark = pytest.mark.django_db

HOUR = timedelta(hours=1)
WRITING = "/api/outreach/writing/"

Asked = list[draft_writing.ShopEmailHandoff]


def waiting(hours: float, id: str = "waits", **more: Any) -> OutreachThread:
    """A shop whose unclear email Julian hasn't answered for so long."""
    more = {"shop_email": f"{id}@shop.example", "said": "How much?", **more}
    thread = a_thread(id, **{"pile": "other", **more})
    waits(thread, hours)
    return thread


def waits(thread: OutreachThread, hours: float) -> None:
    of_shop = OutreachMessage.objects.filter(thread=thread)
    of_shop.filter(sender="shop").update(at=timezone.now() - hours * HOUR)
    of_shop.filter(sender="julian").update(at=timezone.now() - (hours + 24) * HOUR)


def late_after(client: APIClient, hours: Any) -> Any:
    return client.put(WRITING, {"late_after_hours": hours}, format="json")


# --- Late is Julian's number (ticket #2053) ---


def test_the_number_starts_at_24_and_is_saved_on_the_page(client: APIClient) -> None:
    assert client.get(WRITING).json()["late_after_hours"] == 24
    assert late_after(client, 48).json()["late_after_hours"] == 48
    for wrong in (0, 721, 1.5, "24", "", None, True):
        refused = late_after(client, wrong)
        assert (refused.status_code, "1 to 720" in refused.json()["detail"]) == (400, True)
    assert client.get(WRITING).json()["late_after_hours"] == 48


def test_a_wrong_number_saves_no_box_either(client: APIClient) -> None:
    both = {"boxes": {"unclear_reply": "New"}, "late_after_hours": 0}
    assert client.put(WRITING, both, format="json").status_code == 400
    assert client.get(WRITING).json()["boxes"]["unclear_reply"] != "New"


@pytest.mark.parametrize(
    ("number", "waited", "late"), [(24, 23, False), (24, 25, True), (48, 25, False)]
)
def test_a_shop_that_waited_more_than_his_hours_waited_too_long(
    number: int, waited: float, late: bool
) -> None:
    OutreachSettings.objects.update_or_create(pk=1, defaults={"late_after_hours": number})
    assert silence.is_late(Draft(thread=waiting(waited), kind="unclear_reply")) is late


def test_the_writer_is_told_the_hours_and_the_clock(fake_model: FakeModel) -> None:
    thread = waiting(31.2)
    asked: Asked = []
    kept_and_written(fake_model, ANSWER, asked=asked)
    [given] = asked
    since = silence.moment(thread.messages.get(sender="shop").at)
    [wait] = [fact for fact in given.facts if since in fact]
    assert "31 hours" in wait and silence.LATE in wait
    assert silence.moment(timezone.now())[:6] in given.facts[0]
    assert given.thread[-1].date.endswith(since.partition(", ")[2])


def test_each_email_has_its_day_and_time_in_julians_own_time_zone() -> None:
    thread = a_thread()
    thread.messages.update(at=datetime(2026, 12, 20, 2, 5, tzinfo=UTC))
    assert {one.date for one in draft_writing.whole_thread(thread)[0]} == {"Dec 19, 2026, 6:05 PM"}


@pytest.mark.parametrize(
    ("hours", "words"),
    [
        (0.5, "less than an hour"),
        (1.5, "1 hour"),
        (47.9, "47 hours"),
        (48.1, "2 days"),
        (75.5, "3 days 3 hours"),
    ],
)
def test_a_wait_in_words(hours: float, words: str) -> None:
    assert silence.waited_words(timezone.now() - hours * HOUR) == words


def test_an_unedited_draft_is_written_again_when_it_crosses_the_line(
    client: APIClient, fake_model: FakeModel
) -> None:
    thread = waiting(23)
    asked: Asked = []
    draft = kept_and_written(fake_model, ANSWER, asked=asked)
    drafts.keep()
    assert not drafts.due().exists()
    waits(thread, 24.5)
    kept_and_written(fake_model, ANSWER, asked=asked)
    assert [silence.LATE in " ".join(one.facts) for one in asked] == [False, True]
    # A higher number makes it not late again, at the next look.
    late_after(client, 48)
    drafts.keep()
    assert drafts.due().get() == draft


def test_an_edited_draft_that_crossed_the_line_says_so_and_still_goes(
    client: APIClient, fake_model: FakeModel, mail: FakeMail
) -> None:
    thread = waiting(23)
    draft = kept_and_written(fake_model, ANSWER)
    edited(draft, "Mine")
    [row] = rows(client)
    assert (row["waited"], row["old_words"]) == ("23 hours", [])

    waits(thread, 31)
    drafts.keep()
    assert not drafts.due().exists()
    [row] = rows(client)
    line = "This shop has now waited more than 24 hours. Your words are from before that."
    assert (row["waited"], row["old_words"], row["text"]) == ("31 hours", [line], "Mine")
    address = f"/api/outreach/drafts/{draft.pk}/"
    assert client.post(f"{address}send/", {"text": "Mine"}, format="json").status_code == 204
    assert [text for _, text in mail.sent] == ["Mine"]


def test_words_he_typed_when_it_was_late_already_have_no_line(
    client: APIClient, fake_model: FakeModel
) -> None:
    waiting(31)
    edited(kept_and_written(fake_model, ANSWER), "Sorry for the wait")
    assert rows(client)[0]["old_words"] == []


def test_a_follow_up_waits_for_nothing(client: APIClient) -> None:
    Draft.objects.create(thread=waiting(100), kind="follow_up", text="Hi")
    assert the_draft("follow_up")
    assert rows(client)[0]["waited"] is None


# --- A saved rule reaches the waiting drafts (ticket #2054) ---


def saves(client: APIClient, **boxes: str) -> dict[str, Any]:
    answer = client.put(WRITING, {"boxes": boxes}, format="json")
    assert answer.status_code == 200
    found: dict[str, Any] = answer.json()
    return found


def a_written(id: str, kind: str = "unclear_reply", **more: Any) -> Draft:
    """A draft of a shop of its own, written an hour ago."""
    thread = a_thread(id, shop_email=f"{id}@shop.example")
    facts = {"text": "Old words", "written_at": timezone.now() - HOUR, **more}
    return Draft.objects.create(thread=thread, kind=kind, **facts)


def test_save_writes_the_changed_kinds_waiting_drafts_again(client: APIClient) -> None:
    waits, due = a_written("one"), a_written("due", write_due_since=timezone.now() - HOUR)
    his = a_written("his", edited_at=timezone.now() - HOUR)
    a_written("other", "video_ready")
    a_written("sending", send_began_at=timezone.now())
    a_written("maybe gone", send_began_at=timezone.now(), send_problem="Look first.")
    a_written("sent", state="sent")
    before = due.write_due_since
    assert before

    said = saves(client, unclear_reply="New rules")

    assert (said["written_again"], said["left_edited"]) == (2, 1)
    assert set(drafts.due()) == {waits, due}
    due.refresh_from_db()
    assert due.write_due_since and due.write_due_since > before  # One being written is dropped.
    his.refresh_from_db()
    assert (his.text, his.edited_at is not None) == ("Old words", True)


def test_the_same_words_saved_again_change_nothing(client: APIClient) -> None:
    a_written("one")
    changed = WritingRules.objects.get(kind="unclear_reply").changed_at
    said = saves(client, unclear_reply=f"{writing.UNCLEAR_REPLY}\r\n")
    assert (said["written_again"], said["left_edited"]) == (0, 0)
    assert not drafts.due().exists()
    assert WritingRules.objects.get(kind="unclear_reply").changed_at == changed


def test_an_edited_draft_says_it_is_from_before_the_rules_changed(
    client: APIClient, fake_model: FakeModel
) -> None:
    waiting(1)
    draft = kept_and_written(fake_model, ANSWER)
    edited(draft, "Mine")
    assert rows(client)[0]["old_words"] == []
    saves(client, video_ready="New rules")
    assert rows(client)[0]["old_words"] == []
    saves(client, unclear_reply="New rules")
    assert rows(client)[0]["old_words"] == ["Written before you changed your rules."]
    client.post(f"/api/outreach/drafts/{draft.pk}/write-again/")
    kept_and_written(fake_model, ANSWER)
    assert rows(client)[0]["old_words"] == []


def test_a_draft_skipped_before_the_rules_changed_is_written_again_after_an_undo(
    client: APIClient,
) -> None:
    thread = waiting(1)
    old = a_written("one", last_message=drafts.newest_message(thread))
    drafts.skip(old.pk)
    drafts.unskip(old.pk)
    Draft.objects.update(write_due_since=None)
    drafts.skip(old.pk)
    saves(client, unclear_reply="New rules")
    assert not drafts.due().exists()
    drafts.unskip(old.pk)
    assert drafts.due().get() == old


def test_write_again_is_refused_while_the_draft_is_sent(client: APIClient) -> None:
    draft = a_written("one", send_began_at=timezone.now())
    refused = client.post(f"/api/outreach/drafts/{draft.pk}/write-again/")
    assert (refused.status_code, drafts.due().exists()) == (409, False)


def test_the_examples_are_his_sent_emails_of_the_same_kind_since_the_rules_changed(
    client: APIClient, fake_model: FakeModel
) -> None:
    now = timezone.now()
    WritingRules.objects.update(changed_at=now - 20 * HOUR)

    def sent(id: str, hours: float, text: str, kind: str = "unclear_reply") -> None:
        a_written(id, kind, state="sent", sent_at=now - hours * HOUR, text=text)

    sent("before", 21, "From before the change")
    sent("video", 1, "Another kind", "video_ready")
    for number in range(1, 12):
        sent(f"n{number}", number + 1, f"Number {number}")
    links = "Here:\nhttps://app.example/watch/a_1\nhttps://app.example/watch/b-2\n"
    sent("links", 1, f"{links}And https://app.example/start/tok. Bye")
    waiting(1)
    asked: Asked = []
    kept_and_written(fake_model, ANSWER, asked=asked)
    [given] = asked
    assert given.emails_he_sent == [
        "Here:\n[video link]\nAnd [their link]. Bye",
        *(f"Number {number}" for number in range(1, 10)),
    ]

    saves(client, unclear_reply="New rules")
    kept_and_written(fake_model, ANSWER, asked=asked)
    assert (asked[-1].emails_he_sent, asked[-1].rules) == ([], "New rules")


# --- A note for one shop (ticket #2055) ---


def notes_at(draft: Draft) -> str:
    return f"/api/outreach/drafts/{draft.pk}/notes/"


def tells(client: APIClient, draft: Draft, text: str) -> int:
    """Julian types a note on the draft's row. Answers the status."""
    return client.post(notes_at(draft), {"text": text}, format="json").status_code


def noted(client: APIClient) -> list[tuple[str, bool]]:
    return [(one["text"], one["older"]) for one in rows(client)[0]["notes"]]


def test_a_note_shows_on_the_row_and_has_the_draft_written_again(
    client: APIClient, fake_model: FakeModel, julian: User
) -> None:
    waiting(1)
    draft = kept_and_written(fake_model, ANSWER)
    edited(draft, "Mine")
    assert tells(client, draft, " Offer a second ad \n") == 204
    assert tells(client, draft, "Shorter") == 204
    assert drafts.due().get() == draft
    assert noted(client) == [("Offer a second ad", False), ("Shorter", False)]
    first = ShopNote.objects.earliest("at")
    assert (first.thread, first.by) == (draft.thread, julian)

    kept_and_written(fake_model, ANSWER)
    for _ in range(2):  # The second press finds it gone.
        gone = client.delete(f"{notes_at(draft)}{first.pk}/")
        assert gone.status_code in (204, 409)
    assert (noted(client), drafts.due().get()) == ([("Shorter", False)], draft)


@pytest.mark.parametrize("problem", ["", "Instantly didn't say."])
def test_a_note_is_refused_while_a_send_holds_the_draft(client: APIClient, problem: str) -> None:
    draft = a_written("one", send_began_at=timezone.now(), send_problem=problem)
    note = ShopNote.objects.create(thread=draft.thread, text="Kept")
    assert tells(client, draft, "Shorter") == 409
    assert client.delete(f"{notes_at(draft)}{note.pk}/").status_code == 409
    assert (ShopNote.objects.get(), drafts.due().exists()) == (note, False)


def test_a_row_that_is_no_email_takes_no_note_nor_does_any_an_empty_one(client: APIClient) -> None:
    assert tells(client, a_written("owed", "video_owed", text=""), "Hi") == 409
    assert tells(client, a_written("one"), " \n") == 409
    assert not ShopNote.objects.exists()


def test_the_note_of_another_shop_is_not_removed(client: APIClient) -> None:
    theirs = ShopNote.objects.create(thread=a_written("other").thread, text="Theirs")
    draft = a_written("one")
    assert client.delete(f"{notes_at(draft)}{theirs.pk}/").status_code == 409
    assert ShopNote.objects.exists()


def test_the_writer_gets_every_note_of_the_shop_and_which_are_for_this_email(
    client: APIClient, fake_model: FakeModel
) -> None:
    thread = waiting(2)
    twin = a_thread("twin", shop_email=thread.shop_email.upper(), pile="yes")
    waits(twin, 60)
    now = timezone.now()
    # Julian last wrote to the shop here 26 hours ago, and 84 hours ago in the other thread.
    for text, hours, where in (("Old", 50, thread), ("Theirs", 40, twin), ("New", 1, twin)):
        ShopNote.objects.create(thread=where, text=text, at=now - hours * HOUR)
    asked: Asked = []
    kept_and_written(fake_model, ANSWER, asked=asked)
    [given] = asked
    assert [one.text for one in given.older_notes] == ["Old", "Theirs"]
    assert [(one.text, one.date) for one in given.notes] == [
        ("New", silence.moment(now - HOUR, year=True))
    ]
    assert noted(client) == [("Old", True), ("Theirs", True), ("New", False)]


def test_the_draft_as_it_stands_is_given_only_after_a_new_note(
    client: APIClient, fake_model: FakeModel
) -> None:
    waiting(1)
    asked: Asked = []
    draft = kept_and_written(fake_model, ANSWER, asked=asked)
    edited(draft, f"{draft.text}\nPS mine")
    tells(client, draft, "Say hi to Mia")
    kept_and_written(fake_model, ANSWER, asked=asked)
    client.post(f"/api/outreach/drafts/{draft.pk}/write-again/")
    kept_and_written(fake_model, ANSWER, asked=asked)
    client.delete(f"{notes_at(draft)}{ShopNote.objects.get().pk}/")
    kept_and_written(fake_model, ANSWER, asked=asked)
    assert [one.draft_now for one in asked] == ["", f"{ANSWER}\nPS mine", "", ""]
    assert [len(one.notes) for one in asked] == [0, 1, 1, 0]


def test_a_video_emails_links_are_marks_again_for_a_note(
    client: APIClient, fake_model: FakeModel
) -> None:
    a_thread()
    a_chat("Ready to send", ads=2)
    asked: Asked = []
    draft = kept_and_written(fake_model, VIDEO_EMAIL, asked=asked)
    tells(client, draft, "Shorter")
    kept_and_written(fake_model, VIDEO_EMAIL, asked=asked)
    assert [one.draft_now for one in asked] == ["", VIDEO_EMAIL.replace(": [v", ":\n[v")]


def test_a_note_whose_writing_fails_keeps_julians_words(
    client: APIClient, fake_model: FakeModel
) -> None:
    waiting(1)
    draft = kept_and_written(fake_model, ANSWER)
    edited(draft, "Mine")
    tells(client, draft, "Shorter")
    fake_model.respond(draft_writing.PURPOSE, RuntimeError("down"))
    draft_writing.write(draft.pk)
    [row] = rows(client)
    assert (row["text"], row["edited"], row["problem"], row["writing"]) == (
        "Mine",
        True,
        draft_writing.FAILED,
        False,
    )


def test_an_answer_to_a_note_that_cant_be_sent_keeps_julians_words(
    client: APIClient, fake_model: FakeModel
) -> None:
    waiting(1)
    draft = kept_and_written(fake_model, ANSWER)
    edited(draft, "Mine")
    tells(client, draft, "Shorter")
    bad = "See https://elsewhere.example"
    kept_and_written(fake_model, bad, bad)
    [row] = rows(client)
    assert (row["text"], row["edited"]) == ("Mine", True)
    assert "elsewhere.example" in row["problem"]


def test_his_words_are_still_his_after_a_note(client: APIClient, fake_model: FakeModel) -> None:
    thread = waiting(1)
    draft = kept_and_written(fake_model, ANSWER)
    his = "Mine, see https://his.example/a"
    edited(draft, his)
    # A second note may keep the address he typed himself.
    for note in ("Shorter", "Warmer"):
        tells(client, draft, note)
        assert rows(client)[0]["edited"]  # Also while it is being written.
        assert kept_and_written(fake_model, his).problem == ""

    said = saves(client, unclear_reply="New rules")
    assert (said["written_again"], said["left_edited"]) == (0, 1)
    waits(thread, 30)
    drafts.keep()
    assert not drafts.due().exists()
    [row] = rows(client)
    assert (row["text"], row["edited"], len(row["old_words"])) == (his, True, 2)


def test_rules_saved_while_a_note_waits_have_the_draft_written_afresh(
    client: APIClient, fake_model: FakeModel
) -> None:
    waiting(1)
    draft = kept_and_written(fake_model, ANSWER)
    tells(client, draft, "Shorter")
    tells(client, draft, "Warmer")  # The first is not written yet: still from the text.
    draft.refresh_from_db()
    assert draft.changes_text
    saves(client, unclear_reply="New rules")
    asked: Asked = []
    kept_and_written(fake_model, ANSWER, asked=asked)
    assert [(one.draft_now, one.rules, len(one.notes)) for one in asked] == [("", "New rules", 2)]


def test_an_address_from_an_older_note_may_stand_and_what_is_left_out_is_said(
    monkeypatch: pytest.MonkeyPatch, fake_model: FakeModel
) -> None:
    monkeypatch.setattr(draft_writing, "_THREAD_CHARACTERS", 50)
    thread = waiting(1, said="x" * 100)
    the_shop_writes(thread, "Hello?", pile="other")
    writing.save_box(WritingRules.Kind.UNCLEAR_REPLY, "Short.")
    at = timezone.now() - 50 * HOUR
    ShopNote.objects.create(thread=thread, text="Its page is https://fern.example/a", at=at)
    asked: Asked = []
    draft = kept_and_written(fake_model, "See https://fern.example/a", asked=asked)
    assert draft.problem == ""
    assert any(fact.startswith("1 emails after the first") for fact in asked[0].facts)


def test_the_writer_reads_the_whole_thread_of_both_of_a_shops_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    thread = waiting(1, said="x" * 5000)
    twin = a_thread("twin", shop_email=thread.shop_email.upper(), said="Earlier")
    waits(twin, 100)
    for number in range(25):
        thread.messages.create(
            external_id=f"m{number}",
            sender="shop",
            text=f"Email {number}\n\nOn Dec 20, 2026, Julian wrote:\n> Hello",
            at=timezone.now() - (20 - number / 100) * HOUR,
            pile="machine" if number == 0 else "other",
        )
    said, left_out = draft_writing.whole_thread(thread)
    assert left_out == 0
    assert [one.text for one in said[:4]] == [
        "I made a video ad of your board. Reply yes",
        "Earlier",
        "I made a video ad of your board. Reply yes",
        "Email 1",
    ]
    assert (len(said), len(said[-1].text)) == (28, 5000)

    # Over the limit the oldest go, but the first stays.
    monkeypatch.setattr(draft_writing, "_THREAD_CHARACTERS", 5100)
    said, left_out = draft_writing.whole_thread(thread)
    assert (said[0].who, said[-1].text, left_out) == ("Julian", "x" * 5000, 28 - len(said))
    assert said[1].text.startswith("Email 1") or len(said) == 2
    assert sum(len(one.text) for one in said) <= 5100


@pytest.mark.parametrize(
    ("text", "fine"),
    [
        ("See https://fern.example/a-1.", True),
        ("See (https://fern.example/a-1), or mia@fern.example!", True),
        ("See https://fern.example/a-1/more", False),
        ("See https://fern.example", False),
        ("See fern.example/a-1", False),
        ("See eve@fern.example", False),
    ],
)
def test_an_address_julian_typed_in_a_note_may_stand_in_the_draft(text: str, fine: bool) -> None:
    given = draft_writing.addresses(["Send https://fern.example/a-1, and ask mia@fern.example."])
    assert (wrong_with(text, [], given=given) == "") is fine


def noted_draft(
    client: APIClient, fake_model: FakeModel, kind: str, says: str, *, rules: str = "Short."
) -> Draft:
    """A draft of this kind, written after Julian's note. The model tries the same twice."""
    writing.save_box(WritingRules.Kind(kind), rules)
    if kind == "video_ready":
        a_thread()
        a_chat("Ready to send")
    elif kind == "follow_up":
        silent()
        Mailbox.objects.update(last_checked_at=timezone.now())
    else:
        waiting(1)
    fake_model.answer_unscripted(draft_writing.PURPOSE, lambda request: {"email": says})
    drafts.keep()
    draft = drafts.due().get()
    tells(client, draft, "As I say. https://fern.example/a")
    draft_writing.write(draft.pk)
    draft.refresh_from_db()
    return draft


@pytest.mark.parametrize(
    ("kind", "says", "rules", "held"),
    [
        ("unclear_reply", "Hi, see https://fern.example/a", "End with [their link]", ""),
        ("follow_up", "Hi, how was it?", writing.FOLLOW_UP, ""),
        ("video_ready", "Hi, here you go", "Short.", "no video link"),
        ("unclear_reply", "Hi, [video link]", "Short.", "speaks of a video"),
        ("unclear_reply", "Hi, https://elsewhere.example", "Short.", "elsewhere.example"),
    ],
)
def test_what_a_note_for_this_email_relaxes_and_what_it_doesnt(
    client: APIClient, fake_model: FakeModel, kind: str, says: str, rules: str, held: str
) -> None:
    problem = noted_draft(client, fake_model, kind, says, rules=rules).problem
    assert held in problem if held else problem == ""
    assert not ShopLink.objects.exists()  # Made only when the draft uses it.


def test_with_a_note_a_follow_up_may_have_the_shops_link(
    client: APIClient, fake_model: FakeModel
) -> None:
    draft = noted_draft(client, fake_model, "follow_up", "Try it: [their link]")
    link = ShopLink.objects.get()
    assert (draft.problem, draft.text) == ("", f"Try it: https://app.example/start/{link.token}")


def test_a_note_for_an_earlier_email_relaxes_nothing(fake_model: FakeModel) -> None:
    thread = waiting(1)
    ShopNote.objects.create(thread=thread, text="No link", at=timezone.now() - 30 * HOUR)
    assert "no shop's own link" in kept_and_written(fake_model, "Hi", "Hi").problem


def test_a_switched_off_link_holds_back_only_a_draft_that_uses_it(
    client: APIClient, fake_model: FakeModel
) -> None:
    draft = noted_draft(client, fake_model, "unclear_reply", "Hi, no link")
    ShopLink.objects.create(
        thread=draft.thread, email="a@b.example", switched_off_at=timezone.now()
    )
    assert draft.problem == ""
    drafts.write_again(draft.pk)
    assert kept_and_written(fake_model, "[their link]", "Hi").problem == ""
    drafts.write_again(draft.pk)
    held = kept_and_written(fake_model, "[their link]", "[their link]")
    assert held.problem == draft_writing.LINK_OFF


# --- An email Julian asks for (ticket #2056) ---


def asks_for(client: APIClient, thread: OutreachThread, text: str = "Offer a new ad") -> Any:
    return client.post(f"/api/outreach/threads/{thread.pk}/ask/", {"text": text}, format="json")


def quiet(id: str = "quiet") -> OutreachThread:
    """A shop that got an email from Julian after its last one, so no draft waits for it."""
    thread = waiting(30, id)
    wrote(thread, "How was it?", at=timezone.now() - HOUR)
    listed(thread)
    return thread


def listed(thread: OutreachThread) -> None:
    """The shop was sent its own link, so the Shops page has it."""
    ShopLink.objects.create(thread=thread, shop_name=thread.shop_name, email=thread.shop_email)


def panel(client: APIClient, thread: OutreachThread) -> Any:
    """What the Shops page's panel says of writing to this shop."""
    key = f"shop:{thread.shop_email.lower()}"
    return client.get(f"/api/activity/shops/one/?key={key}").json()["ask"]


def asked_draft(client: APIClient, thread: OutreachThread) -> Draft:
    assert asks_for(client, thread).status_code == 204
    draft = the_draft("asked_for")
    assert draft
    return draft


def test_an_email_he_asks_for_is_written_from_his_words_and_waits(
    client: APIClient, fake_model: FakeModel, julian: User, mail: FakeMail
) -> None:
    thread = quiet()
    assert panel(client, thread) == {"state": "ask", "thread": thread.pk}
    draft = asked_draft(client, thread)
    assert panel(client, thread)["state"] == "waiting"
    asked: Asked = []
    kept_and_written(fake_model, "Hi, want a new ad?", asked=asked)
    [given] = asked
    assert [one.text for one in given.notes] == ["Offer a new ad"]
    assert given.rules == writing.ASKED_FOR
    assert (given.links_needed, given.links_allowed) == ([], ["[their link]"])
    assert [one.text for one in given.thread][-2:] == ["How much?", "How was it?"]
    [row] = rows(client)
    assert (row["kind"], row["text"], row["problem"]) == ("asked_for", "Hi, want a new ad?", "")

    drafts.send(draft.pk, row["text"], julian)
    assert mail.sent == [(thread, "Hi, want a new ad?")]
    assert panel(client, thread)["state"] == "ask"


@pytest.mark.parametrize(
    ("says", "held"), [("Hi, [their link]", ""), ("Hi, [video link]", "speaks of a video")]
)
def test_an_asked_for_email_may_have_the_shops_link_but_no_video(
    client: APIClient, fake_model: FakeModel, says: str, held: str
) -> None:
    asks_for(client, quiet())
    problem = kept_and_written(fake_model, says, says).problem
    assert held in problem if held else problem == ""


def test_no_email_is_asked_for_after_a_no_or_beside_one_that_waits(client: APIClient) -> None:
    thread = waiting(1)
    listed(thread)
    drafts.keep()
    assert panel(client, thread) == {"state": "waiting", "thread": thread.pk}
    refused = asks_for(client, thread)
    assert (refused.status_code, refused.json()["detail"]) == (409, drafts.EMAIL_WAITS)

    no = quiet("no")
    twin = a_thread("twin", shop_email=no.shop_email.upper(), never_write=True, pile="no")
    assert panel(client, no)["state"] == "said_no"
    for one in (no, twin):
        refused = asks_for(client, one)
        assert (refused.status_code, refused.json()["detail"]) == (409, drafts.SAID_NO)
    assert asks_for(client, quiet("empty"), " ").status_code == 409
    assert the_draft("asked_for") is None and not ShopNote.objects.exists()


def test_a_video_owed_keeps_no_email_from_being_asked_for(client: APIClient) -> None:
    thread = quiet()
    Draft.objects.create(thread=thread, kind="video_owed")
    assert panel(client, thread)["state"] == "ask"


def test_a_shop_with_no_email_thread_can_not_be_written_to(client: APIClient) -> None:
    shop = shop_owner()
    found = client.get(f"/api/activity/shops/one/?key=account:{shop.pk}").json()
    assert found["ask"] is None
    assert client.post("/api/outreach/threads/999/ask/", {"text": "Hi"}).status_code == 404


def test_an_asked_for_email_is_written_again_when_the_shop_writes_unless_he_edited_it(
    client: APIClient, fake_model: FakeModel
) -> None:
    thread = quiet()
    draft = asked_draft(client, thread)
    kept_and_written(fake_model, "Hi")
    drafts.keep()
    assert not drafts.due().exists()
    the_shop_writes(thread, pile="other")
    asked: Asked = []
    kept_and_written(fake_model, "Hi again", asked=asked)
    # It answers the shop too, so no second draft does.
    assert [one["kind"] for one in rows(client)] == ["asked_for"]

    # Julian's own email in between doesn't make what he asked for old.
    wrote(thread, "One moment", at=timezone.now())
    kept_and_written(fake_model, "Hi again", asked=asked)
    assert [[one.text for one in given.notes] for given in asked] == [["Offer a new ad"]] * 2

    edited(draft, "Mine")
    wrote(thread, "By hand", at=timezone.now())
    drafts.keep()
    [row] = rows(client)
    assert (row["text"], row["problem"]) == ("Mine", drafts.WROTE_SINCE)
    OutreachThread.objects.update(never_write=True)
    drafts.keep()
    assert rows(client) == []


def test_a_skipped_asked_for_email_comes_back_only_by_undo(client: APIClient) -> None:
    thread = quiet()
    draft = asked_draft(client, thread)
    the_shop_writes(thread, pile="other")
    drafts.skip(draft.pk)
    drafts.keep()
    # The shop's email still wants an answer.
    assert [one["kind"] for one in rows(client)] == ["unclear_reply"]
    drafts.unskip(draft.pk)
    drafts.keep()
    assert [one["kind"] for one in rows(client)] == ["asked_for"]


def test_skipping_what_he_asked_for_leaves_the_shops_own_wait(client: APIClient) -> None:
    thread = waiting(31)
    asked = Draft.objects.create(thread=thread, kind="asked_for", text="Hi")
    drafts.skip(asked.pk)
    drafts.keep()
    [row] = rows(client)
    assert (row["kind"], row["waited"]) == ("unclear_reply", "31 hours")
    assert silence.is_late(Draft.objects.get(kind="unclear_reply"))


@pytest.mark.parametrize("his", [False, True])
def test_an_email_he_asked_for_takes_the_place_of_a_reply_but_not_of_his_own_words(
    client: APIClient, his: bool
) -> None:
    thread = waiting(1)
    drafts.keep()
    if his:
        Draft.objects.update(text="Mine", edited_at=timezone.now(), write_due_since=None)
    Draft.objects.create(thread=thread, kind="asked_for", text="Hi")
    drafts.keep()
    kinds = {one["kind"] for one in rows(client)}
    assert kinds == ({"asked_for", "unclear_reply"} if his else {"asked_for"})


def test_no_follow_up_comes_beside_an_email_he_asked_for(client: APIClient) -> None:
    thread, _ = silent()
    Mailbox.objects.update(last_checked_at=timezone.now())
    asked = Draft.objects.create(thread=thread, kind="asked_for", text="Hi")
    drafts.keep()
    assert [one["kind"] for one in rows(client)] == ["asked_for"]
    drafts.skip(asked.pk)
    drafts.keep()
    assert [one["kind"] for one in rows(client)] == ["follow_up"]


def test_the_fifth_box_starts_with_lines_he_approved_and_saves(client: APIClient) -> None:
    lines = writing.ASKED_FOR.split("\n")
    assert client.get(WRITING).json()["boxes"]["asked_for"] == writing.ASKED_FOR
    approved = writing.UNCLEAR_REPLY.split("\n") + writing.VIDEO_READY.split("\n")
    assert len(lines) == 4 and set(lines) <= set(approved)
    assert saves(client, asked_for="Mine")["boxes"]["asked_for"] == "Mine"


def test_what_was_there_before_keeps_its_times() -> None:
    """The migration: a box last changed when it was last saved, and an edited draft was
    written when Julian edited it."""
    then = timezone.now() - 90 * HOUR
    his, written = a_written("his", edited_at=then), a_written("one")
    Draft.objects.update(written_at=None)
    WritingRules.objects.filter(kind="asked_for").delete()
    WritingRules.objects.update(saved_at=then)
    migration = importlib.import_module("outreach.migrations.0015_steer_drafts_start")
    migration.fill(apps, None)
    his.refresh_from_db()
    written.refresh_from_db()
    assert (his.written_at, written.written_at) == (then, None)
    assert WritingRules.objects.get(kind="unclear_reply").changed_at == then
    assert WritingRules.objects.get(kind="asked_for").text == migration.ASKED_FOR
