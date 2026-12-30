"""A silent clip plays the whole stretch the Producer kept, and the music never moves its cut."""

from pathlib import Path
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.beat_note import BEATS_NOTE
from agents.plan_card import Shot
from gateway.fake import FakeModel, turn
from jobs import assembly, notices, pace, words_page
from jobs.clothes_ad import CLOTHES_AD, LONGER_SHOTS
from jobs.models import Job, ProducedItem

from .conftest import ScriptedProducer, given_to_the_producer, recorded, results_of
from .test_ad_words import _stub_join
from .test_cut_windows import _keep_music
from .test_free_scene_plan import free_plan, free_scene
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_write_plan import write_through_chat

BEATS_OPENING = BEATS_NOTE.split("{beats}")[0]

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def _fake_render(monkeypatch: pytest.MonkeyPatch) -> None:
    def encode(_: list[tuple[Path | None, assembly.Cut]], output: Path, **options: object) -> None:
        output.write_bytes(b"ad")

    monkeypatch.setattr(assembly, "join", encode)


def _filmed(
    producer: ScriptedProducer, fake_model: FakeModel, link: str, settings: Settings
) -> Job:
    """Two silent shots planned at 3 seconds, drawn and filmed."""
    settings.QUALITY_CHECKS = False
    form = free_plan(free_scene(seconds=3), free_scene(seconds=3), key_moment=2)
    write_through_chat(producer, fake_model, link, form)
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw both scenes.", [draw(1), draw(2)])
    producer.steps.run_held()
    producer.told("Film both scenes.", [film(1), film(2)])
    producer.steps.run_held()
    return Job.objects.get()


def _joined(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    job: Job,
    monkeypatch: pytest.MonkeyPatch,
    *calls: tuple[str, dict[str, Any]],
) -> ProducedItem:
    # The fake track has a steady beat inside every clip.
    _keep_music(job, fake_model.compose(model="fake", prompt="Gentle percussion", seconds=16))
    _fake_render(monkeypatch)
    producer.told("Join the ad.", *calls, ("assemble_ad", {}))
    return job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).latest("version")


def _played(ad: ProducedItem) -> list[tuple[float, float]]:
    return [(cut["clip_start"], cut["clip_end"]) for cut in ad.cuts]


@pytest.mark.parametrize(
    ("kept", "played"),
    [
        ({}, (0, 4)),
        ({"action_over_at": 2}, (0, 2.5)),
        ({"clean_seconds": [0.2, 2.8]}, (0.2, 2.8)),
    ],
)
def test_a_silent_clip_plays_its_whole_kept_stretch_off_the_beat_fit(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
    kept: dict[str, Any],
    played: tuple[float, float],
) -> None:
    job = _filmed(producer, fake_model, product_page_url, settings)
    producer.told("Keep both clips.", keep(1, **kept), keep(2))
    assert {clip.seconds for clip in job.produced.filter(kind=ProducedItem.Kind.CLIP)} == {4}

    ad = _joined(producer, fake_model, job, monkeypatch)

    assert _played(ad) == [played, (0, 4)]
    assert ad.music_beat_cuts == []
    first = round(played[1] - played[0], 3)
    assert [(cut["start"], cut["end"]) for cut in ad.cuts] == [(0, first), (first, first + 4)]
    assert ad.seconds == pytest.approx(first + 4 + pace.END_CARD_SECONDS)
    answer = results_of("assemble_ad")[-1]
    assert f"scene 2 from {first:g} to {first + 4:g}" in answer
    assert "beat" not in answer.split("Use see")[0]
    assert not recorded(api, producer.session_id, kind=notices.BEATS_NOT_FOUND.name)


def test_a_chosen_window_plays_exactly_even_with_beats_inside_it(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _filmed(producer, fake_model, product_page_url, settings)
    # In the clothes ad the Producer has the beats before it cuts, and cuts alone (#2163).
    job.chosen_plan = {
        **(job.chosen_plan or {}),
        "idea": {"story_shape": CLOTHES_AD, LONGER_SHOTS: True},
    }
    job.save(update_fields=["chosen_plan"])
    producer.told("Keep both clips.", keep(1), keep(2))
    fake_model.music_beat_every = 0.75

    ad = _joined(
        producer,
        fake_model,
        job,
        monkeypatch,
        ("set_cut_windows", {"windows": [{"scene": 1, "start": 0.5, "length": 2.2}]}),
    )

    assert _played(ad) == [(0.5, 2.7), (0, 4)]
    told = results_of("set_cut_windows")[-1]
    assert "Scene 1 uses clip seconds 0.5 to 2.7" in told
    assert "move to the beat" not in told
    assert "In the ad it plays from 0 to 2.2. This cut is at 2.20, " in told
    assert "the beat at" in told.splitlines()[-1]
    assert BEATS_OPENING not in told
    answered = len(fake_model.turns_taken)
    [cutting] = [
        turn_given
        for number in range(1, answered)
        if BEATS_OPENING in (turn_given := given_to_the_producer(number))[-1].get("text", "")
    ]
    assert not any(item.get("result") == told for item in cutting)
    after = given_to_the_producer(answered)
    assert after[: len(cutting)] == cutting
    assert sum(BEATS_OPENING in item.get("text", "") for item in after) == 1


def test_a_reused_clip_plays_its_whole_kept_stretch(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings.QUALITY_CHECKS = False
    form = free_plan(free_scene(seconds=3), free_scene(seconds=2), key_moment=1)
    write_through_chat(producer, fake_model, product_page_url, form)
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the first scene.", [draw(1)])
    producer.steps.run_held()
    producer.told("Film the first scene.", [film(1)])
    producer.steps.run_held()
    producer.told("Keep it.", keep(1))
    job = Job.objects.get()
    clip = job.produced.get(kind=ProducedItem.Kind.CLIP)
    producer.told("Use it again.", ("reuse_clip", {"scene": 2, "clip": clip.pk}))
    assert results_of("reuse_clip")[-1].startswith("Kept clip")

    ad = _joined(producer, fake_model, job, monkeypatch)

    assert _played(ad) == [(0, 4), (0, 4)]


def test_a_saved_words_page_follows_the_longer_cuts(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _filmed(producer, fake_model, product_page_url, settings)
    producer.told("Keep both clips.", keep(1), keep(2))
    drawn: list[list[assembly.Cut]] = []

    def draw_page(
        html: str, *, output: Path, **options: Any
    ) -> words_page.Drawing[words_page.Draft]:
        drawn.append(options["cuts"])
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {}, ("A line",)))

    monkeypatch.setattr(words_page, "draw_words_draft", draw_page)

    def join(*arguments: str) -> None:
        Path(arguments[-1]).write_bytes(b"the ad")

    _stub_join(monkeypatch, join)
    _keep_music(job, fake_model.compose(model="fake", prompt="Gentle percussion", seconds=16))
    producer.told(
        "Put a line over the second shot.",
        (
            "write_words_page",
            {
                "end_card_line": "Made to last.",
                "ad": 1,
                "html": '<p data-start="cut:2:start">A line</p>',
            },
        ),
    )
    # A page saved while the join still played each clip for its planned 3 seconds.
    job.refresh_from_db()
    assert job.words_page is not None
    job.words_page = job.words_page | {"timings": [[1, 0.0, 3.0], [2, 3.0, 6.0]]}
    job.save(update_fields=["words_page"])

    producer.told("Join the ad.", ("assemble_ad", {"ad": 1}))

    assert [(cut.scene, cut.start, cut.end) for cut in drawn[-1]] == [(1, 0, 4), (2, 4, 8)]
    job.refresh_from_db()
    assert job.words_page is not None
    assert job.words_page["redrawn"]["timings"] == [[1, 0, 4], [2, 4, 8]]


def test_the_plan_form_no_longer_says_a_silent_shot_is_trimmed() -> None:
    told = Shot.model_fields["seconds"].description
    assert told is not None
    assert "trimmed" not in told


def test_an_ad_whose_cuts_were_fitted_to_beats_needs_a_new_join(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _filmed(producer, fake_model, product_page_url, settings)
    producer.told("Keep both clips.", keep(1), keep(2))
    ad = _joined(producer, fake_model, job, monkeypatch)
    # As an ad joined before the music stopped moving cuts records it.
    ad.music_beat_cuts = [1, 2]
    ad.save(update_fields=["music_beat_cuts"])

    producer.told("What are the cuts?", ("set_cut_windows", {}), ("assemble_ad", {}))

    assert "The ad needs a new join" in results_of("set_cut_windows")[-1]
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad (version 2")
    rejoined = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD, version=2)
    assert rejoined.music_beat_cuts == []
    assert _played(rejoined) == [(0, 4), (0, 4)]
