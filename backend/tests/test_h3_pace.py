"""She speaks in a natural chatty voice (#451): unsuitable voices are planned again, each pace is
measured and kept without filming it again, and the ad keeps the action before its first word."""

import json
from collections.abc import Callable

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel
from jobs.cast import members
from jobs.models import Job, ProducedItem
from jobs.pace import END_CARD_SECONDS, h3_clip_seconds, h3_planned_clip_seconds

from .conftest import NO_CHOICES, REVIEW_FIRST_AD, ScriptedProducer, chat, paid_for, recorded
from .test_h3_leading_words import only_scene
from .test_h3_planning import h3_plan, script_plan
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_broll import calling
from .test_producer_broll_line_length import all_facts_ok, with_line
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

# Scene 2's line: 14 words, a 6-second clip at 2.8 words a second.
LINE = "This handmade mug costs only $10 and keeps your tea warm all morning long."


@pytest.mark.parametrize(
    ("planned", "asked"), [(2.5, 3), (3.5, 4), (4, 5), (5, 6), (14.8, 15), (20, 15)]
)
def test_silent_clips_are_asked_a_little_longer_than_the_action(planned: float, asked: int) -> None:
    assert h3_planned_clip_seconds(planned) == asked


@pytest.mark.parametrize(("words", "asked"), [(1, 5), (12, 5), (14, 6), (39, 15)])
def test_spoken_clips_keep_the_time_their_words_need(words: int, asked: int) -> None:
    assert h3_clip_seconds(words) == asked


def test_the_voice_rules_are_told_to_the_planner_and_never_send_a_plan_back(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    # Julian, Nov 9 2026: the slow-pace and announcer-word refusals never fired on a real plan,
    # so the planner is only told the rules; a plan whose voice breaks them is kept.
    plan = h3_plan()
    voice = "A confident woman in her thirties, at an easy, unhurried pace."
    plan["plan"]["person_voice"] = voice
    script_plan(fake_model, product_page_url, plan)

    say(product_page_url)

    assert members(Job.objects.get())[0].voice == voice


def test_the_planner_is_told_to_describe_a_warm_chatty_voice_without_ad_pace(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    plan = h3_plan()
    voice = "A warm, natural woman's voice, early thirties, casual American accent, chatty."
    plan["plan"]["person_voice"] = voice
    script_plan(fake_model, product_page_url, plan)

    say(product_page_url)

    assert members(Job.objects.get())[0].voice == voice


@pytest.fixture
def talking_scene_2(fake_model: FakeModel, product_page_url: str, say: Callable[..., None]) -> Job:
    plan = with_line("talking", LINE)
    plan["plan"]["scenes"][1].update(person_shown="has face")
    script_plan(fake_model, product_page_url, plan)
    say(product_page_url)
    fake_model.respond("fact_check", all_facts_ok(plan))
    calling(
        fake_model,
        say,
        ("create_person", {"name": "presenter"}),
        ("run_planning_checks", NO_CHOICES),
    )
    return Job.objects.get()


def film_scene_2(fake_model: FakeModel, producer: ScriptedProducer) -> None:
    action = "The presenter warms her hands around the mug while speaking to the camera."
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("transcribe_line", {"text": LINE})
    producer.told("Draw the second scene.", draw(2, description=action), "Drawing it.")
    producer.steps_run()
    producer.told("Film the second scene.", film(2, description=action), "Filming it.")
    producer.steps_run()
    assert "It passes." in recent_results(fake_model)[-1].text
    producer.told("Keep the second scene.", keep(2), "The clip is kept.")


def test_a_slow_clip_has_its_pace_recorded_and_is_kept_without_filming_again(
    fake_model: FakeModel,
    talking_scene_2: Job,
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
) -> None:
    # Slower than the 2.8 words a second it was planned at.
    fake_model.words_per_second = 2.0

    film_scene_2(fake_model, producer)

    assert paid_for().count("make_broll_clip") == 1
    clip = ProducedItem.objects.get(kind=ProducedItem.Kind.CLIP)
    # Kept beside the clip's verdicts, after the clip judge replaced its ruling.
    assert clip.ruling is not None
    assert clip.ruling["pace"] == {
        "words_per_second": 2.0,
        "words": 14,
        "planned_words_per_second": 2.8,
    }
    assert "word_check" not in clip.ruling
    (noticed,) = [
        json.loads(text) for _, text in recorded(api, session_id) if '"words_per_second"' in text
    ]
    assert noticed == {"scene": 2, "clip": clip.pk, **clip.ruling["pace"]}
    # A developer notice only: the shop owner never sees it.
    assert not any("words_per_second" in text for _, text in chat(api, session_id))


def test_the_ad_keeps_the_action_before_its_first_word(
    fake_model: FakeModel,
    talking_scene_2: Job,
    producer: ScriptedProducer,
) -> None:
    # H3 left 1.2 seconds of silence before her first word, as Bondi's 1.66 seconds did.
    fake_model.words_per_second = 2.8
    fake_model.pause_seconds = 1.2

    film_scene_2(fake_model, producer)
    only_scene(talking_scene_2, 2)
    producer.told(
        "Assemble the single shot.",
        ("create_music", {"mood": "warm and calm"}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        "Here's the ad.",
    )

    clip = ProducedItem.objects.get(kind=ProducedItem.Kind.CLIP)
    assert clip.seconds is not None
    ad = talking_scene_2.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert ad.cuts[0]["clip"] == clip.pk
    assert ad.cuts[0]["clip_start"] == ad.cuts[0]["voice_clip_start"] == 0
    transcript = talking_scene_2.produced.get(kind=ProducedItem.Kind.TRANSCRIPT)
    cut_end = min(clip.seconds, float(transcript.words[-1]["end"]) + 0.5)
    assert ad.seconds == pytest.approx(cut_end + END_CARD_SECONDS, abs=0.001)
    assert ad.captions[0]["start"] == pytest.approx(1.2, abs=0.01)
    assert " ".join(row["text"] for row in ad.captions) == LINE
