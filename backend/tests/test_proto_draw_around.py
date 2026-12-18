"""PROTOTYPE free fake run for spec #1806 Piece 6 (draw_around). Throwaway: this branch is
never merged. Prints what the picture model is sent and what the Producer is told."""

import io
from collections.abc import Sequence

import numpy as np
import PIL.Image
import pytest

from adforge import file_store
from gateway.fake import FakeModel
from jobs import draw_around
from jobs.models import ProducedItem

from .conftest import ScriptedProducer, handoffs, results_of
from .test_one_agent_scene_pictures import recent_results
from .test_use_shop_photo_new_place import plain_photo_in_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

SENT = "/mnt/project-files/rogue-wave-dec16/draw-around-6-shops/sent/bf-1-sent.jpg"
AROUND = "a woman sitting at a cafe table by a window, her whole upper body and the room"


def real_picture() -> bytes:
    """The real in-use photo of the by-hand test, cut out of its grey canvas."""
    with PIL.Image.open(SENT) as sent:
        canvas = sent.convert("RGB")
    a = np.asarray(canvas, np.int16)
    ys, xs = np.where(np.abs(a - 128).max(2) > 12)
    box = (int(np.percentile(xs, 1)), int(np.percentile(ys, 1)))
    box += (int(np.percentile(xs, 99)), int(np.percentile(ys, 99)))
    photo = canvas.crop(box).resize(
        (900, round(900 * (box[3] - box[1]) / (box[2] - box[0]))), PIL.Image.Resampling.LANCZOS
    )
    out = io.BytesIO()
    photo.save(out, format="PNG")
    return out.getvalue()


def keeps_in_place(pictures: Sequence[bytes]) -> bytes:
    """A model that keeps the photo where it was laid and fills the grey."""
    with PIL.Image.open(io.BytesIO(pictures[0])) as opened:
        pixels = np.asarray(opened.convert("RGB"), np.int16)
    grey = np.abs(pixels - 128).max(axis=2) < 4
    ys = np.linspace(0, 1, pixels.shape[0], dtype=np.float32)[:, None, None]
    place = np.broadcast_to(
        np.array([90, 120, 150]) * (1 - ys) + np.array([60, 50, 40]) * ys, pixels.shape
    )
    drawn = np.where(grey[..., None], place, pixels).astype(np.uint8)
    out = io.BytesIO()
    PIL.Image.fromarray(drawn).save(out, format="PNG")
    return out.getvalue()


def zooms_out(pictures: Sequence[bytes]) -> bytes:
    """A model that redraws the photo smaller, as a wider shot."""
    kept = PIL.Image.open(io.BytesIO(keeps_in_place(pictures))).convert("RGB")
    small = kept.resize((round(kept.width * 0.7), round(kept.height * 0.7)))
    wide = PIL.Image.new("RGB", kept.size, (70, 60, 50))
    wide.paste(small, ((kept.width - small.width) // 2, (kept.height - small.height) // 3))
    out = io.BytesIO()
    wide.save(out, format="PNG")
    return out.getvalue()


def chat(producer: ScriptedProducer, fake_model: FakeModel, url: str, drawing) -> None:  # type: ignore[no-untyped-def]
    plain_photo_in_chat(producer, fake_model, url, real_picture(), alone="no")
    fake_model.draws(draw_around.PURPOSE, drawing)


def use(producer: ScriptedProducer, **boxes: object) -> str:
    producer.told(
        "Start scene 1 drawn around library picture 2.",
        ("use_shop_photo", {"scene": 1, "library_item": 2, "method": "draw_around"} | boxes),
        "Drawing.",
    )
    return results_of("use_shop_photo")[-1]


@pytest.mark.parametrize("drawing", [keeps_in_place, zooms_out])
def test_draw_around_run(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, drawing
) -> None:  # type: ignore[no-untyped-def]
    chat(producer, fake_model, product_page_url, drawing)
    told = use(producer, around=AROUND, photo_width=55, focus_x=30)
    print("\n=== TOLD AT ONCE ===\n" + told)
    assert told.startswith("Started fitting")
    producer.steps.run_next()
    (sent,) = handoffs(draw_around.PURPOSE)
    print("=== PICTURE MODEL SENT ===\n" + sent["prompt"])
    print("pictures:", len(sent["pictures"]))
    answer = recent_results(fake_model)[-1].text
    print("=== TOLD WHEN MADE ===\n" + answer)
    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    form = (made.sent or {}).get("form")
    print("=== FORM ===", form)
    assert form["how"] == "drawn_around"
    with PIL.Image.open(io.BytesIO(file_store.read(made.file))) as picture:
        picture.save(f"/tmp/claude-0/proto-draw-around-{drawing.__name__}.png")
    if drawing is keeps_in_place:
        assert form["stayed_in_place"] is True
        assert "The picture stayed in place." in answer
    else:
        assert form["stayed_in_place"] is False
        assert "redrew the picture as a wider shot" in answer


def test_blank_around_and_unknown_person_are_refused(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    chat(producer, fake_model, product_page_url, keeps_in_place)
    blank = use(producer, around="  ")
    print("\n=== BLANK AROUND ===\n" + blank)
    assert "Write in around" in blank
    nobody = use(producer, around=AROUND, person="Zed")
    print("=== UNKNOWN PERSON ===\n" + nobody)
    assert "not in this ad's cast" in nobody
    assert not handoffs(draw_around.PURPOSE)


def test_request_words() -> None:
    print("\n=== PLAIN ===\n" + draw_around.request("A hand holds the mug.", AROUND)[0])
    colour = draw_around.ColourChange("mug", "black", "blue", "ref.png")
    print("=== COLOUR + REFERENCE ===\n" + draw_around.request("A mug.", AROUND, colour=colour)[0])
    print(
        "=== NO FACE + PORTRAIT ===\n" + draw_around.request("A wrist.", AROUND, portrait=True)[0]
    )
    print(
        "=== CUSTOMER FACE + COLOUR ===\n"
        + draw_around.request("A face.", AROUND, colour=colour, face_swap=True)[0]
    )
