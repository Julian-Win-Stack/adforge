"""The optional Ideas-card size and the owner's size saved with a plan."""

import pytest

from agents import changing_facts, plan_card
from agents.models import ToolCall
from agents.plan_tools import OneAgentWritePlan
from chat.models import Session
from jobs import drawn_size, product_look, tiny_product
from jobs.models import Job, Product

from .test_draw_product_shots import six_scenes  # noqa: F401 (a fixture)
from .test_free_scene_plan import free_plan, free_scene
from .test_plan_card import CARD

pytestmark = pytest.mark.django_db


def ideas_size_fact(session: Session) -> str:
    return next(
        (fact.text for fact in changing_facts.facts_now(session, 0) if fact.key == "ideas_size"),
        "",
    )


def test_the_size_question_uses_a_rough_measurement_or_a_saved_guess() -> None:
    session = Session.objects.create()
    product = Product.objects.create(
        session=session,
        longest_side_from="beside",
        longest_side_mm=2000,
        longest_side_guess_mm=20,
        longest_side_status=product_look.SIZE_DONE,
    )

    assert "guess is about 2 m at its longest, rough" in ideas_size_fact(session)

    product.longest_side_from = ""
    product.longest_side_mm = None
    product.save(update_fields=["longest_side_from", "longest_side_mm"])

    assert "guess is about 20 mm at its longest, rough" in ideas_size_fact(session)


@pytest.mark.parametrize("source", ["", "listing", "photos", "owner"])
def test_a_real_size_needs_no_question_even_when_an_older_guess_is_saved(source: str) -> None:
    session = Session.objects.create()
    Product.objects.create(
        session=session, longest_side_mm=30, longest_side_from=source, longest_side_guess_mm=20
    )

    assert ideas_size_fact(session) == ""


@pytest.mark.usefixtures("six_scenes")
def test_an_unfinished_size_read_does_not_hold_back_the_ideas_card() -> None:
    job = Job.objects.get()
    session = job.session
    assert session is not None
    job.product.page_html_key = "mug.html"
    job.product.longest_side_status = product_look.SIZE_PENDING
    job.product.longest_side_guess_mm = 20
    job.product.save(
        update_fields=["page_html_key", "longest_side_status", "longest_side_guess_mm"]
    )
    arguments = {**CARD, "ideas": [{**idea, "seconds": 15} for idea in CARD["ideas"]]}
    call = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="show_plan_card",
        arguments=arguments,
        call_id="ideas-without-size",
    )

    assert ideas_size_fact(session) == ""
    plan_card.ShowPlanCard.model_validate(arguments).run(call)

    card = session.plan_cards.get(tool_call=call)
    assert [question["key"] for question in card.card["questions"]] == ["plan"]
    assert ideas_size_fact(session) == ""


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize(
    ("rough", "answered"),
    [(22, 18), (None, 110), (22, None), (None, None)],
    ids=["replace-rough", "fill-empty", "keep-rough", "keep-guess-apart"],
)
def test_write_plan_saves_only_the_size_the_owner_gave(
    rough: float | None, answered: float | None
) -> None:
    job = Job.objects.get()
    session = job.session
    assert session is not None
    job.scenes.all().delete()
    product = job.product
    product.page_html_key = "mug.html"
    product.longest_side_from = "beside" if rough is not None else ""
    product.longest_side_mm = rough
    product.longest_side_guess_mm = 21
    product.save(
        update_fields=[
            "page_html_key",
            "longest_side_from",
            "longest_side_mm",
            "longest_side_guess_mm",
        ]
    )
    box = {} if answered is None else {"owner_longest_side_mm": answered}
    arguments = free_plan(free_scene(), product_option=None, **box)
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="write_plan",
        arguments=arguments,
        form_version=0 if answered is None else OneAgentWritePlan.form_version,
        call_id="write-plan-with-optional-size",
    )

    assert OneAgentWritePlan.model_validate(call.arguments).run(call).startswith("Saved 1 scene")

    product.refresh_from_db()
    later = Job.start(session)
    assert drawn_size.product_mm(later) == (answered if answered is not None else rough)
    if answered is not None:
        assert product.longest_side_from == "owner"
        assert ideas_size_fact(session) == ""
        assert f"{answered:g} mm" in tiny_product.size_line(product)
        assert "rough" not in tiny_product.size_line(product)
    else:
        assert product.longest_side_from == ("beside" if rough is not None else "")
        assert ideas_size_fact(session)
