"""The "Writing the ideas" status covers only the Producer's first turn."""

import pytest
from django.utils import timezone

from chat import messages
from chat.models import Message, Session
from jobs import step_lines
from jobs.models import Job, Product

pytestmark = pytest.mark.django_db


def _running() -> Session:
    now = timezone.now()
    return Session.objects.create(producer_running=True, producer_seen_at=now, producer_beat_at=now)


def _first_reply_out() -> Session:
    session = _running()
    messages.add(session, role=Message.Role.USER, text="https://shop.example/lamp")
    messages.add(session, role=Message.Role.AGENT, text="Nice lamp! Reading it.", first_reply=True)
    return session


def test_writing_the_ideas_shows_only_until_the_agent_answers_after_its_first_reply() -> None:
    session = _running()
    messages.add(session, role=Message.Role.USER, text="https://shop.example/lamp")
    messages.add(session, role=Message.Role.AGENT, text="Nice lamp! Reading it.", first_reply=True)
    line = step_lines.current(session)
    assert line is not None and line.action == step_lines.WRITING_IDEAS

    # A chat started from the owner's own idea never gets an Ideas card.
    messages.add(session, role=Message.Role.AGENT, text="Here is your ad.")
    messages.add(session, role=Message.Role.USER, text="Make the music softer")

    assert step_lines.current(session) is None


def test_an_ad_picked_without_a_card_or_a_word_ends_writing_the_ideas() -> None:
    session = _first_reply_out()
    product = Product.objects.create(product_url="https://shop.example/lamp")
    job = Job.objects.create(session=session, product=product)
    line = step_lines.current(session)
    assert line is not None and line.action == step_lines.WRITING_IDEAS

    Job.objects.filter(pk=job.pk).update(picked_at=timezone.now())

    assert step_lines.current(session) is None
