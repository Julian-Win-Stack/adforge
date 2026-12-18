"""PROTOTYPE free fake run for spec #1806 Piece 15 (a customer's head becomes the ad's
person's). Throwaway: this branch is never merged. Two customer pictures with a face are drawn
around, both changed from the same portrait; then a picture whose head the vision model can't
find falls back to Piece 6's words. Also: Replicate's busy answers are waited out. Prints what
each step sent and what the Producer is told."""

import io
from collections.abc import Sequence

import httpx
import numpy as np
import PIL.Image
import pytest

from adforge import file_store
from gateway import replicate_adapter
from gateway.fake import FACE_SWAP, FakeModel
from gateway.types import FaceSwapFailed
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
HEAD = {
    "found": True,
    "left": 30.0,
    "top": 10.0,
    "right": 55.0,
    "bottom": 35.0,
    "product_over_head": True,
    "product_left": 40.0,
    "product_top": 28.0,
    "product_right": 46.0,
    "product_bottom": 35.0,
}


def swaps(pictures: Sequence[bytes]) -> bytes:
    """A head tool that paints its whole picture red, at another size: only the ellipse may
    reach the laid-back picture."""
    with PIL.Image.open(io.BytesIO(pictures[0])) as opened:
        size = (opened.width // 2, opened.height // 2)
    out = io.BytesIO()
    PIL.Image.new("RGB", size, (200, 40, 40)).save(out, format="PNG")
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
    heads = {"answer": HEAD}
    fake_model.answer_unscripted(customer_face.HEAD_PURPOSE, lambda _: heads["answer"])
    monkeypatch.setattr(library_items, "from_customer", lambda item: item.number in (1, 2))
    monkeypatch.setattr(as_the_product, "has_face", lambda job, item: True)
    job = Job.objects.get()
    job.cast = [
        CastMember(
            name="Sam",
            looks="a man in his thirties with short dark hair",
            gender="man",
            voice="calm",
        ).model_dump(exclude_defaults=True)
    ]
    job.save(update_fields=["cast"])
    job.scenes.filter(number=1).update(people=["Sam"])
    portrait = keep_cast_portrait(job, "Sam", file_store.save("sam.png", real_picture()))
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
        scene = job.scenes.get(number=1)
        out.append(f"SCENE 1 PICTURE CURRENT: {scene_pictures.current(scene)}")

    step("1. a customer's picture (library 2)", 2)
    step("2. another customer's picture (library 1)", 1)
    assert [face for face, _ in fake_model.faces_swapped] == [file_store.read(portrait.file)] * 2
    assert ad_cast.portrait(job, "Sam").file == portrait.file  # type: ignore[union-attr]
    out.append(f"TOOL PROMPTS: {fake_model.face_swap_prompts}")
    swapped = [i for i in library_of(job) if isinstance(i.source, FaceSwapped)]
    out.append(f"SWAPPED LIBRARY ITEMS: {[(i.number, i.source) for i in swapped]}")
    # Outside the grown ellipse every pixel is the customer's own.
    with PIL.Image.open(io.BytesIO(file_store.read(swapped[0].file))) as laid:
        laid_pixels = np.asarray(laid.convert("RGB"), np.int16)
    with PIL.Image.open(io.BytesIO(real_picture())) as before:
        own = np.asarray(before.convert("RGB"), np.int16)
    h, w = own.shape[:2]
    outside = np.ones((h, w), bool)
    outside[int(h * 0.05) : int(h * 0.40), int(w * 0.25) : int(w * 0.60)] = False
    changed = np.abs(laid_pixels - own).max(axis=2) > 2
    out.append(f"CHANGED OUTSIDE THE HEAD: {int((changed & outside).sum())} pixels")
    out.append(f"CHANGED INSIDE THE HEAD: {int((changed & ~outside).sum())} pixels")
    product = np.zeros((h, w), bool)
    product[int(h * 0.28) : int(h * 0.35), int(w * 0.40) : int(w * 0.46)] = True
    out.append(f"CHANGED ON THE PRODUCT: {int((changed & product).sum())} pixels")
    assert not (changed & product).any()
    assert not (changed & outside).any()
    with PIL.Image.open(io.BytesIO(file_store.read(swapped[0].file))) as picture:
        picture.save("/tmp/claude-0/proto-customer-face-swapped.png")

    job.product.library.filter(source__came_from="face_swapped").delete()
    fake_model.respond(FACE_SWAP, FaceSwapFailed("Replicate's head redraw failed: flagged"))
    step("3. the tool fails (library 2 again, swap removed)", 2)
    assert len(fake_model.faces_swapped) == 3
    open(OUT, "w").write("\n".join(map(str, out)))


def test_busy_answers_are_waited_out(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter([429, 429, 201])
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path.endswith("/predictions"):
            status = next(answers)
            if status == 429:
                return httpx.Response(429, headers={"retry-after": "1"}, json={})
            return httpx.Response(201, json={"id": "p1", "status": "succeeded", "output": "x"})
        return httpx.Response(200)

    monkeypatch.setattr(replicate_adapter.time, "sleep", lambda _: None)
    monkeypatch.setattr(replicate_adapter, "_download", lambda url: b"picture")
    provider = replicate_adapter.ReplicateProvider()
    provider._client = httpx.Client(
        base_url="https://r.test", transport=httpx.MockTransport(answer)
    )
    made = provider.swap_face(model="m/n", face=b"f", picture=b"p", mask=b"m", prompt="words")
    assert made == b"picture" and len(asked) == 3
    answers = iter([429] * 10)
    with pytest.raises(FaceSwapFailed, match="stayed busy"):
        provider.swap_face(model="m/n", face=b"f", picture=b"p", mask=b"m", prompt="words")
