"""Throwaway free fake run for spec #1806 Piece 20 (polish a kept phone snap); prototype only.

Through the chat, every paid service faked: library photos 2, 3 and 4 failed the on-screen
check. 2's product is measured over the polish line, 3's under it, 4's not measured (the
finder fails). Prints what the Producer reads at each step to PIECE20_OUT."""

import os
from typing import Any

import pytest

from adforge import file_store
from gateway.fake import FakeModel
from jobs import notices, on_screen_check, photo_polish, product_look, real_pictures
from jobs.library import library_of
from jobs.models import Job, ProducedItem, Scene

from .conftest import ScriptedProducer, recorded, results_of
from .conftest import picture as make_picture
from .test_close_frame_sharpening import _shop_photo_in_chat
from .test_one_agent_scene_pictures import recent_results
from .test_real_product_film_block import CROP, FOUND

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]
OUT = os.environ.get("PIECE20_OUT", "/tmp/piece20-fake-run.txt")
SNAPSHOT = "casual family snapshot"


def test_piece_20_fake_run(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: Any,
    session_id: str,
) -> None:
    out: list[str] = []
    _shop_photo_in_chat(producer, fake_model, product_page_url, make_picture(1200, 1600, (9, 1, 1)))
    job = Job.objects.get()
    numbers = sorted(item.number for item in library_of(job))
    out.append(f"library numbers: {numbers}")
    over, under, unmeasured, not_there = 2, 3, 4, 5
    files = {
        not_there: file_store.save("not-there.png", make_picture(1200, 1600, (2, 2, 2))),
        under: file_store.save("under.png", make_picture(1200, 1600, (1, 2, 3))),
        unmeasured: file_store.save("unmeasured.png", make_picture(1200, 1600, (3, 2, 1))),
    }
    for number, file in files.items():
        row = job.product.library.get(number=over)
        row.pk = None
        row.number = number
        row.file = file
        row.save()
    numbers = sorted(item.number for item in library_of(job))
    out.append(f"library numbers after copies: {numbers}")
    for number in (over, under, unmeasured, not_there):
        job.product.library.filter(number=number).update(
            on_screen=on_screen_check.FAILS, on_screen_note=SNAPSHOT
        )
    by_file = {item.file: item.number for item in library_of(job)}

    def finder(request: Any) -> dict[str, Any]:
        number = by_file.get(request.images[-1].key)
        if number == over:
            return {"box": {"left": 0.3, "top": 0.3, "right": 0.55, "bottom": 0.4875}}
        if number == under:
            return {"box": {"left": 0.5, "top": 0.5, "right": 0.6667, "bottom": 0.625}}
        if number == not_there:
            return {"box": {"left": 0.5, "top": 0.5, "right": 0.5, "bottom": 0.5}}
        if number == unmeasured:
            raise RuntimeError("finder down")
        return FOUND

    fake_model.answer_unscripted(product_look.BOX_PURPOSE, finder)
    # Piece 21: the side look, faked: "same" lists the first photo, "none" lists none,
    # "fail" raises.
    side = {"mode": "same", "asked": []}

    def look(request: Any) -> dict[str, Any]:
        labels = [image.label for image in request.images]
        side["asked"].append(labels)
        if side["mode"] == "fail":
            raise RuntimeError("look down")
        if side["mode"] == "none":
            return {"numbers": []}
        return {"numbers": [int(labels[1].split()[-1])]}

    fake_model.answer_unscripted(photo_polish.SIDE_PURPOSE, look)
    out.append("=== A. the real-picture list ===")
    listed = real_pictures.list_for(job)
    out.append(listed)
    open(OUT, "w").write("\n".join(map(str, out)))
    assert photo_polish.KEPT_LINE in listed
    assert "only 200 real pixels across" in listed and "too few to polish" in listed
    assert photo_polish.TOO_SMALL_LINE in listed

    out.append("=== B. per-shot line, photo_this_way = 3 (under the line) ===")
    scene = Scene.objects.get(job=job, number=1)
    Scene.objects.filter(pk=scene.pk).update(photo_this_way=str(under))
    scene.refresh_from_db()
    out.append(real_pictures.before_pictures(job, [scene]))
    Scene.objects.filter(pk=scene.pk).update(photo_this_way="")

    out.append("=== C. use_shop_photo crop on 3 (under: must refuse) ===")
    producer.told("Use it.", ("use_shop_photo", {**CROP, "library_item": under}), "Ok.")
    refused = results_of("use_shop_photo")[-1]
    out.append(refused)
    assert refused.startswith("Refused") and "too few for the polish" in refused

    out.append("=== C2. use_shop_photo crop on 5 (finder: not there, must refuse) ===")
    producer.told("Use 5.", ("use_shop_photo", {**CROP, "library_item": not_there}), "Ok.")
    refused = results_of("use_shop_photo")[-1]
    out.append(refused)
    assert refused.startswith("Refused") and "can't be made out in it" in refused
    Scene.objects.filter(pk=scene.pk).update(photo_this_way=str(not_there))
    scene.refresh_from_db()
    out.append(real_pictures.before_pictures(job, [scene]))
    Scene.objects.filter(pk=scene.pk).update(photo_this_way="")

    out.append("=== D. use_shop_photo crop on 2 (over: polished) ===")
    edits_before = len(fake_model.edits_asked)
    producer.told("Use the shop photo for the scene.", ("use_shop_photo", CROP), "Fitting.")
    if producer.steps.held:
        producer.steps.run_next()
    made = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).latest("pk")
    answer = recent_results(fake_model)[-1].text
    out.append(f"edits asked: {fake_model.edits_asked[edits_before:]}")
    out.append(f"polish request: {fake_model.edits_sent[-1][0]}")
    out.append(f"pictures sent to the polish: {len(fake_model.edits_sent[-1][1])}")
    out.append(f"form: {(made.sent or {}).get('form')}")
    out.append(f"answer tail: {answer[-1600:]}")
    form = (made.sent or {})["form"]
    assert form["polished_from"] == over and form["unpolished_file"] != made.file
    assert photo_polish.POLISHED.format(number=over, reason=SNAPSHOT) in answer
    assert photo_polish.SCENE_POLISHED.format(scene=1, number=over) in answer
    out.append(f"side look saw: {side['asked'][-1]}")
    assert "show the same side" in fake_model.edits_sent[-1][0] or (
        "Image 2 shows the same side" in fake_model.edits_sent[-1][0]
    )
    assert photo_polish.NO_SIDE_TOLD not in answer

    out.append("=== E. use_shop_photo crop on 1 (passed the check: untouched) ===")
    edits_before = len(fake_model.edits_asked)
    producer.told("Use photo 1.", ("use_shop_photo", {**CROP, "library_item": 1}), "Fitting.")
    if producer.steps.held:
        producer.steps.run_next()
    again = recent_results(fake_model)[-1].text
    out.append(f"edits asked: {fake_model.edits_asked[edits_before:]}")
    out.append(f"answer tail: {again[-900:]}")
    assert all(p != photo_polish.PURPOSE for p, _ in fake_model.edits_asked[edits_before:])
    assert "polished" not in again

    out.append("=== F. use_shop_photo draw_around on 4 (not measured: polished) ===")
    side["mode"] = "none"
    edits_before = len(fake_model.edits_asked)
    producer.told(
        "Draw around 4.",
        (
            "use_shop_photo",
            {"scene": 1, "library_item": unmeasured, "method": "draw_around", "around": "a park"},
        ),
        "Drawing.",
    )
    if producer.steps.held:
        producer.steps.run_next()
    around = recent_results(fake_model)[-1].text
    out.append(f"edits asked: {fake_model.edits_asked[edits_before:]}")
    out.append(f"answer tail: {around[-1500:]}")
    assert photo_polish.POLISHED.format(number=unmeasured, reason=SNAPSHOT) in around
    out.append(f"polish request: {fake_model.edits_sent[-1][0]}")
    assert photo_polish.NO_SIDE_SENTENCE in fake_model.edits_sent[-1][0]
    assert photo_polish.NO_SIDE_TOLD in around

    out.append("=== G. use_shop_photo crop on 2 again, side look fails ===")
    side["mode"] = "fail"
    producer.told("Again.", ("use_shop_photo", CROP), "Fitting.")
    if producer.steps.held:
        producer.steps.run_next()
    failed_look = recent_results(fake_model)[-1].text
    prompt = fake_model.edits_sent[-1][0]
    out.append(f"polish request: {prompt}")
    out.append(f"pictures sent: {len(fake_model.edits_sent[-1][1])}")
    assert "same side" not in prompt and "None of these photos" not in prompt
    assert photo_polish.POLISHED.format(number=over, reason=SNAPSHOT) in failed_look
    assert photo_polish.NO_SIDE_TOLD not in failed_look

    out.append("=== notices ===")
    for kind in (
        notices.PHOTO_POLISHED,
        notices.POLISH_NOT_MADE,
        notices.POLISH_SIDE_NOT_LOOKED,
        notices.POLISH_TOO_FEW_PIXELS_REFUSED,
        notices.ON_SCREEN_FAILED_STARTS_SHOT,
    ):
        for level, text in recorded(api, session_id, kind=kind.name):
            out.append(f"{kind.name} {level}: {text[:300]}")
    open(OUT, "w").write("\n".join(map(str, out)))
