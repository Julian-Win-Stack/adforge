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

from agents import changing_facts
from agents.models import SystemNote
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.types import Happened, StepFinished, Summary
from jobs import on_screen_check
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
    [old] = [note for note in _fact_notes(before) if "may be shown: none yet" in note.text]
    [new] = _fact_notes(after[len(before) :])
    # A short library is told whole again; a long one only its changed pictures.
    assert "may be shown: picture-1.png." in new.text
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
    dropped = "Dropped at the shop owner's word: ad 2."
    assert _times_held(_given(fake_model)[-1], dropped) == 1

    producer.told(
        "Actually, keep ad 2.",
        ("bring_back_ad", {"ad": 2, "owner_words": "Actually, keep ad 2."}),
        "Ad 2 is back.",
    )
    producer.told("Thanks.", "Carrying on.")

    last = _given(fake_model)[-1]
    assert _times_held(last, dropped) == 1
    assert _times_held(last, "No ad is dropped now.") == 1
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
