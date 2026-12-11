"""The live first-message path uses H3 for every scene, with owner-visible checks."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from jobs.models import Job, ProducedItem

from .conftest import (
    NO_CHOICES,
    READABLE,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    handoffs,
    paid_for,
    plan_for_scenes,
    results_of,
)
from .legacy_ads import open_legacy_ad
from .test_h3_planning import h3_plan
from .test_h3_scene_words import word_records
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import free_plan_from

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def script_h3_scenes(fake: FakeModel, lines: list[str]) -> None:
    fake.answer_unscripted("produce", lambda _: turn())
    fake.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    for line in lines:
        fake.respond("transcribe_line", {"text": line})


def file_change(scene: int, words: str, instruction: str) -> tuple[str, dict[str, Any]]:
    return (
        "file_scene_change",
        {
            "product_looks_wrong": False,
            "scene": scene,
            "new_asked_change": instruction,
            "instruction": instruction,
            "quotes": [words],
        },
    )


def first_h3_ad(producer: ScriptedProducer, fake: FakeModel, link: str) -> None:
    planned = h3_plan()
    fake.respond("check_page", READABLE)
    script_h3_scenes(fake, [scene["line"] for scene in planned["plan"]["scenes"]])
    producer.told(
        link,
        ("read_page", {"link": link, "target_seconds": None}),
        ("write_plan", free_plan_from(plan_for_scenes(planned))),
        ("create_person", {}),
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {"mood": "light upbeat lo-fi"}),
        [draw(n) for n in (1, 2, 3)],
        "I'm making your ad.",
    )
    producer.finished_meanwhile()
    producer.finished_meanwhile()
    producer.woken([film(n) for n in (1, 2, 3)], turn())
    producer.finished_meanwhile()
    producer.finished_meanwhile()
    producer.woken(
        [keep(n) for n in (1, 2, 3)], ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad!"
    )


def test_one_link_makes_every_scene_with_h3_and_no_voice_sample(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    first_h3_ad(producer, fake_model, product_page_url)
    assert paid_for().count("make_broll_clip") == 3
    assert paid_for().count("check_clip_pass_through") == 3
    assert not {"design_voice", "measure_voice", "speak_line", "make_talking_clip"} & set(
        paid_for()
    )
    assert len(handoffs("transcribe_line")) == 3
    conversation = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert sum(message["role"] == "user" for message in conversation) == 1
    assert not any(a["kind"] == "sound" for m in conversation for a in m["attachments"])
    assert any(
        a["kind"] == "video" and a["scene"] is None for m in conversation for a in m["attachments"]
    )
    assert producer.said()[-1] == "Here's your ad!"
    job = Job.objects.get()
    assert word_records(api, session_id) == []
    assert handoffs("check_words") == []
    assert all("Word check" not in result for result in results_of("film"))
    ad = job.produced.get(kind="finished_ad")
    assert [(cut["start"], cut["end"]) for cut in ad.cuts] == [(0, 8), (8, 16), (16, 24)]
    assert " ".join(caption["text"] for caption in ad.captions) == " ".join(
        job.scenes.order_by("number").values_list("line", flat=True)
    )

    before = paid_for()
    producer.told(
        "Try the old scene tools",
        [
            ("create_person", {}),
            ("make_starting_picture", {"scene": 1, "note": None}),
            ("make_line_audio", {"scene": 1}),
            ("transcribe_line_audio", {"scene": 1}),
            ("make_clip", {"scene": 1}),
        ],
        "The Producer can draw and film each scene.",
    )
    for tool in ("make_starting_picture", "make_line_audio", "transcribe_line_audio", "make_clip"):
        assert "unexpected error" in results_of(tool)[-1].lower()
    assert paid_for() == before


def first_h3_person(producer: ScriptedProducer, fake: FakeModel, link: str) -> None:
    fake.respond("check_page", READABLE)
    producer.told(
        link,
        ("read_page", {"link": link, "target_seconds": None}),
        open_legacy_ad(h3_plan()),
        ("create_person", {}),
        ("run_planning_checks", NO_CHOICES),
        "Here is the planned presenter.",
    )


def test_a_voice_change_is_made_on_one_call_without_asking_again(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
) -> None:
    from agents.models import ToolCall

    first_h3_person(producer, fake_model, product_page_url)
    request = {"remake": "voice", "voice": "Warm, low and relaxed"}
    before = list(producer.said())
    producer.told(
        "Make her voice warmer",
        ("remake_person", request),
        "Her voice is warmer now; every scene is filmed again with it.",
    )
    assert Job.objects.get().person_voice == "Warm, low and relaxed"
    assert ToolCall.objects.filter(tool="remake_person").count() == 1
    assert producer.said()[len(before) :] == [
        "Her voice is warmer now; every scene is filmed again with it."
    ]


def test_a_call_with_the_old_approval_boxes_still_runs(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
) -> None:
    first_h3_person(producer, fake_model, product_page_url)
    request = {"remake": "voice", "voice": "Warm, low and relaxed"}
    producer.told(
        "Make her voice warmer",
        ("remake_person", {**request, "approval": 999999, "confirmation": "yes go ahead"}),
        "Her voice is warmer now.",
    )
    assert Job.objects.get().person_voice == "Warm, low and relaxed"


def test_old_clips_still_assemble_and_a_new_clip_uses_h3(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Any,
    api: APIClient,
    session_id: str,
) -> None:
    from .conftest import results_of

    first_h3_ad(producer, fake_model, product_page_url)
    # Stored audio-backed lineage is historical data; no retired provider executes.
    for clip in ProducedItem.objects.filter(kind="clip"):
        audio = ProducedItem.objects.create(
            job=clip.job, scene=clip.scene, kind="line_audio", version=1, seconds=clip.seconds
        )
        ProducedItem.objects.filter(kind="transcript", made_from=clip).update(made_from=audio)
        clip.made_from = audio
        clip.save(update_fields=["made_from"])

    job = Job.objects.get()
    old_clips = list(job.produced.filter(kind="clip").order_by("pk").values_list("pk", "file"))
    old_sent = list(job.produced.filter(kind="clip").order_by("pk").values_list("pk", "sent"))
    old_cuts = job.produced.get(kind="finished_ad").cuts
    producer.told("Put it together again", ("assemble_ad", {}), "It is ready.")
    assert job.produced.get(kind="finished_ad").cuts == old_cuts
    before = paid_for().count("make_talking_clip")
    producer.told(
        "Another try at scene one", ("make_clip", {"scene": 1}), "I can use the current film tool."
    )
    assert "unexpected error" in results_of("make_clip")[-1]
    assert paid_for().count("make_talking_clip") == before
    script_h3_scenes(fake_model, [job.scenes.get(number=1).line])
    words = "Show the product to the lens in scene one."
    producer.told(
        words,
        file_change(1, words, "Show the product to the lens while talking."),
        draw(1),
        "Making it.",
    )
    producer.woken(film(1, owner_asked=True), turn())
    producer.woken(keep(1), ("assemble_ad", {}), "Here is the updated ad.")
    assert paid_for().count("make_talking_clip") == before
    assert paid_for().count("make_broll_clip") == 4
    assert (
        list(
            job.produced.filter(pk__in=[pk for pk, _ in old_clips])
            .order_by("pk")
            .values_list("pk", "file")
        )
        == old_clips
    )
    ad = job.produced.filter(kind="finished_ad").latest("version")
    assert ad.version == 2
    assert all(cut["clip_start"] == 0 for cut in ad.cuts)

    # A later voice change invalidates even the retained historical talking clips,
    # without rewriting their stored sent lists or making old attachments unreadable.
    request = {"remake": "voice", "voice": "Calm and gentle"}
    producer.told(
        "Change the voice", ("remake_person", request), "Every scene needs filming again."
    )
    producer.told("Assemble it now", ("assemble_ad", {}), "I must film the new voice first.")
    assert job.produced.filter(kind="finished_ad").count() == 2
    answer = results_of("assemble_ad")[-1]
    assert answer.startswith("Refused:") and "aren't finished" in answer
    assert "Film them again or remove them" in answer
    assert (
        list(
            job.produced.filter(pk__in=[pk for pk, _ in old_sent])
            .order_by("pk")
            .values_list("pk", "sent")
        )
        == old_sent
    )
    assert api.get(f"/api/sessions/{session_id}/messages/").status_code == 200


def test_old_long_talking_lines_need_shortening_before_new_filming_or_a_voice_quote(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Any,
) -> None:
    from .conftest import results_of
    from .test_producer_broll import BROLL_PLAN

    # Forty-two words were legal for a historical talking scene (at its measured pace).
    line = "Meet the Stoneware Mug, " + "a lovely handmade mug for tea " * 6 + "today at home"
    assert len(line.split()) == 43
    # Over the 39 words that fit in 14 s at 2.8 words a second.
    line = line.removesuffix(" home")
    scenes = [{**BROLL_PLAN["plan"]["scenes"][0], "line": line}, *BROLL_PLAN["plan"]["scenes"][1:]]
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        open_legacy_ad({**BROLL_PLAN, "plan": {**BROLL_PLAN["plan"], "scenes": scenes}}),
        ("create_person", {}),
        ("run_planning_checks", NO_CHOICES),
        "The script is checked.",
    )
    before = paid_for()
    producer.told(
        "Make the voice warmer",
        ("remake_person", {"remake": "voice", "voice": "Warm and relaxed"}),
        "A shorter line is needed first.",
    )
    assert "shorter lines" in results_of("remake_person")[-1]
    producer.told(
        "Film scene one",
        film(1, seconds=15),
        "I need to shorten that line first.",
    )
    assert "more than 14 seconds to say" in results_of("film")[-1]
    assert paid_for() == before


def test_restoring_a_free_h3_version_keeps_its_captions_without_transcribing_again(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
) -> None:
    first_h3_ad(producer, fake_model, product_page_url)
    job = Job.objects.get()
    original_captions = job.produced.get(kind="finished_ad").captions
    script_h3_scenes(fake_model, [job.scenes.get(number=1).line])
    request = "Try scene one again."
    producer.told(
        request,
        file_change(1, request, "Try the action again."),
        draw(1),
        "Making another take.",
    )
    producer.woken(film(1, owner_asked=True), turn())
    producer.woken(keep(1), ("assemble_ad", {}), "Here is the new take.")
    before = paid_for()
    producer.told(
        "Use scene one's first take",
        ("use_version", {"scene": 1, "version": 1}),
        ("set_cut_windows", {"windows": [{"scene": 1, "key_moment_seconds": [0.8, 1.4]}]}),
        ("assemble_ad", {}),
        "The first take is back in the ad.",
    )
    assert paid_for() == before
    assert results_of("assemble_ad")[-1].startswith(("Assembled", "The ad was already assembled"))
    assert job.produced.filter(kind="finished_ad").latest("version").captions == original_captions
