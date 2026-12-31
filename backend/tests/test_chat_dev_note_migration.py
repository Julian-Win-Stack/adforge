"""Each chat's dev notes become its one note, and the old rows stay (migration 0068)."""

from datetime import UTC, datetime
from importlib import import_module
from typing import Any

import pytest
from django.apps import apps
from django.contrib.auth.models import User
from django.db import connection

from chat.models import ChatDevNote, DevNote, Session
from jobs.models import Job, ProducedItem, Product

pytestmark = pytest.mark.django_db


def day(number: int) -> datetime:
    return datetime(2026, 12, number, tzinfo=UTC)


def carry_over() -> None:
    import_module("chat.migrations.0068_one_dev_note_per_chat").carry_over(
        apps, connection.schema_editor()
    )


def ad(chat: Session, number: int = 1) -> Job:
    product = Product.objects.create(product_url="https://shop.example/products/cuff")
    return Job.objects.create(session=chat, number=number, product=product)


def video(job: Job, version: int) -> ProducedItem:
    return job.produced.create(
        kind=ProducedItem.Kind.FINISHED_AD, version=version, file=f"v{version}.mp4"
    )


def old_note(job: Job, text: str, made: int, changed: int, **parts: Any) -> DevNote:
    note = DevNote.objects.create(job=job, text=text, **parts)
    DevNote.objects.filter(pk=note.pk).update(created_at=day(made), updated_at=day(changed))
    return note


def test_one_note_moves_unchanged_and_the_list_keeps_its_order() -> None:
    julian = User.objects.create_user(username="julian@adforge.test", is_staff=True)
    newer, older = Session.objects.create(name="Newer"), Session.objects.create(name="Older")
    job = ad(newer, 2)
    finished = video(job, 3)
    old_note(job, "  Too slow.\n", 2, 9, finished=finished, updated_by=julian)
    old_note(ad(older), "Before the video", 3, 4)

    carry_over()

    first, second = ChatDevNote.objects.order_by("-updated_at")
    assert (first.session, first.text) == (newer, "  Too slow.\n")
    assert (first.job, first.finished, first.updated_by) == (job, finished, julian)
    assert (first.created_at, first.updated_at) == (day(2), day(9))
    assert (second.session, second.text) == (older, "Before the video")
    assert (second.finished, second.updated_at) == (None, day(4))


def test_several_notes_join_oldest_first_each_under_its_ad_and_version() -> None:
    chat = Session.objects.create(name="Cuff")
    one, two = ad(chat, 1), ad(chat, 2)
    v1, v2 = video(one, 1), video(one, 2)
    old_note(two, "Ad two, no video.", 4, 5)
    old_note(one, "Second.", 3, 6, finished=v2)
    old_note(one, "First,\nchanged last.", 1, 8, finished=v1)
    old_note(two, " \n", 1, 9, scene=1)
    before = list(DevNote.objects.order_by("pk").values())

    carry_over()

    note = ChatDevNote.objects.get()
    assert note.text == (
        "Ad 1 · Version 1:\nFirst,\nchanged last.\n\n"
        "Ad 1 · Version 2:\nSecond.\n\n"
        "Ad 2:\nAd two, no video."
    )
    assert (note.job, note.finished) == (one, v1)
    assert (note.created_at, note.updated_at) == (day(1), day(8))
    assert list(DevNote.objects.order_by("pk").values()) == before


def test_a_chat_with_only_blank_notes_gets_none() -> None:
    old_note(ad(Session.objects.create(name="Cuff")), " \n", 1, 1)

    carry_over()

    assert not ChatDevNote.objects.exists()
