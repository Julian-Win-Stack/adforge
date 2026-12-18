"""The edge check is kept per ad and read by the real-picture list."""

from typing import Literal

import pytest

from adforge import file_store
from gateway.fake import FakeModel
from gateway.types import ModelRequestFailed
from jobs import library, real_pictures
from jobs.models import Job, Product

from .conftest import MUG_FRONT, picture
from .test_real_pictures import _keep

pytestmark = pytest.mark.django_db


def test_picture_edges_are_told_and_checked_once_per_ad(fake_model: FakeModel) -> None:
    from jobs import product_edges

    job = Job.objects.create(product=Product.objects.create())
    saved = _keep(job, 1, file=file_store.save("shop.png", MUG_FRONT))
    photo = library.entry(saved)
    fake_model.respond(
        product_edges.PURPOSE, {"edges_cut": ["left", "top", "left"], "whole_product": False}
    )

    first = product_edges.mark(job, photo)
    assert first.cut_off
    assert first.edges_cut == ("top", "left")
    assert product_edges.mark(job, photo) == first
    listed = real_pictures.list_for(job)
    assert first.line() in listed.splitlines()[1]
    assert listed.endswith(product_edges.LIST_FACT)
    assert len([each for each in fake_model.asked if each.purpose == product_edges.PURPOSE]) == 1


def test_a_failed_edge_check_is_remembered_as_cut_off(fake_model: FakeModel) -> None:
    from jobs import notices, product_edges

    job = Job.objects.create(product=Product.objects.create())
    saved = _keep(job, 1, file=file_store.save("shop.png", MUG_FRONT))
    photo = library.entry(saved)
    fake_model.respond(product_edges.PURPOSE, ModelRequestFailed("vision failed"))

    assert product_edges.mark(job, photo) == product_edges.UNKNOWN
    assert product_edges.mark(job, photo) == product_edges.UNKNOWN
    assert product_edges.UNKNOWN.cut_off
    job.refresh_from_db()
    assert [warning["kind"] for warning in job.ad_warnings] == [
        notices.PRODUCT_EDGES_NOT_MARKED.name
    ]
    assert len([each for each in fake_model.asked if each.purpose == product_edges.PURPOSE]) == 1


@pytest.mark.parametrize("edge", ["top", "bottom", "left", "right"])
def test_a_band_is_refused_only_beside_a_cut_edge(
    edge: Literal["top", "bottom", "left", "right"],
) -> None:
    from jobs import product_edges

    proposed = product_edges.Mark((edge,), False)
    assert proposed.paints_cut_edge(("top", "bottom")) is (edge in {"top", "bottom"})
    assert proposed.paints_cut_edge(product_edges.EDGES)
    assert not proposed.paints_cut_edge(())
    assert proposed.line() == f"Cuts the product off ({edge})."
    assert proposed.why() == f"it cuts the product off ({edge})"


@pytest.mark.parametrize(("method", "edge"), [("draw_around", "left"), ("extend", "top")])
def test_a_cut_edge_refusal_names_the_whole_photo_and_crop(
    fake_model: FakeModel,
    method: Literal["draw_around", "extend"],
    edge: str,
) -> None:
    from agents.loop import Refused
    from agents.models import ToolCall
    from agents.one_agent_pictures import UseShopPhoto
    from chat.models import Session
    from jobs import notices, product_edges
    from jobs.models import Scene

    session = Session.objects.create()
    job = Job.objects.create(session=session, product=Product.objects.create(session=session))
    cut_photo = picture(1200, 1600, (90, 110, 130))
    _keep(job, 1, file=file_store.save("cut.png", cut_photo), alone="no")
    _keep(job, 2, file=file_store.save("whole.png", MUG_FRONT))
    scene = Scene.objects.create(job=job, number=1)
    fake_model.respond(
        product_edges.PURPOSE,
        {"edges_cut": [edge], "whole_product": False},
        {"edges_cut": [], "whole_product": True},
    )

    tool = UseShopPhoto(scene=1, library_item=1, method=method, around="A living room.")
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool=tool.name,
        call_id="around",
        arguments=tool.model_dump(exclude_unset=True),
    )
    with pytest.raises(Refused) as refused:
        tool.run(call)

    assert "Nothing was drawn or charged." in str(refused.value)
    assert "Library picture 2 shows the whole product." in str(refused.value)
    assert "method crop, filmed as a push in" in str(refused.value)
    assert not scene.steps.exists()
    job.refresh_from_db()
    assert notices.CUT_OFF_PAINT_REFUSED.name in [w["kind"] for w in job.ad_warnings]


def test_a_new_ad_of_the_product_reads_the_edge_verdict_without_asking(
    fake_model: FakeModel,
) -> None:
    """A second ad is started inside the owner's plan card answer, so it must find the
    checks the card already made."""
    from jobs import product_edges

    first = Job.objects.create(product=Product.objects.create())
    photo = library.entry(_keep(first, 1, file=file_store.save("shop.png", MUG_FRONT)))
    fake_model.respond(product_edges.PURPOSE, {"edges_cut": ["bottom"], "whole_product": False})
    marked = product_edges.mark(first, photo)

    second = Job.objects.create(product=first.product, number=2)

    assert product_edges.mark(second, photo) == marked
    assert len([each for each in fake_model.asked if each.purpose == product_edges.PURPOSE]) == 1
