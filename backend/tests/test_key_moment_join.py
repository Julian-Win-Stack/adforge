"""The Producer keeps the marked key moment through cuts and joins."""

from pathlib import Path
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.producer_versions import (
    JOIN_KEY_MOMENT,
    JOIN_STALE_CLIP,
    VERSION_NAME_AD,
    VERSION_REASK_APPROVAL,
)
from gateway.fake import FakeModel, turn
from jobs import assembly, key_moment, notices, work
from jobs.beats import Beats
from jobs.models import Job, ProducedItem

from .conftest import REVIEW_FIRST_AD, ScriptedProducer, handoffs, recorded, results_of
from .test_assembly import clip
from .test_free_scene_plan import free_from_checked
from .test_mixed_assembly import _finished_clip
from .test_one_agent_asked_changes import file_change
from .test_one_agent_film import film, keep, product_plan
from .test_one_agent_scene_pictures import draw
from .test_write_plan import with_plan_detail

PURPOSE = "Show where the clasp catches and how the movement settles."


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.QUALITY_CHECKS = False


@pytest.fixture
def the_plan() -> dict[str, Any]:
    initial = product_plan()
    return with_plan_detail(
        {
            **initial,
            "idea": "An everyday task gets easier when the clasp clicks into place.",
            "key_moment": 2,
            "scenes": [
                free_from_checked(initial["scenes"][0]) | {"purpose": "Set up the movement."},
                free_from_checked(initial["scenes"][1]) | {"purpose": PURPOSE},
            ],
        }
    )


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


@pytest.mark.parametrize(
    ("wanted", "clean", "expected", "changed"),
    [
        ([1, 2], None, (1, 2), False),
        ([6, -1], None, (0, 5), True),
        ([0, 0.2], [1, 4], (1, 1.5), True),
        ([0, 0.2], [1, 1.25], (1, 1.25), True),
    ],
)
def test_fixed_mark_respects_the_available_clean_footage(
    wanted: list[float], clean: list[float] | None, expected: tuple[float, float], changed: bool
) -> None:
    fitted, note = key_moment.fixed_mark(wanted, 5, clean_seconds=clean)
    assert fitted == expected
    assert bool(note) is changed


@pytest.mark.django_db(transaction=True)
def test_keep_checks_when_the_key_moment_can_be_seen(
    planned: None, producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Prepare the shots.", [draw(1), draw(2)])
    producer.steps.run_held()
    producer.told("Film both.", [film(1), film(2)])
    producer.steps.run_held()
    producer.told(
        "Choose the footage.",
        ("keep_clip", {"scene": 2, "try": 1, "still_wrong": "", "clean_seconds": None}),
        keep(
            2,
            clean_seconds=[0.5, 5],
            still_wrong="The edge flickers.",
            key_moment_seconds=[0.6, 0.8],
        ),
        keep(1, key_moment_seconds=[1, 2]),
    )

    missing, kept, other_kept = results_of("keep_clip")
    assert "key_moment_seconds" in missing and "key moment" in missing
    assert kept.startswith("Kept try 1 for scene 2")
    assert "Code moved the key moment mark to 0.5-1 s" in kept
    assert other_kept.startswith("Kept try 1 for scene 1")
    assert "Code ignored key_moment_seconds" in other_kept
    note = handoffs("produce")[-1]["snapshot"]
    [key_scene] = [line for line in note.splitlines() if line.startswith("2 [key moment]")]
    assert "clip seconds 0.5 to 1" in key_scene
    offered = {
        tool.name: tool.arguments.model_json_schema() for tool in fake_model.turns_taken[-1].tools
    }
    keep_box = offered["keep_clip"]["properties"]["key_moment_seconds"]
    window_box = offered["set_cut_windows"]["$defs"]["WindowChoice"]["properties"][
        "key_moment_seconds"
    ]
    assert key_moment.ON_SCREEN_ACTION in keep_box["description"]
    assert key_moment.ON_SCREEN_ACTION in window_box["description"]
    producer.told(
        "Mark the start of the clip instead.",
        ("set_cut_windows", {"windows": [{"scene": 2, "key_moment_seconds": [0, 1.2]}]}),
    )
    marked = results_of("set_cut_windows")[-1]
    assert marked.startswith("Code moved the key moment mark to 0.5-1.2 s")
    assert "inside the clip and its clean seconds" in marked

    scene = Job.objects.get().scenes.get(number=2)
    old_mark = scene.key_moment_seconds
    assert old_mark is not None
    assert (old_mark["start"], old_mark["end"]) == (0.5, 1.2)
    assert scene.cut_window is None
    change = "Show the action from a different angle."
    producer.told(
        change,
        file_change(change, instruction="Show the action from a different angle."),
        film(2, owner_asked=True, description="The camera slides across the opposite side."),
    )
    producer.steps.run_held()
    producer.told("Keep that angle.", keep(2, key_moment_seconds=[2, 3]))

    assert results_of("keep_clip")[-1].startswith("Kept try 1 for scene 2")
    scene.refresh_from_db()
    new_mark = scene.key_moment_seconds
    assert new_mark is not None and new_mark["clip"] != old_mark["clip"]
    assert scene.clean_seconds is None
    note = handoffs("produce")[-1]["snapshot"]
    [key_scene] = [line for line in note.splitlines() if line.startswith("2 [key moment]")]
    assert "clip seconds 2 to 3" in key_scene and "clip seconds 1 to 2" not in key_scene


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("seconds", [float("nan"), float("inf")], ids=["nan", "infinite"])
def test_a_mark_only_call_requires_a_measured_clip_length(
    planned: None,
    producer: ScriptedProducer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    seconds: float,
) -> None:
    job = Job.objects.get()
    _footage(job, tmp_path, monkeypatch)
    scene = job.scenes.get(number=2)
    scene.produced.filter(kind=ProducedItem.Kind.CLIP).update(seconds=seconds)

    producer.told(
        "Mark the action on the clip.",
        ("set_cut_windows", {"windows": [{"scene": 2, "key_moment_seconds": [1, 2]}]}),
    )

    [answer] = results_of("set_cut_windows")
    assert answer.startswith("Refused:") and "clip has no measured length" in answer
    scene.refresh_from_db()
    assert scene.key_moment_seconds is None and scene.cut_window is None


@pytest.mark.django_db(transaction=True)
def test_a_version_swap_reports_missing_footage_when_it_joins_again(
    planned: None,
    producer: ScriptedProducer,
    tmp_path: Path,
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
) -> None:
    job = Job.objects.get()
    job.planned_video_scene_count = 5
    job.save(update_fields=["planned_video_scene_count"])
    _footage(job, tmp_path, monkeypatch)
    _beat_track(job, fake_model)
    opening = job.scenes.get(number=1)
    replacement = clip(tmp_path, "replacement", seconds=5, colour="blue")
    _finished_clip(opening, replacement, 5, last_word=1.8, version=2)
    producer.told("Review the current cut.", ("assemble_ad", {}), REVIEW_FIRST_AD)
    [original] = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD)

    producer.told("Use the other opening.", ("use_version", {"scene": 1, "version": 1}))

    [answer] = results_of("use_version")
    assert "The ad was assembled again" in answer
    expected = (
        "2 of 5 planned scenes are filmed. Tell the owner which idea could not be filmed "
        "and why, and offer the closest idea that can be filmed."
    )
    assert expected in answer
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exclude(pk=original.pk).exists()
    assert recorded(api, producer.session_id, kind=notices.TOO_FEW_FILMED_SCENES.name) == [
        ("info", expected),
        ("info", expected),
    ]


@pytest.mark.django_db(transaction=True)
def test_the_chat_rejects_a_short_window_and_fits_to_the_next_beat(
    planned: None,
    producer: ScriptedProducer,
    tmp_path: Path,
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job.objects.get()
    _footage(job, tmp_path, monkeypatch)
    _beat_track(job, fake_model)
    monkeypatch.setattr(work, "music_beats", lambda *args, **kwargs: Beats([2.5, 5, 7.8, 8.5]))
    producer.told(
        "Mark the moment and choose a cut.",
        ("set_cut_windows", {"windows": [{"scene": 2, "key_moment_seconds": [3, 4.5]}]}),
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 1, "length": 2.8}]}),
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 1, "length": 3}]}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        "Here is the edit.",
    )

    made = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    cut = next(cut for cut in made.cuts if cut["scene"] == 2)
    assert (cut["clip_start"], cut["clip_end"], cut["end"]) == (1, 4.5, 8.5)
    marked, refused, allowed = results_of("set_cut_windows")
    assert "End card starts" in marked
    assert refused.startswith("Refused") and all(
        part in refused for part in ("Scene 2", "3 to 4.5", "1 to 3.8")
    )
    assert "Scene 2 uses clip seconds 1 to 4.5" in allowed
    assert "Is the key moment" not in allowed

    joined = results_of("assemble_ad")[-1]
    guidance, one_world = joined.splitlines()[-2:]
    assert "trimmed, rushed or hidden" not in joined
    assert all(word in one_world for word in ["place", "light", "people", "movement"])
    assert one_world.endswith("?")
    assert "frames" in guidance and "cut" in guidance
    assert "re-join with other trims" not in joined
    tools = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    assert JOIN_STALE_CLIP in tools["assemble_ad"].description
    assert JOIN_KEY_MOMENT in tools["assemble_ad"].description
    version = tools["use_version"]
    assert "If the voice or presenter changed" not in version.description
    assert version.arguments.model_fields["approval"].description is not None
    assert VERSION_REASK_APPROVAL in version.arguments.model_fields["approval"].description
    assert version.arguments.model_fields["confirmation"].description is not None
    assert VERSION_NAME_AD in version.arguments.model_fields["confirmation"].description

    producer.told("Check that same version.", ("assemble_ad", {}))
    reused = results_of("assemble_ad")[-1]
    assert reused.startswith("The ad was already assembled")
    assert reused.splitlines()[-2:] == [guidance, one_world]
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1


@pytest.mark.django_db(transaction=True)
def test_speech_trim_can_make_an_explicit_key_moment_window_too_short(
    planned: None, producer: ScriptedProducer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = Job.objects.get()
    job.scenes.filter(number=2).update(sound="voice_over", line="The clasp clicks shut.")
    _footage(job, tmp_path, monkeypatch)
    producer.told(
        "Mark the late action and choose the clip's first three seconds.",
        ("set_cut_windows", {"windows": [{"scene": 2, "key_moment_seconds": [2, 3.5]}]}),
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 0, "length": 3}]}),
    )

    marked, refused = results_of("set_cut_windows")
    assert "End card starts" in marked
    assert refused.startswith("Refused") and all(
        text in refused for text in ("2 to 3.5", "0 to 2.3", "requested window", "0 to 3")
    )
    assert job.scenes.get(number=2).cut_window is None


@pytest.mark.django_db(transaction=True)
def test_beat_fitting_skips_a_nominal_second_that_only_renders_24_frames(
    planned: None,
    producer: ScriptedProducer,
    tmp_path: Path,
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job.objects.get()
    _footage(job, tmp_path, monkeypatch)
    _beat_track(job, fake_model)
    monkeypatch.setattr(work, "music_beats", lambda *args, **kwargs: Beats([1, 2.02, 4.02, 4.04]))
    producer.told(
        "Keep the last part of the action and follow the beats.",
        (
            "set_cut_windows",
            {
                "windows": [
                    {"scene": 1, "start": 0, "length": 2.02},
                    {"scene": 2, "start": 0, "length": 2, "key_moment_seconds": [1, 2.25]},
                ],
            },
        ),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
    )

    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert assembly.output_frames(3.02, 4.02) == 24
    cut = ad.cuts[1]
    assert (cut["start"], cut["end"], cut["clip_end"]) == (2.02, 4.04, 2.02)
    assert assembly.output_frames(3.02, cut["end"]) == 25

    monkeypatch.setattr(work, "music_beats", lambda *args, **kwargs: Beats([1, 2.02, 4.02]))
    producer.told(
        "Try the same edit with no later beat.",
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 0, "length": 2.04}]}),
    )
    off_beat = results_of("set_cut_windows")[-1]
    assert "Scene 2 uses clip seconds 0 to 2.04" in off_beat and "off the beat" in off_beat

    monkeypatch.setattr(work, "music_beats", lambda *args, **kwargs: Beats([1, 2, 4.2]))
    producer.told(
        "Try another cut that puts exactly one second of the action on screen.",
        (
            "set_cut_windows",
            {
                "windows": [
                    {"scene": 1, "start": 0, "length": 2},
                    {"scene": 2, "start": 2, "length": 2.2, "key_moment_seconds": [3.02, 4.02]},
                ],
            },
        ),
    )
    refused = results_of("set_cut_windows")[-1]
    assert refused.startswith("Refused") and "24 frames" in refused


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("tool", ["reuse_clip", "use_version"])
def test_replacing_an_unmarked_historical_key_clip_requires_a_new_mark(
    tool: str,
    planned: None,
    producer: ScriptedProducer,
    tmp_path: Path,
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job.objects.get()
    _footage(job, tmp_path, monkeypatch)
    _beat_track(job, fake_model)
    scene = job.scenes.get(number=2)
    blue = clip(tmp_path, "alternate", seconds=5, colour="blue")
    _finished_clip(scene, blue, 5, last_word=1.8, version=2)
    source: dict[str, int]
    if tool == "use_version":
        source = {"version": 1}
    else:
        first = job.scenes.get(number=1)
        source = {"clip": first.produced.get(kind=ProducedItem.Kind.CLIP).pk}

    producer.told(
        "Use the different footage for the moment, then join.",
        (tool, {"scene": 2, **source}),
        ("assemble_ad", {}),
    )

    assert results_of(tool)[-1].startswith(("Kept clip", "Scene 2 uses"))
    answer = results_of("assemble_ad")[-1]
    assert answer.startswith("Refused") and "key_moment_seconds" in answer and "Scene 2" in answer
    assert not job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()


@pytest.mark.django_db(transaction=True)
def test_the_join_refuses_a_cut_saved_before_the_moment_was_marked(
    planned: None,
    producer: ScriptedProducer,
    tmp_path: Path,
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job.objects.get()
    _footage(job, tmp_path, monkeypatch)
    _beat_track(job, fake_model)
    monkeypatch.setattr(work, "music_beats", lambda *args, **kwargs: Beats(None, "no clear beat"))
    producer.told(
        "Save an early cut, then mark the late moment and try joining.",
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 0, "length": 2}]}),
        ("set_cut_windows", {"windows": [{"scene": 2, "key_moment_seconds": [3.25, 4]}]}),
        ("assemble_ad", {}),
    )

    _, marked = results_of("set_cut_windows")
    assert "Scene 2 uses clip seconds 0 to 2" in marked
    scene = job.scenes.get(number=2)
    assert scene.cut_window is not None and scene.cut_window["end"] == 2
    assert scene.key_moment_seconds is not None and scene.key_moment_seconds["start"] == 3.25
    answer = results_of("assemble_ad")[-1]
    assert answer.startswith("Refused") and all(
        part in answer for part in ("Scene 2", "3.25 to 4", "0 to 2", "all")
    )
    assert not job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()


@pytest.mark.django_db(transaction=True)
def test_replanning_to_a_kept_clip_requires_marking_the_new_key_moment(
    planned: None,
    the_plan: dict[str, Any],
    producer: ScriptedProducer,
    tmp_path: Path,
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job.objects.get()
    _footage(job, tmp_path, monkeypatch)
    _beat_track(job, fake_model)
    producer.told(
        "Make the first shot the main moment, keeping both clips.",
        (
            "write_plan",
            the_plan
            | {
                "key_moment": 1,
                "scenes": [scene | {"same_as": n} for n, scene in enumerate(the_plan["scenes"], 1)],
            },
        ),
    )
    assert results_of("write_plan")[-1].startswith("Saved 2 scenes")
    producer.told("Yes, join that plan.", ("assemble_ad", {}))
    refused = results_of("assemble_ad")[-1]
    assert refused.startswith("Refused") and all(
        part in refused for part in ("Scene 1", "key_moment_seconds", "set_cut_windows")
    )
    assert not job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()

    producer.told(
        "Mark the first scene's moment and join.",
        ("set_cut_windows", {"windows": [{"scene": 1, "key_moment_seconds": [1, 1.75]}]}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
    )
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad")
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1


@pytest.mark.django_db(transaction=True)
def test_an_older_plan_can_still_join(
    planned: None,
    producer: ScriptedProducer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job.objects.get()
    _footage(job, tmp_path, monkeypatch)
    # This clip was already kept when marks were introduced.
    assert job.key_moment_id is not None
    start, length = 1, 3
    producer.told(
        "Save the window for the second shot.",
        ("set_cut_windows", {"windows": [{"scene": 2, "start": start, "length": length}]}),
    )
    window = results_of("set_cut_windows")[-1]
    assert f"Scene 2 uses clip seconds {start} to {start + length}" in window
    assert "key moment" not in window

    producer.told("Put it together.", ("create_music", {}), ("assemble_ad", {}), REVIEW_FIRST_AD)
    joined = results_of("assemble_ad")[-1]
    assert joined.startswith("Assembled the ad")
    assert "one world" in joined
    assert "key moment" not in joined and PURPOSE not in joined
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1
