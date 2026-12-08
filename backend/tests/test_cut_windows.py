"""Editing the parts of saved clips that play in an ad."""

from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from agents.producer_cuts import WINDOW_KEY_MOMENT
from agents.snapshot import _edit_pending
from chat.models import Attachment
from gateway.fake import FakeModel
from jobs import assembly, card_versions, notices, words_page, work
from jobs.models import Job, ProducedItem, Scene

from .conftest import (
    MUG_FRONT,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    loudness,
    openai_turn,
    paid_for,
    picture_at,
    recorded,
    results_of,
)
from .test_assembly import clip, generate, music
from .test_mixed_assembly import _finished_clip, _music_only_plan, _two_product_views
from .test_text_cuts import TEXT_SCENE
from .test_write_plan import MIXED_SCENES, free_plan_from, plan, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.mark.real_ffmpeg
def test_a_cut_window_joins_only_those_frames_of_a_saved_clip(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[MIXED_SCENES[0], MIXED_SCENES[2], MIXED_SCENES[1]]),
    )
    job = Job.objects.get()
    varied = generate(
        tmp_path / "middle.mp4",
        "color=c=red:s=72x128:r=25,drawbox=c=blue:t=fill:enable='between(t,1.2,3.56)'",
        seconds=5,
    )
    for scene in job.scenes.order_by("number"):
        source = varied if scene.number == 2 else clip(tmp_path, f"scene-{scene.number}", seconds=5)
        _finished_clip(scene, source, 5, last_word=1.8)
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file=file_store.save("music.wav", music(tmp_path, seconds=18).read_bytes()),
        seconds=18,
    )
    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad.")
    original = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert [(cut["clip_start"], cut["clip_end"]) for cut in original.cuts] == [
        (0.0, 2.3),
        (0, 3.5),
        (0, 2.3),
    ]
    paid = paid_for()

    producer.told(
        "Use the middle part of scene 2.",
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 1.2, "length": 2.4}]}),
        "I picked the window.",
    )

    result = results_of("set_cut_windows")[-1]
    assert "Scene 2" in result and "1.2 to 3.6" in result and "2.3 to 4.7" in result
    assert "End card starts at 7" in result and "10.4 seconds" in result
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1
    producer.told("Join that version", ("assemble_ad", {}), "Here's the new cut.")

    revised = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD, version=2)
    middle = revised.cuts[1]
    assert (middle["clip_start"], middle["clip_end"], middle["start"], middle["end"]) == (
        1.2,
        3.6,
        2.3,
        4.7,
    )
    assert revised.seconds == 10.4
    for at in (2.45, 4.45):
        red, _, blue = cast(
            tuple[int, int, int],
            picture_at(file_store.read(revised.file), at).convert("RGB").getpixel((360, 900)),
        )
        assert blue > 180 and red < 60
    producer.told("Join it again.", ("assemble_ad", {}), "It's already joined.")
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 2
    producer.told(
        "Move scene two's start.",
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 1.4, "length": 2.4}]}),
        ("assemble_ad", {}),
        "Here's the alternate edit.",
    )
    alternate = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD, version=3)
    producer.told(
        "Go back to the first edit.",
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 1.2, "length": 2.4}]}),
        ("assemble_ad", {}),
        "Here's the first edit again.",
    )

    current = work.latest(job, ProducedItem.Kind.FINISHED_AD)
    assert current is not None
    assert (current.version, current.file, current.cuts) == (4, revised.file, revised.cuts)
    assert job.session is not None
    versions = [(scene, work.versions(scene)) for scene in job.scenes.all()]
    assert not _edit_pending(job.session, job, versions)
    shown = Attachment.objects.filter(
        message__session=job.session, file__in=[original.file, revised.file, alternate.file]
    ).order_by("message__seq")
    assert list(shown.values_list("file", flat=True)) == [
        original.file,
        revised.file,
        alternate.file,
        revised.file,
    ]
    producer.told("Join it again.", ("assemble_ad", {}), "It's already joined.")
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 4
    assert shown.count() == 4
    assert paid_for() == paid


def _keep_music(job: Job, track: bytes, *, seconds: float = 18) -> None:
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file=file_store.save("music.wav", track),
        seconds=seconds,
    )


@pytest.mark.real_ffmpeg
def test_spoken_windows_keep_whole_words_and_captions_use_the_ad_clock(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    job = Job.objects.get()
    source = clip(tmp_path, "speech", seconds=5)
    for scene in job.scenes.order_by("number"):
        _finished_clip(scene, source, 5, last_word=1.8)
    speech = job.scenes.get(number=2)
    speech.produced.filter(kind=ProducedItem.Kind.TRANSCRIPT).update(
        words=[
            {"text": word, "start": round(0.5 + index * 0.4, 3), "end": round(0.7 + index * 0.4, 3)}
            for index, word in enumerate(speech.line.split())
        ]
    )
    _keep_music(job, music(tmp_path, seconds=18).read_bytes())

    producer.told(
        "Keep those middle words in scene two.",
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 1, "length": 2.41}]}),
        ("assemble_ad", {}),
        "Here's the edit.",
    )

    result = results_of("set_cut_windows")[-1]
    assert "Scene 2's window start moved from 1 to 0.9 seconds" in result
    assert "Scene 2's window end moved from 3.41 to 3.5 seconds" in result
    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    cut = ad.cuts[1]
    assert (cut["voice_clip_start"], cut["voice_clip_end"]) == (0.9, 3.5)
    said = [caption for caption in ad.captions if caption["start"] >= 2.3]
    assert " ".join(caption["text"] for caption in said) == "how the morning light moves across the"
    assert (said[0]["start"], said[-1]["end"]) == (2.3, 4.9)


@pytest.mark.real_ffmpeg
def test_music_only_windows_keep_their_starts_and_move_their_ends_to_beats(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    job = _music_only_plan(producer, fake_model, product_page_url)
    source = clip(tmp_path, "music-only", seconds=5)
    for scene in job.scenes.order_by("number"):
        _finished_clip(scene, source, 5, last_word=1.8)
    producer.told(
        "Use the middle of both scenes.",
        (
            "set_cut_windows",
            {
                "windows": [
                    {"scene": 1, "start": 1.2, "length": 2.4},
                    {"scene": 2, "start": 0.75, "length": 2.4},
                ]
            },
        ),
        "I've saved the windows.",
    )
    answer = results_of("set_cut_windows")[-1]
    assert "Scene 1 uses clip seconds 1.2 to 3.6" in answer
    assert "The cut ends can move to the beat" in answer
    _keep_music(job, music(tmp_path, seconds=8).read_bytes())
    producer.told("What are the cuts?", ("set_cut_windows", {}), "Here are the cuts.")
    assert "No clear beat was found in the music" in results_of("set_cut_windows")[-1]
    short_track = fake_model.compose(model="fake", prompt="Upbeat guitar", seconds=4)
    job.produced.filter(kind=ProducedItem.Kind.MUSIC).update(
        file=file_store.save("short-track.wav", short_track)
    )
    producer.told(
        "Tell me the cuts for the short track, then join it.",
        ("set_cut_windows", {}),
        ("assemble_ad", {}),
        "Here's the cut.",
    )

    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    answer = results_of("set_cut_windows")[-1]
    assert "The saved music lasts 4 seconds" in answer
    assert "No beat" not in answer
    assert [cut["clip_start"] for cut in ad.cuts] == [1.2, 0.75]
    assert [cut["end"] for cut in ad.cuts] == pytest.approx([2.25, 4.75], abs=0.04)
    assert [cut["clip_end"] for cut in ad.cuts] == pytest.approx([3.45, 3.25], abs=0.07)
    assert ad.seconds is not None
    rendered = file_store.read(ad.file)
    card_start = ad.cuts[-1]["end"]
    before_card = loudness(rendered, "music", between=(card_start - 0.6, card_start - 0.1))
    under_card = loudness(rendered, "music", between=(card_start + 0.3, card_start + 0.6))
    end = loudness(rendered, "music", between=(ad.seconds - 0.3, ad.seconds - 0.1))
    assert before_card > under_card > -30
    assert end < under_card - 14


@pytest.mark.real_ffmpeg
def test_only_the_named_ad_gets_valid_windows_and_a_refilm_clears_the_window(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    first = Job.objects.get()
    assert first.session is not None
    second = Job.start(first.session)
    producer.told(
        "Make the second plan.",
        ("write_plan", free_plan_from(plan()) | {"ad": 2}),
        "Both are planned.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 3 scenes")
    second.refresh_from_db()
    source = clip(tmp_path, "both-ads", seconds=5)
    track = music(tmp_path, seconds=18).read_bytes()
    for job in (first, second):
        for scene in job.scenes.order_by("number"):
            _finished_clip(scene, source, 5, last_word=1.8)
        _keep_music(job, track)
    window = {"scene": 3, "start": 1.2, "length": 2.4}

    producer.told(
        "Use those seconds in the second ad only.",
        ("set_cut_windows", {"windows": [window]}),
        ("set_cut_windows", {"ad": 2, "windows": [window, {"scene": 2, "start": 4, "length": 2}]}),
        "I'll check the ranges.",
    )

    ambiguous, fitted = results_of("set_cut_windows")
    assert "2 ads" in ambiguous and "ad number" in ambiguous
    assert not fitted.startswith("Refused:")
    assert "Scene 2's window plays clip seconds 3 to 5" in fitted
    saved_window = second.scenes.get(number=2).cut_window
    assert saved_window is not None and (saved_window["start"], saved_window["end"]) == (3, 5)
    producer.told(
        "Set the window for scene three of ad two.",
        ("set_cut_windows", {"ad": 2, "windows": [window]}),
        "Ready to join.",
    )
    scene = second.scenes.get(number=3)
    assert not first.scenes.exclude(cut_window__isnull=True).exists()
    assert scene.cut_window is not None

    _finished_clip(scene, source, 5, last_word=1.8, version=2)
    producer.told(
        "Join the second ad and tell me its current cuts.",
        ("assemble_ad", {"ad": 2}),
        ("set_cut_windows", {"ad": 2}),
        "Here's ad two.",
    )

    answer = results_of("set_cut_windows")[-1]
    assert "Scene 3's previous cut window cleared because it has a new clip" in answer
    assert "Scene 3 uses clip seconds 0 to 3.5" in answer
    saved = second.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert (saved.cuts[2]["clip_start"], saved.cuts[2]["clip_end"]) == (0, 3.5)
    scene.refresh_from_db()
    assert scene.cut_window is None


def test_windows_fit_the_last_choice_and_use_only_playable_clean_seconds(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    api: APIClient,
) -> None:
    shots = [*_two_product_views(3.5, 4.5), TEXT_SCENE]
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=shots, person=None, voice=None)
    )
    job = Job.objects.get()
    opening, detail, text = job.scenes.all()
    assert text.kind == Scene.Kind.TEXT
    source = clip(tmp_path, "clean", seconds=5)
    for scene, start, end in ((opening, 1, 4), (detail, 2, 2.08)):
        _finished_clip(scene, source, 5, last_word=1.8)
        kept = scene.produced.get(kind=ProducedItem.Kind.CLIP)
        scene.clean_seconds = {"clip": kept.pk, "start": start, "end": end}
        scene.save(update_fields=["clean_seconds"])

    producer.told(
        "Choose the sharp seconds from the footage.",
        (
            "set_cut_windows",
            {
                "windows": [
                    {"scene": 1, "start": 3, "length": 1},
                    {"scene": "1", "start": "2", "length": -2},
                    {"scene": 2, "key_moment_seconds": [1, 2], "start": 8, "length": 2},
                    {"scene": 3, "start": 1, "length": 2},
                ]
            },
        ),
        "Those are the cuts.",
    )
    answer = results_of("set_cut_windows")[-1]
    assert not answer.startswith("Refused:")
    assert answer.splitlines()[:5] == [
        "A scene named twice uses its last window.",
        "Scene 1's window plays clip seconds 1 to 2.5, fitted by code into its clean "
        "seconds 1 to 4 and widened toward 1.5 seconds.",
        "Scene 2 is not the key moment, so its key_moment_seconds were ignored.",
        "Scene 2's window plays clip seconds 2 to 2.08, fitted by code into its clean "
        "seconds 2 to 2.08 and widened toward 2 seconds.",
        "Scene 3 has no clip, so its window was skipped. Its text cut uses the planned length.",
    ]
    assert recorded(api, producer.session_id, kind=notices.CUT_WINDOWS_FITTED.name) == [
        ("info", "\n".join(answer.splitlines()[:5]))
    ]
    opening.refresh_from_db()
    detail.refresh_from_db()
    text.refresh_from_db()
    assert opening.cut_window is not None
    assert (opening.cut_window["start"], opening.cut_window["end"]) == (1, 2.5)
    assert detail.cut_window is not None
    assert (detail.cut_window["start"], detail.cut_window["end"]) == (2, 2.08)
    assert detail.key_moment_seconds is None and text.cut_window is None

    producer.told(
        "Use the whole clean opening and save the corrected shot window.",
        ("set_cut_windows", {"windows": [{"scene": 1, "start": 1}]}),
        ("set_cut_windows", {"windows": [{"scene": 1, "start": "NaN", "length": "2"}]}),
    )
    filled_length, filled_start = results_of("set_cut_windows")[-2:]
    assert filled_length.startswith("Code set scene 1's missing window length to run to second 4.")
    assert filled_start.startswith("Code set scene 1's non-finite window start to second 1.")
    opening.refresh_from_db()
    assert opening.cut_window is not None
    assert (opening.cut_window["start"], opening.cut_window["end"]) == (1, 3)
    tool = next(tool for tool in fake_model.turns_taken[-1].tools if tool.name == "set_cut_windows")
    assert tool.arguments.model_fields["windows"].description == WINDOW_KEY_MOMENT


def test_model_window_numbers_that_overflow_are_saved_safely_and_fitted(
    planned: None,
    openai_server: Callable[..., None],
    say: Callable[..., None],
    tmp_path: Path,
) -> None:
    job = Job.objects.get()
    source = clip(tmp_path, "decoder-fit", seconds=5)
    for scene in job.scenes.all():
        _finished_clip(scene, source, 5, last_word=1.8)
    response = openai_turn("", ("fit", "set_cut_windows", {}))
    response["output"][0]["arguments"] = (
        '{"windows":[{"scene":1,"start":NaN,"length":2.5},{"scene":2,"start":1e309,"length":2.5}]}'
    )
    openai_server(response, openai_turn("I saved the corrected windows."))

    say("Pick the opening cuts.")

    [answer] = results_of("set_cut_windows")
    assert "Code set scene 1's non-finite window start to second 0." in answer
    assert "Code set scene 2's non-finite window start to second 0." in answer
    assert ToolCall.objects.get(call_id="fit").arguments["windows"] == [
        {"scene": 1, "start": "NaN", "length": 2.5},
        {"scene": 2, "start": "1e309", "length": 2.5},
    ]
    for scene in job.scenes.filter(number__in=(1, 2)):
        assert scene.cut_window is not None
        assert (scene.cut_window["start"], scene.cut_window["end"]) == (0, 2.5)


@pytest.mark.real_ffmpeg
def test_a_saved_words_page_validates_a_window_on_its_frame_grid(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _music_only_plan(producer, fake_model, product_page_url)
    source = clip(tmp_path, "short-window", seconds=5)
    for scene in job.scenes.order_by("number"):
        _finished_clip(scene, source, 5, last_word=1.8)
    _keep_music(job, music(tmp_path, seconds=8).read_bytes())

    def draw(html: str, *, output: Path, **options: object) -> words_page.Drawing[words_page.Draft]:
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {0.0: MUG_FRONT}, ("A line",)))

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    producer.told(
        "Keep these words on the ad.",
        ("write_words_page", {"html": "<p>A line</p>"}),
        "The words are saved.",
    )
    assert results_of("write_words_page")[0].startswith("Stored the words page")

    # This one-frame second cut was saved before the minimum window length was introduced.
    second = job.scenes.get(number=2)
    kept = second.produced.get(kind=ProducedItem.Kind.CLIP)
    second.cut_window = {"clip": kept.pk, "start": 0, "end": 0.04}
    second.save(update_fields=["cut_window"])
    producer.told(
        "Use the opening and then the first frame of the next view.",
        (
            "set_cut_windows",
            {"windows": [{"scene": 1, "start": 0, "length": 2.06}]},
        ),
        "I checked the windows.",
    )

    assert "In the ad it plays from 2.06 to 2.1." in results_of("set_cut_windows")[0]
    assert job.scenes.get(number=2).cut_window is not None


@pytest.mark.real_ffmpeg
def test_a_window_needs_a_drawable_frame_at_both_source_and_output_rates(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    job = Job.objects.get()
    slow = generate(
        tmp_path / "slow.mp4",
        "color=c=blue:s=72x128:r=2",
        seconds=5,
    )
    for scene in job.scenes.order_by("number"):
        source = slow if scene.number == 3 else clip(tmp_path, f"scene-{scene.number}", seconds=5)
        _finished_clip(scene, source, 5, last_word=1.8)
    _keep_music(job, music(tmp_path, seconds=18).read_bytes())

    # Older plans may already have short windows. A preview still checks their frames.
    third = job.scenes.get(number=3)
    kept = third.produced.get(kind=ProducedItem.Kind.CLIP)
    for start, end in ((1, 1.018), (1.2, 1.4)):
        third.cut_window = {"clip": kept.pk, "start": start, "end": end}
        third.save(update_fields=["cut_window"])
        producer.told("Preview the saved cuts.", ("set_cut_windows", {}))

    too_short, between_frames = results_of("set_cut_windows")
    assert "Scene 3's clip is 5 seconds long" in too_short
    assert "at least one frame" in too_short
    assert "Scene 3's clip is 5 seconds long" in between_frames
    assert "no video frame" in between_frames
    third.cut_window = {"clip": kept.pk, "start": 1.4, "end": 1.8}
    third.save(update_fields=["cut_window"])
    producer.told(
        "Keep the frame that falls within seconds 1.4 to 1.8.",
        ("assemble_ad", {}),
        "Here's the edit.",
    )

    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    cut = ad.cuts[2]
    assert (cut["clip_start"], cut["clip_end"]) == (1.4, 1.8)
    for at in (cut["start"] + 0.08, cut["end"] - 0.08):
        red, _, blue = cast(
            tuple[int, int, int],
            picture_at(file_store.read(ad.file), at).convert("RGB").getpixel((360, 900)),
        )
        assert blue > 180 and red < 60


@pytest.mark.real_ffmpeg
def test_keeping_a_new_clip_expires_and_reports_its_window_before_the_ad_is_ready(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    job = Job.objects.get()
    source = clip(tmp_path, "kept-clip", seconds=5)
    for scene in job.scenes.order_by("number"):
        _finished_clip(scene, source, 5, last_word=1.8)
    producer.told(
        "Keep just the middle of scene three.",
        ("set_cut_windows", {"windows": [{"scene": 3, "start": 1.2, "length": 2.4}]}),
        "I picked the window.",
    )
    scene = job.scenes.get(number=3)
    assert scene.cut_window is not None
    earlier = scene.produced.get(kind=ProducedItem.Kind.CLIP)
    scene.clean_seconds = {"clip": earlier.pk, "start": 1, "end": 4}
    scene.save(update_fields=["clean_seconds"])
    _finished_clip(scene, source, 5, last_word=1.8, version=2)
    kept = scene.produced.get(kind=ProducedItem.Kind.CLIP, version=2)
    assert work.finish_with_clip(scene, kept)
    scene.refresh_from_db()
    assert scene.cut_window == {"cleared": True}
    assert scene.clean_seconds is None
    job.scenes.filter(number=2).update(status=Scene.Status.PLANNED)

    producer.told("Show the cut times.", ("set_cut_windows", {}), "I'll check the clips.")

    answer = results_of("set_cut_windows")[-1]
    assert "Scene 3's previous cut window cleared because it has a new clip" in answer
    assert "scene 2" in answer.lower()
    job.scenes.filter(number=2).update(status=Scene.Status.FINISHED)
    producer.told("Check the timings again.", ("set_cut_windows", {}), "Here's the timeline.")

    assert "Scene 3 uses clip seconds 0 to 3.5" in results_of("set_cut_windows")[-1]
    scene.refresh_from_db()
    assert scene.cut_window is None
    with CaptureQueriesContext(connection) as queries:
        restored = card_versions.use(scene, 1)
    locks = [query["sql"] for query in queries if "FOR UPDATE" in query["sql"]]
    assert 'FROM "jobs_job"' in locks[0]
    assert 'FROM "jobs_scene"' in locks[1]
    assert restored.version.back_to == 1


@pytest.mark.parametrize(
    ("start", "end", "words", "expected"),
    [
        (1.2, 3.6, [{"start": 1.0, "end": 1.4}], (1.0, 3.6)),
        (1.2, 3.6, [{"start": 3.1, "end": 3.7}], (1.2, 3.7)),
        (1.2, 3.6, [], (1.2, 3.6)),
    ],
)
def test_cut_edges_move_to_whole_words_only_if_they_split_a_word(
    start: float, end: float, words: list[dict[str, float]], expected: tuple[float, float]
) -> None:
    assert assembly.whole_word_window(start, end, words, clip_seconds=5) == expected
