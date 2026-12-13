"""A stretch of a video the shop owner sent plays in the ad as it was filmed (spec #1608)."""

import io
import subprocess
from pathlib import Path
from typing import Any

import PIL.Image
import pytest
from django.conf import settings
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents import one_agent_note, tasks
from agents.current_limits import current_limits
from agents.owner_footage import PAGE_VIDEO
from agents.producer import PRODUCER
from chat.models import Session
from gateway.fake import FakeModel
from jobs import notices, stale
from jobs.models import Job, ProducedItem, ProductVideo, Scene, SceneStep

from .conftest import (
    NOTHING_WATCHED,
    READABLE,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    ScriptStep,
    chat,
    paid_for,
    recorded,
    results_of,
    scripted_turns,
)
from .test_free_scene_plan import free_plan, free_scene
from .test_owner_video_purpose import send_video
from .test_write_plan import write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

TOOL = "use_owner_footage"
ASK = "Open the ad with seconds 3 to 5 of my dive video."


@pytest.fixture(autouse=True)
def checks_off(settings: Settings) -> None:
    settings.QUALITY_CHECKS = False


def dive_video(
    folder: Path, *, seconds: float = 6, left: str = "", right: str = "", sound: bool = True
) -> bytes:
    """A small wide video with sound; with `left` and `right`, each half one colour."""
    file = folder / f"dive-{left or 'test'}-{seconds:g}.mp4"
    picture = (
        [
            "-f", "lavfi", "-i", f"color={left}:size=160x180:rate=25:duration={seconds}",
            "-f", "lavfi", "-i", f"color={right}:size=160x180:rate=25:duration={seconds}",
        ]
        if left
        else ["-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=25:duration={seconds}"]
    )  # fmt: skip
    audio = ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"] if sound else []
    joined = ["-filter_complex", "[0:v][1:v]hstack=inputs=2[v]", "-map", "[v]"] if left else []
    if left and sound:
        joined += ["-map", "2:a"]
    subprocess.run(
        [settings.FFMPEG, "-nostdin", "-y", "-loglevel", "error", *picture, *audio, *joined]
        + ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-shortest", str(file)],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return file.read_bytes()


def told_with_video(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    words: str,
    video: bytes,
    *script: ScriptStep,
) -> None:
    """The owner sends `words` with `video` attached, and the producer takes `script`."""
    fake_model.respond("produce", *scripted_turns(*script))
    send_video(api, producer.session_id, words, video)
    assert fake_model.left("produce") == 0


def place(**changes: Any) -> tuple[str, dict[str, Any]]:
    return (
        TOOL,
        {"scene": 1, "video": 1, "start": 3, "end": 5, "owner_request": ASK, **changes},
    )


JOIN: tuple[ScriptStep, ...] = (
    ("create_music", {}),
    ("assemble_ad", {}),
    REVIEW_FIRST_AD,
)


def one_scene_plan(producer: ScriptedProducer, fake_model: FakeModel, link: str) -> None:
    write_through_chat(producer, fake_model, link, free_plan(free_scene(seconds=2)))


def footage(clip: ProducedItem) -> dict[str, Any]:
    sent: dict[str, Any] = clip.sent or {}
    return sent["owner_footage"]  # type: ignore[no-any-return]


def clips(scene: Scene) -> list[ProducedItem]:
    return list(scene.produced.filter(kind=ProducedItem.Kind.CLIP).order_by("version"))


def test_the_owners_seconds_open_the_ad_as_filmed_with_the_music_over_them(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    one_scene_plan(producer, fake_model, product_page_url)
    paid_before = paid_for()
    told_with_video(
        producer, fake_model, api, ASK, dive_video(tmp_path), place(), *JOIN, "Here it is."
    )

    scene = Job.objects.get().scenes.get()
    [clip] = clips(scene)
    assert clip.sent == {
        "owner_footage": {"video": 1, "start": 3.0, "end": 5.0, "part": "middle", "sound": False}
    }
    assert clip.seconds == pytest.approx(2, abs=0.05)
    assert clip.picture is None
    assert scene.status == Scene.Status.FINISHED
    assert scene.steps.get().kind == SceneStep.Kind.CLIP
    assert not scene.steps.exclude(kind=SceneStep.Kind.CLIP).exists()
    # Nothing paid beyond the join's music.
    assert [p for p in paid_for() if p not in paid_before] == ["make_music"]
    assert not results_of(TOOL)[0].startswith("Refused:")
    # The key moment is the owner's whole stretch: nothing asks to mark or trim it.
    assert scene.key_moment_seconds == {"clip": clip.pk, "start": 0.0, "end": clip.seconds}
    ad = ProducedItem.objects.get(kind=ProducedItem.Kind.FINISHED_AD)
    [cut] = ad.filmed_cuts
    assert cut["clip"] == clip.pk and cut["sounded"] is False
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.MUSIC).exists()
    shown = [text for role, text in chat(api, producer.session_id) if role == "agent"]
    assert "Your first video, 0:03 to 0:05, middle of the picture, sound off" in shown


def test_the_footage_is_cut_at_source_like_quality(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    one_scene_plan(producer, fake_model, product_page_url)
    commands: list[list[str]] = []
    run = subprocess.run

    def recorded(command: list[str], **options: Any) -> Any:
        commands.append(list(command))
        return run(command, **options)

    monkeypatch.setattr(subprocess, "run", recorded)
    told_with_video(producer, fake_model, api, ASK, dive_video(tmp_path), place(), "Done.")

    [cut] = [command for command in commands if "libx264" in command and "-ss" in command]
    assert int(cut[cut.index("-crf") + 1]) <= 18
    slow_enough = ("medium", "slow", "slower", "veryslow", "placebo")
    assert cut[cut.index("-preset") + 1] in slow_enough


def test_the_owners_sentence_is_required_and_must_be_theirs(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    one_scene_plan(producer, fake_model, product_page_url)
    told_with_video(
        producer,
        fake_model,
        api,
        ASK,
        dive_video(tmp_path),
        [place(owner_request=" "), place(owner_request="Use my whole video as the opening.")],
        "I need your words.",
    )

    blank, not_theirs = results_of(TOOL)
    assert blank.startswith("Refused:") and not_theirs.startswith("Refused:")
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP).exists()


def test_a_page_video_is_for_watching_only(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    one_scene_plan(producer, fake_model, product_page_url)
    job = Job.objects.get()
    ProductVideo.objects.create(
        product=job.product, position=2, kind=ProductVideo.Kind.VIDEO, file="page.mp4"
    )
    told_with_video(
        producer, fake_model, api, ASK, dive_video(tmp_path), place(video=2), "I can't."
    )

    [answer] = results_of(TOOL)
    assert answer.startswith(f"Refused: {PAGE_VIDEO.format(number=2)}")
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP).exists()


def test_seconds_past_the_end_are_fitted_and_an_empty_stretch_is_refused(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    one_scene_plan(producer, fake_model, product_page_url)
    told_with_video(
        producer,
        fake_model,
        api,
        ASK,
        dive_video(tmp_path),
        [
            place(start=4, end=4),
            place(start=8, end=10),
            place(start=2, end=2.0004),
            place(start=4.5, end=9),
        ],
        "Done.",
    )

    *refused, fitted = results_of(TOOL)
    assert all(answer.startswith("Refused:") for answer in refused)
    assert not fitted.startswith("Refused:")
    assert len(recorded(api, producer.session_id, kind=notices.OWNER_FOOTAGE_FITTED.name)) == 1
    [clip] = clips(Job.objects.get().scenes.get())
    assert footage(clip)["end"] == pytest.approx(6, abs=0.05)
    assert clip.seconds == pytest.approx(1.5, abs=0.05)


@pytest.mark.real_ffmpeg
def test_the_part_of_the_picture_asked_for_is_kept_in_the_tall_frame(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    one_scene_plan(producer, fake_model, product_page_url)
    told_with_video(
        producer,
        fake_model,
        api,
        ASK,
        dive_video(tmp_path, left="red", right="blue"),
        place(part="left side"),
        "Done.",
    )

    [clip] = clips(Job.objects.get().scenes.get())
    assert footage(clip)["part"] == "left side"
    frame = tmp_path / "frame.png"
    subprocess.run(
        [settings.FFMPEG, "-nostdin", "-y", "-loglevel", "error", "-i"]
        + [str(file_store.path_of(clip.file)), "-frames:v", "1", str(frame)],
        check=True,
        timeout=60,
    )
    with PIL.Image.open(io.BytesIO(frame.read_bytes())) as picture:
        assert picture.size == (1080, 1920)
        pixel = picture.convert("RGB").getpixel((540, 960))
    assert isinstance(pixel, tuple)
    red, _, blue = pixel
    assert red > 200 and blue < 60


def test_the_videos_own_sound_plays_only_when_asked(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    one_scene_plan(producer, fake_model, product_page_url)
    told_with_video(
        producer,
        fake_model,
        api,
        ASK + " Keep the sound of the sea.",
        dive_video(tmp_path),
        place(sound=True),
        *JOIN,
        "Here it is.",
    )

    ad = ProducedItem.objects.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert [cut["sounded"] for cut in ad.filmed_cuts] == [True]
    shown = [text for role, text in chat(api, producer.session_id) if role == "agent"]
    assert any(text.endswith("middle of the picture, sound on") for text in shown)


def test_a_video_without_sound_is_kept_silent_when_sound_is_asked_for(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    one_scene_plan(producer, fake_model, product_page_url)
    told_with_video(
        producer,
        fake_model,
        api,
        ASK,
        dive_video(tmp_path, sound=False),
        place(sound=True, part="top"),
        "Done.",
    )

    [clip] = clips(Job.objects.get().scenes.get())
    assert footage(clip)["sound"] is False
    # A wide video has no room up or down, and no sound: both fitted, each recorded.
    assert len(recorded(api, producer.session_id, kind=notices.OWNER_FOOTAGE_FITTED.name)) == 2


def test_another_owner_video_for_the_scene_retires_the_earlier_footage(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    one_scene_plan(producer, fake_model, product_page_url)
    told_with_video(producer, fake_model, api, ASK, dive_video(tmp_path), place(), "Done.")
    scene = Job.objects.get().scenes.get()
    [first] = clips(scene)
    assert stale.current_clip(scene) == first
    told_with_video(
        producer,
        fake_model,
        api,
        "Plan scene 1 as this second video instead.",
        dive_video(tmp_path, seconds=5),
        (
            "edit_scene",
            {
                "scene": 1,
                "scene_plan": free_scene(seconds=2, owner_video=2),
                "line_change_reason": "",
            },
        ),
        (
            "edit_scene",
            {
                "scene": 1,
                "scene_plan": free_scene(seconds=2, owner_video=7),
                "line_change_reason": "",
            },
        ),
        "Done.",
    )

    scene.refresh_from_db()
    assert scene.owner_video == 2
    assert stale.current_clip(scene) is None
    edited, unknown = results_of("edit_scene")
    assert not edited.startswith("Refused:"), edited
    assert unknown.startswith("Refused:") and "owner video 7" in unknown


def test_a_second_call_keeps_a_new_version_beside_the_first(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    one_scene_plan(producer, fake_model, product_page_url)
    told_with_video(producer, fake_model, api, ASK, dive_video(tmp_path), place(), "Done.")
    producer.told(
        "Use seconds 1 to 2 instead.",
        place(start=1, end=2, owner_request="Use seconds 1 to 2 instead."),
        "Done.",
    )

    scene = Job.objects.get().scenes.get()
    first, second = clips(scene)
    assert (first.version, second.version) == (1, 2)
    assert footage(second)["start"] == 1
    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    versions = cards[0]["versions"]
    assert len(versions) == 2
    assert [version["in_ad"] for version in versions] == [False, True]
    assert versions[-1]["sent"]["owner_footage"]["end"] == 2


def test_a_video_too_long_to_watch_plays_the_seconds_named(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
    settings: Settings,
) -> None:
    settings.WATCH_VIDEO_MOST_SECONDS = 4
    one_scene_plan(producer, fake_model, product_page_url)
    told_with_video(
        producer,
        fake_model,
        api,
        ASK,
        dive_video(tmp_path),
        ("add_to_library", {"photos": [], "videos": [1]}),
        place(),
        "Done.",
    )

    told = results_of("add_to_library")[0]
    assert "wasn't watched" in told
    # Told at the step it matters: the seconds the owner names still play as filmed.
    assert "use_owner_footage with owner video 1" in told
    assert "names the seconds" in told
    [clip] = clips(Job.objects.get().scenes.get())
    assert clip.seconds == pytest.approx(2, abs=0.05)


def test_a_scene_planned_as_owner_footage_asks_for_no_picture_or_film(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
    settings: Settings,
) -> None:
    fake_model.respond("check_page", READABLE)
    footage = {
        "purpose": "Open on the real animal the pendant is modelled on.",
        "shows": "A manta ray glides over the reef.",
        "seconds": 2,
        "saved_person_in_shot": False,
        "text_only": False,
        "product_motion": "not shown",
        "owner_video": 1,
    }
    told_with_video(
        producer,
        fake_model,
        api,
        f"Plan an ad for {product_page_url} that opens with my dive video.",
        dive_video(tmp_path),
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("write_plan", free_plan({**footage, "owner_video": 3}, free_scene(seconds=3))),
        ("write_plan", free_plan(footage, free_scene(seconds=3))),
        ("run_planning_checks", {}),
        "Here is the plan.",
    )

    saved = results_of("write_plan")[0]
    assert len(results_of("write_plan")) == 2
    assert results_of("write_plan")[0].startswith("Refused:")
    saved = results_of("write_plan")[1]
    assert saved.startswith("Saved 2 scenes"), saved
    assert "Scene 1:" not in saved
    scene = Job.objects.get().scenes.get(number=1)
    assert scene.owner_video == 1
    assert "Scene 1:" not in results_of("run_planning_checks")[0]
    # The producer's scene line names the footage, not a picture or film to make.
    note = one_agent_note.scene_now(scene)
    assert "Not made" not in note
    # With filming off, only the drawn scene still waits for its picture.
    settings.STOP_BEFORE_FILMING = True
    session = Session.objects.get(pk=producer.session_id)
    left = tasks._left_for_ad(session, scene.job, numbered_ads=False)
    assert left is not None and "scene 2" in left.for_producer and "1" not in left.for_producer


def test_the_producer_is_no_longer_told_owner_footage_is_only_a_movement_reference() -> None:
    for told in (current_limits(), PRODUCER.instructions):
        assert "Insert owner's footage unchanged" not in told


def test_a_watched_owner_video_comes_with_the_fact_that_it_can_play_as_filmed(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    one_scene_plan(producer, fake_model, product_page_url)
    fake_model.respond(
        "watch_video",
        {
            **NOTHING_WATCHED,
            "moments": [
                {"start": 0.0, "end": 2.0, "happens": "A ray glides.", "on_screen": "A ray."}
            ],
        },
    )
    told_with_video(
        producer,
        fake_model,
        api,
        "Open with the first two seconds of my video.",
        dive_video(tmp_path),
        ("add_to_library", {"photos": [], "videos": [1]}),
        "Done.",
    )

    told = results_of("add_to_library")[0]
    assert "watched: moments 1 to 1" in told
    assert "use_owner_footage with owner video 1" in told
    assert "as it was filmed, cut to the tall frame" in told
    # The difference the Producer can tell the owner: a piece is only a movement reference.
    assert "movement reference" in told


def test_a_scene_with_people_from_the_owners_footage_is_not_asked_for_a_shop_photo(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    tmp_path: Path,
) -> None:
    # Spec #1640 part 10.2: nothing is drawn for the owner's footage, so a shot with people
    # that shows the product is not asked which photo its real product comes from.
    fake_model.respond("check_page", READABLE)
    member = {"name": "Mia", "gender": "woman", "looks": "Dark curls", "voice": ""}
    footage = {
        "purpose": "Open on the owner wearing the pendant on the dive boat.",
        "shows": "A woman on a boat wears the pendant.",
        "seconds": 2,
        "people": ["Mia"],
        "text_only": False,
        "product_motion": "moved",
        "owner_video": 1,
    }
    told_with_video(
        producer,
        fake_model,
        api,
        f"Plan an ad for {product_page_url} that opens with my dive video.",
        dive_video(tmp_path),
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("write_plan", free_plan(footage, free_scene(seconds=3), cast=[member])),
        "Here is the plan.",
    )

    [saved] = results_of("write_plan")
    assert saved.startswith("Saved 2 scenes"), saved
    scene = Job.objects.get().scenes.get(number=1)
    assert (scene.owner_video, scene.photo_showing_shot) == (1, "")
