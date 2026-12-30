"""The Producer assembles music-only and mixed plans through the chat."""

import io
import subprocess
import wave
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from django.conf import settings
from django.utils import timezone
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents.beat_note import BEATS_NOTE
from agents.models import ToolCall
from gateway.fake import FakeModel
from gateway.fal_adapter import FalProvider
from gateway.models import ModelCall
from jobs.assembly import seconds_of
from jobs.clothes_ad import CLOTHES_AD, LONGER_SHOTS
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.notices import BEATS_NOT_FOUND, warnings_for_ad
from jobs.work import music_prompt

from .conftest import (
    REVIEW_FIRST_AD,
    ScriptedProducer,
    given_to_the_producer,
    handoffs,
    loudness,
    recorded,
    results_of,
    video,
)
from .test_assembly import clip, generate, music
from .test_write_plan import MIXED_SCENES, free_scene_from, plan, write_through_chat

BEATS_OPENING = BEATS_NOTE.split("{beats}")[0]

pytestmark = pytest.mark.django_db(transaction=True)


def _finished_clip(
    scene: Scene, source: Path, seconds: float, *, last_word: float, version: int = 1
) -> None:
    from .test_edit_plan_form import filming_receipt

    # Filming lies before the assembly seam. Give the chat the clips that step would keep,
    # including a soundtrack and overheard words even in a shot planned for music only.
    job = scene.job
    session = job.session
    assert session is not None
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="start_scene_agent",
        call_id=f"film-{job.pk}-{scene.number}-{version}",
        arguments={},
        finished_at=timezone.now(),
    )
    made = scene.produced.create(
        job=job,
        step=scene.steps.create(
            tool_call=call,
            kind=SceneStep.Kind.CLIP,
            status=SceneStep.Status.FINISHED,
            **SceneStep.snapshot(scene),
        ),
        kind=ProducedItem.Kind.CLIP,
        version=version,
        file=file_store.save(source.name, source.read_bytes()),
        seconds=seconds,
        sent=filming_receipt(scene) if scene.people is not None else None,
    )
    words = (scene.line or "Accidental speech").split()
    word_time = (last_word - 0.6) / len(words)
    scene.produced.create(
        job=job,
        step=scene.steps.create(
            tool_call=call,
            kind=SceneStep.Kind.TRANSCRIPT,
            status=SceneStep.Status.FINISHED,
            **SceneStep.snapshot(scene),
        ),
        kind=ProducedItem.Kind.TRANSCRIPT,
        version=version,
        made_from=made,
        text=" ".join(words),
        words=[
            {
                "text": word,
                "start": round(0.6 + at * word_time, 3),
                "end": round(0.6 + (at + 1) * word_time, 3),
            }
            for at, word in enumerate(words)
        ],
    )
    scene.status = Scene.Status.FINISHED
    scene.save(update_fields=["status"])


@pytest.mark.real_ffmpeg
def test_a_mixed_ad_keeps_only_the_shots_planned_to_speak_audible(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    written = plan()
    write_through_chat(producer, fake_model, product_page_url, written)
    job = Job.objects.get()
    for scene, last_word in zip(job.scenes.order_by("number"), (1.8, 2.0, 0.9), strict=True):
        source = clip(tmp_path, f"made-{scene.number}", seconds=4)
        _finished_clip(scene, source, 4, last_word=last_word)
    tune = music(tmp_path, seconds=18).read_bytes()
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        version=1,
        file=file_store.save("mixed-music.wav", tune),
        seconds=18,
    )

    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad.")

    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert [(cut["clip_start"], cut["clip_end"]) for cut in ad.cuts] == [
        (0.0, 2.3),
        (0, 2.5),
        (0, 4),
    ]
    assert [cut["sounded"] for cut in ad.cuts] == [True, True, False]
    talking = [caption for caption in ad.captions if caption["start"] < 2.3]
    voice_over = [caption for caption in ad.captions if caption["start"] >= 2.3]
    assert " ".join(caption["text"] for caption in talking) == written["scenes"][0]["line"]
    assert " ".join(caption["text"] for caption in voice_over) == written["scenes"][1]["line"]
    assert (talking[0]["start"], talking[-1]["end"]) == (0.6, 1.8)
    assert (voice_over[0]["start"], voice_over[-1]["end"]) == (2.9, 4.3)
    assert ad.seconds == 12.2
    sent = api.get(f"/api/sessions/{producer.session_id}/messages/").json()
    assert any(
        attachment["kind"] == "video" for message in sent for attachment in message["attachments"]
    )
    rendered = file_store.read(ad.file)
    assert video(rendered)[2] == pytest.approx(12.2, abs=0.09)
    alone = loudness(rendered, "music", between=(5.35, 6.35))
    for span in ((0.85, 1.35), (3.25, 3.75)):
        assert loudness(rendered, "voice", between=span) > -40
        assert loudness(rendered, "music", between=span) == pytest.approx(alone - 13, abs=1)
    assert loudness(rendered, "voice", between=(5.35, 6.35)) < -45
    # The music never moves a cut, so finding no beat in it is not a failure.
    assert not recorded(api, producer.session_id, kind=BEATS_NOT_FOUND.name)


@pytest.mark.real_ffmpeg
def test_music_starts_at_the_first_sound_under_one_spoken_line_and_whole_shots(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    spoken = MIXED_SCENES[0]
    shots = _two_product_views(3.3, 3.8)
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[spoken, *shots]))
    job = Job.objects.get()
    for scene, colour in zip(job.scenes.order_by("number"), ("red", "lime", "blue"), strict=True):
        source = clip(tmp_path, f"made-{scene.number}", seconds=5, colour=colour)
        _finished_clip(scene, source, 5, last_word=1.8)
    fake_model.music_beat_every = 0.75
    fake_model.MUSIC_FIRST_BEAT = 0.75
    track = fake_model.compose(model="fake", prompt="test track", seconds=16)
    padded = io.BytesIO()
    with wave.open(io.BytesIO(track), "rb") as sound, wave.open(padded, "wb") as out:
        out.setparams(sound.getparams())
        silence = b"\x00" * sound.getframerate() * sound.getnchannels() * sound.getsampwidth()
        out.writeframes(silence + sound.readframes(sound.getnframes()))
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        version=1,
        file=file_store.save("music-with-a-silent-start.wav", padded.getvalue()),
        seconds=17,
    )

    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad.")

    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    voice, first_shot, second_shot = ad.cuts
    assert (voice["clip_start"], voice["clip_end"], voice["end"]) == (0.0, 2.3, 2.3)
    # The music-only shots play their whole clips; the music never moves their cuts.
    assert [first_shot["end"], second_shot["end"]] == [7.3, 12.3]
    assert " ".join(caption["text"] for caption in ad.captions) == spoken["line"]
    rendered = file_store.read(ad.file)
    assert loudness(rendered, "voice", between=(0.9, 1.23)) > -40
    assert loudness(rendered, "music", between=(0, 0.25)) > -40
    finished_file = tmp_path / "finished.mp4"
    finished_file.write_bytes(rendered)
    pictures_file = tmp_path / "frames.rgb"
    knocks_file = tmp_path / "knocks.f32"
    # The fake's knocks sit near 4 kHz, above both its speech and music tones.
    sample_rate = 16000
    frame_rate = 25
    subprocess.run(
        [
            settings.FFMPEG,
            "-v",
            "error",
            "-i",
            str(finished_file),
            "-an",
            "-vf",
            f"fps={frame_rate},crop=4:4:in_w/4:in_h/4,scale=1:1",
            "-pix_fmt",
            "rgb24",
            "-threads",
            "1",
            "-f",
            "rawvideo",
            str(pictures_file),
            "-vn",
            "-af",
            "highpass=f=3000:p=2,highpass=f=3000:p=2",
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-f",
            "f32le",
            str(knocks_file),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    samples = np.abs(np.fromfile(knocks_file, dtype="<f4"))
    heard = []
    for expected in (5.25, 9.75):
        start = round((expected - 0.2) * sample_rate)
        end = round((expected + 0.2) * sample_rate)
        peak = start + int(np.argmax(samples[start:end]))
        assert samples[peak] > 0.01
        heard.append(peak / sample_rate)
    frames = np.fromfile(pictures_file, dtype="uint8").reshape(-1, 3)
    blue = (frames[:, 0] < 40) & (frames[:, 1] < 40) & (frames[:, 2] > 210)
    cuts = (np.flatnonzero(blue[1:] != blue[:-1]) + 1) / frame_rate
    # The track plays from its first sound: its knocks fall on its own 0.75 s grid.
    assert heard == pytest.approx([5.25, 9.75], abs=0.08)
    assert list(cuts) == pytest.approx([7.3, 12.3], abs=0.08)
    answer = results_of("assemble_ad")[-1]
    assert "whole words" in answer and "Scenes 2 and 3 play the whole kept stretch" in answer


def test_music_for_a_written_plan_uses_its_mood_and_covers_its_filmed_length(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan(music_mood="Evening jazz trio"))
    Job.objects.get().scenes.update(fact_checked=True)

    producer.told("Make the music", ("create_music", {}), "The music is ready.")

    (asked,) = handoffs("make_music")
    assert asked["prompt"] == "Evening jazz trio"
    # 6 + 5 s spoken, a 3.5 s silent shot filmed at 4 s, a 3.4 s end card, rounded up.
    assert asked["seconds"] == 19
    track = Job.objects.get().produced.get(kind=ProducedItem.Kind.MUSIC)
    assert file_store.read(track.file) == fake_model.music[0]
    assert track.seconds == 19


def _two_product_views(close_seconds: float, detail_seconds: float) -> list[dict[str, Any]]:
    close = {**free_scene_from(MIXED_SCENES[2]), "seconds": close_seconds}
    detail = {
        **close,
        "shows": "A close detail of a thumb moving over the glaze.",
        "distance": "detail",
        "seconds": detail_seconds,
    }
    return [close, detail]


def _music_only_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> Job:
    shots = _two_product_views(3.5, 4.5)
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=shots, person=None, voice=None)
    )
    job = Job.objects.get()
    job.scenes.update(fact_checked=True)
    fake_model.music_beat_every = 0.75
    fake_model.MUSIC_FIRST_BEAT = 0.75
    return job


def test_music_only_plan_requests_music_past_its_planned_seconds(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    _music_only_plan(producer, fake_model, product_page_url)

    producer.told("Make the music", ("create_music", {}), "The music is ready.")

    # Whole kept clips can play past the planned total of 8 seconds.
    (asked,) = handoffs("make_music")
    assert asked["seconds"] >= 12


@pytest.mark.real_ffmpeg
@pytest.mark.parametrize(("returned_seconds", "saved_seconds"), [(130, 130), (4, 4)])
def test_lyria_music_is_kept_whole_and_joins(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    httpserver: HTTPServer,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    returned_seconds: int,
    saved_seconds: int,
) -> None:
    job = _music_only_plan(producer, fake_model, product_page_url)
    for scene in job.scenes.all():
        source = clip(tmp_path, f"made-{scene.number}", seconds=5)
        _finished_clip(scene, source, 5, last_word=0.9)
    brief = "A lively hand-drum rhythm for the short cuts. The low strings enter at 3 seconds"
    original = generate(tmp_path / "answer.mp3", "sine=frequency=110", seconds=returned_seconds)
    settings.FAL_KEY = "fal-test-key"
    settings.FAL_BASE_URL = httpserver.url_for("")
    monkeypatch.setattr(fake_model, "compose", FalProvider().compose)
    httpserver.expect_oneshot_request(
        "/fal-ai/lyria3/pro", method="POST", json={"prompt": brief}
    ).respond_with_json({"audio": {"url": httpserver.url_for("/track.mp3")}, "lyrics": ""})
    httpserver.expect_oneshot_request("/track.mp3", method="GET").respond_with_data(
        original.read_bytes(), content_type="audio/mpeg"
    )

    producer.told("Make the music", ("create_music", {"mood": brief}), "The music is ready.")
    producer.told("Use that brief again", ("create_music", {"mood": brief}), "Still ready.")
    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad.")

    (paid,) = ModelCall.objects.filter(purpose="make_music")
    assert (paid.model, paid.cost_usd) == ("fal-ai/lyria3/pro", Decimal("0.08"))
    made = job.produced.get(kind=ProducedItem.Kind.MUSIC)
    assert made.file.endswith(".mp3")
    kept = tmp_path / "kept.mp3"
    file_store.copy_to(made.file, kept)
    assert made.seconds == seconds_of(kept) == pytest.approx(saved_seconds, abs=0.08)
    assert kept.read_bytes() == original.read_bytes()
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()
    httpserver.check_assertions()


@pytest.mark.real_ffmpeg
def test_a_short_saved_track_still_plays_to_the_end_of_a_music_only_ad(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    job = _music_only_plan(producer, fake_model, product_page_url)
    for scene, seconds in zip(job.scenes.order_by("number"), (4, 5), strict=True):
        source = clip(tmp_path, f"made-{scene.number}", seconds=seconds)
        _finished_clip(scene, source, seconds, last_word=0.9)
    # A clothes ad: its beats are told before it is joined, with no cut windows set (#2163).
    job.chosen_plan = {
        **(job.chosen_plan or {}),
        "idea": {"story_shape": CLOTHES_AD, LONGER_SHOTS: True},
    }
    job.save(update_fields=["chosen_plan"])
    # The saved track is kept for the ad's 13 seconds of music (two clips filmed at 4 and 5 s
    # and the end card), but its file plays only 11.
    track = fake_model.compose(model="fake", prompt="Evening jazz trio", seconds=11)
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        version=1,
        file=file_store.save("previous-music.wav", track),
        seconds=13,
        text=music_prompt(job.music_mood),
    )

    producer.told("Make the music", ("create_music", {}), "I have the track.")
    producer.told("Put it together", ("assemble_ad", {}), "Here's your ad.")

    given = given_to_the_producer(len(fake_model.turns_taken))
    [note] = [n for n, item in enumerate(given) if BEATS_OPENING in item.get("text", "")]
    [joined] = [
        n for n, item in enumerate(given) if item.get("result") == results_of("assemble_ad")[0]
    ]
    assert note < joined
    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert [cut["end"] for cut in ad.cuts] == [4, 9]
    assert ad.seconds == pytest.approx(12.4, abs=0.04)
    rendered = file_store.read(ad.file)
    playing = loudness(rendered, "music", between=(8.25, 8.75))
    assert loudness(rendered, "music", between=(10.25, 10.5)) < playing - 3
    assert loudness(rendered, "music", between=(12.3, 12.4)) < playing - 18
    job.refresh_from_db()
    assert any(warning["kind"] == "music_repeated_for_ad" for warning in warnings_for_ad(job))
    assert not handoffs("make_music")
