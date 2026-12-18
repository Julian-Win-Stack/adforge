"""Throwaway free fake run for spec #1806 Piece 13 (the cut-off fix); prototype only.

Through the chat, every paid service faked: library photo 2 is marked as cutting the product
off at the top and left. Prints what the Producer reads at each step to PIECE13_OUT."""

import os
from typing import Any

import pytest

from agents.scene_agent import small_in_frame
from gateway.fake import FakeModel
from jobs import library_items, notices, product_edges, real_pictures
from jobs.library import library_of
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .conftest import ScriptedProducer, recorded, results_of
from .test_close_frame_sharpening import EXTEND
from .test_real_product_film_block import CROP, filmed, fitted

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]
OUT = os.environ.get("PIECE13_OUT", "/tmp/piece13-fake-run.txt")
CUT = {"edges_cut": ["top", "left"], "whole_product": False}
WHOLE = {"edges_cut": [], "whole_product": True}


def _marks(fake_model: FakeModel, cut_numbers: set[int]) -> None:
    def answer(request: Any) -> dict[str, Any]:
        job = Job.objects.get()
        key = request.images[0].key
        item = next(i for i in library_of(job) if i.file == key)
        return CUT if item.number in cut_numbers else WHOLE

    fake_model.answer_unscripted(product_edges.PURPOSE, answer)


def test_piece_13_fake_run(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: Any,
    session_id: str,
) -> None:
    out: list[str] = []
    _marks(fake_model, {2})
    # F. crop of the cut-off photo: marked as the real product even though the finder misses it.
    made, answer = fitted(
        producer,
        fake_model,
        product_page_url,
        found={"box": {"left": 0.5, "top": 0.5, "right": 0.5, "bottom": 0.5}},
        fit=CROP,
    )
    job = Job.objects.get()
    out.append("=== LIBRARY ===")
    for item in library_of(job):
        out.append(
            f"{item.number} real={library_items.is_original_shop_photo(item)} :: {item.label}"
        )
    out.append("=== A. the real-picture list ===")
    out.append(real_pictures.list_for(job))
    scene = Scene.objects.get(job=job, number=1)
    Scene.objects.filter(pk=scene.pk).update(photo_this_way="2")
    scene.refresh_from_db()
    out.append("=== B. per-shot line, photo_this_way = 2 (cut off) ===")
    out.append(real_pictures.before_pictures(job, [scene]))
    out.append("=== C. around_picture on 2 ===")
    from agents import one_agent_scenes

    item, why = one_agent_scenes.around_picture(scene, 2, "", None)
    out.append(f"item={item} why={why!r}")
    out.append(one_agent_scenes.record_not_laid(scene, 2, why))
    out.append("=== F. crop of 2: ruling and answer ===")
    out.append(f"ruling={made.ruling}")
    out.append(f"answer={answer[-700:]}")
    assert small_in_frame.cut_off(made.ruling)
    assert small_in_frame.CUT_FILM_FACT in answer
    out.append("=== G1. film with move action (must refuse) ===")
    refused = filmed(producer, move="action")
    out.append(refused)
    assert refused.startswith("Refused") and small_in_frame.CUT_REFUSAL in refused
    out.append("=== G2. film with a push in ===")
    pushed = filmed(producer, move="push in")
    out.append(pushed[:400])
    out.append(f"film steps: {SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).count()}")
    out.append("=== D. use_shop_photo draw_around on 2 (must refuse) ===")
    producer.told(
        "Draw around it.",
        (
            "use_shop_photo",
            {"scene": 1, "library_item": 2, "method": "draw_around", "around": "a kitchen"},
        ),
        "Ok.",
    )
    refused_around = results_of("use_shop_photo")[-1]
    out.append(refused_around)
    assert refused_around.startswith("Refused") and "Nothing was drawn or charged" in refused_around
    out.append("=== E. use_shop_photo extend on 2 (top cut, must refuse) ===")
    producer.told("Extend it.", ("use_shop_photo", EXTEND), "Ok.")
    refused_extend = results_of("use_shop_photo")[-1]
    out.append(refused_extend)
    assert refused_extend.startswith("Refused") and "extended" in refused_extend
    out.append("=== notices ===")
    for kind in (
        notices.CUT_OFF_NOT_DRAWN_AROUND,
        notices.CUT_OFF_PAINT_REFUSED,
        notices.TINY_FILM_BLOCKED,
    ):
        for level, text in recorded(api, session_id, kind=kind.name):
            out.append(f"{kind.name} {level}: {text[:300]}")
    out.append(
        f"starting pictures: {ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).count()}"
    )
    open(OUT, "w").write("\n".join(map(str, out)))
