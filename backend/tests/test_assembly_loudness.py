"""Measure the sound of finished ads with FFmpeg."""

import json
import re
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from django.conf import settings

from jobs import assembly, audio_loudness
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
