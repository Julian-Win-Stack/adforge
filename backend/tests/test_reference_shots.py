"""Measure the cuts in a real video before it is used as a reference ad."""

import subprocess
from pathlib import Path

import pytest
from django.conf import settings

from jobs.reference_shots import Shot, VideoUnreadable, measure_shots

pytestmark = pytest.mark.real_ffmpeg


def video(file: Path, *parts: tuple[str, float]) -> Path:
    inputs = [
        arg
        for colour, seconds in parts
        for arg in ("-f", "lavfi", "-i", f"color={colour}:size=64x48:rate=20:duration={seconds}")
    ]
    subprocess.run(
        [settings.FFMPEG, "-nostdin", "-loglevel", "error", *inputs]
        + ["-filter_complex", f"concat=n={len(parts)}:v=1:a=0", str(file)],
        capture_output=True,
        check=True,
        timeout=30,
    )
    return file


def test_measures_three_shots_and_their_cut_times(tmp_path: Path) -> None:
    measured = measure_shots(
        video(tmp_path / "reference.mp4", ("black", 2.0), ("white", 1.5), ("gray", 3.0))
    )

    assert measured.duration == pytest.approx(6.5)
    first, second, third = measured.shots
    assert first == Shot(start=0, end=second.start)
    assert second.start == pytest.approx(2.0, abs=0.1)
    assert second.end == third.start
    assert third.start == pytest.approx(3.5, abs=0.1)
    assert third.end == measured.duration


def test_one_shot_covers_a_video_with_no_cut(tmp_path: Path) -> None:
    measured = measure_shots(video(tmp_path / "reference.mp4", ("gray", 1.0)))

    assert measured.duration == pytest.approx(1)
    assert measured.shots == (Shot(0, measured.duration),)


def test_cut_times_include_the_offset_of_a_video_that_starts_after_the_audio(
    tmp_path: Path,
) -> None:
    source = video(tmp_path / "source.mp4", ("black", 2.0), ("white", 2.0))
    shifted = tmp_path / "shifted.mp4"
    subprocess.run(
        [settings.FFMPEG, "-nostdin", "-loglevel", "error"]
        + ["-itsoffset", "2", "-i", str(source), "-f", "lavfi", "-i", "anullsrc"]
        + ["-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-t", "6", str(shifted)],
        capture_output=True,
        check=True,
        timeout=30,
    )

    measured = measure_shots(shifted)
    assert measured.duration == pytest.approx(6)
    assert measured.shots == (Shot(0, 4), Shot(4, measured.duration))


def test_a_webm_without_duration_metadata_is_measured_from_its_frames(tmp_path: Path) -> None:
    file = tmp_path / "live.webm"
    subprocess.run(
        [settings.FFMPEG, "-nostdin", "-loglevel", "error"]
        + ["-f", "lavfi", "-i", "color=white:size=64x48:rate=20:duration=1"]
        + ["-c:v", "libvpx-vp9", "-f", "webm", "-live", "1", str(file)],
        capture_output=True,
        check=True,
        timeout=30,
    )

    measured = measure_shots(file)
    assert measured.duration == pytest.approx(1, abs=0.05)
    assert measured.shots == (Shot(0, measured.duration),)


def test_a_brief_flash_is_absorbed_by_the_previous_shot(tmp_path: Path) -> None:
    measured = measure_shots(
        video(tmp_path / "reference.mp4", ("black", 2.0), ("white", 0.1), ("gray", 1.5))
    )

    assert measured.shots == (Shot(0, 2.1), Shot(2.1, measured.duration))


def test_a_short_opening_is_absorbed_by_the_next_shot(tmp_path: Path) -> None:
    measured = measure_shots(video(tmp_path / "reference.mp4", ("white", 0.1), ("black", 1.5)))

    assert measured.shots == (Shot(0, measured.duration),)


def test_a_shot_of_exactly_three_tenths_is_kept(tmp_path: Path) -> None:
    measured = measure_shots(
        video(tmp_path / "reference.mp4", ("black", 2.0), ("white", 0.3), ("gray", 1.5))
    )

    assert measured.shots == (Shot(0, 2), Shot(2, 2.3), Shot(2.3, measured.duration))


def test_an_unreadable_file_cannot_be_measured(tmp_path: Path) -> None:
    file = tmp_path / "reference.mp4"
    file.write_text("I am not a video.")

    with pytest.raises(VideoUnreadable, match="Couldn't read the attached file as a video"):
        measure_shots(file)
