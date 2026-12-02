"""The Producer plans and makes an ad through the Ideas card and one plan form."""

import subprocess
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from rest_framework.test import APIClient

from agents import playbooks
from agents.models import ToolCall
from agents.producer import PRODUCER
from gateway.fake import FakeModel, turn
from gateway.types import Said, Turn
from jobs import assembly, words_page
from jobs.models import Job, ProducedItem, Scene
from jobs.work import voice_words

from .conftest import (
    MUG_FRONT,
    READABLE,
    ScriptedProducer,
    facts_ok,
    handoffs,
    paid_for,
    results_of,
    scripted_turns,
)
from .test_mixed_scene_filming import MIXED_PLAN
from .test_plan_card import CARD, _answer, _the_card
from .test_product_shots import SILENT_FILM, SILENT_PICTURE
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES
from .test_write_plan import plan, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_the_live_producer_only_offers_the_checked_plan() -> None:
    tools = {tool.name for tool in PRODUCER.tools}
    assert {"show_plan_card", "write_plan", "set_cut_windows", "write_words_page"} <= tools
    assert tools.isdisjoint(
        {"plan_ad", "choose_ad_style", "plan_product_shots", "make_up_a_person"}
    )


def test_the_producer_gets_the_ad_types_guide_for_ideas_planning_and_music(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    ad_types = playbooks.read("ad-types")
    planning = "\n\n".join((playbooks.read("planning"), playbooks.read("starting-guide"), ad_types))
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        turn(calls=[("show_plan_card", {**CARD, "why": "Give the owner ideas to choose from."})]),
    )
    before_page, choosing_ideas = handoffs("produce")
    assert ad_types not in before_page["snapshot"]
    assert planning in choosing_ideas["snapshot"]

    fake_model.respond("fact_check", facts_ok(1))
    brief = "A 20-second instrumental track, 100 BPM, light drums and piano, lift at the reveal."
    fake_model.respond(
        "produce",
        *scripted_turns(
            ("write_plan", plan(scenes=[MIXED_PLAN[0]], music_mood=brief)),
            ("run_planning_checks", {}),
            ("create_music", {}),
            "The plan and its music are ready.",
        ),
    )

    answered = _answer(
        api, producer.session_id, _the_card(api, producer.session_id)["id"], use_picks=True
    )

    assert answered.status_code == 201, answered.json()
    writing_plan, checking_plan, making_music, _ = handoffs("produce")[2:]
    assert Job.objects.get().status == Job.Status.READY_TO_RENDER
    assert len(handoffs("make_music")) == 1

    producer.told(
        "Replace the music with something quieter.",
        ("create_music", {"mood": "A quiet instrumental track with soft guitar and brushes."}),
        "The replacement track is ready.",
    )

    replacing_music = handoffs("produce")[-2]
    assert len(handoffs("make_music")) == 2
    for decision in (writing_plan, checking_plan, making_music, replacing_music):
        assert decision["snapshot"].count(planning) == 1


@pytest.mark.real_ffmpeg
def test_the_owner_goes_from_a_link_through_ideas_and_one_mixed_plan_to_the_ad(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def draw_layer(
        html: str, *, output: Path, seconds: float, **_: Any
    ) -> words_page.Drawing[words_page.Draft]:
        subprocess.run(
            [
                settings.FFMPEG,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=black@0:s={assembly.FRAME_WIDTH}x{assembly.FRAME_HEIGHT}:r={assembly.FRAME_RATE},format=argb",
                "-t",
                str(seconds),
                "-c:v",
                "qtrle",
                str(output),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        return words_page.Drawing(words_page.Draft(output, {0.0: MUG_FRONT}, ("Stoneware Mug",)))

    monkeypatch.setattr(words_page, "draw_words_draft", draw_layer)
    approved = {
        **CARD["ideas"][1],
        "opens": "The presenter lifts the mug beside a car cup holder.",
    }
    ideas = {**CARD, "ideas": [CARD["ideas"][0], approved, CARD["ideas"][2]], "ideas_pick": 2}
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        turn(calls=[("show_plan_card", {**ideas, "why": "Present the ideas together."})]),
    )
    given_page = handoffs("produce")[-1]["snapshot"]
    assert playbooks.read("planning") in given_page
    assert playbooks.read("starting-guide") in given_page
    assert not Job.objects.get().scenes.exists()
    assert "draw_person" not in paid_for()

    silent = {
        **MIXED_PLAN[2],
        "on_screen": "product",
        "starts_from": "drawn",
        "start_photo": None,
    }
    complete = [{**MIXED_PLAN[0], "shows": approved["opens"]}, MIXED_PLAN[1], silent]
    broken = [{**MIXED_PLAN[0], "sound": "music", "line": None}, *complete[1:]]

    def plan_from_the_approved_idea(scenes: list[dict[str, Any]]) -> Turn:
        conversation = fake_model.turns_taken[-1].handoff.conversation
        [go] = [
            part.text
            for part in conversation
            if isinstance(part, Said) and "The shop owner gave their go for" in part.text
        ]
        assert approved["title"] in go
        opening = go.split(" Opens: ", 1)[1].split(" Why it fits: ", 1)[0]
        return turn(
            calls=[("write_plan", plan(scenes=[{**scenes[0], "shows": opening}, *scenes[1:]]))]
        )

    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    fake_model.respond("transcribe_line", *({"text": scene["line"]} for scene in complete[:2]))
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
    )
    fake_model.respond(
        "produce",
        *scripted_turns(
            lambda: plan_from_the_approved_idea(broken),
            lambda: plan_from_the_approved_idea(complete),
            ("create_person", {}),
            ("run_planning_checks", {}),
            ("create_music", {}),
            [
                (
                    "start_scene_agent",
                    {
                        "scene": number,
                        "instruction": scene["shows"],
                        "quotes": ["Use the agent's picks."],
                    },
                )
                for number, scene in enumerate(complete, 1)
            ],
            "The scenes are being made.",
        ),
    )

    answered = _answer(
        api, producer.session_id, _the_card(api, producer.session_id)["id"], use_picks=True
    )

    assert answered.status_code == 201, answered.json()
    refused, saved = results_of("write_plan")
    assert "Scene 1" in refused and "speaking voice" in refused
    assert saved.startswith("Saved 3 scenes")
    assert ToolCall.objects.filter(tool="write_plan").values("read_up_to").distinct().count() == 1
    assert all(answer.startswith("Started scene") for answer in results_of("start_scene_agent"))

    producer.finished_meanwhile()
    producer.finished_meanwhile()
    before_edit = len(handoffs("produce"))
    html = '<p data-start="end-card:start" style="position:absolute;top:220px">Stoneware Mug</p>'
    producer.woken(
        ("set_cut_windows", {}),
        ("write_words_page", {"html": html}),
        ("assemble_ad", {}),
        "Here's your ad.",
    )
    assert results_of("keep_clip") == [
        f"Kept try 1 for scene {number}.\nClean all the way." for number in (1, 2, 3)
    ]

    job = Job.objects.get()
    assert (job.chosen_plan or {})["idea"] == approved
    assert job.scenes.get(number=1).shows == approved["opens"]
    assert list(job.scenes.values_list("status", flat=True)) == [Scene.Status.FINISHED] * 3
    assert job.words_page is not None and job.words_page["html"] == html
    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert [cut["sounded"] for cut in ad.cuts] == [True, True, False]
    assert len(ad.cuts) == 3 and ad.captions
    assert "plan_ad" not in paid_for()
    assert not ToolCall.objects.filter(tool__in=["plan_ad", "choose_ad_style"]).exists()
    turns = handoffs("produce")[before_edit:]
    assert playbooks.read("edit") in turns[0]["snapshot"]


def test_two_ads_use_their_own_person_voice_and_music(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    first = plan(scenes=[MIXED_PLAN[0]], music_mood="Gentle acoustic guitar")
    write_through_chat(producer, fake_model, product_page_url, first)
    one = Job.objects.get()
    assert one.session is not None
    two = Job.start(one.session)
    second = plan(
        scenes=[MIXED_PLAN[0]],
        person={"looks": "Short silver hair", "gender": "man"},
        voice="A bright steady voice",
        music_mood="Brisk soft piano",
    )
    fake_model.respond("fact_check", facts_ok(1), facts_ok(1))

    producer.told(
        "Use a different person, voice, and music in the second ad.",
        ("write_plan", {**second, "ad": 2}),
        ("run_planning_checks", {"ad": 1}),
        ("run_planning_checks", {"ad": 2}),
        ("create_person", {"ad": 1}),
        ("create_person", {"ad": 2}),
        ("create_music", {"ad": 1}),
        ("create_music", {"ad": 2}),
        "They each have their own sound and presenter.",
    )

    one.refresh_from_db()
    two.refresh_from_db()
    assert one.person_looks == "Dark curls and glasses"
    assert two.person_looks == "Short silver hair"
    assert voice_words(one) == "a woman's voice. Warm, quiet and unhurried"
    assert voice_words(two) == "a man's voice. A bright steady voice"
    for kind in (ProducedItem.Kind.PORTRAIT, ProducedItem.Kind.MUSIC):
        assert one.produced.get(kind=kind).file != two.produced.get(kind=kind).file
    assert one.music_mood == "Gentle acoustic guitar"
    assert two.music_mood == "Brisk soft piano"

    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
    )
    producer.told(
        "Film the second ad first.",
        (
            "start_scene_agent",
            {
                "ad": 2,
                "scene": 1,
                "instruction": "Film the plan's opening.",
                "quotes": ["Film the second ad first."],
            },
        ),
    )
    producer.steps_run()

    assert one.scenes.get().status != Scene.Status.FINISHED
    assert two.scenes.get().status == Scene.Status.FINISHED
    assert playbooks.read("edit") in handoffs("produce")[-1]["snapshot"]


def test_the_shared_plan_fixture_uses_the_producers_form(planned: None) -> None:
    [answer] = results_of("write_plan")
    assert answer.startswith("Saved 3 scenes")
    assert not ToolCall.objects.filter(tool="plan_ad").exists()
    assert "plan_ad" not in paid_for()
