"""The Ideas-card photo list is frozen on its first read."""

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.db import transaction

from agents import loop, plan_card
from agents.producer import PRODUCER
from chat.models import Message, Session
from gateway.types import Said
from jobs import library, photo_pieces, threads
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


@pytest.mark.django_db
def test_history_lookups_under_the_session_lock_do_not_prepare_a_photo_list(
    session_id: str,
) -> None:
    card = PlanCard.objects.create(
        session_id=session_id,
        card={"questions": [{"key": "plan", "pick": 0}]},
        answer={"plan": None, "idea": "Just the jar."},
    )
    Message.objects.create(
        session_id=session_id, seq=1, role=Message.Role.USER, answers_plan_card=card
    )
    product = Product.objects.create(session_id=session_id, product_url="https://example.com/jar")
    job = Job.objects.create(session_id=session_id, product=product, number=1)
    library.add_to_library(
        job, photo(), library.PictureLabel.model_validate(LABELLED), library.PagePhoto(photo=1)
    )

    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=session_id)
        history, _, _, _ = loop._conversation(PRODUCER, locked)
        [said] = [item.text for item in history if isinstance(item, Said)]
        assert said.endswith(_OWN_GO)
    assert "Library photo 1: usable" in plan_card.for_producer(card)


@pytest.mark.django_db(transaction=True)
def test_the_list_keeps_the_unread_words_when_a_split_finishes_after_the_limit(
    session_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    card = PlanCard.objects.create(
        session_id=session_id,
        card={"questions": [{"key": "plan", "pick": 0}]},
        answer={"plan": None, "idea": "Just the jar."},
    )
    product = Product.objects.create(session_id=session_id, product_url="https://example.com/jar")
    job = Job.objects.create(session_id=session_id, product=product, number=1)
    library.add_to_library(
        job, photo(), library.PictureLabel.model_validate(LABELLED), library.PagePhoto(photo=1)
    )
    entered, release, finished = Event(), Event(), Event()
    pieces = [
        photo_pieces.Piece(number=1, name="jar", product=True, mask="jar.png", box=(0, 0, 1, 1))
    ]

    def split(job: Job, file: str, number: int) -> list[photo_pieces.Piece]:
        entered.set()
        release.wait()
        finished.set()
        return pieces

    bounded_split = photo_pieces.pieces_for_planning

    def short_limit(
        job: Job, photos: Sequence[library.LibraryEntry], *, wait_seconds: float
    ) -> list[list[photo_pieces.Piece] | None]:
        return bounded_split(job, photos, wait_seconds=0.05)

    monkeypatch.setattr(photo_pieces, "split", split)
    monkeypatch.setattr(photo_pieces, "pieces_for_planning", short_limit)
    with ThreadPoolExecutor(1) as pool:
        stopped_waiting = pool.submit(threads.closing_its_connection, plan_card.for_producer, card)
        try:
            assert entered.wait(2)
            go = stopped_waiting.result(timeout=2)
            assert go.endswith("Its pieces are not read yet: use_shop_photo's answer names them.]")
            assert not finished.is_set()
        finally:
            release.set()
        assert finished.wait(2)
    assert plan_card.for_producer(PlanCard.objects.get(pk=card.pk)) == go
