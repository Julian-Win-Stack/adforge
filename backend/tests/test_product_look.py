"""The look line (jobs.product_look): written once per product from its real photos, shown on
the Product card, and added by code to every drawing of the product. Outside calls faked."""

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.one_agent_scenes import LOOK_FACT
from agents.scene_prompts import PRODUCT_DESIGN_LINE
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import ModelRequest, UnusableReply
from jobs import notices, product_card, product_look
from jobs.models import Job, LibraryItem, ProducedItem, Product

from .conftest import (
    LOOK_WRITTEN,
    READABLE,
    HeldSteps,
    handoffs,
    recorded,
    told_text,
)
from .test_one_agent_scene_pictures import FIRST_DESCRIPTION, draw, saved_plan  # noqa: F401
from .test_producer_page import reading
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

LOOK = product_look.joined(product_look.LookParts.model_validate(LOOK_WRITTEN))
LOOK_START = product_look.DRAWING_LINE.split("{", 1)[0]


def drawn_prompt(purpose: str = "draw_scene_picture") -> str:
    return str(handoffs(purpose)[-1]["prompt"])


def drawing_line() -> str:
    return product_look.DRAWING_LINE.format(look=Product.objects.get().product_look)


# --- Written once, from the page's real photos -------------------------------------------------


@pytest.mark.usefixtures("producer_starts_page_read")
def test_reading_a_page_writes_the_look_line_from_its_real_photos_and_the_card_shows_it(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond("check_page", READABLE)
    reading(fake_model, product_page_url)
    say(f"Make an ad for {product_page_url}")
    product = _settled()

    assert product.product_look_status == product_look.READY
    assert product.product_look == LOOK
    assert product.product_look.startswith("A round stoneware mug with one loop handle. Parts: ")
    labels = [f"{label}:" for label in product_look.PART_LABELS.values()]
    shown = [label for label in labels if label in product.product_look]
    assert shown == labels[:-1]
    assert [product.product_look.index(label) for label in shown] == sorted(
        product.product_look.index(label) for label in shown
    )
    # The twelfth part was empty, so it adds nothing.
    assert product_look.PART_LABELS["anything_else"] not in product.product_look
    parts = product_look.saved_parts(product)
    assert parts is not None and parts.model_dump() == {
        name: LOOK_WRITTEN[name] for name in product_look.LookParts.model_fields
    }

    [written] = ModelCall.objects.filter(purpose=product_look.PURPOSE)
    real = product_look.real_photos(Job.objects.get())
    labels_sent = [image["label"] for image in written.images]
    assert labels_sent[-1].startswith("Measuring cut (library photo ")
    assert all(label.startswith("Library photo ") for label in labels_sent[:-1])
    assert 1 <= len(labels_sent) - 1 <= product_look.MOST_PHOTOS
    assert len(labels_sent) - 1 == len(real)
    assert written.handoff["real_size"] == product.real_size
    assert "Hand-thrown, holds 350 ml" in written.handoff["page_text"]
    assert written.job_id is not None and written.tool_call_id is None
    assert catalog_model(product_look.PURPOSE) == catalog_model(product_look.MEASURE_PURPOSE)

    fake_model.respond("produce", turn(says="I see the product."))
    say("What do you know about the product?")
    told = told_text(handoffs("produce")[-1])
    assert product_card.LOOK_LINE.format(look=LOOK) in told


def catalog_model(purpose: str) -> str:
    from gateway.catalog import MODEL_FOR_PURPOSE

    assert MODEL_FOR_PURPOSE[purpose] == "gpt-6.2-sol"
    return MODEL_FOR_PURPOSE[purpose]


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_failed_measuring_pick_still_writes_the_look_line_from_the_first_real_photo_whole(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(_: Any) -> dict[str, Any]:
        raise UnusableReply("The picker couldn't answer.", input_tokens=1, output_tokens=1)

    fake_model.answer_unscripted(product_look.MEASURE_PURPOSE, refuse)
    fake_model.respond("check_page", READABLE)
    reading(fake_model, product_page_url)
    say(f"Make an ad for {product_page_url}")
    product = _settled()

    assert product.product_look == LOOK
    [written] = ModelCall.objects.filter(purpose=product_look.PURPOSE)
    first = written.images[0]["label"].removeprefix("Library photo ")
    assert written.images[-1]["label"].startswith(f"Measuring photo (library photo {first}, whole")
    [(_, text)] = recorded(api, session_id, kind=notices.PRODUCT_LOOK_FALLBACK.name)
    assert "The picker couldn't answer." in text


# --- Added to every drawing of the product -----------------------------------------------------


@pytest.mark.usefixtures("saved_plan")
def test_a_product_shot_carries_the_look_line_after_the_producers_words(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")
    assert LOOK_FACT in next(
        tool.description
        for tool in fake_model.turns_taken[0].tools
        if tool.name == "draw_scene_picture"
    )
    steps.run_held()

    # A product read before the look line existed gets it at its first product drawing.
    assert Product.objects.get().product_look_status == product_look.READY
    prompt = drawn_prompt()
    assert prompt.index(FIRST_DESCRIPTION) < prompt.index(drawing_line())
    assert prompt.index(drawing_line()) < prompt.index(PRODUCT_DESIGN_LINE)

    fake_model.respond(
        "produce",
        turn(
            calls=[("edit_scene_picture", {"scene": 1, "change": "Move the mug left.", "keep": []})]
        ),
    )
    say("Move the mug to the left.")
    steps.run_held()
    edited = drawn_prompt()
    assert len(handoffs("draw_scene_picture")) == 2
    assert edited.index("Move the mug left.") < edited.index(drawing_line())

    fake_model.respond(
        "produce",
        turn(
            calls=[("make_end_picture", {"scene": 1, "change": "The mug is lifted.", "keep": []})]
        ),
    )
    say("Make its end picture.")
    steps.run_held()
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.END_PICTURE).exists()
    assert drawing_line() in drawn_prompt("make_end_picture")
    assert ModelCall.objects.filter(purpose=product_look.PURPOSE).count() == 1


@pytest.mark.usefixtures("saved_plan")
def test_a_scene_that_shows_no_product_gets_no_look_line(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    Job.objects.update(product_photos=[])
    LibraryItem.objects.update(kind="how-to")
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")
    steps.run_held()

    assert LOOK_START not in drawn_prompt()
    assert not ModelCall.objects.filter(purpose=product_look.PURPOSE).exists()


@pytest.mark.usefixtures("saved_plan")
def test_a_drawing_asked_while_the_look_line_is_written_waits_and_carries_it(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writing = threading.Event()
    release = threading.Event()

    def slow_writer(_: ModelRequest[Any]) -> dict[str, Any]:
        writing.set()
        assert release.wait(20)
        return LOOK_WRITTEN

    fake_model.answer_unscripted(product_look.PURPOSE, slow_writer)
    pool = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(product_look, "_writing", pool)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    product_look.start(Job.objects.get())
    assert writing.wait(10)
    assert Product.objects.get().product_look_status == product_look.PENDING
    asked = threading.Event()
    ensure = product_look.ensure

    def asked_while_writing(job: Job) -> str:
        asked.set()
        return ensure(job)

    monkeypatch.setattr(product_look, "ensure", asked_while_writing)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")

    # The writer is let go only once the drawing has asked for the look line.
    def release_once_asked() -> None:
        if asked.wait(20):
            release.set()

    releaser = threading.Thread(target=release_once_asked)
    releaser.start()
    try:
        steps.run_held()
    finally:
        release.set()
        releaser.join()
        pool.shutdown(wait=True)
    assert asked.is_set()

    assert drawing_line() in drawn_prompt()
    assert LOOK in drawn_prompt()
    assert ModelCall.objects.filter(purpose=product_look.PURPOSE).count() == 1


@pytest.mark.usefixtures("saved_plan")
def test_a_failed_writer_records_one_notice_and_drawings_go_without_the_look_line(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
) -> None:
    def refuse(_: Any) -> dict[str, Any]:
        raise UnusableReply("The writer couldn't answer.", input_tokens=1, output_tokens=1)

    fake_model.answer_unscripted(product_look.PURPOSE, refuse)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw(), draw(2)]))
    say("Draw the first two scenes.")
    steps.run_held()

    assert Product.objects.get().product_look_status == product_look.FAILED
    assert len(handoffs("draw_scene_picture")) == 2
    assert all(LOOK_START not in each["prompt"] for each in handoffs("draw_scene_picture"))
    [(_, text)] = recorded(api, session_id, kind=notices.PRODUCT_LOOK_FAILED.name)
    assert "The writer couldn't answer." in text


@pytest.mark.usefixtures("saved_plan")
def test_no_real_photo_fails_the_look_line_with_one_notice(
    api: APIClient, session_id: str, fake_model: FakeModel
) -> None:
    LibraryItem.objects.all().delete()
    job = Job.objects.get()
    assert product_look.ensure(job) == ""
    assert product_look.ensure(job) == ""
    assert Product.objects.get().product_look_status == product_look.FAILED
    [(_, text)] = recorded(api, session_id, kind=notices.PRODUCT_LOOK_FAILED.name)
    assert "no real photo" in text
    assert not ModelCall.objects.filter(purpose=product_look.PURPOSE).exists()


# --- Once per product, never over a ready one --------------------------------------------------


@pytest.mark.usefixtures("saved_plan")
def test_two_ads_and_a_restart_write_the_look_line_once(
    session_id: str, fake_model: FakeModel
) -> None:
    job = Job.objects.get()
    # A worker that stopped mid-write left it pending: it is written when next needed.
    Product.objects.update(product_look_status=product_look.PENDING)
    other = Job.start(Session.objects.get(pk=session_id))
    assert other.product_id == job.product_id

    assert product_look.ensure(job) == LOOK
    assert product_look.ensure(other) == LOOK
    product_look.start(other)
    assert ModelCall.objects.filter(purpose=product_look.PURPOSE).count() == 1


@pytest.mark.usefixtures("saved_plan")
def test_saving_never_overwrites_a_look_line_already_ready(fake_model: FakeModel) -> None:
    job = Job.objects.get()
    kept = {**LOOK_WRITTEN, "what_it_is": "A mug the owner described"}

    def ready_meanwhile(_: ModelRequest[Any]) -> dict[str, Any]:
        product = Product.objects.get()
        product.product_look_parts = product_look.LookParts.model_validate(kept).model_dump()
        product.product_look = product_look.joined(product_look.LookParts.model_validate(kept))
        product.product_look_status = product_look.READY
        product.save()
        return LOOK_WRITTEN

    fake_model.answer_unscripted(product_look.PURPOSE, ready_meanwhile)
    assert product_look.ensure(job).startswith("A mug the owner described.")
    assert Product.objects.get().product_look.startswith("A mug the owner described.")


@pytest.mark.usefixtures("saved_plan")
def test_changing_one_saved_part_changes_only_it_and_the_next_drawing_carries_it(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    job = Job.objects.get()
    before = product_look.ensure(job)
    after = product_look.change_part(
        Product.objects.get(), "joins", "the handle joins the side at three points"
    )

    assert after == before.replace(
        "the handle joins the side at its top and bottom",
        "the handle joins the side at three points",
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")
    steps.run_held()
    assert product_look.DRAWING_LINE.format(look=after) in drawn_prompt()


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_product_read_before_the_look_line_gets_it_when_its_page_is_read_again(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    fake_model.respond("check_page", READABLE)
    reading(fake_model, product_page_url)
    say(f"Make an ad for {product_page_url}")
    _settled()
    Product.objects.update(product_look="", product_look_parts={}, product_look_status="")

    reading(fake_model, product_page_url)
    say("Read the same page again.")
    assert _settled().product_look == LOOK
    assert Product.objects.get().product_look_status == product_look.READY


@pytest.mark.usefixtures("saved_plan")
def test_a_card_still_written_is_waited_for_a_while_then_the_look_line_goes_without_it(
    api: APIClient, session_id: str, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(product_look, "CARD_WAIT_SECONDS", 0.2)
    Product.objects.update(product_card_status=product_card.PENDING, real_size="")
    assert product_look.ensure(Job.objects.get()) == LOOK
    [(_, text)] = recorded(api, session_id, kind=notices.PRODUCT_LOOK_WITHOUT_CARD.name)
    assert "real size" in text


@pytest.mark.usefixtures("saved_plan")
def test_a_look_line_that_couldnt_be_queued_is_written_at_the_first_product_drawing(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = ThreadPoolExecutor(max_workers=1)
    closed.shutdown()
    monkeypatch.setattr(product_look, "_writing", closed)
    product_look.start(Job.objects.get())
    assert Product.objects.get().product_look_status == product_look.PENDING
    assert recorded(api, session_id, kind=notices.PRODUCT_LOOK_FALLBACK.name)

    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")
    steps.run_held()
    assert drawing_line() in drawn_prompt()
    assert Product.objects.get().product_look_status == product_look.READY


# --- Pure logic --------------------------------------------------------------------------------


def test_the_parts_join_in_order_under_their_labels_leaving_empty_ones_out() -> None:
    parts = product_look.LookParts.model_validate(
        {
            **{name: f"{name} words." for name in product_look.LookParts.model_fields},
            "what_it_is": "  A thing  ",
            "printed_words": " ",
        }
    )
    expected = " ".join(
        ["A thing."]
        + [
            f"{label}: {name} words."
            for name, label in product_look.PART_LABELS.items()
            if name != "printed_words"
        ]
    )
    assert product_look.joined(parts) == expected
    assert list(product_look.PART_LABELS) == [
        name for name in product_look.LookParts.model_fields if name != "what_it_is"
    ]


def _settled() -> Product:
    import time

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        product = Product.objects.first()
        if product is not None and product.product_look_status in (
            product_look.READY,
            product_look.FAILED,
        ):
            return product
        time.sleep(0.02)
    pytest.fail("The look line never settled")


# --- Written once and kept: no test rounds (spec #1688 part 12.1) -----------------------------

# The look test's purposes and notice kinds, removed with it: nothing may record them again.
REMOVED_PURPOSES = ("draw_look_test", "compare_product_look")
REMOVED_KINDS = ("product_look_tested", "product_look_test_failed")


@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_look_line_is_ready_after_one_writer_call_and_nothing_tests_it(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond("check_page", READABLE)
    reading(fake_model, product_page_url)
    say(f"Make an ad for {product_page_url}")
    product = _settled()

    assert product.product_look_status == product_look.READY
    assert product.product_look == LOOK
    assert len(handoffs(product_look.PURPOSE)) == 1
    assert not ModelCall.objects.filter(purpose__in=REMOVED_PURPOSES).exists()
    assert not [purpose for purpose, _ in fake_model.edits_asked if purpose in REMOVED_PURPOSES]
    # The drawn-product finder stays for other steps, but the look line no longer calls it.
    assert not ModelCall.objects.filter(purpose=product_look.BOX_PURPOSE).exists()
    warnings = api.get(f"/api/sessions/{session_id}/warnings/").json()
    assert not [each for each in warnings if each["kind"] in REMOVED_KINDS]
    # The test's record and pictures were saved here; nothing is any more.
    from adforge import file_store

    assert not file_store.exists(f"product-looks/{product.pk}/test/record.json")


@pytest.mark.usefixtures("saved_plan")
def test_the_writing_saves_nothing_over_a_look_line_made_ready_meanwhile(
    fake_model: FakeModel,
) -> None:
    kept = {**LOOK_WRITTEN, "what_it_is": "A mug the owner described"}

    def ready_meanwhile(_: ModelRequest[Any]) -> dict[str, Any]:
        Product.objects.filter(product_look_status=product_look.PENDING).update(
            product_look_parts=product_look.LookParts.model_validate(kept).model_dump(),
            product_look=product_look.joined(product_look.LookParts.model_validate(kept)),
            product_look_status=product_look.READY,
        )
        return LOOK_WRITTEN

    Product.objects.update(product_look_status=product_look.PENDING)
    fake_model.answer_unscripted(product_look.PURPOSE, ready_meanwhile)
    assert product_look.ensure(Job.objects.get()).startswith("A mug the owner described.")
    assert len(handoffs(product_look.PURPOSE)) == 1


def test_the_look_tests_purposes_and_notice_kinds_are_gone() -> None:
    from gateway.catalog import MODEL_FOR_PURPOSE

    assert not set(REMOVED_PURPOSES) & set(MODEL_FOR_PURPOSE)
    # The drawn-product finder stays: other steps find a drawn product with it.
    assert MODEL_FOR_PURPOSE[product_look.BOX_PURPOSE] == "gpt-6.2-sol"
    assert MODEL_FOR_PURPOSE[product_look.BOX_PURPOSE] != MODEL_FOR_PURPOSE["produce"]
    kinds = {each.name for each in vars(notices).values() if isinstance(each, notices.Kind)}
    assert kinds and not set(REMOVED_KINDS) & kinds
    for removed in ("PRODUCT_LOOK_TESTED", "PRODUCT_LOOK_TEST_FAILED"):
        assert not hasattr(notices, removed)
    for removed in ("LookTest", "TEST_PURPOSE", "COMPARE_PURPOSE", "rewrite", "differences"):
        assert not hasattr(product_look, removed)


def size_of(key: str) -> tuple[int, int]:
    import io

    import PIL.Image

    from adforge import file_store

    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        return opened.size


def test_a_cut_of_a_thin_wide_box_is_enlarged_to_the_measuring_side() -> None:
    import io

    import PIL.Image

    from adforge import file_store

    made = io.BytesIO()
    PIL.Image.new("RGB", (1000, 2000), "white").save(made, format="PNG")
    key = file_store.save("tests/thin-wide.png", made.getvalue())
    thin = product_look.Box(left=0.0, top=0.5, right=1.0, bottom=0.51)

    width, height = size_of(product_look.cut(key, thin, "tests/thin-measuring.png"))
    assert width == product_look.MEASURING_SIDE and height < width


def test_the_writer_is_told_a_side_face_seen_from_the_front_means_a_thick_piece() -> None:
    # Spec #1640 part 11.2: a solid piece is no longer called flat or thin when a front photo
    # shows its side face.
    bullet = (
        "- depth: a flat sheet, thin, or a solid block; how much of the side shows when it "
        "turns. A side face that shows in a photo taken from the front means the piece is "
        "thick: say how thick against its width (as a share, \"about a third of the arm's "
        'width"), not flat or thin. When no real photo shows a side, say that no photo shows '
        "it and write only what the photos allow."
    )
    assert bullet in " ".join(product_look.WRITER_INSTRUCTIONS.split())
