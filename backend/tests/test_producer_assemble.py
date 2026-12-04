"""The finished ad: every scene's whole clip, put together
with ffmpeg, driven through the chat. The producer's model and the scene models are faked at
the gateway, but the clips are real tiny videos and ffmpeg runs for real."""

import io
import subprocess
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import PIL.Image
import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge.file_store import read, save
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import Turn
from jobs import assembly, clip_judge, notices
from jobs.ad_photos import photos_for_ad
from jobs.card_parts import CardParts, Part, PartKind, Size
from jobs.models import Job, LibraryItem, ProducedItem
from jobs.notices import warnings_for_ad
from jobs.pace import END_CARD_SECONDS
from jobs.work import end_card_parts

from .conftest import (
    PLAN,
    REVIEW_FIRST_AD,
    HeldSteps,
    chat,
    colour_at,
    drawn_in,
    loudness,
    paid_for,
    plan_for_scenes,
    recorded,
    results_of,
    served,
    shows_the_end_card,
    video,
)
from .test_scene_step_lines import _line, _step

# Each request commits on its own, as on the real server, and so does the producer's work.
pytestmark = [pytest.mark.django_db(transaction=True)]


def run(fake_model: FakeModel, steps: HeldSteps) -> None:
    """Run the held steps, the producer replying once, when the last of them finishes."""
    if steps.held:
        fake_model.respond("produce", turn(says="Done."))
    steps.run_held()


def finish(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    *,
    clipped: tuple[int, ...] = (1, 2, 3),
    music: bool = True,
) -> None:
    """Make music and finish the requested scenes through the Producer."""
    from .test_one_agent_film import film, keep
    from .test_one_agent_scene_pictures import draw
    from .test_producer_broll import calling
    from .test_scene_pictures import PICTURE_PASSES

    if music:
        fake_model.respond(
            "produce",
            turn(calls=[("create_music", {"mood": "light upbeat lo-fi"})]),
            turn(says="Music's ready."),
        )
        say("Make the music")
    job = Job.objects.get()
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    calling(fake_model, say, *(draw(number) for number in clipped))
    run(fake_model, steps)
    for number in clipped:
        line = job.scenes.get(number=number).line
        if line:
            fake_model.respond("transcribe_line", {"text": line})
    calling(fake_model, say, *(film(number) for number in clipped))
    run(fake_model, steps)
    calling(fake_model, say, *(keep(number) for number in clipped))
    assert job.scenes.filter(number__in=clipped, status="finished").count() == len(clipped)


@pytest.fixture
def finished(
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
    request: pytest.FixtureRequest,
) -> None:
    """Three finished scenes, including words from an ad saved before words pages."""
    saved = getattr(request, "param", PLAN)["plan"]
    job = Job.objects.get()
    job.product.product_name = saved["product_name"]
    job.product.save(update_fields=["product_name"])
    job.end_card_line = saved["end_card_line"]
    job.end_card_price = saved["end_card_price"]
    job.colour_photo_positions = [1]
    job.save(update_fields=["end_card_line", "end_card_price", "colour_photo_positions"])
    for number, scene in enumerate(saved["scenes"], 1):
        job.scenes.filter(number=number).update(overlay=scene["overlay"] or "")
    finish(fake_model, steps, say)


def assemble(fake_model: FakeModel, say: Callable[..., None], *, review: bool = False) -> None:
    fake_model.respond("produce", turn(calls=[("assemble_ad", {})]))
    if review:
        fake_model.respond("produce", turn(calls=[REVIEW_FIRST_AD]))
    fake_model.respond("produce", turn(says="Here's your ad!"))
    say("Put the ad together")


def ads() -> list[ProducedItem]:
    return list(Job.objects.get().produced.filter(kind="finished_ad").order_by("version"))


def videos_shown(api: APIClient, session_id: str) -> list[dict[str, Any]]:
    """Every message in the chat that carries a video, with who sent it."""
    return [
        message
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
        if any(attached["kind"] == "video" for attached in message["attachments"])
    ]


def ads_shown(api: APIClient, session_id: str) -> list[dict[str, Any]]:
    """Every message in the chat that carries a finished ad: a video of no one scene."""
    return [
        message
        for message in videos_shown(api, session_id)
        if any(attached["scene"] is None for attached in message["attachments"])
    ]


def test_the_scenes_are_assembled_into_one_ad_that_plays_in_the_chat(
    api: APIClient,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
    session_id: str,
    settings: Settings,
) -> None:
    assemble(fake_model, say, review=True)

    assert results_of("assemble_ad")[0].startswith("Assembled the ad (version 1, 18 seconds)")
    (ad,) = ads()
    # The three 5-second clips, then the end card.
    assert (ad.version, ad.scene, ad.seconds) == (1, None, 15.0 + END_CARD_SECONDS)
    width, height, seconds = video(read(ad.file))
    # Every ad is made at the one frame size, whatever size its clips came at.
    assert (width, height) == (assembly.FRAME_WIDTH, assembly.FRAME_HEIGHT)
    assert seconds == pytest.approx(15.0 + END_CARD_SECONDS, abs=0.1)
    # Each scene's own clip, in order: the fake's clips are red, lime and blue, and each
    # is looked at halfway through its scene.
    shows = [colour_at(read(ad.file), middle) for middle in (2.0, 8.0, 13.0)]
    assert shows == ["red", "lime", "blue"]
    # Shown by the producer, with no words of its own: its next message talks about it.
    # Each scene's clip was shown with its number as it was made; the ad with none.
    *clips, shown = videos_shown(api, session_id)
    assert [[each["scene"] for each in clip["attachments"]] for clip in clips] == [[1], [2], [3]]
    assert (shown["role"], shown["text"]) == ("agent", "")
    (attached,) = shown["attachments"]
    assert served(attached["url"], settings) == read(ad.file)
    assert attached["scene"] is None
    last = api.get(f"/api/sessions/{session_id}/messages/").json()[-1]
    assert (last["role"], last["text"]) == ("agent", "Here's your ad!")


def test_only_the_reviewed_first_ad_is_shown_in_the_chat(
    api: APIClient,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
    session_id: str,
    settings: Settings,
) -> None:
    def review() -> Turn:
        assert ads_shown(api, session_id) == []
        return turn(
            calls=[("see", {"what": "finished_ad", "ad": 1, "scene": None, "number": None})]
        )

    fake_model.respond(
        "produce",
        turn(calls=[("assemble_ad", {})]),
        review,
        turn(
            calls=[
                ("set_cut_windows", {"windows": [{"scene": 1, "start": 0, "length": 2.5}]}),
                ("assemble_ad", {}),
            ]
        ),
        turn(says="I tightened the opening cut. Here is your ad."),
    )

    say("Put the ad together")

    first, revised = ads()
    assert first.file != revised.file
    (message,) = ads_shown(api, session_id)
    (video,) = message["attachments"]
    assert served(video["url"], settings) == read(revised.file)


@pytest.mark.parametrize("failed_at", ["looking", "rejoining"])
def test_the_first_join_is_shown_if_its_review_fails(
    api: APIClient,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
    session_id: str,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    failed_at: str,
) -> None:
    def frames_unavailable(*args: Any, **kwargs: Any) -> None:
        raise OSError("Video frames could not be read")

    def join_failed(*args: Any, **kwargs: Any) -> None:
        raise assembly.AssemblyFailed("The revised render failed")

    def look() -> Turn:
        assert ads_shown(api, session_id) == []
        if failed_at == "looking":
            monkeypatch.setattr(clip_judge, "cut_frames", frames_unavailable)
        return turn(
            calls=[("see", {"what": "finished_ad", "ad": 1, "scene": None, "number": None})]
        )

    fake_model.respond("produce", turn(calls=[("assemble_ad", {})]), look)
    if failed_at == "rejoining":

        def rejoin() -> Turn:
            monkeypatch.setattr(assembly, "join", join_failed)
            return turn(
                calls=[
                    ("set_cut_windows", {"windows": [{"scene": 1, "start": 0, "length": 2.5}]}),
                    ("assemble_ad", {}),
                ]
            )

        fake_model.respond("produce", rejoin)
    fake_model.respond("produce", turn(says="Here is the finished ad."))

    say("Put the ad together")

    (first,) = ads()
    (message,) = ads_shown(api, session_id)
    (video,) = message["attachments"]
    assert served(video["url"], settings) == read(first.file)
    assert any(
        level == "problem"
        and ("Could not read frames" if failed_at == "looking" else "The revised render failed")
        in text
        for level, text in recorded(api, session_id)
    )


def test_the_first_join_is_shown_if_the_worker_cannot_start_its_look(
    api: APIClient,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
    session_id: str,
    settings: Settings,
) -> None:
    def interrupted() -> Turn:
        assert ads_shown(api, session_id) == []
        raise RuntimeError("The worker could not start its look at the ad")

    fake_model.respond("produce", turn(calls=[("assemble_ad", {})]), interrupted)
    say("Put the ad together")

    (first,) = ads()
    (message,) = ads_shown(api, session_id)
    (video,) = message["attachments"]
    assert served(video["url"], settings) == read(first.file)


def test_an_ad_ffmpeg_cant_put_together_is_handed_back_as_a_failure_and_leaves_no_ad(
    api: APIClient,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, str] | None] = []

    def ffmpeg_fails(*arguments: str) -> None:
        seen.append(_line(api, session_id))
        raise assembly.AssemblyFailed("Output file #0 does not contain any stream")

    monkeypatch.setattr(assembly, "_ffmpeg", ffmpeg_fails)
    fake_model.respond(
        "produce",
        turn(calls=[("assemble_ad", {})]),
        turn(says="I couldn't put the ad together just now."),
    )

    say("Put the ad together")

    # A stated failure: the producer is told why, and ffmpeg's words are kept for the
    # developer.
    assert results_of("assemble_ad") == [
        "Failed: the clips and music couldn't be put together into the ad, as ffmpeg failed: "
        "Output file #0 does not contain any stream. Every clip and the music are kept. "
        "Assembling the same clips again fails the same way."
    ]
    assert any(
        "ffmpeg couldn't put the ad together" in text and "does not contain any stream" in text
        for _, text in recorded(api, session_id)
    )
    # No half-made ad is left, and none was shown; the producer carried on to tell the owner.
    assert ads() == []
    assert ads_shown(api, session_id) == []
    assert chat(api, session_id)[-1] == ("agent", "I couldn't put the ad together just now.")
    assert seen == [_step("Joining the ad")]
    assert _line(api, session_id) is None


def test_an_ad_that_takes_too_long_to_put_together_is_a_failure_a_later_try_may_clear(
    api: APIClient,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def too_slow(command: list[str], **_: Any) -> None:
        raise subprocess.TimeoutExpired(command, 60)

    monkeypatch.setattr(
        assembly,
        "subprocess",
        SimpleNamespace(run=too_slow, TimeoutExpired=subprocess.TimeoutExpired),
    )
    fake_model.respond(
        "produce",
        turn(calls=[("assemble_ad", {})]),
        turn(says="I couldn't put the ad together just now."),
    )

    say("Put the ad together")

    # Not said to fail the same way again: a slow machine may finish it next time.
    assert results_of("assemble_ad") == [
        "Failed: the clips and music couldn't be put together into the ad, as ffmpeg failed: "
        "ffprobe took over 60 seconds. Every clip and the music are kept."
    ]
    assert any("ffprobe took over 60 seconds" in text for _, text in recorded(api, session_id))
    assert ads() == []


def test_a_failed_loudness_measurement_keeps_the_ad_with_a_developer_notice(
    api: APIClient,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = subprocess.run

    def without_mix_measurement(arguments: list[str], **kwargs: Any) -> Any:
        if any(arg.endswith("/mix.mov") for arg in arguments) and any(
            "loudnorm" in arg for arg in arguments
        ):
            return subprocess.CompletedProcess(arguments, 1, "", "The loudness filter failed.")
        return run(arguments, **kwargs)

    monkeypatch.setattr(subprocess, "run", without_mix_measurement)

    assemble(fake_model, say, review=True)

    assert "Assembled the ad" in results_of("assemble_ad")[-1]
    assert len(ads_shown(api, session_id)) == 1
    assert any(
        "Kept the ad's mix at its original level" in text and "loudness filter failed" in text
        for _, text in recorded(api, session_id)
    )


def test_a_clip_plays_at_most_half_a_second_after_its_last_word(
    fake_model: FakeModel, checked: None, steps: HeldSteps, say: Callable[..., None]
) -> None:
    # She talks faster than the clips were planned for, so each ends on a silence, as
    # round 12's AeroPress scene 3 stalled 1.6 s after her last word (#442).
    fake_model.words_per_second = 4.0
    fake_model.pause_seconds = 0.2
    finish(fake_model, steps, say)
    clips = list(ProducedItem.objects.filter(kind="clip").order_by("scene__number"))
    last_words = [
        ProducedItem.objects.get(kind="transcript", made_from=clip).words[-1]["end"]
        for clip in clips
    ]

    assemble(fake_model, say)

    (ad,) = ads()
    kept_after = [
        round(cut["clip_end"] - last, 3) for cut, last in zip(ad.cuts, last_words, strict=True)
    ]
    assert kept_after == [assembly.AFTER_LAST_WORD_SECONDS] * len(clips)
    assert [cut["voice_clip_end"] for cut in ad.cuts] == [cut["clip_end"] for cut in ad.cuts]
    assert ad.seconds is not None
    assert ad.seconds < sum(clip.seconds or 0 for clip in clips) + END_CARD_SECONDS
    assert video(read(ad.file))[2] == pytest.approx(ad.seconds, abs=0.1)


def test_an_ad_made_before_clips_were_cut_after_their_last_word_is_made_again(
    fake_model: FakeModel, checked: None, steps: HeldSteps, say: Callable[..., None]
) -> None:
    fake_model.words_per_second = 4.0
    fake_model.pause_seconds = 0.2
    finish(fake_model, steps, say)
    clips = list(ProducedItem.objects.filter(kind="clip").order_by("scene__number"))
    assemble(fake_model, say)
    # As an ad assembled before #442 kept them: every clip whole.
    (old,) = ads()
    old.cuts = [
        {**cut, "clip_end": clip.seconds, "voice_clip_end": clip.seconds}
        for cut, clip in zip(old.cuts, clips, strict=True)
    ]
    old.save()

    assemble(fake_model, say)

    assert [ad.version for ad in ads()] == [1, 2]
    assert ads()[-1].cuts[0]["clip_end"] < (clips[0].seconds or 0)


def test_a_clip_whose_last_word_has_a_broken_time_plays_to_its_end_with_a_notice(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
    session_id: str,
) -> None:
    fake_model.words_per_second = 4.0
    fake_model.pause_seconds = 0.2
    finish(fake_model, steps, say)
    clips = list(ProducedItem.objects.filter(kind="clip").order_by("scene__number"))
    transcript = ProducedItem.objects.get(kind="transcript", made_from=clips[1])
    # Past the clip's end: a broken time, never a place to cut.
    broken = (clips[1].seconds or 0) + 5
    transcript.words = [*transcript.words[:-1], {**transcript.words[-1], "end": broken}]
    transcript.save()

    assemble(fake_model, say)

    (ad,) = ads()
    assert ad.cuts[1]["clip_end"] == clips[1].seconds
    assert ad.cuts[0]["clip_end"] < (clips[0].seconds or 0)
    assert any("Scene 2's clip plays to its end" in text for _, text in recorded(api, session_id))


def test_the_ad_isnt_assembled_while_a_scene_is_unfinished(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
    session_id: str,
) -> None:
    finish(fake_model, steps, say, clipped=(1, 2))

    assemble(fake_model, say)

    assert results_of("assemble_ad") == [
        "Refused: scene 3 isn't finished. Film it again or remove it with remove_scene, "
        "then assemble the ad. Nothing was done."
    ]
    assert ads() == []
    assert ads_shown(api, session_id) == []


def test_the_ad_isnt_assembled_before_it_is_planned(
    fake_model: FakeModel, page_read: str, say: Callable[..., None]
) -> None:
    assemble(fake_model, say)

    assert results_of("assemble_ad") == [
        "Refused: the ad hasn't been planned yet, and it is assembled from its scenes. Nothing "
        "was done."
    ]


def test_an_ad_already_assembled_is_handed_back_and_charges_nothing(
    api: APIClient,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
    session_id: str,
) -> None:
    assemble(fake_model, say, review=True)
    paid = paid_for()
    recorded_warnings = warnings_for_ad(Job.objects.get())

    assemble(fake_model, say)

    assert paid_for() == paid
    assert warnings_for_ad(Job.objects.get()) == recorded_warnings
    assert [ad.version for ad in ads()] == [1]
    assert len(ads_shown(api, session_id)) == 1
    answer = results_of("assemble_ad")[-1]
    assert answer.startswith("The ad was already assembled")
    assert "version 1, 18 seconds" in answer
    assert "0.2" in answer and "0.9" in answer
    assert "one world across the cuts" in answer


def test_an_unchanged_legacy_ad_is_mastered_once_when_joined_again(
    fake_model: FakeModel, finished: None, say: Callable[..., None]
) -> None:
    assemble(fake_model, say, review=True)
    (old,) = ads()
    # Versions saved before audio mastering have no record of it.
    ProducedItem.objects.filter(pk=old.pk).update(audio_mastering_attempted=False)

    assemble(fake_model, say)
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad (version 2,")
    assemble(fake_model, say)
    assert "already assembled" in results_of("assemble_ad")[-1]
    assert [ad.version for ad in ads()] == [1, 2]


def test_the_music_mix_is_kept_through_a_new_cut_and_can_reset(
    fake_model: FakeModel, finished: None, say: Callable[..., None]
) -> None:
    assemble(fake_model, say, review=True)
    choice = {
        "under_voice": 0.123456789,
        "alone": 0.8,
        "moments": [
            {"start": 8, "end": 9.5, "level": 0.6},
            {"start": 14, "end": 17, "level": 1.0},
        ],
    }
    fake_model.respond(
        "produce",
        turn(calls=[("assemble_ad", {"music_mix": choice})]),
        turn(says="Here's your ad!"),
    )
    say("Put the ad together with the music lower under the voice.")

    levels = "Music at 0.123456789 while someone talks and 0.8 alone, and 0.6 from second 8 to 9.5"
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad (version 2,")
    assert levels in results_of("assemble_ad")[-1]
    assert "1 from second 14 to 17." in results_of("assemble_ad")[-1]

    assemble(fake_model, say)
    assert "already assembled" in results_of("assemble_ad")[-1]
    assert levels in results_of("assemble_ad")[-1]

    fake_model.respond(
        "produce",
        turn(
            calls=[
                ("set_cut_windows", {"windows": [{"scene": 1, "start": 0, "length": 2.5}]}),
                ("assemble_ad", {}),
            ]
        ),
        turn(says="I've shortened the opening."),
    )
    say("Shorten the opening.")
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad (version 3,")
    assert levels in results_of("assemble_ad")[-1]
    assert "1 from second 14 to 15.5." in results_of("assemble_ad")[-1]

    fake_model.respond(
        "produce",
        turn(calls=[("assemble_ad", {"music_mix": "reset"})]),
        turn(says="I've reset the music levels."),
    )
    say("Put the music back to the starting levels.")
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad (version 4,")
    assert "Music at 0.2 while someone talks and 0.9 alone." in results_of("assemble_ad")[-1]


@pytest.mark.parametrize(
    ("choice", "fix"),
    [
        ({"under_voice": 1.1}, "choose a music level from 0 to 1"),
        (
            {"moments": [{"start": 16, "end": 19, "level": 0.4}]},
            "Choose a start and end between 0 and 18 seconds.",
        ),
        (
            {"moments": [{"start": 10, "end": 9, "level": 0.4}]},
            "Put the earlier second first.",
        ),
    ],
    ids=["out-of-range-level", "outside-the-ad", "end-before-start"],
)
def test_join_refuses_an_invalid_music_choice_with_a_fix(
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
    choice: dict[str, Any],
    fix: str,
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("assemble_ad", {"music_mix": choice})]),
        turn(says="I'll adjust the mix."),
    )
    say("Put the ad together with these music levels.")

    (refusal,) = results_of("assemble_ad")
    assert refusal.startswith("Refused:") and fix in refusal
    assert ads() == []


def test_the_music_plays_under_the_voice_and_is_cut_to_the_ads_length(
    fake_model: FakeModel, finished: None, say: Callable[..., None]
) -> None:
    assemble(fake_model, say)

    (ad,) = ads()
    # Music covers every whole scene clip and the end card.
    music = Job.objects.get().produced.get(kind="music")
    assert (ad.made_from, music.seconds) == (music, 15 + END_CARD_SECONDS)
    heard = read(ad.file)
    assert video(heard)[2] == pytest.approx(15.0 + END_CARD_SECONDS, abs=0.1)
    # The music is heard all the way through, and the voice is clearly louder than it while
    # someone talks; on the end card, where no one does, the music rises well above that.
    assert loudness(heard, "music", between=(0, 4.5)) > -40
    assert loudness(heard, "music", between=(4.5, 9)) > -40
    under = loudness(heard, "music", between=(1, 4))
    assert loudness(heard, "voice", between=(1, 4)) - under >= 10
    assert loudness(heard, "music", between=(15.6, 16.8)) >= under + 10


def test_the_ad_isnt_assembled_before_the_music_is_made(
    fake_model: FakeModel, checked: None, steps: HeldSteps, say: Callable[..., None]
) -> None:
    finish(fake_model, steps, say, music=False)

    assemble(fake_model, say)

    assert results_of("assemble_ad") == [
        "Refused: the music hasn't been made yet, and it plays through the ad. Create "
        "the music, then assemble the ad. Nothing was done."
    ]
    assert ads() == []


def test_new_music_gets_a_new_version_of_the_ad_and_the_old_one_is_kept(
    api: APIClient,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
    session_id: str,
) -> None:
    assemble(fake_model, say, review=True)
    fake_model.respond(
        "produce",
        turn(calls=[("create_music", {"mood": "calm piano"})]),
        turn(says="Calmer music's ready."),
    )
    say("Make the music calmer")

    assemble(fake_model, say)

    first, second = ads()
    upbeat, calm = Job.objects.get().produced.filter(kind="music").order_by("version")
    assert (first.made_from, second.made_from) == (upbeat, calm)
    # The same clips, cut the same way: only the music changed.
    assert second.cuts == first.cuts
    assert first.file != second.file
    assert len(ads_shown(api, session_id)) == 2
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad (version 2, 18 seconds)")


@pytest.mark.parametrize("legacy_rule", [None, "small_slip", "name"])
def test_the_captions_show_the_script_in_time_with_the_voice(
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    legacy_rule: str | None,
) -> None:
    # Scene 1's line is heard a little differently from how it was written.
    fake_model.respond(
        "transcribe_line",
        {"text": "Meet the Stoneware Mug from Kiln and Co for your favourite tea."},
    )
    finish(fake_model, steps, say)

    if legacy_rule is not None:
        clip = ProducedItem.objects.get(kind="clip", scene__number=1)
        clip.ruling = {
            **(clip.ruling or {}),
            "word_check": {
                "verdict": "pass",
                "rule": legacy_rule,
                "caption_line": "Meet the Stonewear Mug and keep this old caption.",
            },
        }
        clip.save(update_fields=["ruling"])

    assemble(fake_model, say)

    (ad,) = ads()
    # Captions use the written script while their times follow the heard words.
    assert " ".join(each["text"] for each in ad.captions) == " ".join(
        Job.objects.get().scenes.order_by("number").values_list("line", flat=True)
    )
    assert ad.captions[0] == {"text": "Meet the Stoneware", "start": 0.0, "end": 1.5}
    scene_two = next(each for each in ad.captions if each["text"] == "Hand-thrown, holds 350")
    assert scene_two["start"] == 5.0
    assert drawn_in(read(ad.file), 7.0) == {"bottom"}

    card = api.get(f"/api/sessions/{session_id}/scenes/").json()[0]
    assert " ".join(caption["text"] for caption in card["versions"][-1]["captions"]) == (
        "Meet the Stoneware Mug from Kiln & Co for your favourite tea."
    )


def test_each_scenes_overlay_shows_along_the_top_while_that_scene_plays(
    fake_model: FakeModel, finished: None, say: Callable[..., None]
) -> None:
    assemble(fake_model, say)

    (ad,) = ads()
    assert [cut["overlay"] for cut in ad.cuts] == ["Kiln & Co", "", "$24.00"]
    heard = read(ad.file)
    # Scenes 1 and 3 have text along the top, scene 2 has none; the captions run along the
    # bottom throughout, and the middle of the picture is left alone.
    shows = [drawn_in(heard, middle) for middle in (2.0, 8.0, 13.0)]
    assert shows == [{"top", "bottom"}, {"bottom"}, {"top", "bottom"}]
    assert [colour_at(heard, middle) for middle in (2.0, 8.0, 13.0)] == ["red", "lime", "blue"]


def test_a_changed_overlay_gets_a_new_version_of_the_ad(
    fake_model: FakeModel, finished: None, say: Callable[..., None]
) -> None:
    assemble(fake_model, say)
    # No tool changes an overlay yet, so it is changed underneath the producer.
    Job.objects.get().scenes.filter(number=2).update(overlay="Dishwasher safe")

    assemble(fake_model, say)

    first, second = ads()
    assert [cut["overlay"] for cut in first.cuts] == ["Kiln & Co", "", "$24.00"]
    assert [cut["overlay"] for cut in second.cuts] == ["Kiln & Co", "Dishwasher safe", "$24.00"]
    assert drawn_in(read(second.file), 8.0) == {"top", "bottom"}


def _without_a_price() -> dict[str, Any]:
    """PLAN as the planner gives it when the shop owner asked to leave the price out: no
    line, overlay or end card says one."""
    plan = {**PLAN["plan"], "scenes": [dict(scene) for scene in PLAN["plan"]["scenes"]]}
    plan["scenes"][-1].update(
        line="Get your Stoneware Mug from Kiln & Co today for your favourite tea.", overlay=None
    )
    return {**PLAN, "plan": {**plan, "end_card_price": ""}}


def test_the_ad_ends_on_its_end_card_held_for_its_seconds_after_the_last_scene(
    fake_model: FakeModel, finished: None, say: Callable[..., None]
) -> None:
    assemble(fake_model, say)

    (ad,) = ads()
    job = Job.objects.get()
    photo = photos_for_ad(job).get(shows_product_colour=True).file
    # The card's parts, made from what the app knows: the photo, the product's name as the
    # headline, the plan's price and line, and the link's website as the shop line, in
    # near-black. The rest are empty until the owner or the planner fills them.
    assert ad.end_card == {
        "start": 15.0,
        "end": 15.0 + END_CARD_SECONDS,
        "file": photo,
        "card": CardParts.of(
            {
                PartKind.PHOTO: {"file": photo},
                PartKind.HEADLINE: {"text": "Stoneware Mug"},
                PartKind.PRICE: {"text": "$24.00"},
                PartKind.SMALL_LINE: {"text": "Hand-thrown, holds 350 ml, dishwasher safe."},
                PartKind.SHOP_LINE: {"text": assembly.website_of(job.product.product_url)},
            }
        ).record(),
    }
    assert END_CARD_SECONDS == 3
    shown = read(ad.file)
    # Held from the last scene's end to the ad's end.
    assert shows_the_end_card(shown, 15.1) and shows_the_end_card(shown, 17.9)
    assert not shows_the_end_card(shown, 14.5)
    assert "the end card from 15 to 18" in results_of("assemble_ad")[0]


@pytest.mark.parametrize("the_plan", [plan_for_scenes(_without_a_price(), seconds=5)])
@pytest.mark.parametrize("finished", [_without_a_price()], indirect=True)
def test_the_end_card_shows_no_price_when_the_plan_has_none(
    fake_model: FakeModel, finished: None, say: Callable[..., None]
) -> None:
    assemble(fake_model, say)

    (ad,) = ads()
    assert ad.end_card is not None
    card = CardParts.model_validate(ad.end_card["card"])
    assert (card.part(PartKind.SMALL_LINE), card.part(PartKind.PRICE)) == (
        Part(kind=PartKind.SMALL_LINE, text="Hand-thrown, holds 350 ml, dishwasher safe."),
        Part(kind=PartKind.PRICE),
    )
    drawn = [words.text for words in assembly.end_card_layout(card).words]
    assert "$24.00" not in drawn and "Stoneware Mug" in drawn


def test_an_ad_made_before_end_cards_is_made_again_with_one(
    fake_model: FakeModel, finished: None, say: Callable[..., None]
) -> None:
    assemble(fake_model, say)
    ProducedItem.objects.filter(kind="finished_ad").update(end_card=None)

    assemble(fake_model, say)

    old, new = ads()
    assert (old.end_card, new.end_card is not None) == (None, True)


def price_of(ad: ProducedItem) -> str:
    part = CardParts.model_validate((ad.end_card or {})["card"]).part(PartKind.PRICE)
    assert part is not None
    return part.text


def test_a_changed_end_card_gets_a_new_version_of_the_ad(
    fake_model: FakeModel, finished: None, say: Callable[..., None]
) -> None:
    assemble(fake_model, say)
    Job.objects.update(end_card_price="")

    assemble(fake_model, say)

    first, second = ads()
    assert (price_of(first), price_of(second)) == ("$24.00", "")
    assert second.cuts == first.cuts


def kept_card(job: Job) -> CardParts:
    """The job's end card as the next join would draw it, kept on the job."""
    card = end_card_parts(job)
    Job.objects.filter(pk=job.pk).update(end_card=card.record())
    return card


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda card: card.model_copy(update={"accent": "#1f4a39"}), id="accent"),
        pytest.param(
            lambda card: card.model_copy(update={"parts": tuple(reversed(card.parts))}),
            id="order",
        ),
        pytest.param(
            lambda card: card.model_copy(
                update={
                    "parts": tuple(
                        part.model_copy(update={"size": Size.LARGE}) for part in card.parts
                    )
                }
            ),
            id="size",
        ),
        pytest.param(lambda card: card.without_file(card.parts[0].file), id="photo"),
    ],
)
def test_any_change_to_the_kept_end_card_gets_a_new_version_and_none_reuses_the_old(
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
    change: Callable[[CardParts], CardParts],
) -> None:
    card = kept_card(Job.objects.get())
    assemble(fake_model, say)
    assemble(fake_model, say)
    assert len(ads()) == 1

    Job.objects.update(end_card=change(card).record())
    assemble(fake_model, say)

    first, second = ads()
    assert first.end_card is not None and second.end_card is not None
    assert (first.end_card["card"], second.end_card["card"]) == (
        card.record(),
        change(card).record(),
    )
    assert second.cuts == first.cuts and second.file != first.file


def changed_photo(card: CardParts, file: str) -> dict[str, Any]:
    return card.model_copy(
        update={
            "parts": tuple(
                part.model_copy(update={"file": file}) if part.kind == PartKind.PHOTO else part
                for part in card.parts
            )
        }
    ).record()


def test_an_end_card_photo_that_isnt_a_picture_is_left_off_and_says_so(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
) -> None:
    # The card's photo is a file that can't be read as a picture.
    broken = save("broken.png", b"not a picture")
    Job.objects.update(end_card=changed_photo(end_card_parts(Job.objects.get()), broken))

    assemble(fake_model, say)

    (ad,) = ads()
    assert ad.end_card is not None and ad.end_card["file"] == ""
    # The finished ad keeps the card it was asked to draw, so the next join compares it.
    kept = CardParts.model_validate(ad.end_card["card"]).part(PartKind.PHOTO)
    assert kept is not None and kept.file == broken
    assert video(read(ad.file))[2] == pytest.approx(15 + END_CARD_SECONDS, abs=0.1)
    assert any(
        level == "problem" and "end card's photo couldn't be drawn" in text
        for level, text in recorded(api, session_id)
    )


def test_an_end_card_with_no_usable_photo_is_drawn_without_one_and_says_so(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
) -> None:
    # Every photo shows a stranger's face, so none may go on the card.
    Job.objects.get().product.photos.update(has_face=True)

    assemble(fake_model, say)

    (ad,) = ads()
    assert ad.end_card is not None and ad.end_card["file"] == ""
    assert video(read(ad.file))[2] == pytest.approx(15 + END_CARD_SECONDS, abs=0.1)
    # The side picker's boxes fill both photos, so no crop could leave the face out: said why.
    warnings = api.get(f"/api/sessions/{session_id}/warnings/").json()
    (said,) = [
        warning["text"]
        for warning in warnings
        if warning["kind"] == notices.END_CARD_WITHOUT_PHOTO.name
    ]
    assert "product photo 1: the product fills it" in said
    assert "product photo 2: the product fills it" in said


# The side picker's box around the product in a photo of a model wearing it: the middle of
# the photo, the face left out above it.
AROUND_THE_PRODUCT = {"left": 0.25, "top": 0.4, "right": 0.75, "bottom": 0.9}


def boxed_around_the_product(request: Any) -> dict[str, Any]:
    """The side picker's answer: a box around the product, not the face, in every photo."""
    numbers = [int(line.split()[1].rstrip(":")) for line in request.handoff.model_dump()["photos"]]
    return {
        "sides": [],
        "boxes": [{"photo": number, "box": AROUND_THE_PRODUCT} for number in numbers],
        "left_out": [],
    }


def every_photo_shows_a_face(*, side_picker_asked: bool) -> None:
    """Every page photo shows a stranger's face; the side picker's answer is kept for the ad
    when `side_picker_asked`, else it hasn't been asked yet."""
    job = Job.objects.get()
    job.product.photos.update(has_face=True)
    job.product.side_photos = None
    # The scene pictures asked it while the scenes were made; as if they hadn't.
    ModelCall.objects.filter(purpose="pick_side_photos").delete()
    if side_picker_asked:
        job.product.side_photos = {
            "answer": {
                "sides": [],
                "boxes": [{"photo": n, "box": AROUND_THE_PRODUCT} for n in (1, 2)],
                "left_out": [],
            }
        }
    job.product.save(update_fields=["side_photos"])


def crop_of(number: int) -> LibraryItem:
    return LibraryItem.objects.get(source={"came_from": "true_crop", "of": number})


def test_an_ad_whose_photos_all_show_a_face_ends_on_a_crop_of_one_around_the_product(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
) -> None:
    every_photo_shows_a_face(side_picker_asked=False)
    fake_model.answer_unscripted("pick_side_photos", boxed_around_the_product)
    asked_before = len(paid_for())

    assemble(fake_model, say)

    # The side picker is asked for the end card, once. Photo 1 (400 x 300) crops too small to
    # look sharp, so photo 2 (1600 x 1200) is cropped, and its crop checked for a face.
    made = paid_for()[asked_before:]
    assert made.count("pick_side_photos") == 1
    assert made.count("note_face") == 1
    (ad,) = ads()
    crop = crop_of(2)
    assert ad.end_card is not None and ad.end_card["file"] == crop.file
    # The crop is the photo's own pixels, cut around the product with a margin.
    with PIL.Image.open(io.BytesIO(read(crop.file))) as cut:
        assert cut.size == (928, 696)
        assert cut.getpixel((10, 10)) == (236, 229, 206)
    assert shows_the_end_card(read(ad.file), 15 + END_CARD_SECONDS / 2)
    texts = [text for _, text in recorded(api, session_id)]
    assert not any("could go on the end card" in text for text in texts)
    (cropped,) = [text for text in texts if "cropped" in text]
    assert "product photo 2" in cropped
    assert "product photo 1" in cropped and "too small" in cropped
    (kept,) = [
        w for w in warnings_for_ad(Job.objects.get()) if w["kind"] == "end_card_photo_cropped"
    ]
    assert kept["text"] == cropped


def test_the_side_pickers_kept_answer_crops_the_end_card_photo_with_no_second_call(
    fake_model: FakeModel, finished: None, say: Callable[..., None]
) -> None:
    every_photo_shows_a_face(side_picker_asked=True)
    asked_before = len(paid_for())

    assemble(fake_model, say)

    assert "pick_side_photos" not in paid_for()[asked_before:]
    (ad,) = ads()
    assert ad.end_card is not None and ad.end_card["file"] == crop_of(2).file


def test_a_crop_that_still_shows_a_face_is_not_used(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    finished: None,
    say: Callable[..., None],
) -> None:
    every_photo_shows_a_face(side_picker_asked=True)
    fake_model.respond("note_face", {"has_face": True})

    assemble(fake_model, say)

    (ad,) = ads()
    assert ad.end_card is not None and ad.end_card["file"] == ""
    (said,) = [text for _, text in recorded(api, session_id) if "could go on the end card" in text]
    assert "product photo 2: its crop still shows a face" in said
    assert "product photo 1: its crop is too small" in said
