"""The ad's music ends on its song's own final hit under the end card, through the chat
(#1180)."""

import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from django.conf import settings
from rest_framework.test import APIClient

from adforge import file_store
from gateway.fake import FakeModel
from jobs.models import Job, ProducedItem
from jobs.notices import MUSIC_ENDING_NOT_FOUND
from jobs.work import music_prompt

from .conftest import REVIEW_FIRST_AD, ScriptedProducer, handoffs, loudness, recorded, results_of
from .test_assembly import clip
from .test_mixed_assembly import _finished_clip, _two_product_views
from .test_write_plan import MIXED_SCENES, plan, write_through_chat

pytestmark = pytest.mark.django_db(transaction=True)

HIT_AT = 36.0
BEAT = 0.5
RATE = 16000


def _three_shots() -> list[dict[str, object]]:
    close, detail = _two_product_views(3.5, 4.5)
    wide = {
        **close,
        "shows": "The whole mug on a wooden shelf by the window.",
        "distance": "wide",
        "seconds": 3.0,
    }
    return [close, detail, wide]


def _whole_song(fake_model: FakeModel, *, fades_out: bool = False) -> None:
    fake_model.music_beat_every = BEAT
    fake_model.MUSIC_FIRST_BEAT = BEAT
    if fades_out:
        fake_model.music_fades_out = True
    else:
        fake_model.music_final_hit = HIT_AT


def _heard(rendered: bytes, tmp_path: Path, band: str) -> np.ndarray:
    """The rendered ad's sound in one band, as absolute samples at RATE."""
    finished = tmp_path / "finished.mp4"
    finished.write_bytes(rendered)
    out = tmp_path / "band.f32"
    subprocess.run(
        [
            settings.FFMPEG,
            "-v",
            "error",
            "-y",
            "-i",
            str(finished),
            "-vn",
            "-af",
            band,
            "-ac",
            "1",
            "-ar",
            str(RATE),
            "-f",
            "f32le",
            str(out),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return np.abs(np.fromfile(out, dtype="<f4"))


def _hit_heard(rendered: bytes, tmp_path: Path) -> float:
    """When the fake song's final hit, in its own tone, starts in the rendered ad."""
    tone = f"bandpass=f={FakeModel.FINAL_HIT_HERTZ}:width_type=h:width=80"
    samples = _heard(rendered, tmp_path, ",".join([tone] * 3))
    window = round(0.005 * RATE)
    envelope = np.convolve(samples, np.ones(window) / window, mode="same")
    return float(np.flatnonzero(envelope > envelope.max() / 2)[0]) / RATE


def _knocks(rendered: bytes, tmp_path: Path) -> np.ndarray:
    # The fake's knocks sit near 4 kHz, above its hum and its final hit.
    return _heard(rendered, tmp_path, "highpass=f=3000:p=2,highpass=f=3000:p=2")


def _ending(item: ProducedItem) -> dict[str, Any]:
    assert isinstance(item.music_ending, dict)
    return item.music_ending


def _card_start(ad: ProducedItem) -> float:
    assert ad.end_card is not None
    return float(ad.end_card["start"])


def _make_and_join(producer: ScriptedProducer) -> ProducedItem:
    producer.told("Make the music", ("create_music", {}), "The music is ready.")
    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad.")
    return Job.objects.get().produced.get(kind=ProducedItem.Kind.FINISHED_AD)


@pytest.mark.real_ffmpeg
def test_a_music_only_ad_ends_on_its_songs_own_final_hit_under_the_end_card(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=_three_shots(), person=None, voice=None)
    )
    job = Job.objects.get()
    job.scenes.update(fact_checked=True)
    for scene in job.scenes.order_by("number"):
        _finished_clip(scene, clip(tmp_path, f"made-{scene.number}", seconds=5), 5, last_word=0.9)
    _whole_song(fake_model)

    ad = _make_and_join(producer)

    song = job.produced.get(kind=ProducedItem.Kind.MUSIC)
    assert song.seconds == pytest.approx(HIT_AT + FakeModel.SONG_RING_SECONDS + 1, abs=0.05)
    assert _ending(song)["hit"] == pytest.approx(HIT_AT, abs=0.04)
    card = _card_start(ad)
    rendered = file_store.read(ad.file)
    assert _hit_heard(rendered, tmp_path) == pytest.approx(card, abs=0.04)
    knocks = _knocks(rendered, tmp_path)
    seam = _ending(ad)["seam"]
    assert _ending(ad)["on_beat"]
    for cut in ad.cuts[:-1]:
        if cut["end"] < seam:
            start = round((cut["end"] - 0.04) * RATE)
            assert knocks[start : round((cut["end"] + 0.04) * RATE)].max() > 0.01
    loudest = knocks[: round(card * RATE)].max()
    assert knocks[round((card + 0.1) * RATE) :].max() < loudest / 10
    answer = results_of("assemble_ad")[-1]
    assert "The music ends on its song's own last chord" in answer


@pytest.mark.real_ffmpeg
def test_the_seam_into_the_ending_is_never_inside_a_spoken_word(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    spoken = MIXED_SCENES[0]
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=[spoken, *_two_product_views(3.3, 3.8)])
    )
    job = Job.objects.get()
    job.scenes.update(fact_checked=True)
    for scene in job.scenes.order_by("number"):
        _finished_clip(scene, clip(tmp_path, f"made-{scene.number}", seconds=5), 5, last_word=1.8)
    _whole_song(fake_model)

    ad = _make_and_join(producer)

    seam = _ending(ad)["seam"]
    assert ad.captions
    for caption in ad.captions:
        assert not caption["start"] - 0.05 < seam < caption["end"] + 0.05
    assert _hit_heard(file_store.read(ad.file), tmp_path) == pytest.approx(
        _card_start(ad), abs=0.04
    )


@pytest.mark.real_ffmpeg
def test_a_song_that_fades_out_with_no_final_hit_ends_with_the_usual_fade(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=_three_shots(), person=None, voice=None)
    )
    job = Job.objects.get()
    job.scenes.update(fact_checked=True)
    for scene in job.scenes.order_by("number"):
        _finished_clip(scene, clip(tmp_path, f"made-{scene.number}", seconds=5), 5, last_word=0.9)
    _whole_song(fake_model, fades_out=True)

    ad = _make_and_join(producer)

    assert "faded" in _ending(ad)
    rendered = file_store.read(ad.file)
    assert ad.seconds is not None
    end = ad.seconds
    playing = loudness(rendered, "music", between=(end - 3, end - 2.5))
    assert loudness(rendered, "music", between=(end - 0.15, end)) < playing - 10
    assert recorded(api, producer.session_id, kind=MUSIC_ENDING_NOT_FOUND.name)
    assert "fades out at the end" in results_of("assemble_ad")[-1]


@pytest.mark.real_ffmpeg
def test_music_saved_before_whole_songs_were_kept_ends_as_before_and_is_not_paid_again(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=_three_shots(), person=None, voice=None)
    )
    job = Job.objects.get()
    job.scenes.update(fact_checked=True)
    for scene in job.scenes.order_by("number"):
        _finished_clip(scene, clip(tmp_path, f"made-{scene.number}", seconds=5), 5, last_word=0.9)
    fake_model.music_beat_every = BEAT
    fake_model.MUSIC_FIRST_BEAT = BEAT
    # Only the song's opening was kept: it stops while it is still playing.
    opening = fake_model.compose(model="fake", prompt="Evening jazz trio", seconds=18)
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        version=1,
        file=file_store.save("opening-only.wav", opening),
        seconds=18,
        text=music_prompt(job.music_mood),
    )

    ad = _make_and_join(producer)

    assert ad.music_ending == {
        "faded": "the track stops while it is still playing, with no ring-out"
    }
    assert recorded(api, producer.session_id, kind=MUSIC_ENDING_NOT_FOUND.name)
    assert not handoffs("make_music")


@pytest.mark.real_ffmpeg
def test_a_short_ring_out_moves_the_final_hit_to_a_later_beat_and_ends_in_silence(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=_three_shots(), person=None, voice=None)
    )
    job = Job.objects.get()
    job.scenes.update(fact_checked=True)
    for scene in job.scenes.order_by("number"):
        _finished_clip(scene, clip(tmp_path, f"made-{scene.number}", seconds=5), 5, last_word=0.9)
    _whole_song(fake_model)
    monkeypatch.setattr(FakeModel, "SONG_RING_SECONDS", 1.5)

    ad = _make_and_join(producer)

    card = _card_start(ad)
    hit = _ending(ad)["hit"]
    assert ad.seconds is not None
    # The ring-out is too short to fill the card: the hit waits for a later beat, so no
    # more than half a second of silence ends the ad.
    assert card < hit <= ad.seconds - 0.5
    assert (hit - card) % BEAT == pytest.approx(0, abs=0.04) or (hit - card) % BEAT == (
        pytest.approx(BEAT, abs=0.04)
    )
    rendered = file_store.read(ad.file)
    assert _hit_heard(rendered, tmp_path) == pytest.approx(hit, abs=0.04)
    sound = _heard(rendered, tmp_path, "anull")
    usual = float(np.sqrt(np.mean(sound[round(2 * RATE) : round(4 * RATE)] ** 2)))
    ending = float(np.sqrt(np.mean(sound[-round(0.25 * RATE) :] ** 2)))
    assert ending < usual / 4  # At least 12 dB under the music's usual level.
