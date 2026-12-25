"""Putting the finished ad together with ffmpeg, called directly on tiny generated clips
and music: what the chat can't easily set up, such as music that runs out before the ad."""

import io
import json
import subprocess
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import PIL.Image
import pytest
from django.conf import settings

from gateway.fake import FakeModel
from jobs import assembly
from jobs.card_parts import NEAR_BLACK, CardParts, PartKind, badge_colour, card_colour, rgb_of
from jobs.pace import END_CARD_SECONDS

from .conftest import loudness, picture, picture_at

pytestmark = [pytest.mark.real_ffmpeg]

# The fake's pitches: a test hears the voice and the music apart by them.
VOICE_HERTZ = FakeModel.VOICE_HERTZ
MUSIC_HERTZ = FakeModel.MUSIC_HERTZ


def generate(into: Path, *inputs: str, seconds: float) -> Path:
    """A real tiny media file made by ffmpeg from generated `inputs`, lasting `seconds`."""
    lavfi = [arg for source in inputs for arg in ("-f", "lavfi", "-i", source)]
    subprocess.run(
        [settings.FFMPEG, "-hide_banner", "-loglevel", "error", *lavfi, "-t", str(seconds)]
        + (["-pix_fmt", "yuv420p"] if into.suffix == ".mp4" else [])
        + [str(into)],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return into


def clip(folder: Path, name: str, *, seconds: float, colour: str = "red") -> Path:
    """A clip of one colour whose voice is a steady tone all the way through."""
    return generate(
        folder / f"{name}.mp4",
        f"color=c={colour}:s=72x128:r=25",
        f"sine=frequency={VOICE_HERTZ}:sample_rate=8000",
        seconds=seconds,
    )


def sized_clip(folder: Path, name: str, *, size: str, fps: int, seconds: float) -> Path:
    """A clip as a video model makes it: `size` such as 720x1280, at `fps` frames a second,
    with a steady tone for its voice."""
    return generate(
        folder / f"{name}.mp4",
        f"color=c=red:s={size}:r={fps}",
        f"sine=frequency={VOICE_HERTZ}:sample_rate=8000",
        seconds=seconds,
    )


def frame(video: Path) -> tuple[int, int, str, str]:
    """A video's width, height, frame rate and average frame rate, as ffprobe reads them.
    The two rates agree when every frame is shown for the same time."""
    probed = subprocess.run(
        [settings.FFPROBE, "-v", "error", "-select_streams", "v", "-show_streams", "-of", "json"]
        + [str(video)],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    (stream,) = json.loads(probed.stdout)["streams"]
    return stream["width"], stream["height"], stream["r_frame_rate"], stream["avg_frame_rate"]


def music(folder: Path, *, seconds: float) -> Path:
    """Music that hums steadily for `seconds`."""
    return generate(
        folder / "music.wav", f"sine=frequency={MUSIC_HERTZ}:sample_rate=8000", seconds=seconds
    )


def test_loud_music_alone_does_not_register_as_speech(tmp_path: Path) -> None:
    track = generate(
        tmp_path / "loud-music.m4a",
        f"sine=frequency={MUSIC_HERTZ}:sample_rate=48000,volume=12dB",
        seconds=3,
    )
    interval = (1.58, 1.74)
    sound = track.read_bytes()
    assert loudness(sound, "music", between=interval) > -15
    assert loudness(sound, "voice", between=interval) < -45


def video_frame_count(video: Path) -> int:
    probed = subprocess.run(
        [
            settings.FFPROBE,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=nb_frames",
            "-of",
            "csv=p=0",
            str(video),
        ],
        capture_output=True,
        check=True,
        text=True,
        timeout=10,
    )
    return int(probed.stdout)


def a_cut(
    scene: int,
    *,
    picture: tuple[float, float, float, float],
    voice: tuple[float, float, float, float] | None = None,
    overlay: str = "",
) -> assembly.Cut:
    """Scene `scene`'s cut: the part of its clip's `picture` kept and where it plays in the
    ad, and the same for its `voice`, as (from, to in the clip, start, end in the ad): the
    picture's own, unless the voice is given. Its `overlay`, blank for none."""
    clip_start, clip_end, start, end = picture
    voice_clip_start, voice_clip_end, voice_start, voice_end = voice or picture
    return assembly.Cut(
        scene=scene,
        clip=scene,
        clip_start=clip_start,
        clip_end=clip_end,
        start=start,
        end=end,
        overlay=overlay,
        voice_clip_start=voice_clip_start,
        voice_clip_end=voice_clip_end,
        voice_start=voice_start,
        voice_end=voice_end,
    )


def one_scene(seconds: float) -> assembly.Cut:
    """An ad of one scene whose clip is kept whole."""
    return a_cut(1, picture=(0.0, seconds, 0.0, seconds))


def words_with_card(folder: Path, *, before_card: float, seconds: float) -> assembly.WordsLayer:
    """A transparent words layer that covers the frame in yellow when the card starts."""
    path = folder / "words.mov"
    size = f"{assembly.FRAME_WIDTH}x{assembly.FRAME_HEIGHT}"
    rate = assembly.FRAME_RATE
    subprocess.run(
        [
            settings.FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=black@0.0:s={size}:r={rate}:d={before_card},format=argb",
            "-f",
            "lavfi",
            "-i",
            f"color=c=yellow:s={size}:r={rate}:d={seconds - before_card},format=argb",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0",
            "-c:v",
            "qtrle",
            str(path),
        ],
        capture_output=True,
        check=True,
        timeout=60,
    )
    return assembly.WordsLayer(path, seconds)


def test_three_windowed_clips_with_words_finish_at_the_planned_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(assembly, "TIMEOUT_SECONDS", 60)
    parts = [
        (
            clip(tmp_path, f"scene-{number}", seconds=5, colour=colour),
            a_cut(number, picture=(0, 4, 4 * (number - 1), 4 * number)),
        )
        for number, colour in enumerate(("red", "lime", "blue"), 1)
    ]
    layer = words_with_card(tmp_path, before_card=12, seconds=13)
    joined = tmp_path / "joined.mp4"

    assembly.join(
        parts,
        joined,
        music=music(tmp_path, seconds=13),
        drawn=[],
        words_layer=layer,
    )

    assert video_frame_count(joined) == 325


def test_a_fractional_cut_meets_the_words_page_card_on_the_next_frame(tmp_path: Path) -> None:
    source = clip(tmp_path, "scene", seconds=1, colour="red")
    # A cut at .61 s lies between frame starts .60 s and .64 s.
    layer = words_with_card(tmp_path, before_card=0.64, seconds=1.4)
    joined = tmp_path / "joined.mp4"

    assembly.join(
        [(source, one_scene(0.61))],
        joined,
        music=music(tmp_path, seconds=1.4),
        drawn=[],
        words_layer=layer,
    )

    data = joined.read_bytes()
    last_clip = picture_at(data, 0.60).convert("RGB")
    first_card = picture_at(data, 0.64).convert("RGB")
    clip_red, clip_green, _ = last_clip.getpixel((500, 500))  # type: ignore[misc]
    card_red, card_green, _ = first_card.getpixel((500, 500))  # type: ignore[misc]
    assert clip_red > 230 and clip_green < 20
    assert card_red > 230 and card_green > 230


def test_a_window_with_one_source_frame_still_fills_its_cut(tmp_path: Path) -> None:
    slow = generate(tmp_path / "slow.mp4", "color=c=blue:s=72x128:r=1", seconds=3)
    red = clip(tmp_path, "before", seconds=1, colour="red")
    parts = [
        (red, a_cut(1, picture=(0, 0.4, 0, 0.4))),
        (slow, a_cut(2, picture=(0.95, 1.4, 0.4, 0.85), voice=(0, 0, 0.4, 0.85))),
    ]
    joined = tmp_path / "joined.mp4"

    assembly.join(parts, joined, music=music(tmp_path, seconds=1), drawn=[])

    assert assembly.seconds_of(joined) == pytest.approx(0.84, abs=0.02)
    last = picture_at(joined.read_bytes(), 0.8).convert("RGB")
    red_channel, _, blue_channel = last.getpixel((500, 500))  # type: ignore[misc]
    assert red_channel < 20 and blue_channel > 230


def test_a_sparse_starting_frame_survives_output_rate_conversion(tmp_path: Path) -> None:
    sparse = tmp_path / "sparse.mp4"
    subprocess.run(
        [
            settings.FFMPEG,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=72x128:r=120:d=0.1084,select='eq(n,0)+eq(n,12)'",
            "-fps_mode",
            "vfr",
            str(sparse),
        ],
        capture_output=True,
        check=True,
        timeout=15,
    )
    # The video frames are at 0 and .1 seconds. The trim includes the second one.
    cut = a_cut(1, picture=(0.067, 0.108, 0, 0.041), voice=(0, 0, 0, 0.041))
    joined = tmp_path / "joined.mp4"

    assembly.join([(sparse, cut)], joined, music=music(tmp_path, seconds=1), drawn=[])

    rendered = picture_at(joined.read_bytes(), 0).convert("RGB")
    red, _, blue = rendered.getpixel((500, 500))  # type: ignore[misc]
    assert red < 20 and blue > 230


def test_a_one_frame_middle_cut_keeps_its_place_before_the_next_clip(tmp_path: Path) -> None:
    parts = [
        (clip(tmp_path, "red", seconds=1), a_cut(1, picture=(0, 0.4, 0, 0.4))),
        (
            clip(tmp_path, "blue", seconds=1, colour="blue"),
            a_cut(2, picture=(0, 0.04, 0.4, 0.44)),
        ),
        (
            clip(tmp_path, "green", seconds=1, colour="lime"),
            a_cut(3, picture=(0, 0.4, 0.44, 0.84)),
        ),
    ]
    joined = tmp_path / "joined.mp4"

    assembly.join(parts, joined, music=music(tmp_path, seconds=1), drawn=[])

    assert video_frame_count(joined) == 21
    data = joined.read_bytes()
    before, middle, after = (
        picture_at(data, second).convert("RGB").getpixel((500, 500)) for second in (0.36, 0.4, 0.44)
    )
    assert isinstance(before, tuple) and before[0] > 230
    assert isinstance(middle, tuple) and middle[2] > 230
    assert isinstance(after, tuple) and after[1] > 230


def test_music_that_runs_out_before_the_ad_ends_fades_out_rather_than_stopping_dead(
    tmp_path: Path,
) -> None:
    parts = [(clip(tmp_path, "scene-1", seconds=9), one_scene(9.0))]
    ad = tmp_path / "ad.mp4"

    assembly.join(parts, ad, music=music(tmp_path, seconds=5), drawn=[])

    heard = ad.read_bytes()
    playing = loudness(heard, "music", between=(1, 2))
    fading = loudness(heard, "music", between=(4, 5))
    gone = loudness(heard, "music", between=(6, 9))
    # Full volume, then quieter but still there over its last 2 seconds, then nothing: as
    # near nothing as the voice's tone leaking faintly into the music's band allows.
    assert playing > -40
    assert playing - 20 < fading < playing - 6
    assert gone < playing - 25
    # The voice is untouched: heard as loud at the end as at the start.
    assert loudness(heard, "voice", between=(7, 9)) == pytest.approx(
        loudness(heard, "voice", between=(0, 2)), abs=1
    )


def test_a_long_music_track_fades_to_silence_before_the_ad_ends(tmp_path: Path) -> None:
    silent = generate(tmp_path / "scene.mp4", "color=c=red:s=72x128:r=25", seconds=3)
    ad = tmp_path / "ad.mp4"

    assembly.join([(silent, one_scene(3.0))], ad, music=music(tmp_path, seconds=5), drawn=[])

    heard = ad.read_bytes()
    usual = loudness(heard, "music", between=(1.5, 1.8))
    falling = loudness(heard, "music", between=(2.1, 2.3))
    last = loudness(heard, "music", between=(2.75, 3))
    assert usual > -30
    # Halfway down the 0.8 second fade the music plays at a quarter of its level, 12 dB down.
    assert falling == pytest.approx(usual - 12, abs=2)
    assert last < usual - 40


@pytest.mark.parametrize(
    ("song", "ad", "card", "fade"),
    [
        (120, 12.5, 10.0, "afade=t=out:st=10.0:d=2.1:curve=qua"),
        (120, 12.5, 12.5, "afade=t=out:st=11.3:d=0.8:curve=qua"),
        (120, 12.5, 12.0, "afade=t=out:st=11.3:d=0.8:curve=qua"),
        (120, 0.6, 0.6, "afade=t=out:st=0.0:d=0.4:curve=qua"),
        (8, 12.5, 10.0, "afade=t=out:st=6:d=2"),
    ],
)
def test_music_fades_over_the_end_card_or_its_own_ending(
    song: float, ad: float, card: float, fade: str
) -> None:
    filters = assembly.music_filters(song, ad, [], card_start=card)
    assert filters.split(",")[-1] == fade


def test_a_quiet_musical_intro_is_kept_ahead_of_the_louder_music(tmp_path: Path) -> None:
    silent = generate(tmp_path / "scene.mp4", "color=c=red:s=72x128:r=25", seconds=3)
    tune = generate(
        tmp_path / "fade-in.wav",
        f"sine=frequency={MUSIC_HERTZ}:sample_rate=48000,afade=t=in:d=2",
        seconds=3,
    )
    ad = tmp_path / "ad.mp4"

    assembly.join([(silent, one_scene(3.0))], ad, music=tune, drawn=[])

    heard = ad.read_bytes()
    opening = loudness(heard, "music", between=(0, 0.2))
    full = loudness(heard, "music", between=(2, 2.5))
    assert opening > -55
    assert full - opening == pytest.approx(25, abs=2)


def test_clips_of_different_sizes_and_frame_rates_are_joined_into_one_ad_at_1080p_25fps(
    tmp_path: Path,
) -> None:
    # A historical talking clip followed by a lower-resolution B-roll clip.
    parts = [
        (
            sized_clip(tmp_path, "scene-1", size="1080x1920", fps=25, seconds=2),
            a_cut(1, picture=(0, 2, 0, 2)),
        ),
        (
            sized_clip(tmp_path, "scene-2", size="720x1280", fps=24, seconds=2),
            a_cut(2, picture=(0, 2, 2, 4)),
        ),
    ]
    ad = tmp_path / "ad.mp4"

    assembly.join(parts, ad, music=music(tmp_path, seconds=4), drawn=[])

    # The B-roll clip is scaled up, the same 9:16 shape, and every frame lasts 1/25 second:
    # a rate that changes partway is handled badly by some players and upload sites.
    assert frame(ad) == (1080, 1920, "25/1", "25/1")
    assert assembly.seconds_of(ad) == pytest.approx(4, abs=0.1)


def h264_level(video: Path) -> int:
    """The H.264 level a video says it needs, times ten (40 is level 4.0), as ffprobe reads
    it. A phone's player refuses a video that says it needs more than its chip decodes."""
    probed = subprocess.run(
        [settings.FFPROBE, "-v", "error", "-select_streams", "v", "-show_streams", "-of", "json"]
        + [str(video)],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    (stream,) = json.loads(probed.stdout)["streams"]
    return int(stream["level"])


def test_a_finished_ad_says_it_needs_no_more_than_a_phone_decodes(tmp_path: Path) -> None:
    # iPhones refuse a video labelled above level 5.2; ads labelled 6.2 played on laptops
    # but showed a crossed-out play button on every iPhone. 1080x1920 at 25 frames a
    # second fits level 4.0, the label phone videos and other ad tools' videos carry.
    parts = [(clip(tmp_path, "scene-1", seconds=2), a_cut(1, picture=(0, 2, 0, 2)))]
    ad = tmp_path / "ad.mp4"

    assembly.join(parts, ad, music=music(tmp_path, seconds=2), drawn=[])

    assert h264_level(ad) == 40
    # ffmpeg 6, as on CI, works the rate out by itself; ffmpeg 7, as on the cloud machines,
    # only knows it when told, and labels the ad 6.2 otherwise.
    rate = assembly.VIDEO_ENCODING.index("-r") + 1
    assert assembly.VIDEO_ENCODING[rate] == str(assembly.FRAME_RATE)


def test_clips_a_few_pixels_apart_in_size_are_joined(tmp_path: Path) -> None:
    # Two B-roll clips of one ad from the video model's two filming modes: scaled to the
    # ad's frame, their pixels would be a hair off square, each by a different amount, which
    # the join refused (fix triage AC2, Nov 4).
    parts = [
        (
            sized_clip(tmp_path, "scene-1", size="768x1376", fps=24, seconds=2),
            a_cut(1, picture=(0, 2, 0, 2)),
        ),
        (
            sized_clip(tmp_path, "scene-2", size="768x1365", fps=24, seconds=2),
            a_cut(2, picture=(0, 2, 2, 4)),
        ),
    ]
    ad = tmp_path / "ad.mp4"

    assembly.join(parts, ad, music=music(tmp_path, seconds=4), drawn=[])

    assert frame(ad) == (1080, 1920, "25/1", "25/1")
    assert assembly.seconds_of(ad) == pytest.approx(4, abs=0.1)


def test_a_clip_with_no_sound_is_joined_silent_and_the_voices_after_it_stay_on_time(
    tmp_path: Path,
) -> None:
    silent = generate(tmp_path / "scene-1.mp4", "color=c=red:s=72x128:r=25", seconds=2)
    parts = [
        (silent, a_cut(1, picture=(0, 2, 0, 2))),
        (clip(tmp_path, "scene-2", seconds=2), a_cut(2, picture=(0, 2, 2, 4))),
    ]
    ad = tmp_path / "ad.mp4"

    assembly.join(parts, ad, music=music(tmp_path, seconds=4), drawn=[])

    heard = ad.read_bytes()
    assert assembly.seconds_of(ad) == pytest.approx(4, abs=0.1)
    assert (
        loudness(heard, "voice", between=(2.3, 3.7))
        > loudness(heard, "voice", between=(0.3, 1.7)) + 20
    )


def test_captions_are_timed_from_where_each_scene_plays_in_the_ad() -> None:
    # Scene 2's clip has a second of silence before its words, and is kept from 0.9 seconds
    # in; that part plays from 4.2 seconds into the ad.
    cuts = [
        a_cut(1, picture=(0.0, 4.2, 0.0, 4.2)),
        a_cut(2, picture=(0.9, 3.1, 4.2, 6.4)),
    ]
    words = [
        [
            {"text": "Meet", "start": 0.1, "end": 0.5},
            {"text": "the", "start": 0.5, "end": 0.8},
            {"text": "mug.", "start": 0.8, "end": 4.1},
        ],
        [
            {"text": "Yours", "start": 1.0, "end": 1.5},
            {"text": "for", "start": 1.5, "end": 2.0},
            {"text": "twenty", "start": 2.0, "end": 2.5},
            {"text": "dollars.", "start": 2.5, "end": 3.0},
        ],
    ]

    assert assembly.captions(cuts, words) == [
        assembly.Caption(text="Meet the mug.", start=0.1, end=4.1),
        # A caption never runs on from one scene into the next: 4 words are split 2 and 2.
        assembly.Caption(text="Yours for", start=4.3, end=5.3),
        assembly.Caption(text="twenty dollars.", start=5.3, end=6.3),
    ]


def text_drawn(ass: Path) -> list[str]:
    """Each piece of text the ASS file at `ass` has ffmpeg draw, with its times and style,
    as the format lists them."""
    return [
        line
        for line in ass.read_text(encoding="utf-8").splitlines()
        if line.startswith("Dialogue:")
    ]


def test_an_overlay_is_drawn_while_its_picture_plays_or_while_its_line_is_said_when_none_does(
    tmp_path: Path,
) -> None:
    parts = [
        # A B-roll picture plays whole, past its line: its overlay stays to its end.
        a_cut(1, picture=(0.0, 5.0, 0.0, 5.0), voice=(0.0, 3.0, 0.0, 3.0), overlay="$24.00"),
        # A talking scene said entirely over it shows none of its picture: its overlay is
        # drawn while its line is said instead, so the price is still seen.
        a_cut(2, picture=(1.0, 1.0, 5.0, 5.0), voice=(0.0, 1.0, 3.0, 4.0), overlay="Kiln & Co."),
        # A scene with no overlay draws nothing.
        a_cut(3, picture=(1.0, 3.0, 5.0, 7.0), voice=(0.0, 3.0, 4.0, 7.0)),
    ]
    into = tmp_path / "text.ass"

    assembly.write_text_to_draw([assembly.Caption(text="Look", start=0.0, end=3.0)], parts, into)

    assert text_drawn(into) == [
        "Dialogue: 0,0:00:00.00,0:00:03.00,Caption,,0,0,0,,Look",
        "Dialogue: 0,0:00:00.00,0:00:05.00,Overlay,,0,0,0,,$24.00",
        "Dialogue: 0,0:00:03.00,0:00:04.00,Overlay,,0,0,0,,Kiln & Co.",
    ]


@pytest.mark.parametrize(
    ("seconds", "written"), [(0.0, "0:00:00.00"), (59.996, "0:01:00.00"), (3661.5, "1:01:01.50")]
)
def test_a_time_is_written_as_the_subtitle_format_reads_it(
    tmp_path: Path, seconds: float, written: str
) -> None:
    # Counted in whole centiseconds, so 59.996 never rounds up to 60 seconds.
    into = tmp_path / "text.ass"

    assembly.write_text_to_draw([assembly.Caption(text="Look", start=0.0, end=seconds)], [], into)

    (caption,) = text_drawn(into)
    assert caption.split(",")[2] == written


def a_scene(
    words: list[dict[str, Any]],
    *,
    seconds: float,
    broll: bool = False,
    said_for: float | None = None,
    number: int = 1,
) -> tuple[int, int, float, list[dict[str, Any]], str, bool, float]:
    """One scene for `cuts`: its number, its clip's id, how long the clip's picture lasts,
    the words heard in it, its overlay, whether it shows the product rather than the person,
    and how long its line's audio lasts: as long as the clip, unless `said_for`."""
    return (number, number, seconds, words, "", broll, seconds if said_for is None else said_for)


def heard(*timed: tuple[str, float, float]) -> list[dict[str, Any]]:
    return [{"text": text, "start": start, "end": end} for text, start, end in timed]


def talking(
    number: int, seconds: float
) -> tuple[int, int, float, list[dict[str, Any]], str, bool, float]:
    """A talking scene whose words fill its clip of `seconds`, but for the margin kept either
    side of them: the whole clip is kept for its words."""
    return a_scene(
        heard(("Hi", 0.1, 1.0), ("there.", 1.0, seconds - 0.1)), seconds=seconds, number=number
    )


def broll(
    number: int, *, picture: float, said_for: float
) -> tuple[int, int, float, list[dict[str, Any]], str, bool, float]:
    """A scene showing the product whose clip's picture lasts `picture` seconds, longer than
    its line's audio of `said_for`, as a B-roll clip kept whole does."""
    return a_scene(
        heard(("Look", 0.0, said_for)),
        seconds=picture,
        broll=True,
        said_for=said_for,
        number=number,
    )


Placed = tuple[tuple[float, float, float, float], tuple[float, float, float, float]]


def placed(cuts: list[assembly.Cut]) -> list[Placed]:
    """Where each part of each clip plays: its picture's (from, to in the clip, start, end in
    the ad), then its voice's."""
    return [
        (
            (cut.clip_start, cut.clip_end, cut.start, cut.end),
            (cut.voice_clip_start, cut.voice_clip_end, cut.voice_start, cut.voice_end),
        )
        for cut in cuts
    ]


def texts(timed: list[dict[str, Any]]) -> list[str]:
    return [word["text"] for word in timed]


def test_the_script_is_timed_by_the_words_heard_where_they_are_heard_differently() -> None:
    line = (
        "This is Beardbrand Fox Hunt Men's Cologne, a crisp and clean, alcohol-free eau de parfum."
    )
    words = heard(
        ("This", 0.08, 0.2),
        ("is", 0.26, 0.42),
        ("Beard", 0.46, 0.7),
        ("Brand", 0.78, 1.04),
        ("Foxhunt", 1.12, 1.62),
        ("Men's", 1.7, 1.94),
        ("Cologne,", 2.0, 2.42),
        ("a", 2.88, 2.94),
        ("crisp", 3.0, 3.3),
        ("and", 3.34, 3.44),
        ("clean", 3.52, 3.86),
        ("alcohol-free", 4.38, 5.08),
        ("eau", 5.14, 5.26),
        ("de", 5.34, 5.48),
        ("parfum", 5.58, 6.06),
    )

    timed = assembly.timed_script(line, words)

    assert texts(timed) == line.split()
    # "Beardbrand Fox Hunt" share the time "Beard Brand Foxhunt" was heard in, from 0.46 to
    # 1.62 seconds, split by how long each word is written: 10, 3 and 4 letters.
    assert timed[2:5] == heard(
        ("Beardbrand", 0.46, 1.142), ("Fox", 1.142, 1.347), ("Hunt", 1.347, 1.62)
    )
    # The words heard as written keep their own times.
    assert timed[5] == {"text": "Men's", "start": 1.7, "end": 1.94}
    assert timed[-1] == {"text": "parfum.", "start": 5.58, "end": 6.06}
    cut = a_cut(1, picture=(0.0, 6.2, 0.0, 6.2))
    assert [caption.text for caption in assembly.captions([cut], [timed])][:2] == [
        "This is Beardbrand",
        "Fox Hunt Men's",
    ]


def test_a_price_is_captioned_as_the_script_writes_it() -> None:
    line = "The Gripmunk Slim Case for iPhone 17e is fourteen ninety-nine."
    words = heard(
        ("The", 0.08, 0.12),
        ("Gripmonk", 0.2, 0.56),
        ("Slim", 0.64, 0.84),
        ("Case", 0.94, 1.2),
        ("for", 1.26, 1.38),
        ("iPhone", 1.46, 1.74),
        ("17E", 1.84, 2.4),
        ("is", 3.0, 3.14),
        ("$14.99", 3.14, 4.28),
    )

    timed = assembly.timed_script(line, words)

    assert texts(timed) == line.split()
    cut = a_cut(1, picture=(0.0, 4.4, 0.0, 4.4))
    last = assembly.captions([cut], [timed])[-1]
    assert (last.text, last.start, last.end) == ("fourteen ninety-nine.", 3.14, 4.28)


def test_a_word_the_transcript_missed_is_timed_between_its_neighbours() -> None:
    words = heard(("Meet", 0.0, 0.5), ("mug.", 1.0, 1.5))

    timed = assembly.timed_script("Meet the mug.", words)

    assert timed == heard(("Meet", 0.0, 0.5), ("the", 0.5, 1.0), ("mug.", 1.0, 1.5))


def test_a_line_heard_as_written_keeps_the_times_it_was_heard_at() -> None:
    words = heard(("Yours", 1.0, 1.5), ("for", 1.5, 2.0), ("$24.00.", 2.0, 2.9))

    assert assembly.timed_script("Yours for $24.00.", words) == words


@pytest.mark.parametrize(
    ("line", "words", "timed"),
    [
        # Heard back to back, with no gap between them: "the" shares the word before it, by
        # length.
        (
            "Meet the mug.",
            heard(("Meet", 0.0, 0.5), ("mug.", 0.5, 1.0)),
            heard(("Meet", 0.0, 0.286), ("the", 0.286, 0.5), ("mug.", 0.5, 1.0)),
        ),
        # The line's first word, with nothing before it: it shares the word after it.
        (
            "Hi there.",
            heard(("there.", 1.0, 1.5)),
            heard(("Hi", 1.0, 1.143), ("there.", 1.143, 1.5)),
        ),
    ],
)
def test_a_word_the_transcript_missed_with_no_gap_for_it_shares_a_neighbours_time(
    line: str, words: list[dict[str, Any]], timed: list[dict[str, Any]]
) -> None:
    assert assembly.timed_script(line, words) == timed


def stream_seconds(video: Path, stream: str) -> float:
    """How long a video's own `stream` ("a" or "v") lasts, as ffprobe reads it: the file's
    length is the longer of the two, so it hides a sound track that stops early."""
    probed = subprocess.run(
        [settings.FFPROBE, "-v", "error", "-select_streams", stream, "-show_entries"]
        + ["stream=duration", "-of", "json", str(video)],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    (found,) = json.loads(probed.stdout)["streams"]
    return float(found["duration"])


def test_the_last_line_is_heard_to_the_end_of_the_picture(tmp_path: Path) -> None:
    # Graded test ads (08 Oct): in all 5, the sound track stopped about 1.2 s before the
    # picture, cutting the last line off mid-word. ffmpeg's amix drops the voice it still holds
    # once the voice, its first input, ends while the longer music lags behind it.
    parts = [(clip(tmp_path, "scene-1", seconds=5), one_scene(5.0))]
    ad = tmp_path / "ad.mp4"

    assembly.join(parts, ad, music=music(tmp_path, seconds=20), drawn=[])

    assert stream_seconds(ad, "a") == pytest.approx(stream_seconds(ad, "v"), abs=0.05)
    heard = ad.read_bytes()
    assert loudness(heard, "voice", between=(4.86, 4.98)) == pytest.approx(
        loudness(heard, "voice", between=(0, 1)), abs=1
    )


def frame_at(video: Path, seconds: float) -> PIL.Image.Image:
    """The picture a video shows `seconds` in."""
    shown = subprocess.run(
        [settings.FFMPEG, "-v", "error", "-ss", str(seconds), "-i", str(video)]
        + ["-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
        capture_output=True,
        timeout=60,
        check=True,
    ).stdout
    return PIL.Image.open(io.BytesIO(shown)).convert("RGB")


def rgb(picture: PIL.Image.Image, x: int, y: int) -> tuple[int, int, int]:
    pixel = picture.getpixel((x, y))
    assert isinstance(pixel, tuple)
    red, green, blue = pixel
    return red, green, blue


def near(colour: tuple[int, int, int], wanted: tuple[int, int, int]) -> bool:
    return sum(abs(a - b) for a, b in zip(colour, wanted, strict=True)) < 40


def a_card(*, start: float, sale: bool = False, accent: str = NEAR_BLACK) -> assembly.EndCard:
    contents: dict[PartKind, dict[str, Any]] = {
        PartKind.PHOTO: {"file": "photo"},
        PartKind.HEADLINE: {"text": "Stoneware Mug"},
        PartKind.PRICE: {
            "text": "$24.00",
            **({"old_price": "$30.00", "percent": 20} if sale else {}),
        },
        PartKind.SMALL_LINE: {"text": "Hand-thrown, holds 350 ml, dishwasher safe."},
        PartKind.SHOP_LINE: {"text": "kilnandco.com"},
    }
    if sale:
        contents[PartKind.SALE_END] = {"ends": date(2026, 12, 1)}
    return assembly.EndCard(
        CardParts.of(contents, accent=accent), start=start, end=start + END_CARD_SECONDS
    )


def card_picture(folder: Path, card: assembly.EndCard, photo: bytes | None) -> Path:
    """The card's picture written beside the ad, with `photo` as its photo, or none."""
    parts = card.card if photo is not None else card.card.without_file("photo")
    written = folder / "card.png"
    written.write_bytes(assembly.end_card_picture(parts, {"photo": photo or b""}))
    return written


def style_margin(style: str) -> int:
    """The vertical margin of `style` in the ad's text styles."""
    (row,) = [
        row for row in assembly.TEXT_STYLES.splitlines() if row.startswith(f"Style: {style},")
    ]
    return int(row.split(",")[-2])


def test_captions_sit_above_the_bottom_380_px_and_overlays_below_the_top_220_px() -> None:
    # Spec #401: TikTok and Reels cover those parts of the 1920 px frame. A caption's margin
    # is from the bottom of the frame and an overlay's from its top.
    assert assembly.FRAME_HEIGHT == 1920
    assert (assembly.SAFE_TOP, assembly.SAFE_BOTTOM) == (220, 1920 - 380)
    assert style_margin("Caption") >= 380
    assert style_margin("Overlay") >= 220


@pytest.mark.parametrize(
    ("link", "website"),
    [
        ("https://www.kilnandco.com/products/stoneware-mug?variant=1", "kilnandco.com"),
        ("http://Shop.Example.co.uk:8080/p/1", "shop.example.co.uk"),
    ],
)
def test_the_website_is_the_product_links_host_without_www(link: str, website: str) -> None:
    assert assembly.website_of(link) == website


@pytest.mark.parametrize("with_photo", [True, False])
def test_the_ad_ends_on_the_end_card_inside_the_safe_area(tmp_path: Path, with_photo: bool) -> None:
    cut = one_scene(3.0)
    card = a_card(start=3.0)
    if not with_photo:
        card = replace(card, card=card.card.without_file("photo"))
    sage = (143, 170, 140)
    photo = picture(400, 300, sage)  # wider than tall
    ad = tmp_path / "ad.mp4"

    assembly.join(
        [(clip(tmp_path, "scene-1", seconds=3), cut)],
        ad,
        music=music(tmp_path, seconds=3 + END_CARD_SECONDS),
        drawn=[assembly.Caption("Meet the mug", 0.0, 3.0)],
        end_card=card,
        card_picture=card_picture(tmp_path, card, photo if with_photo else None),
    )

    assert stream_seconds(ad, "v") == pytest.approx(3 + END_CARD_SECONDS, abs=0.05)
    assert END_CARD_SECONDS == 3.4
    shown = frame_at(ad, 3 + END_CARD_SECONDS / 2)
    width, height = shown.size
    white = (255, 255, 255)
    # Nothing at all is drawn where TikTok and Reels cover the frame: the card is plain there.
    for y in [*range(0, assembly.SAFE_TOP, 4), *range(assembly.SAFE_BOTTOM, height, 4)]:
        assert all(near(rgb(shown, x, y), white) for x in range(0, width, 8)), y
    # Its words are drawn, dark, in their rows.
    layout = assembly.end_card_layout(card.card)
    rows = layout.words
    assert any(
        sum(rgb(shown, x, y)) < 200
        for x in range(0, width, 2)
        for y in range(round(rows[0].top), round(rows[-1].bottom))
    )
    # The photo, as wide as the card's room, in the box above the words; or no photo at all.
    if with_photo:
        (box,) = layout.pictures
        assert near(rgb(shown, width // 2, box.top + box.height // 2), sage)
        assert near(rgb(shown, 70, box.top + box.height // 2), sage)
    else:
        assert not layout.pictures
        assert near(rgb(shown, width // 2, assembly.CARD_TOP + 20), white)
    # Only the music plays under the card: the voice ended with its scene.
    heard = ad.read_bytes()
    assert loudness(heard, "music", between=(3.3, 5.7)) > -40
    assert (
        loudness(heard, "voice", between=(3.3, 5.7)) < loudness(heard, "voice", between=(1, 2)) - 25
    )


def test_a_sale_card_is_drawn_in_inter_in_the_accent_with_a_badge_and_a_crossed_out_price(
    tmp_path: Path,
) -> None:
    jade = "#1f4a39"
    card = a_card(start=3.0, sale=True, accent=jade)
    ad = tmp_path / "ad.mp4"

    assembly.join(
        [(clip(tmp_path, "scene-1", seconds=3), one_scene(3.0))],
        ad,
        music=music(tmp_path, seconds=6),
        drawn=[],
        end_card=card,
        card_picture=card_picture(tmp_path, card, picture(400, 300, (143, 170, 140))),
    )

    shown = frame_at(ad, 5.0)
    words = {row.text: row for row in assembly.end_card_layout(card.card).words}

    def colours_in(row: assembly.Words, *, inset: float = 0) -> list[tuple[int, int, int]]:
        return [
            rgb(shown, x, y)
            for x in range(round(row.left + inset), round(row.right - inset), 2)
            for y in range(round(row.top), round(row.bottom), 2)
        ]

    # The price's letters are the accent colour.
    assert any(near(colour, rgb_of(jade)) for colour in colours_in(words["$24.00"]))
    # The badge is filled with its lighter shade, white letters on it.
    badge = colours_in(words["20% off"])
    assert sum(near(colour, rgb_of(badge_colour(jade))) for colour in badge) > len(badge) / 3
    assert any(near(colour, (255, 255, 255)) for colour in badge)
    # The old price has a line through it: one row of pixels across its middle is grey all
    # along, where a row through letters alone has gaps between them.
    old = words["$30.00"]
    grey = rgb_of("#8b918d")
    struck_rows = [
        y
        for y in range(round(old.top), round(old.bottom))
        if all(
            sum(rgb(shown, x, y)) < sum(card_colour_rgb(jade)) - 60
            for x in range(round(old.left) + 4, round(old.right) - 4)
        )
    ]
    assert struck_rows, "no line through the old price"
    assert any(near(rgb(shown, round(old.middle_x), y), grey) for y in struck_rows)
    # Drawn in Inter, not a fallback font: the headline is as wide as Inter draws it.
    headline = words["Stoneware Mug"]
    inked = [
        x
        for x in range(0, shown.width)
        for y in range(round(headline.top), round(headline.bottom), 3)
        if near(rgb(shown, x, y), rgb_of(jade))
    ]
    assert max(inked) - min(inked) == pytest.approx(headline.width, rel=0.04)


def card_colour_rgb(accent: str) -> tuple[int, int, int]:
    return rgb_of(card_colour(accent))


@pytest.mark.parametrize("format", ["GIF", "PNG"])
def test_a_gif_or_see_through_photo_is_drawn_flat_on_white(format: str, tmp_path: Path) -> None:
    # ffmpeg can't loop a GIF, and a see-through part would be drawn black on the card.
    photo = PIL.Image.new("RGBA", (400, 300), (0, 0, 0, 0))
    photo.paste((143, 170, 140, 255), (100, 0, 300, 300))
    written = io.BytesIO()
    photo.save(written, format=format)
    card = a_card(start=3.0)
    ad = tmp_path / "ad.mp4"

    assembly.join(
        [(clip(tmp_path, "scene-1", seconds=3), one_scene(3.0))],
        ad,
        music=music(tmp_path, seconds=6),
        drawn=[],
        end_card=card,
        card_picture=card_picture(tmp_path, card, written.getvalue()),
    )

    shown = frame_at(ad, 5.0)
    (box,) = assembly.end_card_layout(card.card).pictures
    assert near(rgb(shown, shown.width // 2, box.top + box.height // 2), (143, 170, 140))
    # The see-through sides are white.
    assert near(rgb(shown, 80, box.top + box.height // 2), (255, 255, 255))


def test_a_file_that_isnt_a_picture_cant_go_on_the_end_card() -> None:
    with pytest.raises(ValueError, match="can't be read as a picture"):
        assembly.flat_photo(b"not a picture")
    with pytest.raises(ValueError, match="can't be read as a picture"):
        assembly.end_card_picture(a_card(start=0.0).card, {"photo": b"not a picture"})


def caption(start: float, end: float) -> assembly.Caption:
    return assembly.Caption("words", start, end)


def test_the_voice_is_heard_where_its_words_are_timed_and_short_pauses_join_its_parts() -> None:
    cuts = [
        a_cut(1, picture=(0, 5, 0, 5)),
        a_cut(2, picture=(0, 4, 5, 9)),
        a_cut(3, picture=(0, 3, 9, 12)),
        a_cut(4, picture=(0, 2, 12, 14)),
    ]
    drawn = [
        caption(0.1, 1.5),
        # A breath between two groups of words: too short for the music to rise.
        caption(1.5 + assembly.MUSIC_RISES_AFTER_SECONDS - 0.1, 4.2),
        # A real pause between scenes.
        caption(5.8, 8.4),
    ]

    # Scene 3 has sound but no timed words, so all of it may be voice; scene 4 is silent.
    speech = assembly.speech_times(cuts, drawn, sounded=[True, True, True, False])

    assert speech == [(0.1, 4.2), (5.8, 8.4), (9, 12)]


def test_the_music_rises_where_no_one_talks_and_dips_under_the_voice(tmp_path: Path) -> None:
    parts = [
        (clip(tmp_path, "scene-1", seconds=4), a_cut(1, picture=(0, 4, 0, 4))),
        (clip(tmp_path, "scene-2", seconds=4), a_cut(2, picture=(0, 4, 4, 8))),
    ]
    card = a_card(start=8.0)
    ad = tmp_path / "ad.mp4"
    tune = music(tmp_path, seconds=8 + END_CARD_SECONDS)

    assembly.join(
        parts,
        ad,
        music=tune,
        drawn=[
            caption(0.0, 1.5),
            # A breath shorter than the music waits for.
            caption(1.8, 3.0),
            # A pause of 2 s between the lines, across the cut between the scenes.
            caption(5.0, 7.9),
        ],
        end_card=card,
        card_picture=card_picture(tmp_path, card, None),
    )

    heard = ad.read_bytes()
    under = loudness(heard, "music", between=(0.5, 1.4))
    # Through the breath it stays down.
    assert loudness(heard, "music", between=(1.55, 1.75)) == pytest.approx(under, abs=1.5)
    # The normalized mix preserves the 13 dB rise from 0.2 under speech to 0.9 alone.
    rise = loudness(heard, "music", between=(3.8, 4.4))
    assert rise == pytest.approx(under + 13, abs=1)
    assert loudness(heard, "music", between=(8.8, 8 + END_CARD_SECONDS - 0.2)) == pytest.approx(
        rise, abs=1
    )
    # It swells and dips smoothly, never at once: partway between the two halfway through.
    swelling = loudness(heard, "music", between=(3.1, 3.3))
    assert under + 4 < swelling < rise - 3
    dipping = loudness(heard, "music", between=(4.88, 4.96))
    assert under + 3 < dipping < rise - 3
    # Both scenes' voices are equally loud, and the ad lasts as long as its picture.
    assert loudness(heard, "voice", between=(5.5, 7.5)) == pytest.approx(
        loudness(heard, "voice", between=(1, 2.5)), abs=0.5
    )
    assert stream_seconds(ad, "a") == pytest.approx(8 + END_CARD_SECONDS, abs=0.05)
    assert stream_seconds(ad, "v") == pytest.approx(8 + END_CARD_SECONDS, abs=0.05)


def test_an_ad_no_one_talks_in_plays_its_music_evenly_throughout(tmp_path: Path) -> None:
    silent = generate(tmp_path / "scene-1.mp4", "color=c=red:s=72x128:r=25", seconds=3)
    ad = tmp_path / "ad.mp4"
    # In stereo, as the ad's silence is: mono music would be spread over its two channels.
    tune = generate(
        tmp_path / "music.wav",
        f"sine=frequency={MUSIC_HERTZ}:sample_rate=8000,aformat=channel_layouts=stereo",
        seconds=3,
    )

    assembly.join([(silent, one_scene(3.0))], ad, music=tune, drawn=[])

    early = loudness(ad.read_bytes(), "music", between=(0.2, 1.2))
    late = loudness(ad.read_bytes(), "music", between=(1.8, 2.8))
    assert early > -30
    assert early == pytest.approx(late, abs=1)


def test_words_the_voice_says_beyond_its_script_keep_the_music_down() -> None:
    # The voice adds "Seriously, grab it" after a pause: the script, and so its captions,
    # lack the words, but the clip's sound is kept to the last of them.
    cut = a_cut(1, picture=(0.5, 4.0, 0.0, 3.5))
    heard = [
        {"text": "Get", "start": 0.6, "end": 1.0},
        {"text": "it", "start": 1.0, "end": 1.8},
        {"text": "Seriously,", "start": 2.6, "end": 3.0},
        {"text": "grab", "start": 3.0, "end": 3.2},
        {"text": "it", "start": 3.2, "end": 3.4},
    ]

    speech = assembly.speech_times([cut], [caption(0.1, 1.3)], sounded=[True], heard=[heard])

    # Timed from the clip's start, 0.5 s of which was cut away.
    assert speech == [(0.1, 1.3), (2.1, 2.9)]


def test_the_mix_never_clips_when_the_music_swells_as_a_loud_voice_ends(tmp_path: Path) -> None:
    loud_voice = generate(
        tmp_path / "scene-1.mp4",
        "color=c=red:s=72x128:r=25",
        # Near full scale: ffmpeg's sine source plays at an eighth of it.
        f"aevalsrc=0.99*sin(2*PI*{VOICE_HERTZ}*t):s=8000",
        seconds=3,
    )
    loud_music = generate(
        tmp_path / "music.wav", f"aevalsrc=sin(2*PI*{MUSIC_HERTZ}*t):s=8000", seconds=3
    )
    ad = tmp_path / "ad.mp4"

    assembly.join([(loud_voice, one_scene(3.0))], ad, music=loud_music, drawn=[caption(0.0, 1.5)])

    # Decoded as the player hears it, the loudest sample stays under full scale.
    peak = subprocess.run(
        [settings.FFMPEG, "-i", str(ad), "-af", "astats=measure_overall=Peak_level"]
        + ["-f", "null", "-"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stderr
    levels = [float(row.rsplit(" ", 1)[-1]) for row in peak.splitlines() if "Peak level dB" in row]
    assert levels and max(levels) < 0


def test_a_repeated_track_fades_to_the_ad_end_instead_of_restarting_under_it(
    tmp_path: Path,
) -> None:
    silent = generate(tmp_path / "scene.mp4", "color=c=red:s=72x128:r=25", seconds=7.5)
    words = words_with_card(tmp_path, before_card=7.5, seconds=10)
    ad = tmp_path / "ad.mp4"

    repeated_from = assembly.join(
        [(silent, replace(one_scene(7.5), sounded=False))],
        ad,
        music=music(tmp_path, seconds=4),
        drawn=[],
        words_layer=words,
    )

    assert repeated_from == pytest.approx(4, abs=0.01)
    heard = ad.read_bytes()
    playing = loudness(heard, "music", between=(6.5, 7.4))
    opening_card = loudness(heard, "music", between=(7.5, 7.9))
    middle_card = loudness(heard, "music", between=(8.5, 9.0))
    assert playing - 2 < opening_card <= playing
    assert middle_card < opening_card - 3
    assert loudness(heard, "music", between=(9.9, 10)) < playing - 18
