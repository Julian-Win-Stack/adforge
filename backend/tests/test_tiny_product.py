"""A tiny product (#1624): the look line's writer gives the main part's longest side in mm, it
is saved with the Product, and for a product under 30 mm the Producer is told, with the Look
line, what the picture and video models do to a product that small. Outside calls faked."""

from collections.abc import Callable
from typing import Any

import pytest

from gateway.fake import FakeModel, turn
from gateway.types import Happened, ModelRequest
from jobs import product_card, product_look, tiny_product
from jobs.models import Job, Product

from .conftest import LOOK_WRITTEN, READABLE, ScriptedProducer, handoffs, told_text
from .test_changing_facts import _given
from .test_one_agent_scene_pictures import saved_plan  # noqa: F401
from .test_producer_page import reading
from .test_producer_page_once import _card_shown, _texts
from .test_product_look import _settled, compared, round_of

pytestmark = pytest.mark.django_db(transaction=True)

LOOK = product_look.joined(product_look.LookParts.model_validate(LOOK_WRITTEN))
LOOK_TOLD = product_card.LOOK_LINE.format(look=LOOK)


def written(mm: float | None) -> dict[str, Any]:
    return {**LOOK_WRITTEN, "longest_side_mm": mm}


def tiny_told(mm: str) -> str:
    return tiny_product.TINY_LINE.format(mm=mm)


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_9_mm_product_is_told_tiny_right_after_its_look_line(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    fake_model.answer_unscripted(product_look.PURPOSE, lambda _: written(9))
    fake_model.respond("check_page", READABLE)
    reading(fake_model, product_page_url)
    say(f"Make an ad for {product_page_url}")
    product = _settled()
    assert product.longest_side_mm == 9
    assert tiny_product.is_tiny(product)

    fake_model.respond("produce", turn(says="I see the product."))
    say("What do you know about the product?")
    told = told_text(handoffs("produce")[-1])

    assert f"{LOOK_TOLD}\n{tiny_told('9')}" in told
    assert "about 9 mm at its longest" in told
    assert "The picture model draws a product this small exactly only" in told
    assert tiny_product.VIDEO_FACT in told


@pytest.mark.parametrize("mm", [30, 80, None])
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_product_of_30_mm_or_more_or_of_no_known_size_is_told_as_before(
    mm: float | None, fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    fake_model.answer_unscripted(product_look.PURPOSE, lambda _: written(mm))
    fake_model.respond("check_page", READABLE)
    reading(fake_model, product_page_url)
    say(f"Make an ad for {product_page_url}")
    product = _settled()
    assert product.longest_side_mm == mm
    assert not tiny_product.is_tiny(product)
    assert product_card.look_for_producer(product) == LOOK_TOLD

    fake_model.respond("produce", turn(says="I see the product."))
    say("What do you know about the product?")
    told = told_text(handoffs("produce")[-1])
    assert LOOK_TOLD in told
    assert "Size in the picture" not in told
    assert tiny_product.VIDEO_FACT not in told


@pytest.mark.usefixtures("saved_plan")
def test_the_size_survives_a_rewrite_round_of_the_look_test(fake_model: FakeModel) -> None:
    # The rewrite gives no number: the first writing's stays, like its measures.
    fake_model.respond(product_look.PURPOSE, written(9), written(None))

    def comparer(request: ModelRequest[Any]) -> dict[str, Any]:
        if round_of(request) == (1, product_look.IN_HAND):
            return compared("joins")
        return compared()

    fake_model.answer_unscripted(product_look.COMPARE_PURPOSE, comparer)
    product_look.ensure(Job.objects.get())

    assert len(handoffs(product_look.PURPOSE)) == 2
    product = Product.objects.get()
    assert product.longest_side_mm == 9
    assert tiny_told("9") in product_card.look_for_producer(product)


@pytest.mark.usefixtures("saved_plan")
def test_the_size_survives_the_owner_correcting_a_part_and_clearing_removes_it(
    fake_model: FakeModel,
) -> None:
    fake_model.answer_unscripted(product_look.PURPOSE, lambda _: written(12.5))
    product_look.ensure(Job.objects.get())

    product_look.change_part(Product.objects.get(), "joins", "the chain runs through the top")
    product_look.change_parts(Product.objects.get(), {"depth": "a solid block"})
    product = Product.objects.get()
    assert product.longest_side_mm == 12.5
    told = product_card.look_for_producer(product)
    assert told.startswith(product_card.LOOK_LINE.split("{", 1)[0])
    assert "How the parts join: the chain runs through the top." in told
    assert told.endswith(f"\n{tiny_told('12.5')}")

    fields = product_look.clear(product)
    product.save(update_fields=fields)
    product = Product.objects.get()
    assert product.longest_side_mm is None
    assert not tiny_product.is_tiny(product)
    assert product_card.look_for_producer(product) == ""


def test_tiny_is_above_0_and_under_30_mm() -> None:
    def sized(mm: float | None) -> Product:
        return Product(product_look="A cross.", longest_side_mm=mm)

    assert [tiny_product.is_tiny(sized(mm)) for mm in (None, 0, -3, 0.5, 9, 29.9, 30, 80)] == [
        False,
        False,
        False,
        True,
        True,
        True,
        False,
        False,
    ]


def test_the_wording_names_no_product_kind_and_no_never_or_always() -> None:
    words = tiny_told("9").casefold()
    assert tiny_product.VIDEO_FACT in tiny_told("9")
    for word in ("never", "always", "cross", "necklace", "jewel", "ring", "pendant", "chain"):
        assert word not in words, word


def test_a_look_line_written_after_the_card_brings_the_tiny_line_as_a_new_fact_at_the_end(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_later: list[Job] = []
    monkeypatch.setattr(product_look, "start", write_later.append)
    _card_shown(producer, fake_model, product_page_url)
    producer.told("How is it going?", "The ideas are on the card.")
    assert Product.objects.get(session_id=session_id).product_look == ""

    fake_model.answer_unscripted(product_look.PURPOSE, lambda _: written(9))
    product_look.ensure(Job.objects.get(session_id=session_id))
    producer.told("Any news?", "The look line is in.")

    before, after = _given(fake_model)[-2:]
    assert after[: len(before)] == before
    new: list[Happened] = after[len(before) :]
    told = "\n".join(_texts(new))
    assert f"{LOOK_TOLD}\n{tiny_told('9')}" in told
    assert "Size in the picture" not in "\n".join(_texts(before))
