"""The Ideas-card photo list is frozen on its first read."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from pytest_django import Settings

from agents import plan_card
from jobs import library, photo_pieces, plan_photo_list
from jobs.models import Job, PlanCard, Product

from .conftest import LABELLED
from .test_photo_pieces import photo

_OWN_GO = (
    "[The shop owner gave their go with their own words: “Just the jar.”. "
    "Their words may be a new idea of their own, or choose ideas from the card, change some of "
    "them, or answer its questions. take_owners_idea takes any of these from this answer.]"
)


@pytest.mark.django_db
def test_an_unanswered_card_leaves_the_photo_list_for_the_owners_go(session_id: str) -> None:
    card = PlanCard.objects.create(
        session_id=session_id, card={"questions": [{"key": "plan", "pick": 0}]}
    )
    product = Product.objects.create(session_id=session_id, product_url="https://example.com/jar")
    job = Job.objects.create(session_id=session_id, product=product, number=1)
    label = library.PictureLabel.model_validate(LABELLED)
    assert plan_card.for_producer(card) == ""

    library.add_to_library(job, photo(), label, library.PagePhoto(photo=1))
    card.answer = {"plan": None, "idea": "Just the jar."}
    card.save(update_fields=["answer"])
    assert "Library photo 1: usable" in plan_card.for_producer(card)


@pytest.mark.django_db
def test_the_first_read_stands_even_if_the_ad_had_no_photos(session_id: str) -> None:
    card = PlanCard.objects.create(
        session_id=session_id,
        card={"questions": [{"key": "plan", "pick": 0}]},
        answer={"plan": None, "idea": "Just the jar."},
    )
    other_reader = PlanCard.objects.get(pk=card.pk)
    product = Product.objects.create(session_id=session_id, product_url="https://example.com/jar")
    job = Job.objects.create(session_id=session_id, product=product, number=1)
    assert plan_card.for_producer(card) == _OWN_GO

    label = library.PictureLabel.model_validate(LABELLED)
    library.add_to_library(job, photo(), label, library.PagePhoto(photo=1))
    assert plan_card.for_producer(other_reader) == _OWN_GO
    assert plan_card.for_producer(PlanCard.objects.get(pk=card.pk)) == _OWN_GO


def test_the_list_stops_waiting_while_a_photo_still_splits(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.FAL_KEY = "fal-test-key"
    entered, release, finished = Event(), Event(), Event()
    job = Job()
    item = library.LibraryEntry(
        **LABELLED, number=1, file=photo(), source=library.PagePhoto(photo=1)
    )

    def split(job: Job, file: str, number: int) -> None:
        entered.set()
        release.wait()
        finished.set()

    monkeypatch.setattr(photo_pieces, "split", split)
    with ThreadPoolExecutor(1) as pool:
        stopped_waiting = pool.submit(
            plan_photo_list._split_the_rest, job, [item], wait_seconds=0.05
        )
        try:
            assert entered.wait(2)
            assert stopped_waiting.result(timeout=2) is None
            assert not finished.is_set()
        finally:
            release.set()
        assert finished.wait(2)
