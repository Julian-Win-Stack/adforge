"""Prototype fix 9: one fake run through the real save and read path, every model faked.
Two product shots drawn from one shop photo each (item 1), the small-product zoom (item 5), the
check shown only the one photo (item 2), the part fix from the shot's photo (item 3), and the
side check refusing a redo (item 6). Prints what each step sent, for reading by eye."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from django.test import override_settings

from agents import part_fix_tool, product_shots
from agents.scene_agent import draw_starting_picture, part_fix
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import side_check
from jobs.models import ProducedItem

from .conftest import HeldSteps, results_of
from .test_bare_first_told_where_it_draws import PRODUCT_FAILS
from .test_draw_product_shots import drawn, shot, six_scenes  # noqa: F401
from .test_owner_says_product_looks_wrong import told
from .test_part_fix_prototype import SMALL, drawing, finder  # noqa: F401
from .test_product_redraw import patterned
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

PEOPLE = "No people. A pale wooden windowsill in soft morning light."


def show(purpose: str) -> list[ModelCall]:
    calls = list(ModelCall.objects.filter(purpose=purpose).order_by("created_at", "id"))
    for call in calls:
        handoff = dict(call.handoff)
        print(f"\n--- {purpose} ({call.outcome})")
        if "prompt" in handoff:
            print("PICTURES:", handoff.get("pictures"))
            print("PROMPT:\n" + str(handoff["prompt"]))
        else:
            print("HANDOFF:", json.dumps(handoff, ensure_ascii=False)[:1500])
    return calls


@pytest.mark.usefixtures("six_scenes", "drawing")
@override_settings(ZOOM_SMALL_AFTER_DRAW=True)
def test_fix9_fake_run(fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps) -> None:
    finder(fake_model, SMALL)
    fake_model.draws(part_fix.SMALL_PURPOSE, patterned(1024, 1024))
    fake_model.draws(part_fix.SMALL_PUT_BACK_PURPOSE, patterned(1152, 2048))
    fake_model.respond("check_scene_picture", PRODUCT_FAILS, PICTURE_PASSES, PICTURE_PASSES)
    drawn(
        fake_model,
        say,
        steps,
        (
            "draw_product_shots",
            {
                "people_place_light": PEOPLE,
                "shots": [shot(1, photo_this_way=1), shot(2, photo_this_way=2)],
            },
        ),
    )
    print("\nDRAW ANSWER:", results_of("draw_product_shots")[-1])
    draws = show(product_shots.SHOT_PURPOSE)
    assert len(draws) == 2
    for call in draws:
        pictures = call.handoff["pictures"]
        # One shop photo first; a later shot also gets the first shot's picture for the room.
        assert pictures[0].startswith("mug-") and not any(
            p.startswith("mug-") for p in pictures[1:]
        ), pictures
        assert product_shots.ONE_PHOTO_PRODUCT in call.handoff["prompt"]
    assert not ModelCall.objects.filter(purpose=product_shots.ADD_PURPOSE).exists()
    show(part_fix.SMALL_PURPOSE)
    show(part_fix.SMALL_PUT_BACK_PURPOSE)
    checks = show("check_scene_picture")
    for call in checks:
        assert len(call.handoff["photos"]) == 1, call.handoff["photos"]
    for picture in ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE):
        form = (picture.sent or {}).get("form", {})
        print(
            "KEPT",
            picture.scene.number if picture.scene else None,
            form.get("start_from"),
            "small_zoom:",
            {k: form.get("small_zoom", {}).get(k) for k in ("across", "kept", "size_off")},
        )

    # The edit hole: an edit of a drawn shot sends its one photo as the only product photo.
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    drawn(
        fake_model,
        say,
        steps,
        ("edit_scene_picture", {"scene": 2, "change": "Move it closer.", "keep": ["sill"]}),
    )
    edits = show(draw_starting_picture.DRAW_PURPOSE)
    assert edits, results_of("edit_scene_picture")[-1]
    sent = edits[-1].handoff["pictures"]
    assert [p for p in sent[1:] if p.startswith("mug-")] == ["mug-side.png"], sent
    edited = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).latest("pk")
    products = [p for p in edited.sent["photos"] if p.get("library_number") is not None]
    assert [p["library_number"] for p in products] == [2], edited.sent["photos"]
    assert len(show("check_scene_picture")[-1].handoff["photos"]) == 1

    # Item 3: the part fix redraws from the shot's own photo, short words, checked on it.
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    told(
        fake_model,
        say,
        "Fix the handle.",
        (part_fix_tool.TOOL, {"scene": 1, "part": "the handle (library photo 2)", "what": "x"}),
    )
    steps.run_held()
    fixed = results_of(part_fix_tool.TOOL)[-1]
    print("\nPART FIX ANSWER:", fixed[:600])
    assert not ModelCall.objects.filter(purpose=part_fix.PICK_PURPOSE).exists()
    zooms = show(part_fix.ZOOM_PURPOSE)
    assert zooms and "library" not in zooms[-1].handoff["prompt"]
    last_check = show("check_scene_picture")[-1]
    assert len(last_check.handoff["photos"]) == 1

    # Item 6: a redo whose camera sees a side the photo does not show is refused, free.
    fake_model.respond(
        side_check.PURPOSE,
        {
            "photo_shows": "the front",
            "shot_needs": "the back",
            "unseen_side": True,
            "why": "The photo shows only the front",
        },
    )
    before = ModelCall.objects.filter(purpose=product_shots.SHOT_PURPOSE).count()
    told(
        fake_model,
        say,
        "Show the back.",
        ("draw_product_shots", {"redo": [{"scene": 2, "change": "Seen from behind."}]}),
    )
    steps.run_held()
    refused = results_of("draw_product_shots")[-1]
    print("\nSIDE REFUSAL:", refused)
    assert refused.startswith("Refused") and "real photos by side" in refused
    assert ModelCall.objects.filter(purpose=product_shots.SHOT_PURPOSE).count() == before
