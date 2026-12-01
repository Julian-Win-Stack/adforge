"""Write a checked plan through the Producer's normal chat tools, with models faked."""

from typing import Any

import pytest

from gateway.fake import FakeModel
from jobs.models import Job, Scene

from .conftest import READABLE, ScriptedProducer, paid_for, results_of

pytestmark = pytest.mark.django_db(transaction=True)


MIXED_SCENES = [
    {
        "on_screen": "talking",
        "starts_from": "drawn",
        "sound": "speaking",
        "seconds": 6,
        "shows": "The presenter lifts the mug to the window light.",
        "saved_person_in_shot": True,
        "line": "I reach for this mug every morning.",
        "start_photo": None,
    },
    {
        "on_screen": "product",
        "starts_from": "drawn",
        "sound": "voice_over",
        "seconds": 5,
        "shows": "The whole mug sits beside the window, with steam rising.",
        "saved_person_in_shot": False,
        "line": "Look how the morning light moves across the glaze.",
        "start_photo": None,
    },
    {
        "on_screen": "using",
        "starts_from": "real_photo",
        "sound": "music",
        "seconds": 3.5,
        "shows": "A person's hands wrap around the mug.",
        "saved_person_in_shot": False,
        "line": None,
        "start_photo": 2,
    },
]


def plan(**changes: Any) -> dict[str, Any]:
    return {
        "scenes": MIXED_SCENES,
        "person": {"looks": "Dark curls and glasses", "gender": "woman"},
        "voice": "Warm, quiet and unhurried",
        "music_mood": "Soft acoustic guitar",
        "product_option": "350 ml",
        "product_colour": "cream",
        "product_photos": [1, 2],
        **changes,
    }


def write_through_chat(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    link: str,
    arguments: dict[str, Any],
) -> None:
    fake_model.respond("check_page", READABLE)
    producer.told(
        f"Plan an ad for {link}",
        ("read_page", {"link": link, "target_seconds": None}),
        ("write_plan", arguments),
        "Here is the plan.",
    )


def test_the_producer_saves_a_mixed_plan_without_a_separate_planner(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())

    assert results_of("write_plan") == ["Saved 3 scenes with a total scene length of 14.5 seconds."]
    assert "plan_ad" not in paid_for()
    job = Job.objects.get()
    assert job.status == Job.Status.PLANNED
    assert job.person_looks == "Dark curls and glasses"
    assert job.person_gender == Job.PersonGender.WOMAN
    assert job.person_voice == "Warm, quiet and unhurried"
    assert job.music_mood == "Soft acoustic guitar"
    assert job.product_option == "350 ml"
    assert job.product_colour == "cream"
    assert job.product_photos == [1, 2]
    assert job.end_card == {}

    scenes = list(job.scenes.order_by("number"))
    assert [scene.kind for scene in scenes] == [
        Scene.Kind.TALKING,
        Scene.Kind.BROLL,
        Scene.Kind.SILENT,
    ]
    assert [
        (scene.on_screen, scene.starts_from, scene.sound, scene.seconds) for scene in scenes
    ] == [
        ("talking", "drawn", "speaking", 6),
        ("product", "drawn", "voice_over", 5),
        ("using", "real_photo", "music", 3.5),
    ]
    assert [scene.shows for scene in scenes] == [each["shows"] for each in MIXED_SCENES]
    assert [scene.saved_person_in_shot for scene in scenes] == [True, False, False]
    assert [scene.line for scene in scenes] == [
        MIXED_SCENES[0]["line"],
        MIXED_SCENES[1]["line"],
        "",
    ]
    assert scenes[2].start_photo == 2
    assert scenes[2].silent == {"start": "real photo", "photo": 2, "seconds": 3.5}
    assert all(not scene.overlay for scene in scenes)


def test_the_producer_gets_all_plan_problems_without_saving_any_of_the_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    scene = {
        **MIXED_SCENES[2],
        "seconds": None,
        "saved_person_in_shot": True,
        "start_photo": 90,
    }
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[scene], person=None, voice=None),
    )

    assert results_of("write_plan") == [
        "Refused: the plan has problems:\n"
        "- Scene 1: Give the scene a length in seconds.\n"
        "- Scene 1: This shot shows the saved person, but the plan has no saved person.\n"
        "- Scene 1: The library has no picture 90. Nothing was done."
    ]
    job = Job.objects.get()
    assert job.status == Job.Status.PAGE_READ
    assert not job.scenes.exists()
    assert not job.music_mood
    assert not job.product_option
    assert job.product_photos == []


def test_a_music_only_product_shot_needs_neither_a_person_nor_a_voice(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    scene = {**MIXED_SCENES[2], "on_screen": "product", "shows": "The mug sits on the table."}
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[scene], person=None, voice=None),
    )

    assert results_of("write_plan") == ["Saved 1 scene with a total scene length of 3.5 seconds."]
    job = Job.objects.get()
    assert (job.person_looks, job.person_gender, job.person_voice) == ("", "", "")
    assert job.scenes.get().kind == Scene.Kind.SILENT
