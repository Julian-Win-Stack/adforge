"""Edit a shown ad through chat and check that only the affected work is remade."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import ToolCall
from chat.models import Attachment
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import stale
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .conftest import NO_CHOICES, REVIEW_FIRST_AD, ScriptedProducer, facts_ok, paid_for, results_of
from .test_assembly import clip
from .test_edit_plan_form import filming_receipt
from .test_mixed_assembly import _finished_clip
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_write_plan import MIXED_SCENES, free_scene_from, plan, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

Say = Callable[..., None]

AS_BROLL: dict[str, Any] = {
    "kind": "broll",
    "kind_why": "This detail needs a close view of the product.",
    "broll_kind": "showcase",
    "person_shown": "no face",
    "usage": None,
    "result": None,
}
SHOWS_1 = "The mug on a sunny windowsill, steam rising from it."
SHOWS_3 = "The mug beside its price tag on a shop shelf."


def answer_of(tool: str) -> str:
    """What the newest call handed back."""
    call = ToolCall.objects.filter(tool=tool).last()
    assert call is not None, f"{tool} was called"
    return call.result


def owner_says(fake_model: FakeModel, say: Say, text: str, *calls: tuple[str, Any]) -> None:
    """The shop owner sends text and the Producer makes the calls in one turn."""
    fake_model.respond("produce", turn(calls=list(calls)), turn(says="Done."))
    say(text)


def scene_plan(index: int, **changes: Any) -> dict[str, Any]:
    return free_scene_from(MIXED_SCENES[index]) | changes


@pytest.fixture
def shown(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    settings: Settings,
) -> ProducedItem:
    """Give the editing flow three previously kept clips and the ad that used them."""
    settings.QUALITY_CHECKS = False
    write_through_chat(producer, fake_model, product_page_url, plan())
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    producer.told(
        "Make the music and check the plan.",
        ("create_person", {"name": "presenter"}),
        ("create_music", {}),
        ("run_planning_checks", NO_CHOICES),
        "The plan and music are ready.",
    )
    job = Job.objects.get()
    media = clip(tmp_path, "kept", seconds=6)
    for scene in job.scenes.all():
        _finished_clip(scene, media, scene.seconds or 5, last_word=2)
        scene.produced.filter(kind=ProducedItem.Kind.CLIP).update(sent=filming_receipt(scene))
    producer.told("Put it together.", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here is the ad.")
    return job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)


@pytest.mark.real_ffmpeg
@pytest.mark.parametrize("change", ["line", "action"])
def test_only_the_changed_scene_is_remade_and_used_in_the_next_ad(
    fake_model: FakeModel, producer: ScriptedProducer, shown: ProducedItem, change: str
) -> None:
    changed = scene_plan(1)
    if change == "line":
        changed["line"] = "The light makes the glaze shine beside the window."
    else:
        changed["shows"] = SHOWS_3
    request = "Change the middle shot."
    producer.told(
        request,
        (
            "file_scene_change",
            {
                "scene": 2,
                "new_asked_change": request,
                "instruction": "Replace the middle shot using the changed plan.",
                "quotes": [request],
            },
        ),
        ("edit_scene", {"scene": 2, "scene_plan": changed}),
        "I'll remake the middle shot.",
    )
    assert "Asked change #" in answer_of("file_scene_change")
    assert "clip" in answer_of("edit_scene") and "stale" in answer_of("edit_scene")
    assert ["clip" in stale.stale_steps(scene) for scene in shown.job.scenes.all()] == [
        False,
        True,
        False,
    ]
    paid_before = len(paid_for())

    fake_model.respond("fact_check", facts_ok(2))
    fake_model.respond("transcribe_line", {"text": changed["line"]})
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told(
        "Make the new middle shot.",
        ("run_planning_checks", NO_CHOICES),
        draw(2, description=changed["shows"]),
        "I'm drawing the middle shot.",
    )
    assert results_of("draw_scene_picture")[-1].startswith("Started"), answer_of(
        "draw_scene_picture"
    )
    producer.steps.run_next()
    producer.told("Film it.", film(2, owner_asked=True), "The camera is rolling.")
    assert results_of("film")[-1].startswith("Started"), answer_of("film")
    producer.steps.run_next()
    producer.told("Use it in the ad.", keep(2), ("assemble_ad", {}), "Here is the revised ad.")

    ad = shown.job.produced.get(kind=ProducedItem.Kind.FINISHED_AD, version=2)
    assert [ad.cuts[index]["clip"] for index in (0, 2)] == [
        shown.cuts[index]["clip"] for index in (0, 2)
    ]
    assert ad.cuts[1]["clip"] != shown.cuts[1]["clip"]
    paid = paid_for()[paid_before:]
    assert paid.count("make_broll_clip") == 1 and paid.count("transcribe_line") == 1
    assert ModelCall.objects.filter(
        created_at__gt=shown.created_at, created_at__lt=ad.created_at, cost_usd__gt=0
    ).exists()
    assert "cost" not in answer_of("assemble_ad").lower()
    assert Attachment.objects.filter(file=ad.file).exists()


@pytest.mark.real_ffmpeg
def test_moving_and_removing_scenes_reuses_the_current_clips_without_refilming(
    producer: ScriptedProducer, shown: ProducedItem, api: APIClient
) -> None:
    paid_before = paid_for()
    producer.told(
        "Open with the silent shot and leave out the middle scene.",
        ("reorder_scenes", {"order": [3, 2, 1]}),
        ("remove_scene", {"scene": 2}),
        ("assemble_ad", {}),
        "Here is the shorter ad.",
    )

    for tool in ("reorder_scenes", "remove_scene"):
        assert "Nothing made for the ad is stale." in answer_of(tool)
    ad = shown.job.produced.get(kind=ProducedItem.Kind.FINISHED_AD, version=2)
    assert [cut["clip"] for cut in ad.cuts] == [shown.cuts[index]["clip"] for index in (2, 0)]
    assert paid_for() == paid_before
    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    assert [card["scene"] for card in cards] == [1, 2]
    assert [card["versions"][0]["clip"] for card in cards] == [cut["clip"] for cut in ad.cuts]


def test_an_order_that_misses_a_scene_is_refused_and_changes_nothing(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    before = list(Scene.objects.order_by("number").values_list("pk", flat=True))
    producer.told(
        "Swap the first two.", ("reorder_scenes", {"order": [2, 1]}), "I need every scene."
    )
    assert answer_of("reorder_scenes").startswith("Refused: the new order names each scene once")
    assert list(Scene.objects.order_by("number").values_list("pk", flat=True)) == before


def test_an_added_scene_can_start_before_its_facts_are_checked(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    line = "It keeps your tea hot for a whole hour at home, every day."
    producer.told(
        "Add a scene about keeping tea hot.",
        ("add_scene", {"at": 2, "scene_plan": scene_plan(1, line=line, seconds=6)}),
        draw(2),
        "The new picture is underway.",
    )
    added = Scene.objects.get(number=2)
    assert added.line == line and not added.fact_checked
    assert "scene 2 added" in answer_of("add_scene")
    assert answer_of("draw_scene_picture").startswith("Started scene 2")
    assert len(producer.steps.held) == 1

    original = added.shows
    producer.told(
        "Change the picture while it is still drawing.",
        ("edit_scene", {"scene": 2, "scene_plan": scene_plan(1, line=line, shows=SHOWS_1)}),
        "I will wait for the drawing.",
    )
    assert "scene 2 is still being made" in answer_of("edit_scene")
    assert Scene.objects.get(pk=added.pk).shows == original


@pytest.mark.real_ffmpeg
def test_an_edit_taken_back_reuses_the_existing_ad(
    producer: ScriptedProducer, fake_model: FakeModel, shown: ProducedItem
) -> None:
    original = scene_plan(1)
    producer.told(
        "Make it shorter.",
        ("edit_scene", {"scene": 2, "scene_plan": original | {"line": "I use it daily."}}),
        "I changed the line.",
    )
    paid_before = len(paid_for())

    fake_model.respond("fact_check", facts_ok(2))
    producer.told(
        "No, keep it as it was.",
        ("edit_scene", {"scene": 2, "scene_plan": original}),
        ("run_planning_checks", NO_CHOICES),
        ("assemble_ad", {}),
        "Here is the original ad.",
    )
    assert "Nothing made for the ad is stale." in answer_of("edit_scene")
    assert not stale.stale_steps(shown.job.scenes.get(number=2))
    assert answer_of("assemble_ad").startswith("The ad was already assembled")
    assert paid_for()[paid_before:] == ["fact_check"]


def test_a_free_scene_edit_keeps_archived_talking_metadata(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    scene = Scene.objects.get(number=1)
    Scene.objects.filter(pk=scene.pk).update(
        talking_style="selfie",
        product_state="in use",
        packaging_photo=2,
        second_state=True,
    )

    producer.told(
        "Open on the mug with her voice over it.",
        ("edit_scene", {"scene": 1, "scene_plan": scene_plan(1)}),
        "The mug now opens the ad.",
    )
    scene.refresh_from_db()
    assert scene.kind == Scene.Kind.SILENT
    assert (
        scene.talking_style,
        scene.product_state,
        scene.packaging_photo,
        scene.second_state,
    ) == (
        "selfie",
        "in use",
        2,
        True,
    )


@pytest.mark.real_ffmpeg
def test_two_music_replacements_make_new_ads_without_refilming_or_showing_work_amounts(
    producer: ScriptedProducer, shown: ProducedItem
) -> None:
    first_music = shown.job.produced.filter(kind=ProducedItem.Kind.MUSIC).latest("version")
    paid_before = paid_for().count("make_broll_clip")
    for mood in ("calm piano", "soft strings"):
        producer.told(
            "Other music, please.",
            ("create_music", {"mood": mood}),
            ("assemble_ad", {}),
            "Here is the ad with new music.",
        )

    second, third = shown.job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).order_by(
        "version"
    )[1:]
    latest = shown.job.produced.filter(kind=ProducedItem.Kind.MUSIC).latest("version")
    assert (latest.version, latest.text) == (first_music.version + 2, "Soft strings")
    assert third.made_from == latest
    assert [cut["clip"] for cut in third.cuts] == [cut["clip"] for cut in shown.cuts]
    assert paid_for().count("make_broll_clip") == paid_before
    assert ModelCall.objects.filter(
        created_at__gt=second.created_at, created_at__lt=third.created_at, cost_usd__gt=0
    ).exists()
    assert all("cost" not in result.lower() for result in results_of("assemble_ad"))
    assert not SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).exists()
