"""Transcripts time script captions without judging what H3 said."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from django.db.models.signals import pre_save
from rest_framework.test import APIClient

from agents import tasks
from gateway.fake import FakeModel
from gateway.types import UnusableReply
from jobs.models import AgentFixTry, Job, ProducedItem, Scene, SceneStep

from .conftest import (
    NO_CHOICES,
    REVIEW_FIRST_AD,
    HeldSteps,
    chat,
    facts_ok,
    handoffs,
    paid_for,
    recorded,
)
from .test_h3_planning import h3_plan, script_plan
from .test_h3_scene_film import h3_agent_ready  # noqa: F401
from .test_producer_broll import calling, run
from .test_scene_pictures import PICTURE_FORM, picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)
LINE = "This handmade mug costs only $10 and holds warm tea every single day."
TALKING_PICTURE = {
    **PICTURE_FORM,
    "person_and_room": "The presenter at the desk with her face and both hands visible",
    "pose": "She holds the mug beside her face, its handle facing the lens",
    "bodies": "One woman, with her face and both hands visible",
}


def word_records(api: APIClient, session_id: str) -> list[dict[str, Any]]:
    """Word-check results as the developer's recorded notices expose them."""
    return [json.loads(text) for _, text in recorded(api, session_id) if '"settled_by"' in text]


@pytest.fixture
def words_ready(h3_agent_ready: Job) -> Job:  # noqa: F811
    Scene.objects.filter(job=h3_agent_ready, number=2).update(
        line=LINE, kind=Scene.Kind.TALKING, kind_why="", person_shown=Scene.PersonShown.HAS_FACE
    )
    return h3_agent_ready


@pytest.mark.parametrize("checks_on", [True, False])
def test_quality_off_still_transcribes_and_no_word_check_runs(
    fake_model: FakeModel,
    words_ready: Job,
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    settings: Any,
    checks_on: bool,
) -> None:
    from .test_one_agent_film import film, keep
    from .test_one_agent_scene_pictures import draw, recent_results

    settings.QUALITY_CHECKS = checks_on
    fake_model.respond("transcribe_line", {"text": LINE.replace("$10", "ten dollars")})
    calling(fake_model, say, draw(2, description=TALKING_PICTURE["pose"]))
    run(fake_model, steps)
    calling(fake_model, say, film(2, seconds=6))
    run(fake_model, steps)
    filmed = recent_results(fake_model)[-1].text
    assert ("It passes." in filmed) is checks_on
    calling(fake_model, say, keep(2))

    assert "Word check" not in filmed
    assert handoffs("check_words") == []
    assert paid_for().count("transcribe_line") == 1
    assert ("check_clip_pass_through" in paid_for()) is checks_on
    assert word_records(api, session_id) == []


def test_good_words_do_not_pass_a_clip_the_picture_judge_failed(
    fake_model: FakeModel,
    words_ready: Job,
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw, recent_results
    from .test_producer_auto_fix import FLOATS, failing

    fake_model.respond("transcribe_line", {"text": LINE}, {"text": LINE})
    fake_model.respond("check_clip_product", failing(FLOATS))
    films = []
    for description in (TALKING_PICTURE["pose"], "The presenter points to the mug's handle."):
        calling(fake_model, say, draw(2, description=description))
        run(fake_model, steps)
        calling(fake_model, say, film(2, seconds=6))
        run(fake_model, steps)
        films.append(recent_results(fake_model)[-1].text)

    assert "It fails." in films[0] and FLOATS in films[0]
    assert "It passes." in films[1]
    assert all("Word check" not in result for result in films)
    assert paid_for().count("make_broll_clip") == 2


@pytest.mark.parametrize("transcribed", [True, False])
def test_wrong_words_pass_and_finished_captions_show_the_script(
    fake_model: FakeModel,
    product_page_url: str,
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    transcribed: bool,
) -> None:
    from .test_one_agent_film import film, keep
    from .test_one_agent_scene_pictures import draw, recent_results

    plan = h3_plan()
    lines = [
        "Meet the Stoneware Mug from Kiln & Co, and rinse away the gunk after tea.",
        "This mug holds warm tea for you to enjoy at home every day.",
        "Get your Stoneware Mug today from our shop and enjoy your favourite drink.",
    ]
    for scene, line in zip(plan["plan"]["scenes"], lines, strict=True):
        scene.update(line=line)
    script_plan(fake_model, product_page_url, plan)
    say(product_page_url)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    calling(fake_model, say, ("create_person", {}), ("run_planning_checks", NO_CHOICES))
    heard = lines[0].replace("gunk", "junk")
    fake_model.respond(
        "transcribe_line",
        {"text": heard}
        if transcribed
        else UnusableReply("No answer", input_tokens=0, output_tokens=0),
        *[{"text": text} for text in lines[1:]],
    )
    films = []
    for number in range(1, 4):
        calling(fake_model, say, draw(number))
        run(fake_model, steps)
        calling(fake_model, say, film(number))
        run(fake_model, steps)
        films.append(recent_results(fake_model)[-1].text)
        calling(fake_model, say, keep(number))
    calling(
        fake_model,
        say,
        ("create_music", {"mood": "warm and calm"}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
    )

    assert paid_for().count("make_broll_clip") == 3
    assert all("It passes." in result for result in films)
    ad = Job.objects.get().produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    captions = " ".join(caption["text"] for caption in ad.captions)
    assert len(ad.cuts) == 3
    assert captions == " ".join(lines if transcribed else lines[1:])
    cards = api.get(f"/api/sessions/{session_id}/scenes/").json()
    assert all(card["versions"][-1]["in_ad"] for card in cards)
    assert all(card["versions"][-1]["verdict"] == "pass" for card in cards)
    if not transcribed:
        assert any("could not be transcribed" in text for _, text in recorded(api, session_id))
        assert cards[0]["versions"][-1]["captions"] == []
    assert handoffs("check_words") == []
    assert all("Word check" not in result for result in films)
    assert word_records(api, session_id) == []
    assert not any(
        "please listen" in text.lower() or "spoken words could not be checked" in text.lower()
        for _, text in chat(api, session_id)
    )
    assert not any(
        message.get("watch") for message in api.get(f"/api/sessions/{session_id}/messages/").json()
    )


def test_a_resumed_clip_ignores_a_cached_word_only_failure(
    fake_model: FakeModel,
    words_ready: Job,
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    from .test_one_agent_film import film, keep
    from .test_one_agent_scene_pictures import draw, recent_results
    from .test_producer_auto_fix import FLOATS, failing
    from .test_producer_restarts import WorkerStopped, the_worker_stops

    fake_model.respond("check_clip_product", failing(FLOATS))
    fake_model.respond("transcribe_line", {"text": LINE})
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, film(2, seconds=6))
    with (
        the_worker_stops(
            pre_save,
            SceneStep,
            when=lambda step: (
                step.kind == SceneStep.Kind.FILM_SCENE and step.status == SceneStep.Status.FINISHED
            ),
        ),
        pytest.raises(WorkerStopped),
    ):
        steps.run_held()
    # Keep the paid render and exercise a stored verdict from before the word check retired.
    row = AgentFixTry.objects.get()
    assert row.clip is not None and row.passed is False
    row.clip.ruling = {
        **(row.clip.ruling or {}),
        "verdict": "pass",
        "checks": {"product": "pass"},
        "answers": {"product": []},
        "word_check": {"verdict": "fail", "reason": "The claim changed."},
    }
    row.clip.save(update_fields=["ruling"])
    tasks.carry_on_after_the_worker_starts()
    run(fake_model, steps)

    filmed = recent_results(fake_model)[-1].text
    assert "It passes." in filmed and "Word check" not in filmed
    calling(fake_model, say, keep(2))
    assert paid_for().count("make_broll_clip") == 1
    assert handoffs("check_words") == []
    card = next(
        card for card in api.get(f"/api/sessions/{session_id}/scenes/").json() if card["scene"] == 2
    )
    assert card["versions"][-1]["in_ad"] is True
