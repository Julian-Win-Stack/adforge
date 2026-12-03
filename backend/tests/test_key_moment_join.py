"""The Producer's advice about the planned key moment when it cuts and joins."""

from pathlib import Path
from typing import Any

import pytest
from pytest_django import Settings

from adforge import file_store
from agents.producer_cuts import key_moment_trim
from gateway.fake import FakeModel
from jobs import assembly
from jobs.models import Job, ProducedItem

from .conftest import REVIEW_FIRST_AD, ScriptedProducer, results_of
from .test_assembly import clip
from .test_free_scene_plan import free_from_checked
from .test_mixed_assembly import _finished_clip
from .test_one_agent_film import product_plan

PURPOSE = "Show where the clasp catches and how the movement settles."


@pytest.mark.parametrize(
    ("start", "end", "kept", "left_out"),
    [
        (1.25, 4.75, "1.25 to 4.75", ("0 to 1.25", "4.75 to 6")),
        (0, 4.75, "0 to 4.75", ("4.75 to 6",)),
        (1.25, 6, "1.25 to 6", ("0 to 1.25",)),
    ],
)
def test_the_trim_advice_names_the_kept_and_left_out_clip_seconds(
    start: float, end: float, kept: str, left_out: tuple[str, ...]
) -> None:
    advice = key_moment_trim(2, start=start, end=end, length=6)
    assert "Scene 2" in advice and kept in advice
    assert all(part in advice for part in left_out)
    assert "key moment" in advice and "?" in advice


@pytest.mark.parametrize(("end", "length"), [(6, 6), (5.083, 5.083333)])
def test_a_full_clip_has_no_trim_advice(end: float, length: float) -> None:
    assert not key_moment_trim(2, start=0, end=end, length=length)


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.ONE_AGENT = True
    settings.QUALITY_CHECKS = False


@pytest.fixture
def the_plan() -> dict[str, Any]:
    initial = product_plan()
    return {
        **initial,
        "idea": "An everyday task gets easier when the clasp clicks into place.",
        "key_moment": 2,
        "scenes": [
            free_from_checked(initial["scenes"][0]) | {"purpose": "Set up the movement."},
            free_from_checked(initial["scenes"][1]) | {"purpose": PURPOSE},
        ],
    }


def _footage(job: Job, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert job.scenes.count() == 2, results_of("write_plan")
    source = clip(tmp_path, "held", seconds=5)
    for scene in job.scenes.all():
        _finished_clip(scene, source, 5, last_word=1.8)
    preview = clip(tmp_path, "joined-preview", seconds=16).read_bytes()

    def encode(_: list[tuple[Path | None, assembly.Cut]], output: Path, **options: Any) -> None:
        output.write_bytes(preview)

    # The real timeline is computed and recorded. Only the expensive movie encode is faked.
    monkeypatch.setattr(assembly, "join", encode)


def _beat_track(job: Job, fake_model: FakeModel) -> None:
    fake_model.music_beat_every = 0.75
    fake_model.MUSIC_FIRST_BEAT = 0.75
    track = fake_model.compose(model="fake", prompt="An easy movement", seconds=16)
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file=file_store.save("track.wav", track),
        seconds=16,
    )


@pytest.mark.django_db(transaction=True)
def test_the_chat_reviews_the_actual_cut_and_reports_the_effective_trim(
    planned: None,
    producer: ScriptedProducer,
    tmp_path: Path,
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job.objects.get()
    _footage(job, tmp_path, monkeypatch)
    _beat_track(job, fake_model)
    producer.told(
        "Use only the middle of the second shot, then join.",
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 1.2, "length": 2.4}]}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        "Here is the edit.",
    )

    made = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    cut = next(cut for cut in made.cuts if cut["scene"] == 2)
    assert cut["clip_start"] == 1.2 and cut["clip_end"] != 3.6  # It moves to the beat.
    assert cut["start"] != cut["clip_start"]
    trimming = results_of("set_cut_windows")[-1]
    kept = f"{cut['clip_start']:g} to {cut['clip_end']:g}"
    left_out = f"{cut['clip_end']:g} to 5"
    assert any(
        "key moment" in line and kept in line and "0 to 1.2" in line and left_out in line
        for line in trimming.splitlines()
    )

    joined = results_of("assemble_ad")[-1]
    guidance, key_moment, one_world = joined.splitlines()[-3:]
    assert PURPOSE in key_moment and "Scene 2" in key_moment
    assert f"{cut['start']:g} to {cut['end']:g}" in key_moment
    assert "screen" in key_moment and "text" in key_moment and key_moment.endswith("?")
    assert all(word in one_world for word in ["place", "light", "people", "movement"])
    assert one_world.endswith("?")
    assert "frames" in guidance and "cut" in guidance
    assert guidance.index("trims") < guidance.index("refilm")

    producer.told("Check that same version.", ("assemble_ad", {}))
    reused = results_of("assemble_ad")[-1]
    assert reused.startswith("The ad was already assembled")
    assert reused.splitlines()[-2:] == [key_moment, one_world]
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("legacy", [False, True], ids=["before-key-moment", "legacy-agent"])
def test_an_older_plan_or_the_legacy_agent_can_still_join(
    planned: None,
    producer: ScriptedProducer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    legacy: bool,
) -> None:
    job = Job.objects.get()
    _footage(job, tmp_path, monkeypatch)
    if legacy:
        assert job.session is not None
        job.session.one_agent = False
        job.session.save(update_fields=["one_agent"])
    start, length = (1, 3) if legacy else (0, 5)
    producer.told(
        "Save the window for the second shot.",
        ("set_cut_windows", {"windows": [{"scene": 2, "start": start, "length": length}]}),
    )
    window = results_of("set_cut_windows")[-1]
    assert f"Scene 2 uses clip seconds {start} to {start + length}" in window
    assert "key moment" not in window

    # Older plans did not have a key moment, although their scene purposes were saved.
    if not legacy:
        Job.objects.filter(pk=job.pk).update(key_moment=None)
    producer.told("Put it together.", ("create_music", {}), ("assemble_ad", {}), REVIEW_FIRST_AD)
    joined = results_of("assemble_ad")[-1]
    assert joined.startswith("Assembled the ad")
    assert ("one world" in joined) is not legacy
    assert "key moment" not in joined and PURPOSE not in joined
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1
