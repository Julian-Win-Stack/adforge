"""Video stills only enter the page library after they pass the stated checks."""

import io
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image
from pytest_django import Settings

from adforge import file_store
from gateway.fake import FakeModel
from gateway.types import BlockedBySafetyFilter, ModelRequest, ModelRequestFailed
from jobs import frame_words, notices, photos, product_videos, watcher
from jobs.library import FrameWords, PictureLabel, WatchedMoment, WordBlock, entry
from jobs.models import Job, LibraryItem, Product, ProductVideo

from .conftest import picture

OVERLAY = WordBlock(left=10, top=90, right=50, bottom=97, text="Buy it", on_product=False)


@pytest.mark.parametrize(
    ("changes", "starts"),
    [
        ({}, True),
        ({"blocks": [OVERLAY]}, True),
        ({"product_width": 49.9}, False),
        ({"product_seen": "small"}, False),
        ({"product_seen": "blurred_or_hidden"}, False),
        ({"product_seen": "not_in_frame"}, False),
        ({"split_screen": True}, False),
        ({"unchecked": True}, False),
        ({"blocks": [OVERLAY.model_copy(update={"on_product": True})]}, False),
    ],
)
def test_only_usable_video_stills_start_a_shot(changes: dict[str, Any], starts: bool) -> None:
    words = FrameWords(product_seen="clear", product_width=50).model_copy(update=changes)
    assert watcher.can_start_a_shot(words) is starts


def _answer(
    count: int, *, width: float = 70, overlays: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "stills": [
            {
                "still": number,
                "overlays": overlays or [],
                "split_screen": False,
                "product_seen": "clear",
                "product_width": width,
            }
            for number in range(1, count + 1)
        ]
    }


@pytest.mark.django_db
def test_vision_receives_at_most_eight_scaled_stills(fake_model: FakeModel) -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="A mug"))
    sample = picture(960, 480, (70, 80, 90))

    def look(request: ModelRequest[Any]) -> dict[str, Any]:
        for number, sent in enumerate(request.images, 1):
            assert sent.label == f"Still {number}"
            with Image.open(io.BytesIO(sent.data)) as shown:
                assert shown.size == (768, 384)
        assert request.handoff.model_dump()["product_name"] == "A mug"
        return _answer(len(request.images))

    fake_model.answer_unscripted(frame_words.PURPOSE, look)

    results = frame_words.find(job, [sample] * 9)

    assert len(results) == 9
    assert all(result.product_width == 70 for result in results)
    assert [len(request.images) for request in fake_model.asked] == [8, 1]


@pytest.mark.django_db
def test_a_refused_still_is_marked_unchecked(fake_model: FakeModel) -> None:
    job = Job.objects.create(product=Product.objects.create())
    fake_model.respond(frame_words.PURPOSE, BlockedBySafetyFilter("An image was refused."))

    [words] = frame_words.find(job, [picture(10, 10, (100, 110, 0))])

    assert words.unchecked
    assert not watcher.can_start_a_shot(words)


@pytest.mark.django_db
def test_an_unavailable_vision_check_records_a_failure(fake_model: FakeModel) -> None:
    job = Job.objects.create(product=Product.objects.create())
    fake_model.respond(frame_words.PURPOSE, ModelRequestFailed("Vision unavailable."))

    [words] = frame_words.find(job, [picture(10, 10, (100, 110, 0))])

    assert words.unchecked
    job.product.refresh_from_db()
    assert [warning["kind"] for warning in job.product.warnings] == [
        notices.FRAME_WORDS_CHECK_FAILED.name
    ]


@pytest.mark.django_db
def test_a_clean_replacement_is_the_nearest_qualifying_still(fake_model: FakeModel) -> None:
    job = Job.objects.create(product=Product.objects.create())
    stills = [(at, picture(20, 20, (at, 20, 40))) for at in (2, 4, 5, 7)]
    answer = _answer(4)
    answer["stills"][0]["product_width"] = 40
    answer["stills"][1]["overlays"] = [OVERLAY.model_dump()]
    fake_model.respond(frame_words.PURPOSE, answer)

    clean = frame_words.swap_for_clean(job, 4.5, stills, watcher.can_start_a_shot)

    assert clean is not None
    assert clean.second == 2
    assert clean.picture == stills[0][1]
    assert not clean.words.blocks


def _stills(count: int) -> list[bytes]:
    """Distinct monochrome patterns so the real perceptual comparison can run."""
    generator = np.random.default_rng(12)
    frames = []
    for _ in range(count):
        pixels = generator.integers(0, 255, size=(64, 64), dtype=np.uint8)
        content = io.BytesIO()
        Image.fromarray(pixels).save(content, format="PNG")
        frames.append(content.getvalue())
    return frames


def test_page_selection_removes_existing_look_alikes_and_caps_ranked_results() -> None:
    label = PictureLabel(kind="side", side="front", colour="green", alone="yes", label="A mug.")
    contents = _stills(23)
    frames = [
        watcher._Frame(
            frame_words.Kept(
                float(number),
                content,
                FrameWords(
                    product_seen="clear", product_width=70, blocks=[OVERLAY] if number == 1 else []
                ),
            ),
            label,
            float(number),
        )
        for number, content in enumerate(contents)
    ]
    existing = photos.fingerprint_of(contents[22])
    assert existing is not None
    selected = watcher._select_distinct(frames, [existing], 20)
    assert len(selected) == 20
    assert id(frames[22]) not in selected
    assert id(frames[1]) not in selected
    assert id(frames[21]) in selected


def test_an_owner_video_keeps_up_to_twelve_watcher_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    video = ProductVideo(duration=20)
    payload = picture(20, 20, (20, 40, 60))
    answer = watcher.WatcherAnswer.model_validate(
        {
            "shows_this_product": True,
            "moments": [],
            "colour": "green",
            "look_frames": [
                {
                    "second": index,
                    "kind": "side",
                    "side": "front",
                    "colour": "green",
                    "alone": "yes",
                    "label": f"Angle at second {index}.",
                }
                for index in range(15)
            ],
        }
    )
    monkeypatch.setattr(watcher, "frames_of", lambda _, asked: [payload for _ in asked])

    candidates = watcher._candidate_frames(
        video, answer, watcher._Watched(answer, None, None), is_page=False
    )

    assert [second for second, _, _ in candidates] == list(range(12))


@pytest.mark.django_db
def test_a_library_row_without_overlay_evidence_is_a_valid_picture() -> None:
    row = LibraryItem.objects.create(
        product=Product.objects.create(),
        number=1,
        file="picture.jpg",
        kind="side",
        side="front",
        alone="yes",
        colour="black",
        label="The mug.",
        source={"came_from": "look_frame", "video": 1, "second": 0.5},
    )

    assert entry(row).words is None


@pytest.mark.real_ffmpeg
def test_sharpest_still_uses_the_full_size_frame_and_its_second(
    tmp_path: Path,
    settings: Settings,
) -> None:
    Image.new("L", (64, 64), color=100).save(tmp_path / "still-00.png")
    (tmp_path / "still-01.png").write_bytes(_stills(1)[0])
    movie = tmp_path / "sharp.mp4"
    subprocess.run(
        [
            settings.FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-framerate",
            "2",
            "-i",
            str(tmp_path / "still-%02d.png"),
            "-pix_fmt",
            "yuv420p",
            "-threads",
            "1",
            str(movie),
        ],
        check=True,
    )
    stored = file_store.save("sharp.mp4", movie.read_bytes())
    video = ProductVideo(file=stored, duration=1.0)

    [(second, still)] = product_videos.sharpest_frames_of(
        video, [product_videos.FrameWindow(0.1, 0, 1)]
    )

    assert second == 0.5
    with Image.open(io.BytesIO(still)) as frame:
        assert frame.size == (64, 64)
    assert product_videos.frame_sharpness(still) > 1000


def test_partially_refused_video_pulls_only_exact_accepted_sample_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    video = ProductVideo(source_url="https://shop.example/video.mp4", duration=2)
    label = PictureLabel(kind="side", side="front", colour="green", alone="yes", label="A mug.")
    watched = watcher.WatcherAnswer.model_validate(
        {
            "shows_this_product": True,
            "moments": [
                {"start": 0, "end": 1, "happens": "The lid opens.", "on_screen": "The mug."},
                {"start": 1, "end": 2, "happens": "The lid closes.", "on_screen": "The mug."},
            ],
            "colour": "green",
            "look_frames": [{**label.model_dump(), "second": 0.6}],
        }
    )
    earlier, later = _stills(2)
    monkeypatch.setattr(watcher, "frames_of", lambda *_: pytest.fail("Re-sought unseen bytes"))
    monkeypatch.setattr(
        watcher, "sharpest_frames_of", lambda *_: pytest.fail("Looked outside accepted samples")
    )

    candidates = watcher._candidate_frames(
        video,
        watched,
        watcher._Watched(
            watched,
            None,
            None,
            look_pictures=[later],
            safe_pictures={0.2: earlier, 0.8: later},
        ),
        is_page=True,
    )

    assert [(at, data) for at, _, data in candidates] == [(0.8, later), (0.2, earlier)]


def test_a_replacement_is_only_pulled_when_the_actual_seek_stays_in_the_moment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    video = ProductVideo(duration=5)
    sample = _stills(1)[0]
    moment = WatchedMoment(start=3.5, end=5, happens="The mug opens.", on_screen="A mug.")

    def exact(_: ProductVideo, at: Sequence[float]) -> list[bytes]:
        assert list(at) == [3.75]
        return [sample] * len(at)

    monkeypatch.setattr(watcher, "frames_of", exact)

    assert watcher._nearby(video, 4.25, [moment]) == [(3.75, sample)]
