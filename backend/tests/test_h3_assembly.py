"""H3 clips play whole with their own sound and captions from the written script."""

from collections.abc import Callable
from inspect import getdoc
from pathlib import Path

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from agents.one_agent_guidance import TOOLS
from agents.producer_versions import AssembleAd
from chat.models import Session
from gateway.fake import FakeModel, turn
from jobs import assembly
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.pace import END_CARD_SECONDS

from .conftest import chat, loudness, results_of, video
from .test_assembly import clip, music


def test_planned_cuts_keep_their_sound_in_order() -> None:
    cuts = assembly.planned_cuts([(1, 11, 8.5, "First"), (2, 12, 10.0, "")])

    assert cuts == [
        assembly.Cut(1, 11, 0.0, 8.5, 0.0, 8.5, "First", 0.0, 8.5, 0.0, 8.5),
        assembly.Cut(2, 12, 0.0, 10.0, 8.5, 18.5, "", 0.0, 10.0, 8.5, 18.5),
    ]


@pytest.mark.django_db(transaction=True)
def test_the_producer_is_told_the_assembly_contract_without_retired_cuts(
    fake_model: FakeModel, say: Callable[..., None], session_id: str
) -> None:
    Job.start(Session.objects.get(pk=session_id))
    fake_model.respond("produce", turn(says="I can put your ad together."))

    say("How do you put the ad together?")

    offered = next(tool for tool in fake_model.turns_taken[0].tools if tool.name == "assemble_ad")
    assert offered.description == f"{getdoc(AssembleAd)}\n\n{TOOLS['assemble_ad']}"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("missing_transcript", [False, True])
def test_the_chat_assembles_clips_and_written_captions(
    fake_model: FakeModel,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    tmp_path: Path,
    missing_transcript: bool,
) -> None:
    job = Job.start(Session.objects.get(pk=session_id))
    made = []
    for number, (line, heard, seconds) in enumerate(
        [("Show our mug.", "Show your mug.", 5.0), ("Get it today.", "Get it today.", 6.0)],
        1,
    ):
        scene = job.scenes.create(
            number=number,
            line=line,
            kind=Scene.Kind.TALKING if number == 1 else Scene.Kind.BROLL,
            shows="She shows the mug.",
            status=Scene.Status.FINISHED,
        )
        call = ToolCall.objects.create(
            session_id=session_id,
            job=job,
            agent="producer",
            tool="start_scene_agent",
            call_id=str(number),
            arguments={},
            finished_at=timezone.now(),
        )
        step = scene.steps.create(
            tool_call=call,
            kind=SceneStep.Kind.CLIP,
            status=SceneStep.Status.FINISHED,
            **SceneStep.snapshot(scene),
        )
        path = clip(tmp_path, f"scene-{number}", seconds=seconds)
        made_clip = scene.produced.create(
            job=job,
            step=step,
            kind=ProducedItem.Kind.CLIP,
            version=1,
            file=file_store.save(path.name, path.read_bytes()),
            seconds=seconds,
        )
        made.append(made_clip)
        if missing_transcript and number == 2:
            continue
        transcript_step = scene.steps.create(
            tool_call=call,
            kind=SceneStep.Kind.TRANSCRIPT,
            status=SceneStep.Status.FINISHED,
            **SceneStep.snapshot(scene),
        )
        scene.produced.create(
            job=job,
            step=transcript_step,
            kind=ProducedItem.Kind.TRANSCRIPT,
            version=1,
            made_from=made_clip,
            text=heard,
            words=[
                # The ad's first word comes within 0.3 s, so no opening silence is cut, and
                # each last word ends within half a second of its clip's end, so none is cut
                # after it either.
                {"text": word, "start": lead + at * 1.5, "end": lead + 1.5 + at * 1.5}
                for lead in [0.2 if number == 1 else 1.0]
                for at, word in enumerate(heard.split())
            ],
        )
    # Music for the two clips and the end card, as music_seconds asks for.
    music_path = music(tmp_path, seconds=11 + END_CARD_SECONDS)
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        version=1,
        file=file_store.save("music.wav", music_path.read_bytes()),
        seconds=11 + END_CARD_SECONDS,
    )
    fake_model.respond("produce", turn(calls=[("assemble_ad", {})]), turn(says="Here's your ad."))

    say("Put the ad together")

    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    # The two clips, then the end card.
    assert ad.seconds == 11 + END_CARD_SECONDS
    assert [cut["clip"] for cut in ad.cuts] == [item.pk for item in made]
    assert [(cut["clip_start"], cut["clip_end"]) for cut in ad.cuts] == [(0, 5), (0, 6)]
    assert [(cut["voice_start"], cut["voice_end"]) for cut in ad.cuts] == [(0, 5), (5, 11)]
    expected = [
        {"text": "Show our mug.", "start": 0.2, "end": 4.7},
        {"text": "Get it today.", "start": 6.0, "end": 10.5},
    ]
    assert ad.captions == (expected[:1] if missing_transcript else expected)
    # The sidebar plays each original clip from zero, with the same written captions.
    cards = api.get(f"/api/sessions/{session_id}/scenes/").json()
    assert cards[0]["versions"][0]["captions"] == expected[:1]
    assert cards[1]["versions"][0]["captions"] == (
        [] if missing_transcript else [{"text": "Get it today.", "start": 1.0, "end": 5.5}]
    )
    data = file_store.read(ad.file)
    assert video(data)[2] == pytest.approx(11 + END_CARD_SECONDS, abs=0.1)
    for start, end in [(0.2, 0.8), (5.2, 5.8), (10.2, 10.8)]:
        assert loudness(data, "voice", between=(start, end)) > -40
        assert loudness(data, "music", between=(start, end)) > -40
    # The relative rise from 0.2 to 0.9 survives normalization. Music rises in the pause
    # when the transcript shows the gap, and always on the end card.
    under = loudness(data, "music", between=(2, 3))
    # The voice is clearly louder than the music under it.
    assert loudness(data, "voice", between=(2, 3)) - under >= 10
    alone = loudness(data, "music", between=(11.6, 10.8 + END_CARD_SECONDS))
    assert alone == pytest.approx(under + 13, abs=1)
    pause = loudness(data, "music", between=(5.3, 5.7))
    assert pause == pytest.approx(under if missing_transcript else alone, abs=1)
    assert (
        "each clip with its own sound, up to 0.5 seconds after its last word"
        in results_of("assemble_ad")[-1]
    )
    assert "over the end" not in results_of("assemble_ad")[-1]
    assert chat(api, session_id)[-1] == ("agent", "Here's your ad.")
    # Editing the scene while its replacement is pending must not relabel an old clip.
    job.scenes.filter(number=1).update(line="A different line for the next clip.")
    cards = api.get(f"/api/sessions/{session_id}/scenes/").json()
    assert cards[0]["versions"][0]["captions"] == expected[:1]
