"""The Producer sees the joined edit of the ad it names."""

import io
from dataclasses import asdict
from pathlib import Path
from typing import Any

import PIL.Image
import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from agents.see import FINISHED_AD_FRAMES_LINE
from chat.models import Session
from jobs import assembly, clip_judge, frame_sheets
from jobs.models import Job, ProducedItem

from .conftest import (
    ScriptedProducer,
    _rgb,
    given_to_the_producer,
    paid_for,
    producer_turns,
    results_of,
)
from .test_assembly import clip, music
from .test_scene_step_lines import _line, _step

pytestmark = pytest.mark.django_db(transaction=True)


def _see(ad: int) -> tuple[str, dict[str, Any]]:
    return "see", {"what": "finished_ad", "ad": ad, "scene": None, "number": None}


def _answers() -> list[dict[str, Any]]:
    return [each for each in given_to_the_producer(producer_turns()) if each.get("tool") == "see"]


@pytest.mark.real_ffmpeg
def test_finished_ad_uses_its_number_and_may_be_opened_again(
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Session.objects.get(pk=session_id)
    first = Job.start(session, product_url="https://shop.example/mugs")
    second = Job.start(session)
    for ad, colour in ((first, "blue"), (second, "red")):
        stored = clip(tmp_path, f"ad-{ad.number}", seconds=1.2, colour=colour)
        ad.produced.create(
            kind=ProducedItem.Kind.FINISHED_AD,
            file=file_store.save(stored.name, stored.read_bytes()),
            seconds=1.2,
            cuts=[{"scene": 1, "start": 0.0, "end": 0.8}],
            end_card={"start": 0.8, "end": 1.2},
        )
    active: list[dict[str, str] | None] = []
    cut = clip_judge.cut_frames

    def while_looking(*arguments: Any, **keywords: Any) -> list[tuple[Path, float]]:
        active.append(_line(api, session_id))
        return cut(*arguments, **keywords)

    monkeypatch.setattr(clip_judge, "cut_frames", while_looking)
    producer.told(
        "Look at the second ad twice, then the first one.",
        ("see", _see(2)[1] | {"scene": 4, "number": 19}),
        _see(2),
        _see(1),
        "They have different coloured footage.",
    )

    second_view, again, first_view = _answers()
    assert "finished ad 2" in second_view["result"].lower()
    assert "These frames carry no sound." in second_view["result"]
    assert (
        "Code changed: scene and number were ignored; the finished ad is named by the ad box alone."
        in second_view["result"]
    )
    assert "Scene 1: 0 to 0.8 s" in second_view["result"]
    assert "End card: 0.8 to 1.2 s" in second_view["result"]
    assert "finished ad 1" in first_view["result"].lower()
    assert again["result"].startswith("Finished ad 2, version 1.")
    saved, repeated, latest = ToolCall.objects.filter(tool="see").values_list("pictures", flat=True)
    assert saved and repeated == saved
    for pictures, channel in ((saved, 0), (latest, 2)):
        key = pictures[0]["key"]
        with PIL.Image.open(io.BytesIO(file_store.read(key))) as sheet:
            assert sheet.width == frame_sheets.FRAMES_PER_SHEET * 72
            assert _rgb(sheet, 20, 20)[channel] > 220
    assert active == [
        _step("Looking at the finished ad", "Ad 2"),
        _step("Looking at the finished ad", "Ad 2"),
        _step("Looking at the finished ad", "Ad 1"),
    ]
    assert _line(api, session_id) is None
    assert paid_for() == []


def test_review_without_a_join_is_refused(producer: ScriptedProducer, session_id: str) -> None:
    session = Session.objects.get(pk=session_id)
    Job.start(session, product_url="https://shop.example/mugs")

    producer.told(
        "Can you inspect the video now?",
        _see(1),
        "There is no joined video yet.",
    )

    [answer] = results_of("see")
    assert answer.startswith(
        "Refused: Ad 1 hasn't been joined yet. Join it before asking to see it."
    )
    assert not _answers()[0].get("pictures")


@pytest.mark.real_words_page
@pytest.mark.real_ffmpeg
def test_producer_reviews_joined_words_and_rejoins_without_filming(
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jobs.models import Scene

    from .conftest import picture_at
    from .test_assembly import music
    from .test_mixed_assembly import _finished_clip

    session = Session.objects.get(pk=session_id)
    Job.start(session, product_url="https://shop.example/mugs")
    job = Job.start(session)
    for number, seconds, colour in ((1, 0.8, "red"), (2, 0.6, "blue")):
        scene = Scene.objects.create(
            job=job, number=number, on_screen="product", sound="music", seconds=seconds
        )
        # A music-only clip plays whole, so each lasts as long as its scene.
        footage = clip(tmp_path, f"clip-{number}", seconds=seconds, colour=colour)
        _finished_clip(scene, footage, seconds, last_word=0.9)
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file=file_store.save("under-the-ad.wav", music(tmp_path, seconds=4).read_bytes()),
        seconds=4,
    )
    page = """
    <style>
      .title {position:absolute;top:120px;left:80px;width:730px;height:180px;
              color:black;background:lime;font:100px Inter}
      .card {position:absolute;inset:0;background:yellow;color:black;font:100px Inter}
    </style>
    <div class="title" data-end="end-card:start">Stoneware mug</div>
    <div class="card" data-start="end-card:start">Shop the mug</div>
    """
    revised = page.replace("Stoneware mug", "Shop the range").replace(
        "background:lime", "background:cyan"
    )
    active: list[dict[str, str] | None] = []
    cut = clip_judge.cut_frames

    def while_looking(*arguments: Any, **keywords: Any) -> list[tuple[Path, float]]:
        active.append(_line(api, session_id))
        return cut(*arguments, **keywords)

    monkeypatch.setattr(clip_judge, "cut_frames", while_looking)
    answers = [{"scene": scene, "answer": "the words are off the product"} for scene in (1, 2, 3)]
    producer.told(
        "Put the words on ad 2, inspect it and fix its opening words.",
        (
            "write_words_page",
            {"end_card_line": "Made to last.", "ad": 2, "html": page, "end_card_seconds": 2.5},
        ),
        ("assemble_ad", {"ad": 2, "words_and_product": answers}),
        _see(2),
        (
            "write_words_page",
            {"end_card_line": "Made to last.", "ad": 2, "html": revised, "end_card_seconds": 2.5},
        ),
        ("assemble_ad", {"ad": 2, "words_and_product": answers}),
        "Here is the revised edit.",
    )

    [answer] = _answers()
    assert answer["result"].startswith("Finished ad 2, version 1.")
    assert "Scene 1: 0 to 0.8 s" in answer["result"]
    assert "Scene 2: 0.8 to 1.4 s" in answer["result"]
    assert "End card: 1.4 to 3.9 s" in answer["result"]
    assert "These frames carry no sound." in answer["result"]
    assert FINISHED_AD_FRAMES_LINE in answer["result"]
    first, last = answer["pictures"]
    # One a second, with the first frame of each cut and the last frame.
    assert "Frames at 0 s, 0.8 s, 1 s, 1.4 s" in first["label"]
    assert "Frames at 2 s, 3 s, 3.88 s" in last["label"]
    with PIL.Image.open(io.BytesIO(file_store.read(first["key"]))) as sheet:
        assert _rgb(sheet, 100, 285)[1] > 230
        assert (
            len(
                [
                    pixel
                    for pixel in sheet.crop((90, 140, 530, 250)).convert("RGB").get_flattened_data()
                    if isinstance(pixel, tuple) and max(pixel) < 70
                ]
            )
            > 100
        )
    with PIL.Image.open(io.BytesIO(file_store.read(last["key"]))) as sheet:
        assert min(_rgb(sheet, 100, 500)[:2]) > 230

    original, current = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).order_by("version")
    assert original.file != current.file
    updated = picture_at(file_store.read(current.file), 0.4)
    assert min(_rgb(updated, 100, 285)[1:]) > 230
    producer.told("Look at the revised ad 2.", _see(2), "I looked at the revised edit.")
    revised_answer = _answers()[-1]
    assert revised_answer["result"].startswith("Finished ad 2, version 2.")
    with PIL.Image.open(io.BytesIO(file_store.read(revised_answer["pictures"][0]["key"]))) as sheet:
        assert min(_rgb(sheet, 100, 285)[1:]) > 230
    assert active == [_step("Looking at the finished ad", "Ad 2")] * 2
    assert _line(api, session_id) is None
    assert paid_for() == []


@pytest.mark.real_ffmpeg
def test_finished_ad_sheets_keep_each_cut_in_a_long_edit(
    producer: ScriptedProducer,
    session_id: str,
    tmp_path: Path,
) -> None:
    from agents.picture_budget import MOST_SEE_PICTURES

    session = Session.objects.get(pk=session_id)
    job = Job.start(session, product_url="https://shop.example/mugs")
    video = clip(tmp_path, "long-finished-ad", seconds=23.2)
    job.produced.create(
        kind=ProducedItem.Kind.FINISHED_AD,
        file=file_store.save(video.name, video.read_bytes()),
        seconds=23.2,
        cuts=[
            {"scene": 1, "start": 0, "end": 10.02},
            {"scene": 2, "start": 10.02, "end": 10.08},
            {"scene": 3, "start": 10.08, "end": 20},
        ],
        end_card={"start": 20, "end": 23.2},
    )
    producer.told("Look at the edit.", _see(1), "I looked at the edit.")

    [answer] = _answers()
    labels = [sheet["label"] for sheet in answer["pictures"]]
    # One frame a second (0 to 23 s) beside the first frame of each cut and the last frame.
    assert len(labels) == 7 < MOST_SEE_PICTURES
    assert FINISHED_AD_FRAMES_LINE in answer["result"]
    assert "0 s" in labels[0]
    assert any("10 s" in label for label in labels)
    assert all("10.04 s" not in label for label in labels)
    assert any("10.08 s" in label for label in labels)
    assert any("20 s" in label for label in labels)
    assert "23.16 s" in labels[-1]


@pytest.mark.real_ffmpeg
def test_finished_ad_review_shows_the_only_frame_of_a_text_cut_and_the_final_frame(
    producer: ScriptedProducer, session_id: str, tmp_path: Path
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session, product_url="https://shop.example/mugs")
    red = clip(tmp_path, "before-text", seconds=0.48, colour="red")
    blue = clip(tmp_path, "after-text", seconds=0.48, colour="blue")
    cuts = assembly.planned_cuts(
        [(1, 1, 0.26, ""), (2, None, 0.04, ""), (3, 2, 0.28, "")],
        sounded=[False, False, False],
    )
    joined = tmp_path / "text-cut.mp4"
    assembly.join(
        list(zip((red, None, blue), cuts, strict=True)),
        joined,
        music=music(tmp_path, seconds=1.2),
        drawn=[],
    )
    job.produced.create(
        kind=ProducedItem.Kind.FINISHED_AD,
        file=file_store.save(joined.name, joined.read_bytes()),
        seconds=cuts[-1].end,
        cuts=[asdict(cut) for cut in cuts],
    )

    producer.told("Look at the finished ad.", _see(1), "I looked at the edit.")

    [answer] = _answers()
    [first] = answer["pictures"]
    assert "Scene 2: 0.26 to 0.3 s" in answer["result"]
    assert "Frames at 0 s, 0.28 s, 0.32 s, 0.56 s" in first["label"]
    with PIL.Image.open(io.BytesIO(file_store.read(first["key"]))) as sheet:
        width = sheet.width // frame_sheets.FRAMES_PER_SHEET
        assert _rgb(sheet, 20, 20)[0] > 220
        assert max(_rgb(sheet, width + 20, 20)) < 15
        assert _rgb(sheet, width * 2 + 20, 20)[2] > 220
    assert paid_for() == []
