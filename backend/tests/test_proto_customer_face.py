"""PROTOTYPE free fake run for spec #1806 Piece 11 (a customer's face). Throwaway: this branch
is never merged. A customer's picture with a face is drawn around three times: first (only the
face changes, the portrait is drawn again from it), the same picture again (laid as swapped,
nothing redrawn), and another customer's picture (swapped from the new portrait, the head
redrawn by the words). Prints what each step sent and what the Producer is told."""

import io
from collections.abc import Sequence

import numpy as np
import PIL.Image
import pytest

from adforge import file_store
from gateway.fake import FACE_SWAP, FakeModel
from jobs import as_the_product, customer_face, draw_around, library_items, scene_pictures
from jobs import cast as ad_cast
from jobs.library import FaceSwapped, library_of
from jobs.models import Job, ProducedItem
from jobs.plan_form import CastMember
from jobs.work import keep_cast_portrait

from .conftest import ScriptedProducer, handoffs, results_of
from .test_one_agent_scene_pictures import recent_results
from .test_proto_draw_around import AROUND, keeps_in_place, real_picture
from .test_use_shop_photo_new_place import plain_photo_in_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]
OUT = "/tmp/claude-0/proto-customer-face.txt"


def swaps(pictures: Sequence[bytes]) -> bytes:
    """A face swap that marks a square where the face is, and changes nothing else."""
    with PIL.Image.open(io.BytesIO(pictures[0])) as opened:
        pixels = np.asarray(opened.convert("RGB")).copy()
    h, w = pixels.shape[:2]
    pixels[h // 8 : h // 4, w // 3 : w // 2] = (200, 40, 40)
    out = io.BytesIO()
    PIL.Image.fromarray(pixels).save(out, format="PNG")
    return out.getvalue()


def use(producer: ScriptedProducer, item: int) -> str:
    producer.told(
        f"Start scene 1 drawn around library picture {item}.",
        (
            "use_shop_photo",
            {
                "scene": 1,
                "library_item": item,
                "method": "draw_around",
                "around": AROUND,
                "person": "Sam",
            },
        ),
        "Drawing.",
    )
    told = results_of("use_shop_photo")[-1]
    assert told.startswith("Started"), told
    producer.steps.run_next()
    return told


def test_customer_face(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out: list[str] = []
    plain_photo_in_chat(producer, fake_model, product_page_url, real_picture(), alone="no")
    fake_model.draws(draw_around.PURPOSE, keeps_in_place)
    fake_model.draws(FACE_SWAP, swaps)
    monkeypatch.setattr(library_items, "from_customer", lambda item: item.number in (1, 2))
    monkeypatch.setattr(as_the_product, "has_face", lambda job, item: True)
    job = Job.objects.get()
    job.cast = [
        CastMember(
            name="Sam", looks="a man in his thirties with short dark hair", gender="man", voice="calm"
        ).model_dump(exclude_defaults=True)
    ]
    job.save(update_fields=["cast"])
    job.scenes.filter(number=1).update(people=["Sam"])
    first_portrait = keep_cast_portrait(job, "Sam", file_store.save("sam.png", real_picture()))
    # Library picture 1 becomes a second customer's picture.
    second = file_store.save("c2.png", real_picture())
    one = next(item.source for item in library_of(job) if item.number == 1)
    job.product.library.filter(number=1).update(file=second, alone="no")
    job.product.photos.filter(position=one.photo).update(file=second)  # type: ignore[union-attr]

    def step(title: str, item: int) -> None:
        told = use(producer, item)
        answer = recent_results(fake_model)[-1].text
        out.append(f"=== {title} ===\nTOLD AT ONCE: {told}\nTOLD WHEN MADE: {answer}")
        sent = handoffs(draw_around.PURPOSE)[-1]
        out.append(f"PICTURE MODEL WORDS: {sent['prompt']}")
        out.append(f"PICTURES SENT: {len(sent['pictures'])}")
        made = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).last()
        assert made is not None
        out.append(f"FORM: {(made.sent or {}).get('form')}")
        out.append(f"PORTRAIT NOW: {ad_cast.portrait(job, 'Sam').file}")
        scene = job.scenes.get(number=1)
        out.append(f"SCENE 1 PICTURE CURRENT: {scene_pictures.current(scene)}")
        out.append(f"MISMATCH: {scene_pictures.mismatch(made, scene)!r}")

    step("1. first customer picture (library 2)", 2)
    portrait = ad_cast.portrait(job, "Sam")
    assert portrait is not None and portrait.file != first_portrait.file
    behind = customer_face.drawn_from(job, portrait.file)
    assert behind is not None
    swapped_pictures = [i for i in library_of(job) if isinstance(i.source, FaceSwapped)]
    out.append(f"SWAPPED LIBRARY ITEMS: {[(i.number, i.source) for i in swapped_pictures]}")
    out.append(f"FACE SWAPS SENT: {len(fake_model.faces_swapped)}")
    portrait_calls = handoffs(customer_face.PORTRAIT_PURPOSE)
    out.append(f"PORTRAIT REDRAW WORDS: {portrait_calls[-1]['prompt']}")
    out.append(f"PORTRAIT REDRAW SIZE: {portrait_calls[-1].get('size')}")
    with PIL.Image.open(io.BytesIO(file_store.read(behind))) as picture:
        picture.save("/tmp/claude-0/proto-customer-face-swapped.png")

    step("2. the same picture again (as a redo would)", 2)
    assert len(fake_model.faces_swapped) == 1
    assert len(handoffs(customer_face.PORTRAIT_PURPOSE)) == 1

    step("3. another customer's picture (library 1)", 1)
    assert len(fake_model.faces_swapped) == 2
    assert fake_model.faces_swapped[-1][0] == file_store.read(portrait.file)
    assert len(handoffs(customer_face.PORTRAIT_PURPOSE)) == 1
    out.append(f"PORTRAIT STILL THE FIRST REDRAW: {ad_cast.portrait(job, 'Sam').file}")
    chat_pictures = [
        a.file
        for m in job.session.messages.all()
        for a in m.attachments.all()
        if a.file == portrait.file
    ]
    out.append(f"NEW PORTRAIT SHOWN IN CHAT: {bool(chat_pictures)}")
    open(OUT, "w").write("\n".join(map(str, out)))
