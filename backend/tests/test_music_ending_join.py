"""The ad keeps the song's opening and fades under the end card, through the chat."""

import subprocess
from pathlib import Path

import numpy as np
import pytest
from django.conf import settings
from rest_framework.test import APIClient

from adforge import file_store
from gateway.fake import FakeModel
from jobs.models import Job, ProducedItem
from jobs.work import music_ending_line

from .conftest import REVIEW_FIRST_AD, ScriptedProducer, loudness, recorded, results_of
from .test_assembly import clip
from .test_mixed_assembly import _finished_clip, _two_product_views
from .test_write_plan import plan, write_through_chat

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


def _card_start(ad: ProducedItem) -> float:
    assert ad.end_card is not None
    return float(ad.end_card["start"])


def test_a_music_only_ad_keeps_one_stretch_of_music_and_fades_under_its_card(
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
    fake_model.music_final_hit = HIT_AT
    producer.told("Make the music", ("create_music", {}), "The music is ready.")
    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad.")

    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    card = _card_start(ad)
    end = ad.seconds
    assert end is not None
    rendered = file_store.read(ad.file)
    knocks = _heard(rendered, tmp_path, "highpass=f=3000:p=2,highpass=f=3000:p=2")
    assert ad.music_beat_cuts == [1, 2, 3]
    for cut in ad.cuts[:-1]:
        assert (
            knocks[round((cut["end"] - 0.04) * RATE) : round((cut["end"] + 0.04) * RATE)].max()
            > 0.01
        )

    tone = f"bandpass=f={FakeModel.FINAL_HIT_HERTZ}:width_type=h:width=80"
    assert _heard(rendered, tmp_path, ",".join([tone] * 3)).max() < 0.01
    playing = loudness(rendered, "music", between=(2.0, 2.5))
    assert loudness(rendered, "music", between=(card - 0.5, card)) == pytest.approx(playing, abs=1)
    opening_card = loudness(rendered, "music", between=(card + 0.25, card + 0.5))
    middle_card = loudness(rendered, "music", between=(card + 1.0, card + 1.25))
    closing_card = loudness(rendered, "music", between=(end - 0.1, end))
    assert playing - 3 < opening_card < playing - 0.5
    assert opening_card > middle_card > closing_card
    assert closing_card < playing - 18

    assert ad.music_ending is None
    assert not recorded(api, producer.session_id, kind="music_ending_not_found")
    answer = results_of("assemble_ad")[-1]
    assert "The music ends on its song's own last chord" not in answer
    assert "The music fades out at the end instead" not in answer


def test_the_music_ending_line_preserves_a_saved_splice() -> None:
    old_join = {"hit": 10.0, "seam": 7.5, "ending_from": 34.0, "on_beat": True}
    assert music_ending_line(old_join) == (
        "The music ends on its song's own last chord at 10 seconds, "
        "joined to the song's ending on a beat at 7.5 seconds."
    )
