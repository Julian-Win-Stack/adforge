"""The optional zoom makes one attempt and retains only a measured, size-safe edit."""

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.pause import StoppedByPause
from agents.scene_agent import zoom_after_draw
from gateway.fake import FakeModel
from gateway.gateway import charged_to, checked_before_paid_work
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import product_look
from jobs.models import Job

from .conftest import handoffs, picture, recorded
from .test_part_fix import part_fix_shot  # noqa: F401
from .test_part_fix_zoom import AT_LINE, BEFORE, found

ZOOM, PUT_BACK = "zoom_small_product", "zoom_small_put_back"
EMPTY = {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0}


def run(shot: tuple[Job, str, str]) -> zoom_after_draw.ZoomResult:
    job, drawn, photo = shot
    return zoom_after_draw.redraw(job, drawn, photo, scene=1)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("before", "enabled", "reason"),
    [
        (AT_LINE, True, "at_or_over_zoom_line"),
        (EMPTY, True, "not_found"),
        (BEFORE, False, "disabled"),
    ],
)
def test_zoom_is_skipped_when_not_needed_or_disabled(
    fake_model: FakeModel,
    shot: tuple[Job, str, str],
    settings: Settings,
    before: dict[str, float],
    enabled: bool,
    reason: str,
) -> None:
    settings.ZOOM_SMALL_AFTER_DRAW = enabled
    found(fake_model, before)

    result = run(shot)

    assert result.file == shot[1]
    assert result.record["reason"] == reason and result.record["ran"] is False
    assert not handoffs(ZOOM) and not handoffs(PUT_BACK)
    assert bool(handoffs("find_drawn_product")) is enabled


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("after", "reason"),
    [({**BEFORE, "right": 0.27}, "size"), (EMPTY, "size_unmeasured"), (BEFORE, "")],
)
def test_only_the_measured_size_safe_zoom_is_kept(
    fake_model: FakeModel,
    shot: tuple[Job, str, str],
    api: APIClient,
    session_id: str,
    after: dict[str, float],
    reason: str,
) -> None:
    found(fake_model, BEFORE, after)
    zoomed = picture(1152, 2048, (80, 100, 120))
    fake_model.draws(PUT_BACK, lambda _: zoomed)

    result = run(shot)

    assert result.record["ran"] is True and result.record["product_width_px"] == 115
    assert result.record["reason"] == reason
    assert result.record["kept"] is (not reason)
    assert result.record["steps"][PUT_BACK]["drawn_on"] == "openai"
    assert len(handoffs(ZOOM)) == len(handoffs(PUT_BACK)) == 1
    [request] = handoffs(ZOOM)
    assert request["pictures"][1:] == [shot[2]]
    assert request["prompt"] == zoom_after_draw.SMALL_WORDS
    assert request["moderation"] == "low"
    if reason:
        assert result.file == shot[1]
        assert recorded(api, session_id, kind="small_product_zoom_dropped")
    else:
        assert file_store.read(result.file) == zoomed
        assert result.record["size_off"] == 0
        assert recorded(api, session_id, kind="small_product_zoomed")


@pytest.mark.django_db
def test_repeated_filter_refusals_keep_the_first_picture_without_a_whole_redraw(
    fake_model: FakeModel, shot: tuple[Job, str, str], settings: Settings
) -> None:
    settings.AZURE_PICTURES_KEY = "azure-test"
    found(fake_model, BEFORE)
    fake_model.respond(ZOOM, *([BlockedBySafetyFilter("refused")] * 5))

    result = run(shot)

    assert result.file == shot[1] and result.record["reason"] == "refused"
    assert fake_model.pictures_drawn_on == ["azure"] * 2 + ["openai"] * 3
    assert len(result.record["steps"][ZOOM]["refused"]) == 3
    assert not handoffs(PUT_BACK) and not handoffs("fix_part_whole")


@pytest.mark.django_db
def test_a_broken_zoom_keeps_the_original_but_a_pause_stops_it(
    fake_model: FakeModel, shot: tuple[Job, str, str]
) -> None:
    found(fake_model, BEFORE)
    fake_model.respond(ZOOM, RuntimeError("picture service broke"), StoppedByPause("The draw ran."))

    failed = run(shot)

    assert failed.file == shot[1] and failed.record["reason"] == "failed"
    with pytest.raises(StoppedByPause):
        run(shot)


@pytest.mark.django_db
@pytest.mark.parametrize("put_back_finished", [False, True])
def test_an_uncertain_paid_zoom_is_not_submitted_again(
    fake_model: FakeModel,
    shot: tuple[Job, str, str],
    api: APIClient,
    session_id: str,
    put_back_finished: bool,
) -> None:
    from agents.models import ToolCall

    job = shot[0]
    call = ToolCall.objects.create(
        session_id=session_id, job=job, agent="producer", tool="draw_product_shots", arguments={}
    )
    ModelCall.objects.create(
        tool_call=call,
        job=job,
        model="gpt-image-2.6-sunburst",
        provider="openai",
        purpose=ZOOM,
        attempt=1,
        handoff={},
        outcome=ModelCall.Outcome.SUCCEEDED if put_back_finished else ModelCall.Outcome.STARTED,
        output={"file": "finished-piece.png"} if put_back_finished else None,
        duration_ms=0,
    )
    finished = file_store.save("finished.png", picture(1152, 2048, (90, 110, 140)))
    if put_back_finished:
        ModelCall.objects.create(
            tool_call=call,
            job=job,
            model="gpt-image-2.6-sunburst",
            provider="azure",
            purpose=PUT_BACK,
            attempt=1,
            handoff={},
            outcome=ModelCall.Outcome.SUCCEEDED,
            output={"file": finished},
            duration_ms=0,
        )
    found(fake_model, BEFORE, BEFORE)

    with charged_to(call):
        result = run(shot)

    assert not fake_model.edits_asked
    if put_back_finished:
        assert result.file == finished and result.record["kept"] is True
        assert result.record["steps"][PUT_BACK]["drawn_on"] == "azure"
    else:
        assert result.file == shot[1] and result.record["reason"] == "interrupted"
        assert recorded(api, session_id, kind="small_product_zoom_dropped")


@pytest.mark.django_db
@pytest.mark.parametrize("azure_refused_put_back", [False, True])
def test_a_paid_crop_resumes_only_its_put_back_and_keeps_the_resized_file_on_replay(
    fake_model: FakeModel,
    shot: tuple[Job, str, str],
    api: APIClient,
    session_id: str,
    azure_refused_put_back: bool,
) -> None:
    from agents.models import ToolCall

    job = shot[0]
    call = ToolCall.objects.create(
        session_id=session_id, job=job, agent="producer", tool="draw_product_shots", arguments={}
    )
    piece = file_store.save("paid-piece.png", picture(1024, 1024, (90, 110, 140)))
    ModelCall.objects.create(
        tool_call=call,
        job=job,
        model="gpt-image-2.6-sunburst",
        provider="openai",
        purpose=ZOOM,
        attempt=1,
        handoff={},
        outcome=ModelCall.Outcome.SUCCEEDED,
        output={"file": piece},
        duration_ms=0,
    )
    if azure_refused_put_back:
        # The worker stopped before the next model was asked.
        ModelCall.objects.create(
            tool_call=call,
            job=job,
            model="gpt-image-2.6-sunburst",
            provider="azure",
            purpose=PUT_BACK,
            attempt=1,
            handoff={"pictures": []},
            outcome=ModelCall.Outcome.FAILED,
            error="BlockedBySafetyFilter: refused",
            duration_ms=0,
        )
    found(fake_model, BEFORE, BEFORE)
    fake_model.draws(PUT_BACK, lambda _: picture(1024, 1024, (80, 100, 120)))

    with charged_to(call, save_picture_intent=True):
        result = run(shot)
        replay = run(shot)

    assert result.file != shot[1] and result.record["kept"] is True
    assert result == replay
    assert result.record["output_size"] == "1024x1024"
    assert fake_model.edits_asked == [(PUT_BACK, "1152x2048")]
    put_back = handoffs(PUT_BACK)[-1]
    assert put_back["pictures"][1] == piece
    looked = handoffs(product_look.BOX_PURPOSE)
    assert len(looked) == 2 and not any("product_to_find" in each for each in looked)
    assert len(recorded(api, session_id, kind="small_product_zoomed")) == 1
    assert len(recorded(api, session_id, kind="part_fix_image_rescaled")) == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("error", "reason"),
    [("BlockedBySafetyFilter: refused", "refused"), ("RuntimeError: broken", "failed")],
)
def test_resume_keeps_a_definitive_fault_distinct_from_an_uncertain_send(
    fake_model: FakeModel,
    shot: tuple[Job, str, str],
    api: APIClient,
    session_id: str,
    error: str,
    reason: str,
) -> None:
    from agents.models import ToolCall

    job = shot[0]
    call = ToolCall.objects.create(
        session_id=session_id, job=job, agent="producer", tool="draw_product_shots", arguments={}
    )
    ModelCall.objects.create(
        tool_call=call,
        job=job,
        model="gpt-image-2.6-sunburst",
        provider="openai",
        purpose=ZOOM,
        attempt=1,
        handoff={},
        outcome=ModelCall.Outcome.FAILED,
        error=error,
        duration_ms=0,
    )
    found(fake_model, BEFORE)

    with charged_to(call):
        result = run(shot)
        assert run(shot) == result

    assert result.file == shot[1] and result.record["reason"] == reason
    assert not fake_model.edits_asked
    assert len(recorded(api, session_id, kind="small_product_zoom_dropped")) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("stopping_at", [1, 2])
def test_a_pause_stops_before_the_next_zoom_measurement(
    fake_model: FakeModel, shot: tuple[Job, str, str], stopping_at: int
) -> None:
    checked = 0

    def check(purpose: str) -> None:
        nonlocal checked
        if purpose == product_look.BOX_PURPOSE:
            checked += 1
            if checked == stopping_at:
                raise StoppedByPause("The next measurement was not sent.")

    found(fake_model, BEFORE, BEFORE)
    with checked_before_paid_work(check), pytest.raises(StoppedByPause):
        run(shot)

    assert len(handoffs(product_look.BOX_PURPOSE)) == stopping_at - 1
