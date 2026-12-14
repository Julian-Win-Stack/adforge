"""Prototype agent hands (agents/workbench.py): the free fake run through the chat. A pasted
picture's answer carries its close-up; run_python runs code on the shot's files in a child
process; use_workbench_picture keeps the workbench picture with the shop photo's pixels laid by
code. Every paid service faked; the child's code uses only free steps."""

import json

import cv2
import numpy as np
import pytest

from agents import workbench
from jobs import new_place
from jobs.models import ProducedItem

from .conftest import ScriptedProducer, results_of
from .test_real_product_in_scene import in_chat, made, picture_of
from .test_real_product_whole_flow import (
    LAID_PX,
    MM,
    draws_copy,
    product_photo,
    relighting,  # noqa: F401
    true_size_next_to_the_person,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

CODE = """
import json
ctx = json.load(open("context.json"))
photo = bench.load("app-photo.png"); body = bench.cut_out("app-photo")
scene = bench.load("drawing.png")
mine = bench.paste(photo, body, scene, ctx["matrix"])
bench.save(mine, "mine.png")
bench.show(bench.side_by_side(bench.load("app.png"), mine), "app | mine")
kept_matrix = ctx["matrix"]
print("pasted", photo.shape, int((body > 0).sum()))
def twice(x):
    return 2 * x
"""


def test_the_producer_fixes_a_paste_on_its_workbench_and_hands_it_back(
    producer: ScriptedProducer, relighting, product_page_url: str, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(workbench, "ROOT", tmp_path / "bench")
    fake_model = relighting
    in_chat(producer, fake_model, product_page_url, product_photo(), mm=MM)
    fake_model.draws(new_place.PURPOSE, draws_copy())
    true_size_next_to_the_person(fake_model, 0.75 * LAID_PX)
    told, answer = made(producer, fake_model)
    start = picture_of()
    print("\n--- use_shop_photo answer ---\n", answer)
    assert "close-up of the product" in answer
    assert (start.sent or {}).get("close_up")

    producer.told("Fix it.", ("run_python", {"scene": 1, "code": CODE}), "Looking.")
    ran = results_of("run_python")[-1]
    print("\n--- run_python ---\n", ran)
    assert "pasted" in ran and "ERROR" not in ran
    producer.told("Again.", ("run_python", {"scene": 1, "code": "print(kept_matrix, twice(1), json.dumps(2))"}), "Looking.")
    print("\n--- run_python 2 ---\n", results_of("run_python")[-1])
    assert "ERROR" not in results_of("run_python")[-1]

    folder = workbench.folder_for(start.scene, start)
    ctx = json.loads((folder / "context.json").read_text())
    producer.told(
        "Use it.",
        (
            "use_workbench_picture",
            {
                "scene": 1,
                "file": "mine.png",
                "what_was_wrong": "test",
                "pieces": [{"photo": "app-photo", "mask": "app-photo-cutout.png", "matrix": ctx["matrix"]}],
            },
        ),
        "Done.",
    )
    back = results_of("use_workbench_picture")[-1]
    print("\n--- use_workbench_picture ---\n", back)
    new = picture_of()
    assert new.pk != start.pk
    form = (new.sent or {})["form"]
    assert form["workbench"] and form["pieces"][0]["photo"] == "app-photo"
    assert "close-up" in back
    # The saved picture's product is the photo's own pixels where the record says.
    from adforge import file_store

    saved = cv2.imdecode(np.frombuffer(file_store.read(new.file), np.uint8), 1).astype(np.float32)
    m = np.asarray(ctx["matrix"], np.float64)
    own = cv2.warpAffine(cv2.imread(str(folder / "app-photo.png")), m, (1080, 1920)).astype(np.float32)
    mask = cv2.warpAffine(cv2.imread(str(folder / "app-photo-cutout.png"), 0), m, (1080, 1920))
    inside = cv2.erode((mask > 127).astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    detail = lambda p: p - cv2.GaussianBlur(p, (0, 0), 3)  # noqa: E731
    diff = float(np.abs(detail(saved) - detail(own))[inside].mean())
    print("fine detail difference inside the product:", diff, "pixels", int(inside.sum()))
    assert inside.sum() > 1000 and diff < 2.0

    producer.told(
        "None.",
        ("use_workbench_picture", {"scene": 1, "file": "none", "what_was_wrong": "x", "reason": "y"}),
        "Ok.",
    )
    assert "Noted" in results_of("use_workbench_picture")[-1]
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).count() == 2
