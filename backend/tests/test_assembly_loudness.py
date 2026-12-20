"""Measure the sound of finished ads with FFmpeg."""

import json
import re
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from django.conf import settings
from pytest_django import Settings

from adforge import file_store
from agents.models import ToolCall
from chat.models import Session
from jobs import assembly, audio_loudness, work
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.music_mix import MusicMix, MusicMoment

from .test_assembly import MUSIC_HERTZ, VOICE_HERTZ, a_cut, generate, one_scene


@pytest.mark.real_ffmpeg
@pytest.mark.parametrize("amplitude", [0.08, 0.85], ids=["quiet", "loud"])
def test_music_only_ads_finish_at_social_loudness(tmp_path: Path, amplitude: float) -> None:
    tune = generate(
        tmp_path / "music.wav", f"aevalsrc={amplitude}*sin(2*PI*{MUSIC_HERTZ}*t):s=48000", seconds=3
    )
    out = tmp_path / "ad.mp4"
    cut = replace(one_scene(3.0), sounded=False)

    assembly.join([(None, cut)], out, music=tune, drawn=[])

    loudness, peak = measured(out)
    assert loudness == pytest.approx(-14, abs=1)
    assert peak <= -1


@pytest.mark.real_ffmpeg
def test_speaking_clips_are_matched_before_the_mix(tmp_path: Path) -> None:
    cuts = [a_cut(1, picture=(0, 3, 0, 3)), a_cut(2, picture=(0, 3, 3, 6))]
    voices = [
        generate(
            tmp_path / f"voice-{index}.mp4",
            "color=c=red:s=72x128:r=25",
            f"aevalsrc={amplitude}*sin(2*PI*{VOICE_HERTZ}*t):s=48000",
            seconds=3,
        )
        for index, amplitude in enumerate((0.08, 0.253))
    ]
    tune = generate(tmp_path / "music.wav", "anullsrc=r=48000", seconds=6)
    out = tmp_path / "ad.mp4"
    assert measured(voices[1])[0] - measured(voices[0])[0] == pytest.approx(10, abs=1)

    assembly.join(
        list(zip(voices, cuts, strict=True)),
        out,
        music=tune,
        drawn=[],
        music_mix=MusicMix(under_voice=0, alone=0),
    )

    quiet, _ = measured(out, prefilter="atrim=start=0.5:end=2.5,")
    loud, _ = measured(out, prefilter="atrim=start=3.5:end=5.5,")
    assert quiet == pytest.approx(loud, abs=2)


@pytest.mark.django_db
@pytest.mark.real_ffmpeg
def test_named_speakers_share_one_voice_level_in_the_finished_ad(
    tmp_path: Path, settings: Settings
) -> None:
    # Which machine and code made it is kept on the ad for staff (spec #1974).
    settings.MACHINE_NAME, settings.GIT_BRANCH, settings.GIT_COMMIT = "proto", "try-x", "abc123"
    session = Session.objects.create()
    job = Job.start(session, product_url="https://shop.example/mug")
    call = ToolCall.objects.create(
        session=session, job=job, agent="producer", tool="film", call_id="film-clips", arguments={}
    )
    parts = []
    original_levels = []
    for number, (speaker, voice, amplitude) in enumerate(
        (("Alex", "warm alto", 0.08), ("Alex", "warm alto", 0.253), ("Lee", "baritone", 0.45)),
        start=1,
    ):
        scene = job.scenes.create(
            number=number,
            kind=Scene.Kind.TALKING,
            line="I use it every morning.",
            sound="speaking",
            people=[speaker],
            speaker=speaker,
        )
        step = scene.steps.create(
            kind=SceneStep.Kind.FILM_SCENE,
            status=SceneStep.Status.FINISHED,
            tool_call=call,
            **SceneStep.snapshot(scene),
        )
        source = generate(
            tmp_path / f"voice-{number}.mp4",
            "color=c=red:s=72x128:r=25",
            f"aevalsrc={amplitude}*sin(2*PI*{VOICE_HERTZ}*t):s=48000",
            seconds=3,
        )
        original_levels.append(measured(source)[0])
        clip = scene.produced.create(
            job=job,
            kind=ProducedItem.Kind.CLIP,
            seconds=3,
            step=step,
            file=file_store.save(source.name, source.read_bytes()),
            sent={"voice_words": voice},
        )
        parts.append(work.SceneCut(scene=scene, clip=clip))
    assert original_levels[1] - original_levels[0] == pytest.approx(10, abs=1)
    assert original_levels[2] - original_levels[1] > 4
    tune = generate(tmp_path / "music.wav", "anullsrc=r=48000", seconds=13)
    music = job.produced.create(
        kind=ProducedItem.Kind.MUSIC, file=file_store.save(tune.name, tune.read_bytes())
    )
    timeline = work.ad_timeline(parts, music)

    made = work.assemble_ad(job, parts, music, timeline)

    out = tmp_path / "ad.mp4"
    out.write_bytes(file_store.read(made.file))
    levels = [
        measured(out, prefilter=f"atrim=start={start + 0.5}:end={start + 2.5},")[0]
        for start in (0, 3, 6)
    ]
    assert max(levels) - min(levels) <= 2
    assert timeline.matches(made.cuts)
    assert made.made_on == {"machine": "proto", "branch": "try-x", "commit": "abc123"}


def test_voice_matching_limits_the_gain_on_near_silent_audio() -> None:
    assert audio_loudness.matching_voice_gains([-20.0, -60.0, None]) == [-20.0, 12.0, 0.0]


@pytest.mark.real_ffmpeg
@pytest.mark.parametrize("amplitude", [0.0, 0.00005], ids=["silent", "below-the-gate"])
def test_only_nonzero_audio_below_the_loudness_gate_records_a_fallback(
    tmp_path: Path, amplitude: float
) -> None:
    tune = generate(
        tmp_path / "music.wav", f"aevalsrc={amplitude}*sin(2*PI*110*t):s=48000", seconds=3
    )
    out = tmp_path / "ad.mp4"
    problems: list[str] = []

    assembly.join(
        [(None, replace(one_scene(3), sounded=False))],
        out,
        music=tune,
        drawn=[],
        loudness_problem=problems.append,
    )

    assert out.exists()
    if amplitude:
        (problem,) = problems
        assert "fell below the loudness meter's gate" in problem
    else:
        assert problems == []


@pytest.mark.real_ffmpeg
def test_a_high_crest_factor_mix_meets_both_targets_after_aac_encoding(tmp_path: Path) -> None:
    # A quiet bed with brief, sharp transients has plenty of peak level and little loudness.
    tune = generate(
        tmp_path / "music.wav",
        "aevalsrc='0.031*sin(2*PI*110*t)+if(lt(mod(t,0.31),0.002),0.94*sin(2*PI*5100*t),0)':s=48000",
        seconds=5,
    )
    original_level, original_peak = measured(tune)
    assert original_peak - original_level > 20
    out = tmp_path / "ad.mp4"
    problems: list[str] = []

    assembly.join(
        [(None, replace(one_scene(5), sounded=False))],
        out,
        music=tune,
        drawn=[],
        loudness_problem=problems.append,
    )

    loudness, peak = measured(out)
    assert loudness == pytest.approx(-14, abs=1)
    assert peak <= -1
    assert problems == []


@pytest.mark.real_ffmpeg
def test_normalization_keeps_the_chosen_music_levels_relative_to_each_other(tmp_path: Path) -> None:
    tune = generate(tmp_path / "music.wav", f"sine=f={MUSIC_HERTZ}:r=48000", seconds=4)
    out = tmp_path / "ad.mp4"
    mix = MusicMix(alone=0.1, moments=(MusicMoment(start=1.5, end=3, level=0.6),))

    assembly.join(
        [(None, replace(one_scene(4), sounded=False))], out, music=tune, drawn=[], music_mix=mix
    )

    alone, _ = measured(out, prefilter="atrim=start=0.3:end=1.3,")
    moment, _ = measured(out, prefilter="atrim=start=1.8:end=2.8,")
    assert moment - alone == pytest.approx(15.6, abs=1)


def measured(path: Path, *, prefilter: str = "") -> tuple[float, float]:
    checked = subprocess.run(
        [
            settings.FFMPEG,
            "-nostats",
            "-i",
            str(path),
            "-vn",
            "-af",
            f"{prefilter}loudnorm=print_format=json",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    report = re.search(r'\{\s*"input_i".*?\}', checked.stderr, re.S)
    assert report is not None, checked.stderr
    fields = json.loads(report.group())
    return float(fields["input_i"]), float(fields["input_tp"])
