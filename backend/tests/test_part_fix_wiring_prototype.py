"""Prototype fix 8, the wiring (design thread "Get drawn products right in custom ads"): the
part fix reached at both moments, with the engine (agents/scene_agent/part_fix.py:fix_part)
faked here by its shape. Through the chat, outside services faked. Free fake run: prints what
the Producer reads at each step."""

from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents import look_check, part_fix_tool
from agents.scene_agent import part_fix, product_flags
from chat.models import Attachment
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import notices
from jobs.models import ProducedItem

from .conftest import MUG_SIDE, HeldSteps, recorded, results_of
from .test_bare_first_told_where_it_draws import PRODUCT_FAILS, answer_after
from .test_draw_product_shots import drawn, shots, six_scenes  # noqa: F401
from .test_one_agent_scene_pictures import draw, saved_plan  # noqa: F401
from .test_owner_says_product_looks_wrong import OWNER, checked, filed, pictures_of, told
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

PART = "the handle"
WHAT = "one round loop on the right side"


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The engine faked by its shape: each call is recorded; it returns a copy of the picture as
    the new picture, made from library photo 2 the zoom way, unless `reason` is set."""
    calls: list[dict[str, Any]] = []

    def fake(job: Any, key: str, **kwargs: Any) -> part_fix.PartFix:
        calls.append({"key": key, **kwargs})
        reason = engine_reason[0]
        if reason:
            return part_fix.PartFix("", "", "", reason, {"reason": reason})
        new = file_store.save(f"part-fix-{len(calls)}.png", file_store.read(key))
        owner = bool(kwargs.get("owner_photo"))
        return part_fix.PartFix(
            new,
            "zoom",
            kwargs.get("owner_photo") or "photo-2",
            "",
            {"photo": {"from": "owner" if owner else "picked", "number": 2, "among": 2}},
        )

    monkeypatch.setattr(part_fix, "fix_part", fake)
    return calls


engine_reason: list[str] = [""]


@pytest.fixture(autouse=True)
def _reset_reason() -> None:
    engine_reason[0] = ""


def fix_call(scene: int = 1) -> tuple[str, dict[str, Any]]:
    return part_fix_tool.TOOL, {"scene": scene, "part": PART, "what": WHAT}


@pytest.mark.usefixtures("saved_plan")
def test_moment_a_a_flagged_drawing_is_fixed_by_its_part_and_a_flag_after_it_changes_the_shot(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
    engine: list[dict[str, Any]],
) -> None:
    fake_model.respond("check_scene_picture", PRODUCT_FAILS, PRODUCT_FAILS)
    fake_model.respond("produce", turn(calls=[draw()]))
    first = answer_after(fake_model, say, steps)
    print("\nFIRST FLAG ANSWER:", first)
    assert part_fix_tool.FIRST_FLAG_PART_LINE in first

    told(fake_model, say, "Fix the handle.", fix_call())
    fixed = results_of(part_fix_tool.TOOL)[-1]
    print("\nPART FIX ANSWER:", fixed)
    [sent] = engine
    print("ENGINE GOT:", sent)
    assert sent["part"] == PART and sent["what"] == WHAT and sent["owner_photo"] == ""
    old, new = pictures_of(1)
    assert new.version == old.version + 1 and new.step_id == old.step_id
    assert new.sent["part_fix"]["moment"] == part_fix_tool.CHECK  # type: ignore[index]
    assert "from library photo 2" in fixed
    assert part_fix_tool.AFTER_PART_FIX_FLAG in fixed
    assert product_flags.SECOND_FLAG_FACT.format(count=2) in fixed
    assert len(product_flags.flagged(new.scene)) == 2  # type: ignore[arg-type]

    told(fake_model, say, "Fix it again.", fix_call())
    again = results_of(part_fix_tool.TOOL)[-1]
    print("\nPART FIX AGAIN:", again)
    assert again.startswith("Refused") and len(engine) == 1
    ran = recorded(api, session_id, kind=notices.PART_FIX_RAN.name)
    still = recorded(api, session_id, kind=notices.PART_FIX_STILL_FLAGGED.name)
    print("\nNOTICES:", ran, still)
    assert len(ran) == 1 and len(still) == 1


@pytest.mark.usefixtures("saved_plan")
def test_moment_a_a_passing_part_fix_is_kept_and_the_film_fact_follows(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    engine: list[dict[str, Any]],
) -> None:
    fake_model.respond("check_scene_picture", PRODUCT_FAILS, PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    answer_after(fake_model, say, steps)
    told(fake_model, say, "Fix the handle.", fix_call())
    fixed = results_of(part_fix_tool.TOOL)[-1]
    print("\nPASSING PART FIX:", fixed)
    assert '"status": "passed"' in fixed
    assert part_fix_tool.AFTER_PART_FIX_FLAG not in fixed


@pytest.mark.usefixtures("saved_plan")
def test_moment_a_no_photo_shows_the_part_draws_nothing_and_says_change_the_shot(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
    engine: list[dict[str, Any]],
) -> None:
    fake_model.respond("check_scene_picture", PRODUCT_FAILS)
    fake_model.respond("produce", turn(calls=[draw()]))
    answer_after(fake_model, say, steps)
    engine_reason[0] = "no_photo"
    told(fake_model, say, "Fix the handle.", fix_call())
    answer = results_of(part_fix_tool.TOOL)[-1]
    print("\nNO PHOTO:", answer)
    assert answer.startswith("Nothing was drawn for scene 1: no real photo shows the handle")
    assert part_fix_tool.NO_PHOTO_OWNER not in answer
    assert len(pictures_of(1)) == 1
    assert len(recorded(api, session_id, kind=notices.PART_FIX_NO_PHOTO.name)) == 1


@pytest.mark.usefixtures("saved_plan")
def test_moment_a_a_picture_that_passed_is_refused_before_anything_is_paid(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    engine: list[dict[str, Any]],
) -> None:
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    answer_after(fake_model, say, steps)
    told(fake_model, say, "Fix the handle.", fix_call())
    answer = results_of(part_fix_tool.TOOL)[-1]
    print("\nPASSED, REFUSED:", answer)
    assert answer.startswith("Refused") and not engine


def part_checked(**extra: Any) -> tuple[str, Any]:
    name, arguments = checked("right", fix=look_check.PART)
    return name, {**arguments, "part": PART, "what": WHAT, **extra}


@pytest.mark.usefixtures("six_scenes")
def test_moment_b_the_owners_photo_goes_to_the_engine_and_the_new_picture_is_kept(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
    engine: list[dict[str, Any]],
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    fake_model.respond("produce", turn(calls=[filed()]))
    say(OWNER, ("handle.png", MUG_SIDE))
    photo = Attachment.objects.filter(kind=Attachment.Kind.PICTURE).order_by("pk").last()
    assert photo is not None
    told(fake_model, say, "Fix it.", part_checked())
    answer = results_of("check_product_look")[-1]
    print("\nOWNER FIX ANSWER:", answer)
    [sent] = engine
    print("ENGINE GOT:", sent)
    assert sent["owner_photo"] == photo.file
    old, new = pictures_of(2)
    assert new.sent["part_fix"]["moment"] == part_fix_tool.OWNER  # type: ignore[index]
    assert "from the owner's photo" in answer
    assert look_check.OUT_OF_DATE in answer


@pytest.mark.usefixtures("six_scenes")
def test_moment_b_no_photo_settles_the_filing_and_says_change_the_shot_and_tell_the_owner(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    engine: list[dict[str, Any]],
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    told(fake_model, say, OWNER, filed())
    engine_reason[0] = "no_photo"
    told(fake_model, say, "Fix it.", part_checked())
    answer = results_of("check_product_look")[-1]
    print("\nOWNER NO PHOTO:", answer)
    [sent] = engine
    assert sent["owner_photo"] == ""
    assert part_fix_tool.NO_PHOTO_OWNER in answer
    assert len(pictures_of(2)) == 1
    from agents.models import AskedChangeFiling

    assert AskedChangeFiling.objects.get().look_checked is not None


@pytest.mark.usefixtures("six_scenes")
def test_moment_b_blank_part_is_refused_and_nothing_saved(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    engine: list[dict[str, Any]],
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    told(fake_model, say, OWNER, filed())
    told(fake_model, say, "Fix it.", part_checked(part=" "))
    answer = results_of("check_product_look")[-1]
    assert answer.startswith("Refused") and "part is empty" in answer and not engine
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).count() == 2


# --- With Builder A's real engine (models faked) -------------------------------------------------

from .test_part_fix_prototype import BIG, SMALL, drawing, finder, picked  # noqa: E402, F401


@pytest.mark.usefixtures("saved_plan", "drawing")
def test_real_engine_moment_a_zoom_way_from_the_picked_photo(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> None:
    finder(fake_model, SMALL)
    picked(fake_model, lambda numbers: numbers[-1])
    fake_model.respond("check_scene_picture", PRODUCT_FAILS, PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    first = answer_after(fake_model, say, steps)
    assert part_fix_tool.FIRST_FLAG_PART_LINE in first
    told(fake_model, say, "Fix the handle.", fix_call())
    fixed = results_of(part_fix_tool.TOOL)[-1]
    print("\nREAL ENGINE, MOMENT A:", fixed)
    old, new = pictures_of(1)
    record = new.sent["part_fix"]  # type: ignore[index]
    print("RECORD:", {k: v for k, v in record.items() if k not in ("first_file",)})
    assert record["way"] == "zoom" and record["moment"] == part_fix_tool.CHECK
    assert '"status": "passed"' in fixed and "from library photo" in fixed
    ran = recorded(api, session_id, kind=notices.PART_FIX_RAN.name)
    print("NOTICES:", ran)
    assert len(ran) == 1


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_real_engine_moment_b_whole_way_from_the_owners_photo(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> None:
    finder(fake_model, BIG)
    picked(fake_model, lambda numbers: numbers[0])
    drawn(fake_model, say, steps, shots(1, 2))
    fake_model.respond("produce", turn(calls=[filed()]))
    say(OWNER, ("handle.png", MUG_SIDE))
    told(fake_model, say, "Fix it.", part_checked())
    answer = results_of("check_product_look")[-1]
    print("\nREAL ENGINE, MOMENT B:", answer)
    old, new = pictures_of(2)
    record = new.sent["part_fix"]  # type: ignore[index]
    print("RECORD:", {k: v for k, v in record.items() if k not in ("first_file",)})
    assert record["way"] == "whole" and record["photo"]["from"] == "owner"
    assert "from the owner's photo" in answer
    assert not ModelCall.objects.filter(purpose=part_fix.PICK_PURPOSE).exists()


@pytest.mark.usefixtures("saved_plan", "drawing")
def test_real_engine_moment_a_picker_answers_none(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> None:
    finder(fake_model, SMALL)
    picked(fake_model, lambda numbers: 0)
    fake_model.respond("check_scene_picture", PRODUCT_FAILS)
    fake_model.respond("produce", turn(calls=[draw()]))
    answer_after(fake_model, say, steps)
    told(fake_model, say, "Fix the handle.", fix_call())
    answer = results_of(part_fix_tool.TOOL)[-1]
    print("\nREAL ENGINE, NO PHOTO:", answer)
    assert "no real photo shows the handle" in answer and len(pictures_of(1)) == 1
    assert len(recorded(api, session_id, kind=notices.PART_FIX_NO_PHOTO.name)) == 1
