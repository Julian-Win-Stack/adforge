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


# --- Tested on two test pictures and rewritten where they differ (#1557) ----------------------

MEASURE = "mug width / mug height"


def compared(*different: str, share: float = 0.95) -> dict[str, Any]:
    """The comparer's answer: `different` parts drawn differently, the measure read as
    `share`."""
    return {
        **{
            part: {"same": part not in different, "what_differs": f"the {part} is off"}
            for part in product_look.COMPARED_PARTS
        },
        "measures": [{"name": MEASURE, "share": share}],
    }


def round_of(request: ModelRequest[Any]) -> tuple[int, str]:
    handoff = request.handoff.model_dump()
    return handoff["round"], handoff["picture"]


def rewritten(number: int) -> dict[str, Any]:
    return {**LOOK_WRITTEN, "what_it_is": f"A round stoneware mug, version {number}"}


def look_of_version(number: int) -> str:
    return product_look.joined(product_look.LookParts.model_validate(rewritten(number)))


def record_of(api: APIClient, session_id: str, kind: str) -> tuple[str, dict[str, Any]]:
    import json

    from adforge import file_store

    [(_, text)] = recorded(api, session_id, kind=kind)
    key = text.rsplit("Record: ", 1)[1].rstrip(".")
    return text, json.loads(file_store.read(key))


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_look_line_off_in_round_1_is_rewritten_and_the_passing_round_2_is_saved(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(product_look.PURPOSE, rewritten(1), rewritten(2))

    def comparer(request: ModelRequest[Any]) -> dict[str, Any]:
        # Round 1's close-up draws the handle wrong and the mug 20% too narrow.
        if round_of(request) == (1, product_look.IN_HAND):
            return compared("joins", share=0.95 * 0.8)
        return compared()

    fake_model.answer_unscripted(product_look.COMPARE_PURPOSE, comparer)
    fake_model.respond("check_page", READABLE)
    reading(fake_model, product_page_url)
    say(f"Make an ad for {product_page_url}")
    product = _settled()

    assert product.product_look_status == product_look.READY
    assert product.product_look == look_of_version(2)
    written = handoffs(product_look.PURPOSE)
    assert len(written) == 2
    assert written[0]["earlier"] == "" and written[0]["differences"] == []
    assert "version 1" in written[1]["earlier"]
    assert written[1]["differences"] == [
        "in_hand: How the parts join: the joins is off",
        "in_hand: mug width / mug height reads 0.76 on the test picture, 0.95 on the real "
        "product (20% off)",
    ]
    tests = handoffs(product_look.TEST_PURPOSE)
    assert len(tests) == 4
    assert [each["details"]["round"] for each in tests] == [1, 1, 2, 2]

    text, record = record_of(api, session_id, notices.PRODUCT_LOOK_TESTED.name)
    assert "passed its test in round 2" in text
    assert not recorded(api, session_id, kind=notices.PRODUCT_LOOK_TEST_FAILED.name)
    assert record["saved_round"] == 2 and record["passed"] is True
    assert record["tolerance"] == product_look.TOLERANCE == 0.15
    assert record["stopped_on_time"] is False
    assert record["measures"] == [{"name": MEASURE, "share": 0.95}]
    assert record["measuring_photo"] == 1 and record["measuring_cut"]
    assert record["seconds"] >= 0 and record["started_at"] and record["finished_at"]
    first, second = record["rounds"]
    assert first["look"] == look_of_version(1) and second["look"] == look_of_version(2)
    assert first["parts"]["what_it_is"] == rewritten(1)["what_it_is"]
    assert first["passed"] is False and second["passed"] is True
    assert first["differences"] == written[1]["differences"]
    for done in (first, second):
        assert set(done["pictures"]) == {product_look.IN_HAND, product_look.IN_USE}
        for picture in done["pictures"].values():
            assert picture["test_picture"] and picture["real_cut"] and picture["drawn_cut"]
            assert picture["request"]["prompt"]
            assert set(picture["parts"]) == set(product_look.COMPARED_PARTS)
    # The measuring cut is enlarged; the real and drawn cuts the comparer sees are as tall.
    assert max(size_of(record["measuring_cut"])) == product_look.MEASURING_SIDE
    for done in (first, second):
        for picture in done["pictures"].values():
            assert size_of(picture["real_cut"])[1] == product_look.CUT_HEIGHT
            assert size_of(picture["drawn_cut"])[1] == product_look.CUT_HEIGHT
    [measured] = first["pictures"][product_look.IN_HAND]["measures"]
    assert measured == {"name": MEASURE, "real": 0.95, "drawn": pytest.approx(0.76), "off": 0.2}

    # Test pictures never enter the ad's library or any scene.
    test_pictures = {
        picture["test_picture"]
        for done in record["rounds"]
        for picture in done["pictures"].values()
    }
    assert not LibraryItem.objects.filter(file__in=test_pictures).exists()
    assert not ProducedItem.objects.filter(file__in=test_pictures).exists()


@pytest.mark.usefixtures("saved_plan")
def test_when_every_round_fails_the_version_with_fewest_differences_is_saved(
    api: APIClient, session_id: str, fake_model: FakeModel
) -> None:
    fake_model.respond(product_look.PURPOSE, rewritten(1), rewritten(2), rewritten(3))
    wrong = {1: ("depth", "joins"), 2: ("depth",), 3: ("depth", "joins", "missing")}
    fake_model.answer_unscripted(
        product_look.COMPARE_PURPOSE,
        lambda request: (
            compared(*wrong[round_of(request)[0]])
            if round_of(request)[1] == product_look.IN_HAND
            else compared()
        ),
    )

    assert product_look.ensure(Job.objects.get()) == look_of_version(2)

    assert len(handoffs(product_look.PURPOSE)) == 3
    assert len(handoffs(product_look.TEST_PURPOSE)) == 6
    text, record = record_of(api, session_id, notices.PRODUCT_LOOK_TEST_FAILED.name)
    assert "no version passed in 3 rounds; round 2 was saved" in text
    assert "Still different: in_hand: Depth: the depth is off." in text
    assert "joins" not in text.split("Record:")[0]
    assert record["saved_round"] == 2 and record["passed"] is False
    assert [len(each["differences"]) for each in record["rounds"]] == [2, 1, 3]


@pytest.mark.usefixtures("saved_plan")
def test_two_rounds_with_the_same_differences_save_the_later_one(fake_model: FakeModel) -> None:
    fake_model.respond(product_look.PURPOSE, rewritten(1), rewritten(2), rewritten(3))
    wrong = {1: ("depth",), 2: ("depth", "joins"), 3: ("joins",)}
    fake_model.answer_unscripted(
        product_look.COMPARE_PURPOSE,
        lambda request: (
            compared(*wrong[round_of(request)[0]])
            if round_of(request)[1] == product_look.IN_USE
            else compared()
        ),
    )
    assert product_look.ensure(Job.objects.get()) == look_of_version(3)


@pytest.mark.usefixtures("saved_plan")
def test_both_test_pictures_of_a_round_are_drawn_at_once_from_what_a_drawing_gets(
    fake_model: FakeModel,
) -> None:
    both_asked = threading.Barrier(2, timeout=10)

    def drawing(pictures: Any) -> bytes:
        # Each waits for the other: only two requests in flight at once get past.
        both_asked.wait()
        import io

        import PIL.Image

        made = io.BytesIO()
        PIL.Image.new("RGB", (72, 128), "green").save(made, format="PNG")
        return made.getvalue()

    fake_model.draws(product_look.TEST_PURPOSE, drawing)
    Product.objects.update(real_size="10 cm tall")
    job = Job.objects.get()
    product_look.ensure(job)

    measuring = 1
    in_hand, in_use = sorted(
        handoffs(product_look.TEST_PURPOSE), key=lambda each: each["details"]["picture"]
    )
    photo = next(item for item in product_look.real_photos(job) if item.number == measuring)
    for handoff, shot in (
        (in_hand, product_look.TEST_SHOTS[product_look.IN_HAND]),
        (in_use, product_look.TEST_SHOTS[product_look.IN_USE].format(use=LOOK_WRITTEN["use_line"])),
    ):
        assert handoff["pictures"] == [photo.file]
        assert handoff["prompt"] == "\n".join(
            [
                product_look.REAL_PHOTO_LINE.format(number=measuring),
                shot,
                product_look.REAL_SIZE_LINE.format(size="10 cm tall"),
                product_look.DRAWING_LINE.format(look=LOOK),
                PRODUCT_DESIGN_LINE,
            ]
        )


@pytest.mark.parametrize("failing", ["test picture", "empty box", "comparer"])
@pytest.mark.usefixtures("saved_plan")
def test_an_error_inside_the_test_saves_the_newest_version_and_blocks_nothing(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    failing: str,
) -> None:
    from gateway.types import BlockedBySafetyFilter

    fake_model.respond(product_look.PURPOSE, rewritten(1), rewritten(2))
    fake_model.answer_unscripted(
        product_look.COMPARE_PURPOSE,
        lambda request: compared("depth") if round_of(request)[0] == 1 else compared(),
    )

    def round_2(answer: Callable[[], dict[str, Any]], usual: dict[str, Any]) -> Any:
        return lambda request: answer() if round_of(request)[0] == 2 else usual

    if failing == "test picture":
        # Round 1's two test pictures are drawn; round 2's first is refused.
        drawn: dict[str, Any] = {}
        fake_model.respond(
            product_look.TEST_PURPOSE, lambda: drawn, lambda: drawn, BlockedBySafetyFilter("no")
        )
    elif failing == "empty box":
        fake_model.answer_unscripted(
            product_look.BOX_PURPOSE,
            round_2(
                lambda: {"box": {"left": 0.5, "top": 0.5, "right": 0.5, "bottom": 0.5}},
                {"box": {"left": 0.2, "top": 0.2, "right": 0.8, "bottom": 0.8}},
            ),
        )
    else:

        def refuse() -> dict[str, Any]:
            raise UnusableReply("The comparer couldn't answer.", input_tokens=1, output_tokens=1)

        fake_model.answer_unscripted(
            product_look.COMPARE_PURPOSE,
            lambda request: refuse() if round_of(request)[0] == 2 else compared("depth"),
        )

    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")
    steps.run_held()

    # Round 2, the newest written, is saved though its test could not run.
    assert Product.objects.get().product_look_status == product_look.READY
    assert Product.objects.get().product_look == look_of_version(2)
    assert product_look.DRAWING_LINE.format(look=look_of_version(2)) in drawn_prompt()
    text, record = record_of(api, session_id, notices.PRODUCT_LOOK_TEST_FAILED.name)
    assert "the test could not run (round 2: " in text
    assert "round 2 was saved" in text
    assert record["saved_round"] == 2 and record["error"].startswith("round 2: ")


@pytest.mark.usefixtures("saved_plan")
def test_a_failed_rewrite_keeps_the_best_version_so_far(
    api: APIClient, session_id: str, fake_model: FakeModel
) -> None:
    fake_model.respond(
        product_look.PURPOSE,
        rewritten(1),
        UnusableReply("The writer couldn't answer.", input_tokens=1, output_tokens=1),
    )
    fake_model.answer_unscripted(product_look.COMPARE_PURPOSE, lambda _: compared("depth"))
    assert product_look.ensure(Job.objects.get()) == look_of_version(1)
    text, record = record_of(api, session_id, notices.PRODUCT_LOOK_TEST_FAILED.name)
    assert "round 1 was saved" in text and "rewrite 2: " in text
    assert len(record["rounds"]) == 1


@pytest.mark.usefixtures("saved_plan")
def test_past_the_time_limit_the_best_version_so_far_is_saved(
    api: APIClient, session_id: str, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    monkeypatch.setattr(product_look, "_now", lambda: clock[0])

    def slow_comparer(_: ModelRequest[Any]) -> dict[str, Any]:
        clock[0] += product_look.TIME_LIMIT_SECONDS / 2 + 1
        return compared("depth")

    fake_model.respond(product_look.PURPOSE, rewritten(1), rewritten(2))
    fake_model.answer_unscripted(product_look.COMPARE_PURPOSE, slow_comparer)
    assert product_look.ensure(Job.objects.get()) == look_of_version(1)

    assert len(handoffs(product_look.PURPOSE)) == 1
    text, record = record_of(api, session_id, notices.PRODUCT_LOOK_TEST_FAILED.name)
    assert "(stopped at the time limit)" in text
    assert record["stopped_on_time"] is True and record["saved_round"] == 1


@pytest.mark.usefixtures("saved_plan")
def test_a_drawing_asked_during_the_test_waits_and_carries_the_tested_look_line(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    testing = threading.Event()
    release = threading.Event()

    def slow_comparer(request: ModelRequest[Any]) -> dict[str, Any]:
        if round_of(request)[0] == 1:
            testing.set()
            assert release.wait(20)
            return compared("depth")
        return compared()

    fake_model.respond(product_look.PURPOSE, rewritten(1), rewritten(2))
    fake_model.answer_unscripted(product_look.COMPARE_PURPOSE, slow_comparer)
    pool = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(product_look, "_writing", pool)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    product_look.start(Job.objects.get())
    assert testing.wait(10)
    assert Product.objects.get().product_look_status == product_look.PENDING
    asked = threading.Event()
    ensure = product_look.ensure

    def asked_while_testing(job: Job) -> str:
        asked.set()
        return ensure(job)

    monkeypatch.setattr(product_look, "ensure", asked_while_testing)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")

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
    assert product_look.DRAWING_LINE.format(look=look_of_version(2)) in drawn_prompt()


@pytest.mark.usefixtures("saved_plan")
def test_the_test_saves_nothing_over_a_look_line_made_ready_meanwhile(
    api: APIClient, session_id: str, fake_model: FakeModel
) -> None:
    kept = {**LOOK_WRITTEN, "what_it_is": "A mug the owner described"}

    def ready_meanwhile(_: ModelRequest[Any]) -> dict[str, Any]:
        Product.objects.filter(product_look_status=product_look.PENDING).update(
            product_look_parts=product_look.LookParts.model_validate(kept).model_dump(),
            product_look=product_look.joined(product_look.LookParts.model_validate(kept)),
            product_look_status=product_look.READY,
        )
        return compared()

    Product.objects.update(product_look_status=product_look.PENDING)
    fake_model.answer_unscripted(product_look.COMPARE_PURPOSE, ready_meanwhile)
    assert product_look.ensure(Job.objects.get()).startswith("A mug the owner described.")
    text, record = record_of(api, session_id, notices.PRODUCT_LOOK_TESTED.name)
    assert "A look line saved meanwhile was kept instead." in text
    assert record["saved"] is False


def test_the_look_tests_models_are_in_the_catalog_and_none_is_the_producers() -> None:
    from gateway.catalog import MODEL_FOR_PURPOSE

    assert MODEL_FOR_PURPOSE[product_look.TEST_PURPOSE] == "gpt-image-2.5-sunburst"
    assert MODEL_FOR_PURPOSE[product_look.BOX_PURPOSE] == "gpt-6.2-sol"
    assert MODEL_FOR_PURPOSE[product_look.COMPARE_PURPOSE] == "gpt-6.2-sol"
    producer = MODEL_FOR_PURPOSE["produce"]
    assert producer not in {
        MODEL_FOR_PURPOSE[purpose]
        for purpose in (
            product_look.TEST_PURPOSE,
            product_look.BOX_PURPOSE,
            product_look.COMPARE_PURPOSE,
        )
    }


def test_a_measure_15_percent_off_passes_and_more_fails() -> None:
    measures = [product_look.Measure(name="Arm width / height", share=1.0)]
    assert product_look.TOLERANCE == 0.15

    def found(share: float) -> list[str]:
        answer = product_look.Compared.model_validate(compared(share=share))
        answer.measures = [product_look.Measure(name="arm width/height", share=share)]
        return product_look.differences("in_hand", answer, measures)[1]

    assert found(0.85) == [] and found(1.15) == []
    assert found(0.849) == [
        "in_hand: Arm width / height reads 0.85 on the test picture, 1.00 on the real product "
        "(15% off)"
    ]
    assert len(found(1.2)) == 1


def size_of(key: str) -> tuple[int, int]:
    import io

    import PIL.Image

    from adforge import file_store

    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        return opened.size


def test_a_cut_of_a_thin_wide_box_stays_within_the_longest_cut() -> None:
    import io

    import PIL.Image

    from adforge import file_store

    made = io.BytesIO()
    PIL.Image.new("RGB", (1000, 2000), "white").save(made, format="PNG")
    key = file_store.save("tests/thin-wide.png", made.getvalue())
    thin = product_look.Box(left=0.0, top=0.5, right=1.0, bottom=0.51)

    assert max(size_of(product_look.cut(key, thin, "tests/thin-measuring.png"))) == (
        product_look.MEASURING_SIDE
    )
    width, height = size_of(product_look.cut(key, thin, "tests/thin.png", height=768))
    assert width == product_look.LONGEST_CUT and height < 768
    square = product_look.Box(left=0.2, top=0.2, right=0.6, bottom=0.4)
    assert size_of(product_look.cut(key, square, "tests/square.png", height=768))[1] == 768


@pytest.mark.usefixtures("saved_plan")
def test_test_pictures_still_drawing_at_the_time_limit_save_the_newest_version_and_stop(
    api: APIClient, session_id: str, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def stuck(pictures: Any) -> bytes:
        assert release.wait(20)
        import io

        import PIL.Image

        made = io.BytesIO()
        PIL.Image.new("RGB", (72, 128), "green").save(made, format="PNG")
        return made.getvalue()

    monkeypatch.setattr(product_look, "TIME_LIMIT_SECONDS", 1.5)
    fake_model.draws(product_look.TEST_PURPOSE, stuck)
    try:
        assert product_look.ensure(Job.objects.get()) == LOOK
    finally:
        release.set()
    text, record = record_of(api, session_id, notices.PRODUCT_LOOK_TEST_FAILED.name)
    assert "(stopped at the time limit)" in text
    assert record["stopped_on_time"] is True and record["saved_round"] == 1
    assert all(
        each["error"] == "stopped at the time limit"
        for each in record["rounds"][0]["pictures"].values()
    )
    # The workers still drawing make no paid call after the limit.
    import time

    deadline = time.monotonic() + 10
    while any(each.name.startswith("look-test") for each in threading.enumerate()):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert not ModelCall.objects.filter(purpose=product_look.BOX_PURPOSE).exists()
    assert not ModelCall.objects.filter(purpose=product_look.COMPARE_PURPOSE).exists()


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
