"""The plan tools save the photo showing how the product is used."""

import io
from typing import Any

import PIL.Image
import pytest

from adforge import file_store
from agents.loop import Refused, settle
from agents.models import ToolCall
from agents.plan_tools import OneAgentWritePlan
from agents.producer import PRODUCER
from agents.producer_scenes import OneAgentAddScene, OneAgentEditScene
from chat.models import Session
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs.models import Job, Product
from jobs.plan_edits import scene_plan
from jobs.plan_form import SceneWithPurpose

from .conftest import shop_owner
from .test_free_scene_plan import free_plan, free_scene

pytestmark = pytest.mark.django_db


def _run(
    job: Job,
    tool: type[OneAgentWritePlan | OneAgentAddScene | OneAgentEditScene],
    args: dict[str, Any],
    *,
    restarted: bool = False,
    legacy: bool = False,
) -> str:
    assert job.session is not None
    call = ToolCall.objects.create(
        session=job.session,
        job=job,
        agent="producer",
        tool=tool.name,
        form_version=0 if legacy else tool.form_version,
        call_id=f"plan_call_{ToolCall.objects.count()}",
        arguments=args,
        why="Save the scene plan.",
    )
    if restarted:
        assert settle(PRODUCER, call, restarted=True)
        call.refresh_from_db()
        assert call.arguments == args
        return call.result
    return tool.model_validate(call.arguments).run(call)


@pytest.fixture
def photographed_ad() -> Job:
    session = Session.objects.create(owner=shop_owner())
    Product.objects.create(
        session=session, product_url="https://shop.test/mug", page_html_key="pages/mug.html"
    )
    ad = Job.start(session)
    ad.product.photos.create(position=1, file="photos/mug.png")
    # The side question at the plan reads the photo a drawn shot names.
    picture = io.BytesIO()
    PIL.Image.new("RGB", (8, 8), "green").save(picture, "PNG")
    file_store.keep_as("library/1.png", picture.getvalue())
    for number, source in (
        (1, {"came_from": "page_photo", "photo": 1}),
        (2, {"came_from": "product_only", "of": 1}),
    ):
        ad.product.library.create(
            number=number,
            file=f"library/{number}.png",
            kind="in-use" if number == 1 else "side",
            source=source,
            side="front",
            alone="no" if number == 1 else "yes",
            colour="green",
            label="The green mug being held by its handle." if number == 1 else "The mug alone.",
        )
    return ad


def test_photo_choice_is_kept_when_a_scene_is_reused_or_retimed(photographed_ad: Job) -> None:
    job = photographed_ad
    original = free_scene(photo_this_way=1)
    _run(job, OneAgentWritePlan, free_plan(original, product_photos=[1]))
    initial = job.scenes.get()

    kept_scene = {"same_as": 1, "shows": "", "text_only": False}
    _run(job, OneAgentWritePlan, free_plan(kept_scene, key_moment=None, product_photos=[1]))
    retimed = {name: value for name, value in original.items() if name != "photo_this_way"}
    _run(job, OneAgentEditScene, {"scene": 1, "scene_plan": retimed | {"seconds": 4}})

    kept = job.scenes.get()
    assert kept.pk == initial.pk and kept.seconds == 4
    saved = scene_plan(kept)
    assert isinstance(saved, SceneWithPurpose) and saved.photo_this_way == 1


def test_plan_tools_save_none_for_unknown_photos_and_versions(photographed_ad: Job) -> None:
    job = photographed_ad
    written = _run(
        job, OneAgentWritePlan, free_plan(free_scene(photo_this_way=999), product_photos=[1])
    )
    assert "Code changed: Scene 1: library photo 999" in written
    original = job.scenes.get(number=1)
    assert original.photo_this_way == "none"

    retry = _run(
        job,
        OneAgentWritePlan,
        free_plan(
            {"same_as": 1, "shows": "", "text_only": False, "photo_this_way": 999},
            key_moment=None,
            product_photos=[1],
        ),
    )
    assert "Code changed: Scene 1: library photo 999" in retry
    assert job.scenes.get(number=1).pk == original.pk

    answer = _run(job, OneAgentAddScene, {"at": 2, "scene_plan": free_scene(photo_this_way=2)})
    assert "Code changed: Scene 2: library photo 2" in answer
    assert job.scenes.get(number=2).photo_this_way == "none"

    edited = _run(job, OneAgentEditScene, {"scene": 2, "scene_plan": free_scene(photo_this_way=1)})
    assert edited.startswith("Changed the plan:")
    assert job.scenes.get(number=2).photo_this_way == "1"


def test_all_plan_tools_refuse_current_blanks_and_accept_legacy_checkpoint_replay(
    photographed_ad: Job,
) -> None:
    job = photographed_ad
    blank = free_scene()
    del blank["photo_this_way"]
    written = free_plan(blank, product_photos=[1])
    del written["scenes"][0]["photo_this_way"]
    for tool, args, number in (
        (OneAgentWritePlan, written, 1),
        (OneAgentEditScene, {"scene": 1, "scene_plan": blank | {"shows": "A hand lifts it."}}, 1),
        (OneAgentAddScene, {"at": 2, "scene_plan": blank}, 2),
    ):
        with pytest.raises(Refused, match=f"Scene {number}: the photo_this_way box is blank"):
            _run(job, tool, args)
        replayed = _run(job, tool, args, restarted=True)
        assert replayed.startswith("Refused:")
        assert f"Scene {number}: the photo_this_way box is blank" in replayed

        legacy_result = _run(job, tool, args, restarted=True, legacy=True)
        assert legacy_result.startswith(("Saved", "Changed the plan:"))
        assert job.scenes.get(number=number).photo_this_way == ""

    result = _run(job, OneAgentEditScene, {"scene": 2, "scene_plan": blank | {"seconds": 4}})
    assert result.startswith("Changed the plan:")
    assert job.scenes.get(number=2).photo_this_way == ""


def test_photo_choice_metadata_does_not_invalidate_a_paused_step(photographed_ad: Job) -> None:
    job = photographed_ad
    blank = free_plan(free_scene(), product_photos=[1])
    del blank["scenes"][0]["photo_this_way"]
    _run(job, OneAgentWritePlan, blank, restarted=True, legacy=True)
    before = job.scenes.get()
    fingerprint = before.plan_print()

    _run(job, OneAgentEditScene, {"scene": 1, "scene_plan": free_scene(photo_this_way=1)})
    after = job.scenes.get()
    assert after.photo_this_way == "1"
    assert after.plan_print() == fingerprint


def test_plan_and_scene_edits_refuse_a_side_the_photo_does_not_show(
    photographed_ad: Job, fake_model: FakeModel
) -> None:
    """Fix 9 item 6 at the plan: write_plan and edit_scene ask the side question of a drawn
    shot's photo_this_way photo and send back only a side it doesn't show at all."""
    fake_model.answer_unscripted(
        "shot_side_check",
        lambda request: {
            "photo_shows": "the front",
            "shot_needs": "the back"
            if "behind" in request.handoff.model_dump()["shot"]
            else "the front",
            "unseen_side": "behind" in request.handoff.model_dump()["shot"],
            "why": "The back is not in the photo.",
        },
    )
    job = photographed_ad
    back = free_scene(photo_this_way=1, shows="The mug seen from behind on a shelf.")
    with pytest.raises(Refused) as refused:
        _run(job, OneAgentWritePlan, free_plan(back, product_photos=[1]))
    assert "Scene 1: the shot's camera sees the back, and library photo 1 shows the front" in str(
        refused.value
    )
    assert "real photos by side: front: 1." in str(refused.value)

    _run(job, OneAgentWritePlan, free_plan(free_scene(photo_this_way=1), product_photos=[1]))
    with pytest.raises(Refused, match="library photo 1 shows the front"):
        _run(job, OneAgentEditScene, {"scene": 1, "scene_plan": back})
    with pytest.raises(Refused, match="Scene 2: the shot's camera sees the back"):
        _run(job, OneAgentAddScene, {"at": 2, "scene_plan": back})
    asked = ModelCall.objects.filter(job=job, purpose="shot_side_check")
    # The front shot asked once; the same photo and words again (write_plan's back shot,
    # edit_scene, add_scene) reuse the first answer.
    assert sorted(call.handoff["shot"] for call in asked) == [
        "The mug seen from behind on a shelf.",
        "The product is used by a window in morning light.",
    ]
