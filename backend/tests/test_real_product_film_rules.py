"""Direct checks for camera moves and the tiny-product rule on real starting pictures."""

import pytest
from django.utils import timezone
from pytest_django import Settings

from agents.models import ToolCall
from agents.one_agent_filming import FilmScene, TinyFilmBlocked
from agents.scene_agent import small_in_frame
from chat.models import Session
from gateway.models import ModelCall
from jobs.models import Job, ProducedItem, Product, Scene
from jobs.tiny_product import VIDEO_FACT

pytestmark = pytest.mark.django_db


def test_pull_back_from_the_real_product_starts_on_the_preview_and_ends_wide(
    settings: Settings,
) -> None:
    settings.TINY_FILM_BLOCK = True
    session = Session.objects.create()
    product = Product.objects.create(product_url="https://shop.test/mug", longest_side_mm=100)
    job = Job.objects.create(product=product, session=session)
    picture = ProducedItem(job=job, file="wide.png", ruling={"real_product": True})
    close = {"key": "preview.png", "label": "Close frame"}
    preview = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="show_close_frame",
        call_id="preview",
        arguments={},
        answer="made",
        finished_at=timezone.now(),
        pictures=[{"key": picture.file, "label": "Starting picture"}, close],
    )
    ModelCall.objects.create(
        session=session,
        purpose="produce",
        outcome=ModelCall.Outcome.SUCCEEDED,
        images=[close],
        attempt=1,
        handoff={},
        duration_ms=0,
    )
    call = ToolCall.objects.create(
        session=session, job=job, agent="producer", tool="film", call_id="film", arguments={}
    )
    film = FilmScene(
        scene=1,
        description="Pull back from the mug.",
        sounds="Room tone.",
        move="pull back",
        close_frame=preview.pk,
    )

    first, last, end = film.frames(call, picture)

    assert (first, last, end) == ("preview.png", "wide.png", None)
    film._refuse_an_unpinned_clip(
        call, Scene(job=job, number=1), picture, has_last_frame=last is not None
    )


def test_small_tiny_real_product_gets_both_facts_and_still_requires_a_fixed_last_frame(
    settings: Settings,
) -> None:
    settings.TINY_FILM_BLOCK = True
    product = Product.objects.create(product_url="https://shop.test/pendant", longest_side_mm=9)
    job = Job(product=product)
    ruling: dict[str, object] = {
        "real_product": True,
        "product_height_px": 38,
        "picture_height_px": 1920,
    }
    picture = ProducedItem(pk=12, job=job, file="wide.png", ruling=ruling)
    scene = Scene(job=job, number=1)
    film = FilmScene(scene=1, description="The pendant rocks.", sounds="Room tone.")

    advice = small_in_frame.line(job, ruling)

    assert advice.count(small_in_frame.REAL_PRODUCT_FILM_FACT) == 1
    assert small_in_frame.HOW_TO_PIN in advice and VIDEO_FACT in advice
    with pytest.raises(TinyFilmBlocked, match="Not filmed, nothing was charged") as refused:
        film._refuse_an_unpinned_clip(ToolCall(), scene, picture, has_last_frame=False)
    assert VIDEO_FACT in str(refused.value)
    assert "product 38 of 1920 px tall" in refused.value.record
