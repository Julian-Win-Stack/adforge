"""Throwaway free fake run for spec #1806 Piece 14 (the colour look); prototype only.

Library photo 2 (green) drawn around for an ad whose colour is red: the colour look's answer
decides whether code asks the picture model to change the colour."""

import os
from typing import Any

import pytest

from agents.scene_agent import silent
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs import colour_look, draw_around
from jobs.models import ProducedItem

from .conftest import ScriptedProducer, picture, recorded, results_of
from .test_close_frame_sharpening import _shop_photo_in_chat
from .test_proto_draw_around import keeps_in_place

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]
OUT = os.environ.get("PIECE14_OUT", "/tmp/piece14-fake-run.txt")


@pytest.mark.parametrize("answer", ["same", "different", "not_sure", "fails"])
def test_piece_14_fake_run(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
    api: Any,
    session_id: str,
    answer: str,
) -> None:
    monkeypatch.setattr(silent.cut_and_send, "planned_colour", lambda _: "red")
    _shop_photo_in_chat(producer, fake_model, product_page_url, picture(1200, 1600, (90, 110, 130)))

    if answer == "fails":
        fake_model.respond(
            colour_look.PURPOSE, *[colour_look.ModelRequestFailed("fake 500") for _ in range(1)]
        )
    else:
        fake_model.answer_unscripted(colour_look.PURPOSE, lambda _: {"colour": answer})
    fake_model.draws(draw_around.PURPOSE, keeps_in_place)
    producer.told(
        "Draw around it.",
        (
            "use_shop_photo",
            {"scene": 1, "library_item": 2, "method": "draw_around", "around": "a kitchen"},
        ),
        "Ok.",
    )
    if producer.steps.held:
        producer.steps.run_next()
    made = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).last()
    asked = ModelCall.objects.filter(purpose=draw_around.PURPOSE).last()
    looks = ModelCall.objects.filter(purpose=colour_look.PURPOSE)
    prompt = str(asked.handoff.get("prompt")) if asked else ""
    out = [
        f"=== look answer: {answer} ===",
        f"looks asked: {looks.count()} handoff={looks.last().handoff if looks.exists() else None}",
        f"colour change in request: {'colour' in prompt.lower() and 'change' in prompt.lower()}",
        f"colour_changed_to: {(made.sent or {}).get('form', {}).get('colour_changed_to') if made else None}",
        f"request: {prompt[:600]}",
        f"answer: {results_of('use_shop_photo')[-1][-500:]}",
    ]
    out += [f"notice {lvl}: {t}" for lvl, t in recorded(api, session_id, kind="colour_kept_unsure")]
    changed = (made.sent or {}).get("form", {}).get("colour_changed_to") if made else None
    assert (changed == "red") == (answer == "different")
    with open(OUT, "a") as f:
        f.write("\n".join(out) + "\n")
