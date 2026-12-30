"""Find audible beats in music (#773). Cuts no longer move to them (ADR 0028)."""

import subprocess
import tempfile
from pathlib import Path

import numpy as np

from adforge import file_store

from .assembly import seconds_of
from .beat_tracking import SHORTEST_TRACK_SECONDS, track_beats
from .models import ProducedItem
from .music_audio import ANALYSIS_SAMPLE_RATE, MusicTiming, read_music


def find_beats(music: bytes) -> list[float] | None:
    """The beat times in `music`, an audio file, on its original clock."""
    pcm, timing = _decode(music)
    beats = _track_beats(pcm, timing)
    return [round(timing.start + beat, 3) for beat in beats] if beats is not None else None


def beats_from_first_sound(music: bytes) -> tuple[list[float] | None, float]:
    """The beat times in seconds from the track's first sound, where the join starts playing
    it (`assembly._music_playback`), and how long it plays from there."""
    pcm, timing = _decode(music)
    beats = _track_beats(pcm, timing)
    return [round(beat, 3) for beat in beats] if beats is not None else None, timing.seconds


def _decode(music: bytes) -> tuple[bytes, MusicTiming]:
    with tempfile.TemporaryDirectory() as folder:
        track = Path(folder) / "music"
        track.write_bytes(music)
        return read_music(track)


def _track_beats(pcm: bytes, timing: MusicTiming) -> list[float] | None:
    if timing.seconds < SHORTEST_TRACK_SECONDS:
        return None
    first = round(timing.start * ANALYSIS_SAMPLE_RATE)
    return track_beats(np.frombuffer(pcm, dtype="<f4")[first:])


def music_length(music: ProducedItem, *, through: float) -> MusicTiming | None:
    """When the saved track's sound starts and how long it plays, or None if ffmpeg can't
    read it (the join then reads it again and reports why). Only `through` seconds are
    decoded; ffprobe reads the full length of a longer track."""
    with tempfile.TemporaryDirectory() as folder:
        track = Path(folder) / "music"
        track.write_bytes(file_store.read(music.file))
        read = through + 2.0
        try:
            _, timing = read_music(track, seconds=read)
            if timing.start + timing.seconds >= read - 0.01:
                timing = MusicTiming(timing.start, seconds_of(track) - timing.start)
        except subprocess.CalledProcessError, subprocess.TimeoutExpired:
            return None
    return timing
