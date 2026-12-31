from collections.abc import Sequence

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents import product_shots
from agents.models import ToolCall
from agents.one_agent_pictures import EditScenePicture, edit_picture
from agents.scene_agent import shot_side_after_draw
from agents.scene_agent.photos import CUSTOMER_PHOTO_LINE
from agents.scene_agent.picture_check import check as check_picture
from gateway.fake import FakeModel
from gateway.gateway import charged_to
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import notices, product_edges, real_pictures
from jobs.library import (
    CustomerPhoto,
    FrameWords,
    LibraryEntry,
    PagePhoto,
    PictureLabel,
    Side,
    add_to_library,
)
from jobs.models import Job, LibraryItem, ProducedItem, SceneStep

from .conftest import WorkerStopped, handoffs, picture, recorded
from .test_draw_product_shots import (
    form,
    shots,
    six_scenes,  # noqa: F401
    start_shots,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("six_scenes")]


def run(step: SceneStep) -> ProducedItem:
    with charged_to(step.tool_call, save_picture_intent=True):
        return product_shots.draw_shot(step)


def start() -> SceneStep:
    start_shots(shots(1)[1])
    return SceneStep.objects.get()


def answer(fake_model: FakeModel, side: Side) -> None:
    fake_model.respond(shot_side_after_draw.PURPOSE, {"side": side, "second_side": "none"})


def mark(fake_model: FakeModel, job: Job, item: LibraryEntry, *, whole: bool = True) -> None:
    fake_model.respond(
        product_edges.PURPOSE,
        {"edges_cut": [] if whole else ["right"], "whole_product": whole},
    )
    assert product_edges.mark(job, item).whole is whole


@pytest.mark.parametrize("case", ["unknown answer", "unknown label", "no match", "fault", "off"])
def test_the_original_drawing_is_kept_when_a_side_cannot_be_matched(
    fake_model: FakeModel, api: APIClient, session_id: str, settings: Settings, case: str
) -> None:
    if case == "off":
        settings.SIDE_CHECK_AFTER_DRAW = False
    elif case == "fault":
        fake_model.respond(shot_side_after_draw.PURPOSE, BlockedBySafetyFilter("refused"))
    else:
        if case == "unknown label":
            LibraryItem.objects.filter(number=1).update(side="none")
        answer(fake_model, "none" if case == "unknown answer" else "back")

    made = run(start())

    [original] = ModelCall.objects.filter(purpose=product_shots.SHOT_PURPOSE)
    assert isinstance(original.output, dict)
    assert made.file == original.output["file"]
    kept = form(made)
    assert kept["start_from"] == 1
    if case == "off":
        assert not handoffs(shot_side_after_draw.PURPOSE)
        assert "side_after_draw" not in kept
        return
    assert len(handoffs(shot_side_after_draw.PURPOSE)) == 1
    record = kept["side_after_draw"]
    assert record["ran"] is False
    if case == "no match":
        [notice] = recorded(api, session_id, kind=notices.SHOT_SIDE_NO_MATCH.name)
        assert notice[0] == "info"
        assert made.sent is not None
        assert (
            shot_side_after_draw.NO_MATCH_LINE.format(scene=1, side="back", label="front", photo=1)
            in made.sent["code_changes"]
        )
    elif case == "fault":
        assert record["side"] is None
        assert recorded(api, session_id, kind=notices.SHOT_SIDE_AFTER_DRAW_UNANSWERED.name)
    else:
        assert not record["reason"]


def test_a_redraw_uses_the_widest_whole_photo_then_the_lower_number(fake_model: FakeModel) -> None:
    job = Job.objects.get()
    answer(fake_model, "side")
    [original_side] = [photo for photo in real_pictures.real_pictures(job) if photo.number == 2]
    LibraryItem.objects.filter(number=2).update(words=FrameWords().model_dump(mode="json"))
    mark(fake_model, job, original_side)
    label = PictureLabel(kind="side", side="side", alone="yes", colour="green", label="The side.")
    candidates = []
    for number, (width, whole) in enumerate([(1800, True), (1800, True), (2000, False)], 3):
        key = file_store.save(f"side-{number}.png", picture(width, 1200, (number, 120, 70)))
        candidate = add_to_library(job, key, label, PagePhoto(photo=number), words=FrameWords())
        mark(fake_model, job, candidate, whole=whole)
        candidates.append(candidate)

    made = run(start())

    _, redraw = handoffs(product_shots.SHOT_PURPOSE)
    assert redraw["pictures"] == [candidates[0].file]
    assert form(made)["start_from"] == candidates[0].number


def test_the_redraw_uses_one_product_photo_and_an_edit_inherits_it(fake_model: FakeModel) -> None:
    job = Job.objects.get()
    job.product_colour = "blue"
    job.save(update_fields=["product_colour"])
    LibraryItem.objects.filter(number=2).update(
        colour="blue", words=FrameWords().model_dump(mode="json")
    )
    [replacement] = [photo for photo in real_pictures.real_pictures(job) if photo.number == 2]
    mark(fake_model, job, replacement)
    answer(fake_model, "side")

    made = run(start())

    original, redraw = handoffs(product_shots.SHOT_PURPOSE)
    assert original["pictures"][1:] == [replacement.file]
    assert redraw["pictures"] == [replacement.file]
    colour_line = f"Image 2: {product_shots.COLOUR_PHOTO_LINE.format(colour='blue')}\n"
    assert redraw["prompt"] == original["prompt"].replace(colour_line, "", 1)
    assert made.step_id is not None
    SceneStep.objects.filter(pk=made.step_id).update(status=SceneStep.Status.FINISHED)
    args = {"scene": 1, "picture": made.pk, "change": "Brighten the light.", "keep": []}
    session = job.session
    assert session is not None
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool=EditScenePicture.name,
        call_id="edit-the-redraw",
        arguments=args,
    )
    EditScenePicture.model_validate(args).run(call)
    with charged_to(call, save_picture_intent=True):
        edit_picture(call.scene_steps.get())

    [edited] = handoffs("draw_scene_picture")
    assert edited["pictures"] == [made.file, replacement.file]
    assert len(handoffs(shot_side_after_draw.PURPOSE)) == 1


@pytest.mark.parametrize("stop_at", ["refused redraw", "interrupted redraw", "after redraw"])
def test_a_restarted_step_reuses_the_side_answer_and_the_redraw(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    stop_at: str,
) -> None:
    job = Job.objects.get()
    LibraryItem.objects.filter(number=2).update(words=FrameWords().model_dump(mode="json"))
    [replacement] = [photo for photo in real_pictures.real_pictures(job) if photo.number == 2]
    mark(fake_model, job, replacement)
    answer(fake_model, "side")

    def draw(references: Sequence[bytes]) -> bytes:
        if references[0] == file_store.read(replacement.file):
            if stop_at == "refused redraw":
                raise BlockedBySafetyFilter("the redraw was refused")
            if stop_at == "interrupted redraw":
                raise WorkerStopped
        return picture(72, 128, (70, 80, 90))

    def stop_before_check(*_: object, **_kwargs: object) -> None:
        monkeypatch.setattr(product_shots, "check", check_picture)
        raise WorkerStopped

    fake_model.draws(product_shots.SHOT_PURPOSE, draw)
    if stop_at == "after redraw":
        monkeypatch.setattr(product_shots, "check", stop_before_check)
    step = start()
    if stop_at == "refused redraw":
        made = run(step)
    else:
        with pytest.raises(WorkerStopped):
            run(step)
        step.refresh_from_db()
        if stop_at == "after redraw":
            settings.SIDE_CHECK_AFTER_DRAW = False
        made = run(step)

    first, redraw = ModelCall.objects.filter(purpose=product_shots.SHOT_PURPOSE).order_by("pk")
    assert len(handoffs(shot_side_after_draw.PURPOSE)) == 1
    if stop_at == "after redraw":
        assert isinstance(redraw.output, dict)
        assert made.file == redraw.output["file"]
        assert form(made)["start_from"] == 2
    else:
        assert isinstance(first.output, dict)
        assert made.file == first.output["file"]
        assert form(made)["start_from"] == 1
    assert len(recorded(api, session_id, kind=notices.SHOT_SIDE_REDRAWN.name)) == 1


def test_turning_the_check_off_on_pickup_never_starts_a_new_redraw(
    fake_model: FakeModel, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stop_before_choosing(*_: object) -> None:
        raise WorkerStopped

    answer(fake_model, "side")
    monkeypatch.setattr(shot_side_after_draw, "_best_photo", stop_before_choosing)
    step = start()
    with pytest.raises(WorkerStopped):
        run(step)

    settings.SIDE_CHECK_AFTER_DRAW = False
    step.refresh_from_db()
    made = run(step)

    assert len(handoffs(shot_side_after_draw.PURPOSE)) == 1
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 1
    assert form(made)["start_from"] == 1


def test_failed_setup_keeps_the_first_drawing(
    fake_model: FakeModel, api: APIClient, session_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(*_: object) -> None:
        raise OSError("The photo store was unavailable.")

    answer(fake_model, "side")
    monkeypatch.setattr(shot_side_after_draw, "_best_photo", unavailable)

    made = run(start())

    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 1
    assert form(made)["start_from"] == 1
    assert recorded(api, session_id, kind=notices.SHOT_SIDE_LOOKUP_FAILED.name)


@pytest.mark.parametrize("shop_matches", [False, True])
def test_matching_side_prefers_a_shop_photo_and_draws_from_a_customer_photo_as_needed(
    shop_matches: bool, fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    job = Job.objects.get()
    answer(fake_model, "side")
    LibraryItem.objects.filter(number=2).update(words=FrameWords().model_dump(mode="json"))
    shop = next(photo for photo in real_pictures.real_pictures(job) if photo.number == 2)
    if shop_matches:
        mark(fake_model, job, shop)
    refs = []
    sides: list[tuple[int, Side]] = [(3, "front"), (4, "side")]
    for number, side in sides:
        key = file_store.save(f"customer-{number}.png", picture(1600, 1000, (number, 120, 70)))
        job.product.photos.create(position=number, file=key, from_customer=True)
        refs.append(
            add_to_library(
                job,
                key,
                PictureLabel(
                    kind="side",
                    side=side,
                    alone="yes",
                    colour="green",
                    label="The mug in a customer review.",
                ),
                CustomerPhoto(photo=number),
                words=None,
            )
        )
    first, alternate = refs
    mark(fake_model, job, alternate)
    args = shots(1)[1]
    args["shots"][0]["photo_this_way"] = first.number
    start_shots(args)

    made = run(SceneStep.objects.get())

    _, redraw = handoffs(product_shots.SHOT_PURPOSE)
    assert redraw["pictures"] == ([shop.file] if shop_matches else [alternate.file])
    assert (CUSTOMER_PHOTO_LINE in redraw["prompt"]) is not shop_matches
    assert made.sent is not None
    line = " ".join(made.sent["code_changes"])
    assert shot_side_after_draw.GUESSED_CUSTOMER_LINE.format(first=first.number) in line
    assert shot_side_after_draw.GUESSED_LINE.format(first=first.number) not in line
    if not shop_matches:
        assert (
            shot_side_after_draw.CUSTOMER_REDRAW_LINE.format(
                scene=1, side="side", first=first.number, label="front", photo=alternate.number
            )
            in line
        )
        assert recorded(api, session_id, kind="customer_photo_side_source")
        [named, fallback] = recorded(api, session_id, kind="customer_photo_drawn_from")
        assert f"customer photo {first.number}" in named[1]
        assert f"customer photo {alternate.number}" in fallback[1]
        assert "same side and a usable option exists: yes." in fallback[1]


def test_a_redraw_the_first_azure_model_refused_is_kept_from_the_second(
    fake_model: FakeModel, settings: Settings
) -> None:
    job = Job.objects.get()
    settings.AZURE_PICTURES_KEY = "azure-key"
    settings.AZURE_PICTURES_BASE_URL = "https://ours.openai.azure.com/openai/v1/"
    LibraryItem.objects.filter(number=2).update(words=FrameWords().model_dump(mode="json"))
    [other] = [photo for photo in real_pictures.real_pictures(job) if photo.number == 2]
    mark(fake_model, job, other)
    answer(fake_model, "side")
    redraws: list[None] = []

    def draw(shown: Sequence[bytes]) -> bytes:
        if shown[0] == file_store.read(other.file):
            redraws.append(None)
            if len(redraws) == 1:
                raise BlockedBySafetyFilter("refused")
        return picture(72, 128, (70, 80, 90 + len(redraws)))

    fake_model.draws(product_shots.SHOT_PURPOSE, draw)

    made = run(start())

    redrawn = ModelCall.objects.filter(purpose=product_shots.SHOT_PURPOSE).latest("pk")
    assert isinstance(redrawn.output, dict)
    assert len(redraws) == 2
    assert made.file == redrawn.output["file"]
