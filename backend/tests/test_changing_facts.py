"""Facts that change with no tool call of the Producer's are told once, in a note that stays
where it was added, and again only when they change (#1423, spec #1419). Driven through the
chat with a scripted Producer and faked paid services; the asserts read the conversation the
Producer was given, not the status note."""

from collections.abc import Callable, Sequence
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from django.utils import timezone
from pytest_django import Settings

from agents import changing_facts, dropped_ads, loop
from agents.models import SystemNote
from agents.producer import PRODUCER
from chat import messages
from chat.models import Message, Session
from gateway.fake import FakeModel, turn
from gateway.types import Happened, StepFinished, Summary
from jobs import ad_words, notices, on_screen_check
from jobs.models import Job, LibraryItem, Product

from .conftest import ScriptedProducer
from .test_dropped_ads import ad_1_planned, more_ads  # noqa: F401 (a fixture)
from .test_producer_page_once import _card_shown, _texts
from .test_producer_see import _library_picture
from .test_producer_summary import _BLOCK, _READ, _check, _summary_reply, _work
from .test_producer_summary import advance as advance  # noqa: F401 (a fixture)

pytestmark = pytest.mark.django_db(transaction=True)


def _given(fake_model: FakeModel) -> list[list[Happened]]:
    return [
        request.handoff.conversation
        for request in fake_model.turns_taken
        if request.purpose == "produce"
    ]


def _facts(session_id: str) -> list[str]:
    session = Session.objects.get(pk=session_id)
    return [fact.text for fact in changing_facts.facts_now(session, read_up_to=10_000) if fact.text]


def _times_held(conversation: Sequence[Happened], text: str) -> int:
    return sum(text in each for each in _texts(conversation))


def _fact_notes(conversation: Sequence[Happened]) -> list[StepFinished]:
    notes = {
        f"note:{pk}"
        for pk in SystemNote.objects.filter(kind=SystemNote.Kind.CHANGING_FACT).values_list(
            "pk", flat=True
        )
    }
    return [
        each for each in conversation if isinstance(each, StepFinished) and each.source_id in notes
    ]


def _options_photographed(session_id: str) -> None:
    product = Product.objects.get(session_id=session_id)
    product.product_options = ["Blue", "Red"]
    product.save(update_fields=["product_options"])
    LibraryItem.objects.filter(product=product, number=1).update(option="Blue")


def test_after_the_page_read_each_fact_is_held_once_and_not_told_again(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, session_id: str
) -> None:
    _card_shown(producer, fake_model, product_page_url)
    _options_photographed(session_id)
    producer.told("How is it going?", "The ideas are on the card.")
    facts = _facts(session_id)
    labels = ("Today:", "Stock:", "product options in the photos", "may be shown")
    assert all(any(label in fact for fact in facts) for label in labels), facts

    producer.told("Thanks.", "You're welcome.")

    before, after = _given(fake_model)[-2:]
    for fact in facts:
        assert _times_held(before, fact) == 1, fact
    # Nothing is told again: the later turn only gains what was said since.
    assert after[: len(before)] == before
    assert not _fact_notes(after[len(before) :])
    # The page's short facts are in the page read's answer, so no note repeats them.
    assert not any("Stock:" in note.text for note in _fact_notes(after))


def test_a_finished_on_screen_check_is_told_after_the_old_list_which_stays(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, session_id: str
) -> None:
    _card_shown(producer, fake_model, product_page_url)
    producer.told("How is it going?", "The ideas are on the card.")
    product = Product.objects.get(session_id=session_id)
    LibraryItem.objects.filter(product=product).update(on_screen="")
    producer.told("And now?", "Still checking the photos.")
    LibraryItem.objects.filter(product=product, number=1).update(on_screen=on_screen_check.PASSES)

    producer.told("Any news?", "Picture 1 may go on screen.")

    before, after = _given(fake_model)[-2:]
    assert after[: len(before)] == before
    [old] = [
        note for note in _fact_notes(before) if f"{ad_words.MAY_BE_SHOWN}: none yet" in note.text
    ]
    [new] = _fact_notes(after[len(before) :])
    # A short library is told whole again; a long one only its changed pictures.
    assert f"{ad_words.MAY_BE_SHOWN}: picture-1.png." in new.text
    assert after.index(old) < after.index(new)


@pytest.mark.usefixtures("ad_1_planned")
def test_dropping_an_ad_and_bringing_it_back_each_tell_the_producer_once(
    producer: ScriptedProducer, fake_model: FakeModel, session_id: str
) -> None:
    more_ads(session_id, 1)
    producer.told(
        "don't make ad 2",
        ("drop_ad", {"ads": [2], "owner_words": "don't make ad 2"}),
        "Ad 2 is dropped.",
    )
    producer.told("How is it going?", "Ad 1 carries on.")
    dropped = f"{dropped_ads.DROPPED_AT} ad 2."
    assert _times_held(_given(fake_model)[-1], dropped) == 1

    producer.told(
        "Actually, keep ad 2.",
        ("bring_back_ad", {"ad": 2, "owner_words": "Actually, keep ad 2."}),
        "Ad 2 is back.",
    )
    producer.told("Thanks.", "Carrying on.")

    last = _given(fake_model)[-1]
    assert _times_held(last, dropped) == 1
    assert _times_held(last, dropped_ads.NONE_DROPPED) == 1
    assert not [note for note in _fact_notes(last) if "dropped" in note.text]


def test_after_a_summary_cut_the_telling_away_the_facts_are_told_again_once(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session)
    product = job.product
    product.page_html_key = "read-page.html"
    product.page_text = "A hand-thrown stoneware mug that keeps coffee warm."
    product.save(update_fields=["page_html_key", "page_text"])
    product.photos.create(position=1, file=_library_picture(job, 1))
    job.scenes.create(number=1, line="Here is the product.")
    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, _READ, _READ, _READ, _READ)
    say("Make it warmer.")
    first = _given(fake_model)[0]
    told_first = _fact_notes(first)
    assert any("Today:" in note.text for note in told_first)
    anthropic_client.files.upload.return_value.id = "file_sheet"
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)

    fake_model.respond("produce", turn(says="I'll make it warmer."))
    say("Carry on.")
    fake_model.respond("produce", turn(says="Done."))
    say("Thanks.")

    summarized, later = _given(fake_model)[-2:]
    assert isinstance(summarized[0], Summary)
    for fact in _facts(session_id):
        assert _times_held(summarized, fact) == 1, fact
    assert later[: len(summarized)] == summarized
    assert not _fact_notes(later[len(summarized) :])


def test_a_new_day_is_told_as_replacing_the_old_date(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    _card_shown(producer, fake_model, product_page_url)
    today = timezone.localdate()
    tomorrow = today + timedelta(days=1)
    monkeypatch.setattr(timezone, "localdate", lambda: tomorrow)

    producer.told("Good morning.", "Good morning.")

    notes = [note.text for note in _fact_notes(_given(fake_model)[-1]) if "Today:" in note.text]
    assert notes[0].endswith(f"Today: {today.isoformat()}.")
    assert notes[-1].endswith(f"{changing_facts.REPLACES}\nToday: {tomorrow.isoformat()}.")
    assert len(notes) == 2


def test_only_the_changed_pictures_of_a_long_on_screen_list_are_told() -> None:
    names = [f"picture-{number}.png" for number in range(1, 21)]
    pictures = {name: ["not checked yet", ""] for name in names}
    before = {"pictures": pictures, "logo": ""}
    now = {
        "pictures": {
            **pictures,
            "picture-3.png": ["may be shown", ""],
            "picture-7.png": ["failed the on-screen check", "blurry"],
        },
        "logo": "shop-logo.png",
    }

    assert changing_facts._screen_changes(before, now) == (
        f"{changing_facts.SCREEN_CHANGED} May be shown: picture-3.png. Failed the on-screen "
        "check: picture-7.png (blurry). Shop logo: shop-logo.png."
    )


@pytest.mark.usefixtures("ad_1_planned")
def test_a_long_library_is_told_only_the_picture_whose_check_finished(
    producer: ScriptedProducer, fake_model: FakeModel, session_id: str
) -> None:
    job = Job.objects.get(session_id=session_id, number=1)
    for number in range(3, 15):
        _library_picture(job, number)
    LibraryItem.objects.filter(product=job.product).update(on_screen="")
    producer.told("How is it going?", "Still checking the photos.")
    first = LibraryItem.objects.filter(product=job.product).order_by("number").first()
    assert first is not None
    LibraryItem.objects.filter(pk=first.pk).update(on_screen=on_screen_check.PASSES)

    producer.told("Any news?", "One picture may go on screen.")

    before, after = _given(fake_model)[-2:]
    [new] = _fact_notes(after[len(before) :])
    assert changing_facts.SCREEN_CHANGED in new.text
    changed = new.text.split(changing_facts.SCREEN_CHANGED)[1]
    assert changed.startswith(f" May be shown: picture-{first.number}.")
    assert ad_words.NOT_CHECKED not in changed.lower()


@pytest.mark.usefixtures("ad_1_planned")
def test_a_safety_filter_wait_is_told_once_and_once_more_when_the_owner_writes(
    producer: ScriptedProducer, fake_model: FakeModel, session_id: str
) -> None:
    job = Job.objects.get(session_id=session_id, number=1)
    job.ad_warnings = [
        *job.ad_warnings,
        {"kind": notices.AD_WAITING_AFTER_FILTER.name, "at": timezone.now().isoformat()},
    ]
    job.save(update_fields=["ad_warnings"])
    waits = "Ad 1 waits for the owner after a safety-filter stop."
    session = Session.objects.get(pk=session_id)
    latest = session.messages.filter(role=Message.Role.USER).last()
    assert latest is not None
    fact = next(
        each
        for each in changing_facts.facts_now(session, read_up_to=latest.seq)
        if each.key == "waits_after_filter:1"
    )
    assert fact.text == waits

    producer.told("Please carry on.", "Carrying on.")

    last = _given(fake_model)[-1]
    assert _times_held(last, waits) == 0
    assert _times_held(last, fact.gone) == 0
    # Its stop was told before this message; the owner has written since.
    assert changing_facts.tell_changes(session, last, read_up_to=latest.seq)
    note = SystemNote.objects.filter(kind=SystemNote.Kind.CHANGING_FACT).last()
    assert note is not None and note.text == waits

    producer.told("Go on.", "Going on.")

    told = _given(fake_model)[-1]
    assert _times_held(told, waits) == 1
    assert _times_held(told, fact.gone) == 1


def test_a_withdrawn_message_with_a_finished_check_starts_no_turn(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, session_id: str
) -> None:
    _card_shown(producer, fake_model, product_page_url)
    product = Product.objects.get(session_id=session_id)
    LibraryItem.objects.filter(product=product).update(on_screen="")
    # A turn that ends with nothing said: the conversation it was given is all there is.
    producer.told("How is it going?", turn())
    session = Session.objects.get(pk=session_id)
    messages.add(session, role=Message.Role.WITHDRAWN, text="")
    LibraryItem.objects.filter(product=product, number=1).update(on_screen=on_screen_check.PASSES)
    conversation, read_up_to, steps, notes = loop._conversation(PRODUCER, session)
    assert changing_facts.tell_changes(session, conversation, read_up_to)
    conversation, _, steps, notes = loop._conversation(PRODUCER, session)

    assert loop._only_withdrawn(
        Session.objects.get(pk=session_id), PRODUCER, conversation, steps, notes
    )
