"""The clothes ad's short cuts: windows from 1 second, kept as the Producer chose them."""

from pathlib import Path
from typing import Any

import pytest

from adforge import file_store
from agents import cut_or_refilm, producer_cuts, try_on
from chat.models import Session
from gateway.fake import FakeModel
from jobs import assembly, key_moment
from jobs.models import Job, ProducedItem, Scene

from .conftest import READABLE, REVIEW_FIRST_AD, ScriptedProducer, picture_at, results_of
from .test_assembly import generate, music, video_frame_count
from .test_mixed_assembly import _finished_clip, _two_product_views
from .test_write_plan import free_plan_from, plan

CLOTHES_AD = {"idea": {"title": "Out the door", "story_shape": try_on.TRY_ON}}
# Start and length in the clip, one window a shot, some off the ad's 25 fps frame grid.
WINDOWS = [
    (0.4, 2.5),
    (1.0, 1.0),
    (0.35, 1.37),
    (0.5, 2.0),
    (2.0, 1.0),
    (0.72, 1.53),
    (0.0, 1.0),
    (0.79, 2.21),
]


def _fitted(
    start: float, length: float, *, clean: tuple[float, float] | None = None, **floor: bool
) -> tuple[float, float]:
    window, _ = producer_cuts._fitted_window(
        producer_cuts.WindowChoice(scene=1, start=start, length=length),
        7,
        3.0,
        clean,
        minimum=assembly.minimum_film_seconds(**{"opening": False, **floor}),
    )
    return window["start"], window["end"]


def test_the_clothes_ad_keeps_a_one_second_window_and_other_ads_widen_it() -> None:
    assert _fitted(1, 1, clothes_ad=True) == (1, 2)
    assert _fitted(1, 1, clothes_ad=True, opening=True) == (1, 2)
    assert _fitted(1, 0.4, clothes_ad=True) == (1, 2)
    # Three beats at 125 a minute: under the 1.5 seconds the Producer is told, kept on its beat.
    assert _fitted(1, 1.44, clothes_ad=True) == (1, 2.44)
    assert _fitted(1, 1, clothes_ad=True, clean=(1.2, 1.9)) == (1.2, 1.9)
    assert _fitted(1, 1) == (1, 3)
    assert _fitted(1, 1, opening=True) == (1, 2.5)


def test_a_trimmed_key_moment_is_said_only_when_too_little_of_it_plays() -> None:
    assert key_moment.trim_fact(3, (1, 2.5), (1, 2)) == ""
    fact = key_moment.trim_fact(3, (1, 2.5), (0.2, 1.4))
    assert "Scene 3" in fact and "1 to 2.5" in fact and "0.4 seconds" in fact and "kept" in fact
    assert "plays 0 seconds" in key_moment.trim_fact(3, (2, 3), (0, 1))


@pytest.mark.django_db
def test_a_clothes_ads_fix_names_the_shortest_shot_it_is_told_to_cut(
    session_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = Job.start(Session.objects.get(pk=session_id))
    job.scenes.create(number=1, kind=Scene.Kind.SILENT)
    scene = job.scenes.create(number=2, kind=Scene.Kind.SILENT)
    clip = scene.produced.create(
        job=job, kind=ProducedItem.Kind.CLIP, file="clip.mp4", version=1, seconds=3
    )
    monkeypatch.setattr(cut_or_refilm, "filmed_clip", lambda _: clip)

    floor = assembly.minimum_film_seconds(opening=False)
    assert f"{floor:g} seconds" in cut_or_refilm.hand_over(scene, None, room=0)[0]
    job.chosen_plan = CLOTHES_AD
    job.save(update_fields=["chosen_plan"])
    scene.refresh_from_db()
    told = cut_or_refilm.CLOTHES_AD_SHOT_SECONDS
    assert f"{told:g} seconds" in cut_or_refilm.hand_over(scene, None, room=0)[0]


@pytest.mark.real_ffmpeg
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_eight_short_windows_play_exactly_as_chosen(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    fake_model.respond("check_page", READABLE)
    producer.told(
        f"Plan an ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        "Read.",
    )
    job = Job.objects.get()
    job.chosen_plan = {**CLOTHES_AD, "length_by_owner": False}
    job.save(update_fields=["chosen_plan"])
    shots = _two_product_views(2, 2) * 4
    producer.told(
        "Plan it",
        ("write_plan", free_plan_from(plan(scenes=shots, person=None, voice=None))),
        "Planned.",
    )
    answer = results_of("write_plan")[-1]
    assert answer.startswith("Saved 8 scenes with a total scene length of 16 seconds."), answer
    assert "The ad runs 19 seconds" in answer
    assert list(job.scenes.values_list("seconds", flat=True)) == [2.0] * 8

    for scene in job.scenes.order_by("number"):
        # The left half's grey says which scene a frame is from, the right which second.
        greys = f"geq=lum='if(lt(X,36),{scene.number * 28},80*T)'"
        source = generate(
            tmp_path / f"scene-{scene.number}.mp4",
            f"color=c=black:s=72x128:r=24,format=gray,{greys}",
            seconds=3,
        )
        _finished_clip(scene, source, 3, last_word=1.8)
    job.refresh_from_db()
    key = job.key_moment
    assert key is not None
    clip = key.produced.get(kind=ProducedItem.Kind.CLIP)
    start, length = WINDOWS[key.number - 1]
    # The marked moment starts just before its window ends, so 0.2 seconds of it play.
    key.key_moment_seconds = {"clip": clip.pk, "start": start + length - 0.2, "end": 3.0}
    key.save(update_fields=["key_moment_seconds"])
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file=file_store.save("music.wav", music(tmp_path, seconds=30).read_bytes()),
        seconds=30,
    )

    windows: list[dict[str, Any]] = [
        {"scene": number, "start": start, "length": length}
        for number, (start, length) in enumerate(WINDOWS, 1)
    ]
    producer.told(
        "Cut it",
        ("set_cut_windows", {"windows": windows}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        "Here's your ad.",
    )

    said = results_of("set_cut_windows")[-1]
    assert not said.startswith("Refused") and "fitted by code" not in said
    assert "plays 0.2 seconds of it. The window is kept." in said
    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    cuts = ad.cuts
    assert cuts is not None
    at = 0.0
    for cut, (start, length) in zip(cuts, WINDOWS, strict=True):
        wanted = (start, round(start + length, 3), at, round(at + length, 3))
        assert (cut["clip_start"], cut["clip_end"], cut["start"], cut["end"]) == wanted
        at = wanted[3]
    video = file_store.read(ad.file)
    made = tmp_path / "made.mp4"
    made.write_bytes(video)
    assert ad.seconds == round(at + 3.4, 3)
    assert video_frame_count(made) == round(ad.seconds * assembly.FRAME_RATE)
    for cut in cuts:
        # The first and last frame of each cut, on the ad's 25 fps grid.
        first, past = (round(cut[edge] * assembly.FRAME_RATE) for edge in ("start", "end"))
        for number, second in ((first, cut["clip_start"]), (past - 1, cut["clip_end"] - 0.04)):
            picture = picture_at(video, max(0, number - 0.5) / assembly.FRAME_RATE).convert("RGB")
            shown = [picture.getpixel((x, 640)) for x in (270, 810)]
            seen = [pixel[0] for pixel in shown if isinstance(pixel, tuple)]
            assert abs(seen[0] - cut["scene"] * 28) < 8
            assert abs(seen[1] / 80 - second) < 0.08
