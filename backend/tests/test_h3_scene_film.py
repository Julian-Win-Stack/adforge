"""H3 speaks a checked line without a separate voice or line-audio step."""

from collections.abc import Callable
from decimal import Decimal

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.scene_prompts import LIP_SYNC_LINE, OFF_CAMERA_VOICE
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs.models import Job, ProducedItem, Scene
from jobs.pace import h3_clip_seconds

from .conftest import (
    NO_CHOICES,
    HeldSteps,
    ScriptedProducer,
    WorkerStopped,
    facts_ok,
    handoffs,
    paid_for,
    plan_for_scenes,
    results_of,
    silences,
)
from .legacy_ads import save_legacy_ad
from .test_h3_planning import h3_plan
from .test_producer_broll import LINE_2, calling, run
from .test_scene_pictures import picture_checked  # noqa: F401

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.fixture
def h3_agent_ready(page_read: str) -> Job:
    """A saved older H3 plan and portrait with no line audio."""
    plan = h3_plan()
    plan["plan"]["scenes"][1]["line"] = LINE_2 + " At home, every day."
    save_legacy_ad(plan)
    job = Job.objects.get()
    # Scripted starting records: a checked plan and its portrait, with no voice file.
    Scene.objects.filter(job=job).update(fact_checked=True)
    photo = job.product.photos.first()
    assert photo is not None
    ProducedItem.objects.create(job=job, kind=ProducedItem.Kind.PORTRAIT, file=photo.file)
    return job


def test_a_slow_clip_notice_belongs_to_its_ad(
    api: APIClient,
    fake_model: FakeModel,
    h3_agent_ready: Job,
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    session_id: str,
    settings: Settings,
) -> None:
    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw

    settings.CLIP_SLOW_AFTER_SECONDS = 0
    settings.CLIP_POLL_SECONDS = 0
    fake_model.respond("collect_clip", {"state": "working"})
    fake_model.respond("transcribe_line", {"text": h3_agent_ready.scenes.get(number=2).line})
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, film(2, seconds=6))
    run(fake_model, steps)

    rows = api.get(f"/api/sessions/{session_id}/messages/").json()
    [progress] = [row for row in rows if "taking longer than usual" in row["text"]]
    assert progress["ad"] == h3_agent_ready.number


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("kind", [Scene.Kind.BROLL, Scene.Kind.TALKING])
def test_h3_scene_films_without_line_audio_and_transcribes_its_own_sound(
    fake_model: FakeModel,
    h3_agent_ready: Job,
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    restart: bool,
    kind: str,
) -> None:
    from agents import tasks

    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw, recent_results

    talking = kind == Scene.Kind.TALKING
    Scene.objects.filter(job=h3_agent_ready, number=2).update(
        kind=kind,
        kind_why="" if talking else "The view inside needs a close shot.",
        person_shown=Scene.PersonShown.HAS_FACE if talking else Scene.PersonShown.NO_FACE,
    )
    description = (
        "The presenter at the desk holds the mug with its handle visible beside her face."
        if talking
        else "The mug rests on the desk while a hand tilts the tea pot."
    )
    line = h3_agent_ready.scenes.get(number=2).line
    seconds = h3_clip_seconds(len(line.split()))
    fake_model.respond("transcribe_line", {"text": line})
    calling(fake_model, say, draw(2, description=description))
    run(fake_model, steps)
    calling(fake_model, say, film(2, seconds=seconds, description="The hand lifts the mug."))
    if restart:
        fake_model.respond("collect_clip", WorkerStopped())
        with pytest.raises(WorkerStopped):
            steps.run_held()
        tasks.carry_on_after_the_worker_starts()
    run(fake_model, steps)
    sent = handoffs("make_broll_clip")
    assert len(sent) == 1, results_of("film")
    # The line at 2.8 words a second and 0.6 seconds of action after it, rounded up.
    assert sent[0]["seconds"] == seconds
    assert sent[0]["prompt_enhancement"] is False
    assert f"<d>[English] {line}</d>" in sent[0]["prompt"]
    assert h3_agent_ready.person_voice.rstrip(".") in sent[0]["prompt"]
    assert (LIP_SYNC_LINE if talking else OFF_CAMERA_VOICE) in sent[0]["prompt"]
    assert not {"design_voice", "speak_line", "measure_voice"} & set(paid_for())
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.LINE_AUDIO).exists()
    clip = ProducedItem.objects.get(kind=ProducedItem.Kind.CLIP)
    transcript = ProducedItem.objects.get(kind=ProducedItem.Kind.TRANSCRIPT)
    assert clip.made_from is None
    assert transcript.made_from == clip
    assert transcript.text == line
    collected = ModelCall.objects.get(purpose="collect_broll_clip")
    assert collected.output is not None
    assert clip.file == collected.output["file"]
    transcribed = ModelCall.objects.get(purpose="transcribe_line")
    # The fake's 5 s AAC track decodes to about 5 s, billed at Scribe's $0.22/hour.
    assert transcribed.cost_usd == Decimal("0.000313")
    assert len(fake_model.transcribed) == 1
    assert paid_for().count("transcribe_line") == 1
    assert fake_model.spoken == []
    assert silences(fake_model.transcribed[0]) == []
    assert "passes" in recent_results(fake_model)[-1].text.casefold()


def test_changed_h3_line_is_checked_without_being_voiced_in_advance(
    fake_model: FakeModel,
    h3_agent_ready: Job,
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from jobs.plan_form import EARLIER_PRESENTER

    from .test_free_scene_plan import free_scene
    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw, recent_results

    line = "This mug holds three hundred and fifty millilitres of tea every day."
    fake_model.respond("fact_check", facts_ok(2))
    fake_model.respond("transcribe_line", {"text": line})
    scene = h3_agent_ready.scenes.get(number=2)
    edit = free_scene(shows=scene.shows, line=line, speaker=EARLIER_PRESENTER, seconds=6)
    calling(fake_model, say, ("edit_scene", {"scene": 2, "scene_plan": edit}))
    updated = h3_agent_ready.scenes.get(number=2)
    assert updated.line == line and not updated.fact_checked
    calling(fake_model, say, ("run_planning_checks", NO_CHOICES))
    assert h3_agent_ready.scenes.get(number=2).fact_checked
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, film(2, seconds=h3_clip_seconds(len(line.split()))))
    run(fake_model, steps)
    assert handoffs("fact_check")[-1]["lines"][0]["line"] == line
    assert f"<d>[English] {line}</d>" in handoffs("make_broll_clip")[0]["prompt"]
    assert fake_model.spoken == []
    assert "passes" in recent_results(fake_model)[-1].text.casefold()


def test_a_clip_description_can_quote_a_product_detail_and_keep_the_script(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
) -> None:
    from .conftest import READABLE
    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw
    from .test_scene_pictures import PICTURE_PASSES
    from .test_write_plan import free_plan_from

    planned = h3_plan()
    voice = "An adult woman's voice with a warm tone and a steady pace."
    planned["plan"]["person_voice"] = voice
    line = planned["plan"]["scenes"][0]["line"]
    fake_model.respond("check_page", READABLE)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("transcribe_line", {"text": line})
    detail = 'The mug has a stamp reading "Kiln & Co"'
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("write_plan", free_plan_from(plan_for_scenes(planned))),
        ("create_person", {}),
        ("run_planning_checks", NO_CHOICES),
        draw(1),
        "I'm drawing this scene.",
    )
    producer.steps_run("The picture is ready.")
    producer.told("Film the mug.", film(1, description=detail), "I'm filming this scene.")
    producer.steps_run("This scene is ready.")

    (result,) = results_of("film")
    assert not result.startswith("Refused:")
    (sent,) = handoffs("make_broll_clip")
    assert detail in sent["prompt"]
    assert voice.rstrip(".") in sent["prompt"]
    assert f"<d>[English] {line}</d>" in sent["prompt"]


@pytest.mark.parametrize(
    ("gender", "voice", "said_with"),
    [
        pytest.param(
            "woman",
            "Warm, unhurried, with a soft British accent.",
            "a woman's voice. Warm, unhurried, with a soft British accent",
            id="voice without the gender gets it",
        ),
        pytest.param(
            "man",
            "A calm male voice with an even pace.",
            "A calm male voice with an even pace",
            id="voice that says it is left alone",
        ),
    ],
)
def test_h3_voice_words_always_say_the_plans_gender_once(
    fake_model: FakeModel,
    h3_agent_ready: Job,
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    gender: str,
    voice: str,
    said_with: str,
) -> None:
    from jobs import work

    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw

    Job.objects.filter(pk=h3_agent_ready.pk).update(person_gender=gender, person_voice=voice)
    line = h3_agent_ready.scenes.get(number=2).line
    fake_model.respond("transcribe_line", {"text": line})
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, film(2, seconds=h3_clip_seconds(len(line.split()))))
    run(fake_model, steps)
    prompt = handoffs("make_broll_clip")[0]["prompt"]
    assert said_with in prompt and f"<d>[English] {line}</d>" in prompt
    # This B-roll scene is not the hook, so its existing voice wording has no energy phrase.
    other = "man's voice" if gender == "woman" else "woman's voice"
    assert other not in prompt.replace(f"a {gender}'s", "")
    clip = ProducedItem.objects.get(kind=ProducedItem.Kind.CLIP)
    assert (clip.sent or {})["voice_words"] == said_with + "."
    assert work.clip_voice_is_current(Scene.objects.get(job=h3_agent_ready, number=2), clip)


def test_a_clip_made_with_the_old_voice_words_stays_current(h3_agent_ready: Job) -> None:
    from jobs import work

    job = h3_agent_ready
    scene = job.scenes.get(number=2)
    clip = ProducedItem.objects.create(
        job=job,
        scene=scene,
        kind=ProducedItem.Kind.CLIP,
        file="clip.mp4",
        sent={"voice_words": f"A {job.person_gender}'s voice. {job.person_voice}"},
    )
    assert work.clip_voice_is_current(scene, clip)
