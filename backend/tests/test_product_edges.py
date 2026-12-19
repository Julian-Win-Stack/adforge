"""The edge check is kept per ad and read by the real-picture list."""

from contextlib import nullcontext
from typing import Literal

import pytest
from django.utils import timezone
from pytest_django import Settings

from adforge import file_store
from agents.models import ToolCall
from agents.one_agent_filming import FilmScene
from chat.models import Session
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import ModelRequestFailed
from jobs import key_moment, library, real_pictures
from jobs.models import Job, ProducedItem, Product, Scene, SceneStep

from .conftest import MUG_FRONT, picture
from .test_real_pictures import _keep

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("move", ["pull back", "end picture", "archived end picture"])
def test_filming_past_a_cut_edge_records_a_notice(
    move: Literal["pull back", "end picture", "archived end picture"], settings: Settings
) -> None:
    session = Session.objects.create()
    job = Job.objects.create(session=session, product=Product.objects.create(session=session))
    scene = Scene.objects.create(job=job, number=1)
    picture_call = ToolCall.objects.create(
        session=session, agent="producer", tool="use_shop_photo", arguments={}
    )
    start_step = SceneStep.objects.create(
        scene=scene,
        tool_call=picture_call,
        kind=SceneStep.Kind.STARTING_PICTURE,
        status=SceneStep.Status.FINISHED,
    )
    cut = {"real_product_cut": ["left"]}
    start = ProducedItem.objects.create(
        job=job,
        scene=scene,
        step=start_step,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        file="start.png",
        ruling={"real_product": True, **({} if move == "pull back" else cut)},
        sent={"form": cut} if move == "pull back" else {},
    )
    close_frame = None
    end_picture = None
    if move == "pull back":
        settings.TINY_FILM_BLOCK = False
        close = {"key": "close.png", "label": "Close frame"}
        preview = ToolCall.objects.create(
            session=session,
            job=job,
            agent="producer",
            tool="show_close_frame",
            call_id="preview",
            arguments={},
            answer="made",
            finished_at=timezone.now(),
            pictures=[{"key": start.file, "label": "Starting picture"}, close],
        )
        ModelCall.objects.create(
            session=session,
            job=job,
            purpose="produce",
            outcome=ModelCall.Outcome.SUCCEEDED,
            attempt=1,
            handoff={},
            images=[close],
            duration_ms=0,
        )
        close_frame = preview.pk
    else:
        end_step = SceneStep.objects.create(
            scene=scene,
            tool_call=picture_call,
            kind=SceneStep.Kind.END_SCENE_PICTURE,
            status=SceneStep.Status.FINISHED,
        )
        end = ProducedItem.objects.create(
            job=job,
            scene=scene,
            step=end_step,
            kind=ProducedItem.Kind.END_PICTURE,
            file="end.png",
            made_from=start,
        )
        end_picture = end.pk
    tool = FilmScene(
        scene=1,
        description="The light shifts.",
        sounds="Room tone.",
        move="pull back" if close_frame is not None else "action",
        close_frame=close_frame,
        end_picture=end_picture,
    )
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="film",
        call_id="film",
        arguments=tool.model_dump(exclude_unset=True),
    )

    archived = move == "archived end picture"
    with key_moment.replay_archived_clip() if archived else nullcontext():
        assert tool.run(call).startswith("Started filming")

    job.refresh_from_db()
    warned = [row for row in job.ad_warnings if row["kind"] == "cut_photo_filmed_past_edge"]
    assert len(warned) == (0 if archived else 1)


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
    from agents.one_agent_pictures import UseShopPhoto
    from jobs import notices, product_edges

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
