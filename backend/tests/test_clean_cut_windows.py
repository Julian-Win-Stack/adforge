"""The Producer keeps the clean part of a filmed clip through cuts and joins."""

from pathlib import Path

import pytest
from pytest_django import Settings

from gateway.fake import FakeModel, turn
from jobs import assembly, work
from jobs.beats import Beats
from jobs.models import Job, ProducedItem, SceneAgentRun

from .conftest import ScriptedProducer, results_of
from .test_assembly import clip
from .test_cut_windows import _keep_music
from .test_mixed_assembly import _finished_clip
from .test_one_agent_film import film, keep, product_plan
from .test_one_agent_film import write_through_chat as write_product_plan
from .test_one_agent_scene_pictures import draw
from .test_write_plan import plan, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def _fake_render(monkeypatch: pytest.MonkeyPatch) -> None:
    def encode(_: list[tuple[Path | None, assembly.Cut]], output: Path, **options: object) -> None:
        output.write_bytes(b"ad")

    # Keep the real cuts and captions while skipping the movie encode.
    monkeypatch.setattr(assembly, "join", encode)


def test_kept_clean_seconds_bound_the_join_and_its_beat_fit(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings.QUALITY_CHECKS = False
    planned = product_plan()
    planned["key_moment"] = 2
    planned["scenes"][0]["seconds"] = 4
    planned["scenes"][1]["seconds"] = 6
    write_product_plan(producer, fake_model, product_page_url, planned)
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw both scenes.", [draw(1), draw(2)])
    producer.steps.run_held()
    producer.told("Film both scenes.", [film(1), film(2)])
    producer.steps.run_held()
    # The later scene already used its other tries. Only its last usable clip matters here.
    SceneAgentRun.objects.filter(agent_fix__step__scene__number=2).update(clips=4)
    producer.told(
        "Use the best sections of both clips.",
        keep(1),
        keep(
            2,
            still_wrong="The background changes near the edges.",
            clean_seconds=[0.8, 5],
            key_moment_seconds=[3.8, 4.8],
        ),
    )
    assert all(answer.startswith("Kept try 1") for answer in results_of("keep_clip"))

    job = Job.objects.get()
    _keep_music(job, fake_model.compose(model="fake", prompt="Gentle percussion", seconds=16))
    _fake_render(monkeypatch)
    monkeypatch.setattr(
        work, "music_beats", lambda *args, **kwargs: Beats([0.4, 0.8, 1, 1.2, 1.4, 4, 8, 8.5])
    )
    producer.told("Join the saved clips.", ("assemble_ad", {}))

    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert [(cut["clip_start"], cut["clip_end"]) for cut in ad.cuts] == [(0, 4), (0.8, 4.8)]
    assert ad.music_beat_cuts == [1, 2]
    assert "to stay within its clean seconds" in results_of("assemble_ad")[-1]

    producer.told(
        "Try a few cuts.",
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 0.8, "length": 5.2}]}),
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 1, "length": 1.8}]}),
        ("set_cut_windows", {"windows": [{"scene": 1, "start": 0, "length": 1.6}]}),
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 1, "length": 3.8}]}),
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 0.7, "length": 4.4}]}),
        ("assemble_ad", {}),
    )
    beyond, too_short, opening, inside, tolerance = results_of("set_cut_windows")
    assert beyond.startswith("Refused") and "0.8 to 5" in beyond
    assert too_short.startswith("Refused") and "2 seconds" in too_short
    assert "Scene 1 uses clip seconds" in opening
    assert "Scene 2 uses clip seconds 1 to 5" in inside
    assert "within its clean seconds" in tolerance
    last = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD, version=2)
    assert last.cuts[0]["clip_end"] >= 1.5
    assert (last.cuts[1]["clip_start"], last.cuts[1]["clip_end"]) == (0.8, 4.8)


def test_both_tools_explain_a_short_opening_cut_to_its_words(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    job = Job.objects.get()
    source = clip(tmp_path, "opening-with-a-pause", seconds=6)
    for scene in job.scenes.all():
        _finished_clip(scene, source, 6, last_word=4.1)
    opening = job.scenes.get(number=1)
    opening.produced.filter(kind=ProducedItem.Kind.TRANSCRIPT).update(
        words=[{"text": opening.line.split()[0], "start": 3.4, "end": 4.1}]
    )
    _keep_music(job, fake_model.compose(model="fake", prompt="Quiet strings", seconds=16))
    _fake_render(monkeypatch)

    producer.told(
        "Look at the opening cut and join it.",
        ("set_cut_windows", {"windows": [{"scene": 1, "start": 0, "length": 5.5}]}),
        ("assemble_ad", {}),
        ("assemble_ad", {}),
    )

    for result in [*results_of("set_cut_windows"), *results_of("assemble_ad")]:
        [reason] = [line for line in result.splitlines() if "first word" in line]
        assert "Scene 1" in reason and "3.4" in reason and "0.5" in reason
    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert (ad.cuts[0]["clip_start"], ad.cuts[0]["clip_end"], ad.cuts[0]["end"]) == (
        3.35,
        4.6,
        1.25,
    )
