"""A product flag (the picture check fails `product_same`) on a tiny product makes code redraw
only a square around the product, enlarged, paste it back and check the picture again (#1627,
ADR 0032). A product that is not tiny, or of unknown size, keeps its picture as drawn (#1643).
Through the chat, outside services faked."""

import io
from collections.abc import Callable
from typing import Any

import numpy
import PIL.Image
import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents import product_shots
from agents.scene_agent import product_redraw
from agents.scene_agent.draw_starting_picture import DRAW_PURPOSE
from agents.scene_prompts import PRODUCT_DESIGN_LINE
from bench.resend import saved_call
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import as_the_product, cut_and_send, notices, product_guides, product_look
from jobs.models import Job, LibraryItem, ProducedItem, Product, SceneAgentRun, SceneStep

from .conftest import DRAWN_PRODUCT_FOUND, LOOK_WRITTEN, HeldSteps, handoffs, recorded
from .test_draw_product_shots import drawn, shot, shots, six_scenes, start_shots  # noqa: F401
from .test_one_agent_scene_pictures import draw, recent_results
from .test_pause import pause
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_end_pictures import end_picture
from .test_scene_pictures import END_PICTURE_PASSES, PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

SAYS = "The pendant has a ring above it that the real one does not have."
FLAGGED = {**PICTURE_PASSES, "product_same": {"passes": False, "says": SAYS}}
FLOATS = {**PICTURE_PASSES, "physics": {"passes": False, "says": "The object floats."}}
BROLL = 2
# The drawn picture's size, and the product's main part in it: 58 x 57 px, so the patch is the
# smallest cut, 230 px (4 times the longer side), and the wider one 553 px.
WIDTH, HEIGHT = 576, 1024
DRAWN_BOX = {"left": 0.45, "top": 0.472, "right": 0.55, "bottom": 0.528}
REDRAWN_BLUE = (10, 20, 240)
# A tiny product's check measures its main part (#1626): the finder's default box holds 60%
# of the 1024 px tall picture.
MEASURED = {"product_height_px": 614, "picture_height_px": 1024}


def patterned(width: int, height: int) -> Callable[[Any], bytes]:
    """A picture with every pixel its own, so a pixel changed anywhere shows."""

    def drawing(_pictures: Any) -> bytes:
        ys, xs = numpy.mgrid[0:height, 0:width]
        pixels = numpy.stack([(xs * 7) % 256, (ys * 3) % 256, (xs + ys) % 256], axis=-1)
        made = io.BytesIO()
        PIL.Image.fromarray(pixels.astype(numpy.uint8), "RGB").save(made, format="PNG")
        return made.getvalue()

    return drawing


def blue(_pictures: Any) -> bytes:
    made = io.BytesIO()
    PIL.Image.new("RGB", (1024, 1024), REDRAWN_BLUE).save(made, format="PNG")
    return made.getvalue()


def boxes(
    fake_model: FakeModel, drawn_box: dict[str, float] | None, *redrawn: dict[str, float] | None
) -> None:
    """The box finder's answers: `drawn_box` in a drawn picture, then each of `redrawn` in a
    redrawn patch, in turn (the last one for every later patch); None is a box of zero size."""
    left = list(redrawn)
    zero = {"left": 0.5, "top": 0.5, "right": 0.5, "bottom": 0.5}

    def answer(request: Any) -> dict[str, Any]:
        handoff = request.handoff.model_dump()
        if handoff.get("searching") == product_redraw.DRAWN:
            return {"box": drawn_box or zero}
        if handoff.get("searching") == product_redraw.REDRAWN:
            box = left.pop(0) if len(left) > 1 else left[0]
            return {"box": box or zero}
        return DRAWN_PRODUCT_FOUND

    fake_model.answer_unscripted(product_look.BOX_PURPOSE, answer)


def same_size(scale_height: float = 1.0, scale_width: float = 1.0) -> dict[str, float]:
    """The main part's box in a 230 px patch, its size the drawn one's times the scales."""
    height = 0.056 * HEIGHT / 230 * scale_height
    width = 0.1 * WIDTH / 230 * scale_width
    return {
        "left": 0.5 - width / 2,
        "top": 0.5 - height / 2,
        "right": 0.5 + width / 2,
        "bottom": 0.5 + height / 2,
    }


def sized(fake_model: FakeModel, mm: float | None) -> None:
    """The product's longest side is `mm`, now and as the look line's writer reads it later."""
    Product.objects.update(longest_side_mm=mm)
    fake_model.answer_unscripted(
        product_look.PURPOSE, lambda _: {**LOOK_WRITTEN, "longest_side_mm": mm}
    )


@pytest.fixture
def tiny_unguided(fake_model: FakeModel) -> None:
    """A 9 mm product not found in any real photo: it has no guides, so its redraw is drawn from
    the real photos, as the redraw's own steps below expect."""
    sized(fake_model, 9)
    fake_model.answer_unscripted(product_guides.PURPOSE, lambda _: NOT_IN_PHOTO)


@pytest.fixture
def drawing(fake_model: FakeModel) -> None:
    fake_model.draws(DRAW_PURPOSE, patterned(WIDTH, HEIGHT))
    fake_model.draws("make_end_picture", patterned(WIDTH, HEIGHT))
    fake_model.draws("draw_product_shot", patterned(WIDTH, HEIGHT))
    fake_model.draws("draw_product_shot_add", patterned(WIDTH, HEIGHT))
    fake_model.draws(product_redraw.PURPOSE, blue)
    boxes(fake_model, DRAWN_BOX, same_size())


def drawn_start(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, *rulings: dict[str, Any]
) -> ProducedItem:
    fake_model.respond("check_scene_picture", *rulings)
    calling(fake_model, say, draw(BROLL))
    run(fake_model, steps)
    return ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)


def first_drawn() -> str:
    [drawn_call] = ModelCall.objects.filter(purpose=DRAW_PURPOSE)
    assert isinstance(drawn_call.output, dict)
    return str(drawn_call.output["file"])


def pixels(key: str) -> numpy.ndarray:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as picture:
        return numpy.asarray(picture.convert("RGB"))


def redraw_record(picture: ProducedItem) -> dict[str, Any]:
    return dict((picture.sent or {})["product_redraw"])


def skipped_notices(api: APIClient, session_id: str) -> list[tuple[str, str]]:
    return recorded(api, session_id, kind=notices.PRODUCT_REDRAW_SKIPPED.name)


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny_unguided")
def test_a_flagged_starting_picture_gets_its_product_redrawn_pasted_back_and_checked_again(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    picture = drawn_start(fake_model, say, steps, FLAGGED, PICTURE_PASSES)

    [request] = handoffs(product_redraw.PURPOSE)
    patch, *photos = request["pictures"]
    job = Job.objects.get()
    real = [as_the_product.sent_as(job, item).file for item in as_the_product.real_photos(job)]
    assert 0 < len(photos) <= 3 and set(photos) <= set(real)
    assert request["size"] == "1024x1024"
    lines = request["prompt"].splitlines()
    shown = f"pictures 2 to {len(photos) + 1}" if len(photos) > 1 else "picture 2"
    size = product_redraw.SIZE_LINE.format(share=0.25)
    look = product_look.drawing_line(job)
    assert lines[0] == product_redraw.FIRST_LINE.format(shown=shown)
    assert lines.index(look) < lines.index(size)
    assert lines[-1] == PRODUCT_DESIGN_LINE

    record = redraw_record(picture)
    assert record["first_file"] == first_drawn() != picture.file
    assert record["first_ruling"]["answers"]["product_same"]["says"] == SAYS
    assert record["patch"] == patch
    assert record["cut"] == {"left": 173, "top": 397, "side": 230}
    assert record["kept_try"] == 0 and len(record["tries"]) == 1
    assert record["box"] == DRAWN_BOX and "seconds" in record
    assert picture.ruling == {"status": "passed", "answers": PICTURE_PASSES}
    assert picture.ruling == record["ruling"]
    assert len(handoffs("check_scene_picture")) == 2

    answer = recent_results(fake_model)[-1].text
    assert product_redraw.FLAGGED_LINE.format(says=SAYS) in answer


@pytest.mark.usefixtures("scene_agent_ready", "drawing")
@pytest.mark.parametrize("ruling", [PICTURE_PASSES, FLOATS], ids=["passed", "other-fault"])
def test_a_picture_without_a_product_flag_is_left_alone(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, ruling: dict[str, Any]
) -> None:
    picture = drawn_start(fake_model, say, steps, ruling)

    assert not ModelCall.objects.filter(purpose=product_redraw.PURPOSE).exists()
    assert not ModelCall.objects.filter(
        purpose=product_look.BOX_PURPOSE, handoff__has_key="searching"
    ).exists()
    assert len(handoffs("check_scene_picture")) == 1
    assert picture.file == first_drawn()
    assert "product_redraw" not in (picture.sent or {})


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny_unguided")
def test_every_pixel_outside_the_square_is_kept_and_the_tries_are_not_used(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    picture = drawn_start(fake_model, say, steps, FLAGGED, PICTURE_PASSES)

    before, after = pixels(first_drawn()), pixels(picture.file)
    cut = redraw_record(picture)["cut"]
    left, top, side = cut["left"], cut["top"], cut["side"]
    outside = numpy.ones(before.shape[:2], dtype=bool)
    outside[top : top + side, left : left + side] = False
    assert (before[outside] == after[outside]).all()
    middle = after[top + side // 2, left + side // 2]
    assert tuple(int(value) for value in middle) == REDRAWN_BLUE
    # The fade: the square's edge is still the first picture's.
    assert (after[top, left : left + side] == before[top, left : left + side]).all()
    assert SceneAgentRun.objects.get().starting_pictures == 1


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny_unguided")
@pytest.mark.parametrize(
    "first_try",
    [same_size(scale_height=1.4), same_size(scale_width=0.6), None],
    ids=["taller", "narrower", "not-found"],
)
def test_a_redraw_off_in_size_is_tried_again_with_the_size_sentence_second(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    first_try: dict[str, float] | None,
) -> None:
    boxes(fake_model, DRAWN_BOX, first_try, same_size(scale_height=1.1))

    picture = drawn_start(fake_model, say, steps, FLAGGED, PICTURE_PASSES)

    first, again = handoffs(product_redraw.PURPOSE)
    size = product_redraw.SIZE_LINE.format(share=0.25)
    look = product_look.drawing_line(Job.objects.get())
    assert first["prompt"].splitlines().index(size) > first["prompt"].splitlines().index(look)
    assert again["prompt"].splitlines().index(size) == 1
    assert first["pictures"] == again["pictures"]
    record = redraw_record(picture)
    assert record["kept_try"] == 1
    assert len(record["tries"]) == 2


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny_unguided")
def test_the_closer_try_is_kept_when_the_second_is_further_off(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    boxes(fake_model, DRAWN_BOX, same_size(scale_height=1.4), same_size(scale_height=1.6))

    picture = drawn_start(fake_model, say, steps, FLAGGED, PICTURE_PASSES)

    record = redraw_record(picture)
    assert record["kept_try"] == 0
    assert record["size_off"] == [pytest.approx(0.4, abs=0.01), pytest.approx(0.6, abs=0.01)]


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny_unguided")
def test_a_safety_refusal_is_tried_once_more_with_a_wider_patch(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.respond(product_redraw.PURPOSE, BlockedBySafetyFilter("bare skin"))

    picture = drawn_start(fake_model, say, steps, FLAGGED, PICTURE_PASSES)

    record = redraw_record(picture)
    assert record["refused"] == [230]
    assert record["cut"]["side"] == 553
    assert record["file"] == picture.file != first_drawn()


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny_unguided")
@pytest.mark.parametrize("why", ["refused-twice", "not-found", "no-real-photo", "error"])
def test_a_redraw_that_cannot_be_made_keeps_the_picture_and_its_first_ruling(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
    why: str,
) -> None:
    if why == "refused-twice":
        refused = BlockedBySafetyFilter("bare skin")
        fake_model.respond(product_redraw.PURPOSE, refused, refused)
    elif why == "not-found":
        boxes(fake_model, None, same_size())
    elif why == "no-real-photo":
        monkeypatch.setattr(product_redraw, "real_photos", lambda _job, _colour: [])
    else:
        fake_model.respond(product_redraw.PURPOSE, RuntimeError("the provider broke"))

    picture = drawn_start(fake_model, say, steps, FLAGGED)

    assert picture.file == first_drawn()
    assert picture.ruling == {"status": "failed", "answers": FLAGGED}
    assert len(handoffs("check_scene_picture")) == 1
    assert "skipped" in redraw_record(picture)
    [(level, text)] = skipped_notices(api, session_id)
    assert level == "problem" and "kept as drawn" in text
    assert SAYS in recent_results(fake_model)[-1].text
    assert product_redraw.FLAGGED_LINE.format(says=SAYS) not in recent_results(fake_model)[-1].text


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny_unguided")
def test_a_flagged_end_picture_is_redrawn_and_its_answer_says_so(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn_start(fake_model, say, steps, PICTURE_PASSES)
    end_flagged = {**END_PICTURE_PASSES, "product_same": FLAGGED["product_same"]}
    fake_model.respond("check_scene_picture", end_flagged, END_PICTURE_PASSES)
    calling(fake_model, say, end_picture(scene=BROLL))
    run(fake_model, steps)

    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    [request] = handoffs(product_redraw.PURPOSE)
    record = redraw_record(end)
    assert record["patch"] == request["pictures"][0]
    assert end.file == record["file"] != record["first_file"]
    assert end.ruling == {"status": "passed", "answers": END_PICTURE_PASSES}
    assert product_redraw.FLAGGED_LINE.format(says=SAYS) in recent_results(fake_model)[-1].text
    run_window = SceneAgentRun.objects.get()
    assert (run_window.starting_pictures, run_window.end_pictures) == (1, 1)


@pytest.mark.usefixtures("six_scenes", "drawing", "tiny_unguided")
@pytest.mark.parametrize("source", [1, 2])
def test_a_flagged_tiny_product_shot_redraws_from_its_one_photo(
    fake_model: FakeModel, steps: HeldSteps, source: int
) -> None:
    if source == 2:
        fake_model.answer_unscripted(product_guides.PURPOSE, lambda _: FOUND_IN_PHOTO)
    fake_model.respond("check_scene_picture", FLAGGED, PICTURE_PASSES)
    start_shots(
        shots(shots=[shot(1, on_product="A hand holds the mug.", photo_this_way=source)])[1]
    )
    steps.run_held()

    picture = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    drawn_call = ModelCall.objects.get(purpose=product_shots.SHOT_PURPOSE)
    assert isinstance(drawn_call.output, dict)
    photo = LibraryItem.objects.get(number=source).file
    checks = ModelCall.objects.filter(purpose="check_scene_picture").order_by("created_at")
    real = set(LibraryItem.objects.values_list("file", flat=True))
    assert [[image["key"] for image in call.images if image["key"] in real] for call in checks] == [
        [photo],
        [photo],
    ]
    [request] = handoffs(product_redraw.PURPOSE)
    record = redraw_record(picture)
    assert record["first_file"] == drawn_call.output["file"]
    guide = next(
        (guide for guide in product_guides.of_job(picture.job) if guide.photo == source), None
    )
    assert (guide is not None) == (source == 2)
    assert request["pictures"] == [record["patch"], guide.file if guide else photo]
    assert product_look.DRAWING_LINE.split("{look}")[0] not in request["prompt"]
    assert picture.file == record["file"]
    assert picture.ruling is not None
    assert picture.ruling["status"] == "passed"
    assert picture.ruling["answers"] == PICTURE_PASSES
    assert product_redraw.FLAGGED_LINE.format(says=SAYS) in (picture.sent or {})["code_changes"]


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny_unguided")
def test_a_pause_during_the_redraw_stops_the_step_without_a_skip_notice(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> None:
    def paused_while_found(request: Any) -> dict[str, Any]:
        if request.handoff.model_dump().get("searching") == product_redraw.DRAWN:
            pause(api, session_id)
            return {"box": DRAWN_BOX}
        return DRAWN_PRODUCT_FOUND

    fake_model.answer_unscripted(product_look.BOX_PURPOSE, paused_while_found)
    fake_model.respond("check_scene_picture", FLAGGED)
    calling(fake_model, say, draw(BROLL))
    steps.run_held()

    step = SceneStep.objects.get(kind=SceneStep.Kind.DRAW_SCENE_PICTURE)
    assert step.status == SceneStep.Status.CANCELLED
    assert not ModelCall.objects.filter(purpose=product_redraw.PURPOSE).exists()
    assert not skipped_notices(api, session_id)


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny_unguided")
def test_the_bench_resends_the_drawing_a_redrawn_picture_was_made_from(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    picture = drawn_start(fake_model, say, steps, FLAGGED, PICTURE_PASSES)

    call = saved_call(picture)

    assert call.purpose == DRAW_PURPOSE
    assert isinstance(call.output, dict) and call.output["file"] == first_drawn()


# A tiny product (#1628): redrawn again from the last picture with the check's own words while
# the check still flags the product, up to MOST_TINY_REDRAWS redraws in all.
WORDS = [
    "The pendant has a ring above it that the real one does not have.",
    "The pendant's arms are thinner than in the real photos.",
    "A second chain is drawn inside the box.",
    "The pendant's bail is missing.",
    "The pendant's tip is rounded.",
]
FOUND_IN_PHOTO = {"box": {"left": 0.1, "top": 0.1, "right": 0.9, "bottom": 0.9}}
NOT_IN_PHOTO = {"box": {"left": 0, "top": 0, "right": 0, "bottom": 0}}


def flagged(says: str) -> dict[str, Any]:
    return {**PICTURE_PASSES, "product_same": {"passes": False, "says": says}}


@pytest.fixture
def tiny(fake_model: FakeModel) -> None:
    """A 9 mm product whose main part is found in every real photo, so it has guides."""
    Product.objects.update(longest_side_mm=9)
    fake_model.answer_unscripted(product_guides.PURPOSE, lambda _: FOUND_IN_PHOTO)


def guide_line(count: int) -> str:
    return product_redraw.prompt(
        count, 0.25, product_redraw.Asked(look="", guided=True), size_first=False
    ).splitlines()[1]


def guide_files() -> list[str]:
    return [guide.file for guide in product_guides.of_job(Job.objects.get())]


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny")
def test_a_tiny_product_is_redrawn_from_the_last_picture_with_the_checks_words_until_it_passes(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    picture = drawn_start(
        fake_model,
        say,
        steps,
        flagged(WORDS[0]),
        flagged(WORDS[1]),
        flagged(WORDS[2]),
        PICTURE_PASSES,
    )

    requests = handoffs(product_redraw.PURPOSE)
    assert len(requests) == 3
    guides = guide_files()
    assert guides
    for request in requests:
        patch, *references = request["pictures"]
        assert references == guides
        lines = request["prompt"].splitlines()
        assert lines[1] == guide_line(len(references))
    assert redraw_record(picture)["guides"] == guides
    shown = f"pictures 2 to {len(guides) + 1}" if len(guides) > 1 else "picture 2"
    assert not any(words in requests[0]["prompt"] for words in WORDS[1:])
    for n, request in enumerate(requests[1:], 1):
        check = product_redraw.CHECK_LINE.format(says=WORDS[n], shown=shown)
        assert check in request["prompt"].splitlines()
    record = redraw_record(picture)
    redraws = record["redraws"]
    assert [each["patch"] for each in redraws] == [r["pictures"][0] for r in requests]
    # Each redraw is cut from the picture kept just before it: the faked redraw is all blue.
    for each in redraws[1:]:
        patch = pixels(each["patch"])
        assert tuple(int(v) for v in patch[512, 512]) == REDRAWN_BLUE
    assert picture.file == redraws[-1]["file"]
    assert record["first_file"] == first_drawn()
    assert record["first_ruling"]["answers"]["product_same"]["says"] == WORDS[0]
    assert picture.ruling == {"status": "passed", "answers": PICTURE_PASSES, **MEASURED}
    answer = recent_results(fake_model)[-1].text
    assert (
        product_redraw.REPEATED_LINE.format(
            times=3, ended=product_redraw.PASSED, says=PICTURE_PASSES["product_same"]["says"]
        )
        in answer
    )
    assert len(handoffs("check_scene_picture")) == 4


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny")
def test_a_tiny_product_the_check_never_passes_is_redrawn_four_times_and_kept(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> None:
    picture = drawn_start(fake_model, say, steps, *(flagged(words) for words in WORDS))

    assert len(handoffs(product_redraw.PURPOSE)) == product_redraw.MOST_TINY_REDRAWS == 4
    record = redraw_record(picture)
    assert len(record["redraws"]) == 4
    assert picture.file == record["redraws"][-1]["file"]
    assert picture.ruling == {"status": "failed", "answers": flagged(WORDS[4]), **MEASURED}
    answer = recent_results(fake_model)[-1].text
    ended = product_redraw.AT_LIMIT.format(most=4)
    assert product_redraw.REPEATED_LINE.format(times=4, ended=ended, says=WORDS[4]) in answer
    assert not skipped_notices(api, session_id)
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).count() == 1


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny")
def test_a_tiny_product_with_no_guide_is_redrawn_from_the_real_photos_and_still_repeated(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted(product_guides.PURPOSE, lambda _: NOT_IN_PHOTO)

    picture = drawn_start(
        fake_model, say, steps, flagged(WORDS[0]), flagged(WORDS[1]), PICTURE_PASSES
    )

    first, second = handoffs(product_redraw.PURPOSE)
    job = Job.objects.get()
    real = [as_the_product.sent_as(job, item).file for item in as_the_product.real_photos(job)]
    for request in (first, second):
        assert set(request["pictures"][1:]) <= set(real)
        assert not any(line.startswith("Picture") for line in request["prompt"].splitlines()[1:])
    assert "guides" not in redraw_record(picture)
    assert f'"{WORDS[1]}"' in second["prompt"]
    assert len(redraw_record(picture)["redraws"]) == 2


# A product that is not tiny, or of unknown size (#1643): the picture is kept as drawn with its
# first check's ruling, and the Producer decides what to do with the flag.
NOT_TINY = pytest.mark.parametrize("longest_side_mm", [40, None], ids=["not-tiny", "unknown-size"])


def assert_kept_as_drawn(picture: ProducedItem, purpose: str, ruling: dict[str, Any]) -> None:
    assert not ModelCall.objects.filter(purpose=product_redraw.PURPOSE).exists()
    searches = ModelCall.objects.filter(
        purpose=product_look.BOX_PURPOSE, handoff__has_key="searching"
    )
    if purpose == "draw_product_shot":
        # The initial shot can measure the whole product for its optional zoom.
        searches = searches.filter(handoff__whole__isnull=True)
    assert not searches.exists()
    drawn_calls = ModelCall.objects.filter(purpose=purpose).order_by("pk")
    assert picture.file == drawn_calls.last().output["file"]  # type: ignore[index, union-attr]
    assert picture.ruling == {"status": "failed", "answers": ruling}
    assert "product_redraw" not in (picture.sent or {})


@NOT_TINY
@pytest.mark.usefixtures("scene_agent_ready", "drawing")
def test_a_flagged_starting_picture_of_a_product_not_tiny_is_kept_as_drawn(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, longest_side_mm: int | None
) -> None:
    sized(fake_model, longest_side_mm)

    picture = drawn_start(fake_model, say, steps, FLAGGED, PICTURE_PASSES)

    assert_kept_as_drawn(picture, DRAW_PURPOSE, FLAGGED)
    assert len(handoffs("check_scene_picture")) == 1
    answer = recent_results(fake_model)[-1].text
    assert SAYS in answer
    assert product_redraw.FLAGGED_LINE.format(says=SAYS) not in answer


@NOT_TINY
@pytest.mark.usefixtures("scene_agent_ready", "drawing")
def test_a_flagged_edit_of_a_product_not_tiny_is_kept_as_drawn(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, longest_side_mm: int | None
) -> None:
    sized(fake_model, longest_side_mm)
    drawn_start(fake_model, say, steps, PICTURE_PASSES)
    fake_model.respond("check_scene_picture", FLAGGED, PICTURE_PASSES)
    calling(
        fake_model,
        say,
        ("edit_scene_picture", {"scene": BROLL, "change": "Move the mug closer.", "keep": []}),
    )
    run(fake_model, steps)

    edited = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).latest("pk")
    assert_kept_as_drawn(edited, DRAW_PURPOSE, FLAGGED)
    assert product_redraw.FLAGGED_LINE.format(says=SAYS) not in recent_results(fake_model)[-1].text


@NOT_TINY
@pytest.mark.usefixtures("scene_agent_ready", "drawing")
def test_a_flagged_end_picture_of_a_product_not_tiny_is_kept_as_drawn(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, longest_side_mm: int | None
) -> None:
    sized(fake_model, longest_side_mm)
    drawn_start(fake_model, say, steps, PICTURE_PASSES)
    end_flagged = {**END_PICTURE_PASSES, "product_same": FLAGGED["product_same"]}
    fake_model.respond("check_scene_picture", end_flagged, END_PICTURE_PASSES)
    calling(fake_model, say, end_picture(scene=BROLL))
    run(fake_model, steps)

    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    assert_kept_as_drawn(end, "make_end_picture", end_flagged)
    assert product_redraw.FLAGGED_LINE.format(says=SAYS) not in recent_results(fake_model)[-1].text


@NOT_TINY
@pytest.mark.usefixtures("six_scenes", "drawing")
def test_a_flagged_product_shot_of_a_product_not_tiny_is_kept_as_drawn(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, longest_side_mm: int | None
) -> None:
    sized(fake_model, longest_side_mm)
    fake_model.respond("check_scene_picture", FLAGGED, PICTURE_PASSES)

    drawn(fake_model, say, steps, shots(1))

    picture = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert_kept_as_drawn(picture, "draw_product_shot", FLAGGED)
    changes = (picture.sent or {})["code_changes"]
    assert "Drawn starting from library photo 1." in changes
    assert product_redraw.FLAGGED_LINE.format(says=SAYS) not in changes


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny")
def test_a_skipped_repeat_ends_the_repeats_and_keeps_the_last_kept_picture(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> None:
    made: list[int] = []

    def two_then_broken(pictures: Any) -> bytes:
        made.append(1)
        if len(made) > 2:
            raise RuntimeError("the provider broke")
        return blue(pictures)

    fake_model.draws(product_redraw.PURPOSE, two_then_broken)

    picture = drawn_start(
        fake_model, say, steps, flagged(WORDS[0]), flagged(WORDS[1]), flagged(WORDS[2])
    )

    record = redraw_record(picture)
    assert len(record["redraws"]) == 2
    assert picture.file == record["redraws"][-1]["file"]
    assert picture.ruling == {"status": "failed", "answers": flagged(WORDS[2]), **MEASURED}
    [(_level, text)] = skipped_notices(api, session_id)
    assert "after 2 product redraws" in text
    answer = recent_results(fake_model)[-1].text
    line = product_redraw.REPEATED_LINE.format(times=2, ended=product_redraw.STOPPED, says=WORDS[2])
    assert line in answer


@pytest.mark.usefixtures("scene_agent_ready", "drawing", "tiny")
def test_a_tiny_product_drawn_in_a_colour_its_guides_do_not_show_is_redrawn_from_real_photos(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cut_and_send, "planned_colour", lambda _scene: "purple")

    picture = drawn_start(fake_model, say, steps, flagged(WORDS[0]), PICTURE_PASSES)

    job = Job.objects.get()
    assert not any(item.colour == "purple" for item in as_the_product.real_photos(job))
    [request] = handoffs(product_redraw.PURPOSE)
    assert not set(request["pictures"][1:]) & set(guide_files())
    assert "guides" not in redraw_record(picture)
