"""Prototype fix 8 (the part fix engine): fake runs through the real save and read path. A
drawn starting picture made through the chat, then `fix_part` on it with every model faked."""

import io
from collections.abc import Callable
from typing import Any

import PIL.Image
import pytest

from adforge import file_store
from agents.scene_agent import part_fix
from agents.scene_agent.draw_starting_picture import DRAW_PURPOSE
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import as_the_product, notices, product_look
from jobs.models import Job, Product

from .conftest import DRAWN_PRODUCT_FOUND, HeldSteps, handoffs
from .test_draw_product_shots import drawn, shot, shots, six_scenes, start_shots  # noqa: F401
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_product_redraw import drawn_start, patterned
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

WIDTH, HEIGHT = 1152, 2048
SMALL = {"left": 0.4, "top": 0.4, "right": 0.6, "bottom": 0.5}  # 230 x 205 px: zoom
BIG = {"left": 0.1, "top": 0.2, "right": 0.9, "bottom": 0.8}  # 922 px: whole


def finder(fake_model: FakeModel, *boxes: dict[str, float]) -> None:
    """The whole-product finder's answers in turn (the last one for every later call)."""
    left = list(boxes)

    def answer(request: Any) -> dict[str, Any]:
        if request.handoff.model_dump().get("searching") == "whole product":
            return {"box": left.pop(0) if len(left) > 1 else left[0]}
        return DRAWN_PRODUCT_FOUND

    fake_model.answer_unscripted(product_look.BOX_PURPOSE, answer)


def picked(fake_model: FakeModel, pick: Callable[[list[int]], int]) -> None:
    fake_model.answer_unscripted(
        part_fix.PICK_PURPOSE, lambda request: {"number": pick(request.handoff.numbers)}
    )


@pytest.fixture
def drawing(fake_model: FakeModel) -> None:
    for purpose in (DRAW_PURPOSE, "draw_product_shot", "draw_product_shot_add"):
        fake_model.draws(purpose, patterned(WIDTH, HEIGHT))
    fake_model.draws(part_fix.WHOLE_PURPOSE, patterned(WIDTH, HEIGHT))
    fake_model.draws(part_fix.PUT_BACK_PURPOSE, patterned(WIDTH, HEIGHT))
    fake_model.draws(part_fix.ZOOM_PURPOSE, patterned(1024, 1024))
    Product.objects.update(longest_side_mm=300)


def drawn_picture(fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps) -> str:
    return drawn_start(fake_model, say, steps, PICTURE_PASSES).file


def show(fix: part_fix.PartFix) -> None:
    print("\nFIX", fix.way, fix.reason, fix.photo, fix.key)
    print("RECORD", {k: v for k, v in fix.record.items() if k != "first_file"})
    for call in ModelCall.objects.filter(
        purpose__in=[
            part_fix.PICK_PURPOSE,
            part_fix.WHOLE_PURPOSE,
            part_fix.ZOOM_PURPOSE,
            part_fix.PUT_BACK_PURPOSE,
        ]
    ).order_by("pk"):
        print("CALL", call.purpose, call.outcome, {k: v for k, v in call.handoff.items()})
    for kind in notices.__dict__.values():
        pass


def size_of(key: str) -> tuple[int, int]:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as made:
        return made.size


@pytest.mark.usefixtures("scene_agent_ready", "drawing")
def test_whole_way_with_the_picked_photo(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    key = drawn_picture(fake_model, say, steps)
    finder(fake_model, BIG)
    picked(fake_model, lambda numbers: numbers[-1])
    job = Job.objects.get()

    fix = part_fix.fix_part(job, key, part="the strap", what="blue, no logo", scene=2)
    show(fix)

    assert fix.way == part_fix.WHOLE and fix.reason == "" and fix.key and fix.key != key
    real = part_fix.candidates(job, "")
    assert fix.photo == real[fix.record["photo"]["number"]]
    assert set(fix.record["photo"]["among"]) == {
        item.number for item in as_the_product.real_photos(job)
    } or len(real) <= len(as_the_product.real_photos(job))
    [whole] = handoffs(part_fix.WHOLE_PURPOSE)
    assert whole["pictures"] == [key, fix.photo]
    assert whole["prompt"] == part_fix.WHOLE_WORDS.format(part="the strap", what="blue, no logo")
    assert whole["moderation"] == "low"
    assert size_of(fix.key) == size_of(key)
    assert not handoffs(part_fix.ZOOM_PURPOSE)


@pytest.mark.usefixtures("scene_agent_ready", "drawing")
def test_zoom_way_with_the_owner_photo(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    key = drawn_picture(fake_model, say, steps)
    finder(fake_model, SMALL)
    job = Job.objects.get()
    owner = as_the_product.real_photos(job)[0].file

    fix = part_fix.fix_part(job, key, part="the clasp", what="round", owner_photo=owner)
    show(fix)

    assert fix.way == part_fix.ZOOM and fix.photo == owner and fix.reason == ""
    assert not handoffs(part_fix.PICK_PURPOSE)
    [zoom] = handoffs(part_fix.ZOOM_PURPOSE)
    [back] = handoffs(part_fix.PUT_BACK_PURPOSE)
    assert zoom["size"] == "1024x1024" and zoom["pictures"][1] == owner
    assert size_of(zoom["pictures"][0]) == (1024, 1024)
    boxed = zoom_cut = fix.record
    assert back["pictures"][1] != key
    with PIL.Image.open(io.BytesIO(file_store.read(back["pictures"][0]))) as red:
        assert red.size == (WIDTH, HEIGHT)
        assert red.convert("RGB").getpixel((0, 0)) != (255, 0, 0)
    assert back["prompt"] == part_fix.PUT_BACK_WORDS
    assert zoom["moderation"] == back["moderation"] == "low"
    assert boxed["across"] < part_fix.ZOOM_LINE and zoom_cut


@pytest.mark.usefixtures("scene_agent_ready", "drawing")
def test_zoom_refused_three_times_falls_back_to_whole(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    key = drawn_picture(fake_model, say, steps)
    finder(fake_model, SMALL)
    picked(fake_model, lambda numbers: numbers[0])
    fake_model.respond(part_fix.ZOOM_PURPOSE, *[BlockedBySafetyFilter("no")] * 3)
    job = Job.objects.get()

    fix = part_fix.fix_part(job, key, part="the clasp", what="round")
    show(fix)

    assert fix.way == part_fix.WHOLE and fix.reason == "" and fix.record["refused"] == 3
    assert len(handoffs(part_fix.WHOLE_PURPOSE)) == 1


@pytest.mark.usefixtures("scene_agent_ready", "drawing")
def test_picker_answers_none(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    key = drawn_picture(fake_model, say, steps)
    finder(fake_model, BIG)
    picked(fake_model, lambda numbers: 0)

    fix = part_fix.fix_part(Job.objects.get(), key, part="the back", what="plain")
    show(fix)

    assert (fix.key, fix.way, fix.reason) == ("", "", part_fix.NO_PHOTO)
    assert not handoffs(part_fix.WHOLE_PURPOSE)


@pytest.mark.usefixtures("scene_agent_ready", "drawing")
def test_size_net_redraws_once_and_keeps_the_closer(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    key = drawn_picture(fake_model, say, steps)
    bigger = {**BIG, "bottom": 0.95}  # 25% taller
    closer = {**BIG, "bottom": 0.85}
    finder(fake_model, BIG, bigger, closer)
    picked(fake_model, lambda numbers: numbers[0])

    fix = part_fix.fix_part(Job.objects.get(), key, part="the strap", what="thin")
    show(fix)

    first, again = handoffs(part_fix.WHOLE_PURPOSE)
    assert again["prompt"].splitlines()[0].startswith("The product must stay exactly its size")
    assert fix.record["kept_try"] == 1 and fix.key == fix.record["tries"][1]


@pytest.mark.usefixtures("scene_agent_ready", "drawing")
def test_not_found(fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps) -> None:
    key = drawn_picture(fake_model, say, steps)
    finder(fake_model, {"left": 0.5, "top": 0.5, "right": 0.5, "bottom": 0.5})
    picked(fake_model, lambda numbers: numbers[0])

    fix = part_fix.fix_part(Job.objects.get(), key, part="the strap", what="thin")

    assert fix.reason == part_fix.NOT_FOUND and fix.key == ""


@pytest.fixture
def azure(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from gateway import gateway

    settings.AZURE_PICTURES_KEY = "azure-key"
    settings.AZURE_PICTURES_BASE_URL = "https://ours.openai.azure.com/openai/v1/"
    monkeypatch.setattr(gateway, "_wait", lambda _: None)


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "azure")
def test_zoom_refused_on_openai_is_drawn_on_azure(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    key = drawn_picture(fake_model, say, steps)
    finder(fake_model, SMALL)
    picked(fake_model, lambda numbers: numbers[0])
    fake_model.respond(part_fix.ZOOM_PURPOSE, *[BlockedBySafetyFilter("no")] * 3)
    drawn_before = len(fake_model.pictures_drawn_on)

    fix = part_fix.fix_part(Job.objects.get(), key, part="the clasp", what="round")
    show(fix)

    assert fix.way == part_fix.ZOOM and fix.reason == "" and fix.record["refused"] == 3
    assert fix.record["drawn_on"] == {
        part_fix.ZOOM_PURPOSE: "azure",
        part_fix.PUT_BACK_PURPOSE: "openai",
    }
    assert fake_model.pictures_drawn_on[drawn_before:] == ["openai"] * 3 + ["azure", "openai"]
    assert not handoffs(part_fix.WHOLE_PURPOSE)
    assert any(
        notices.PART_FIX_DRAWN_ON_AZURE.name == warning.get("kind")
        for warning in notices.warnings_for_ad(Job.objects.get())
    )


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "azure")
def test_zoom_refused_on_both_falls_back_to_whole(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    key = drawn_picture(fake_model, say, steps)
    finder(fake_model, SMALL)
    picked(fake_model, lambda numbers: numbers[0])
    fake_model.respond(part_fix.ZOOM_PURPOSE, *[BlockedBySafetyFilter("no")] * 6)
    drawn_before = len(fake_model.pictures_drawn_on)

    fix = part_fix.fix_part(Job.objects.get(), key, part="the clasp", what="round")
    show(fix)

    assert fix.way == part_fix.WHOLE and fix.reason == "" and fix.record["refused"] == 6
    assert fake_model.pictures_drawn_on[drawn_before:] == ["openai"] * 3 + ["azure"] * 3 + [
        "openai"
    ]
    assert fix.record["drawn_on"] == {part_fix.WHOLE_PURPOSE: "openai"}
