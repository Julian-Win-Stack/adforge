"""The owner-notes run (evals/owner_notes): the shop owner's side of the chat, what a case
keeps, and how round 4's saved ads are read and replayed."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from adforge.file_store import read
from agents.models import ToolCall
from agents.plan_tools import OneAgentWritePlan
from chat.models import Message, Session
from evals.owner_notes.chat import SAY_YES, Chat, Notes, make_first_version, send_notes, since
from evals.owner_notes.provider import OwnerNotesProvider
from evals.owner_notes.record import record
from evals.owner_notes.saved_ads import SavedAd, SavedScene
from gateway.fake import COLOURS, FakeModel, turn
from gateway.gateway import use_model
from gateway.models import ModelCall
from jobs.models import Job, ProducedItem

from .conftest import (
    NO_CHOICES,
    READABLE,
    REVIEW_FIRST_AD,
    HeldSteps,
    a_video,
    checked_plan,
    colour_at,
    handoffs,
    picture,
)
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import (
    assemble_through_the_chat,
    checked,  # noqa: F401 (a fixture)
)
from .test_producer_picture_then_clip import assembled  # noqa: F401 (a fixture)
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import free_plan_from

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

NOTE_2 = "Scene 2 just sits there. The hand should turn the mug all the way round."
TURN = "The hand turns the mug all the way round."


def a_chat() -> Chat:
    return Chat(str(Session.objects.get().pk))


def test_a_case_sends_the_note_to_the_producer_and_keeps_what_was_made(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    assembled: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    tmp_path: Path,
) -> None:
    chat = a_chat()
    start = since(chat)
    filing = {
        "scene": 2,
        "instruction": TURN,
        "quotes": [NOTE_2],
        "new_asked_change": NOTE_2,
        "product_looks_wrong": False,
    }
    scene = Job.objects.get().scenes.get(number=2)
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("transcribe_line", {"text": scene.line})
    fake_model.respond(
        "produce",
        turn(calls=[("file_scene_change", filing), draw(2, description=TURN)]),
        turn(says="I'm fixing scene 2."),
        turn(calls=[film(2, description=TURN, owner_asked=True)]),
        turn(says="I'm filming the revised scene."),
        turn(calls=[keep(2), ("assemble_ad", {})]),
        turn(says="Scene 2 is fixed."),
    )

    turned = send_notes(chat, Notes([NOTE_2]))
    kept = record(chat, start, turned, {"id": "mug-turn", "ad": "mug", "wants": "a turn"}, tmp_path)

    assert turned.sent == [NOTE_2]
    assert turned.error == ""
    assert [(call["tool"], call["arguments"]) for call in kept["tool_calls"]][0] == (
        "file_scene_change",
        filing,
    )
    assert NOTE_2 in str(handoffs("produce")[-1])
    assert TURN in handoffs("make_broll_clip")[-1]["prompt"]
    assert {"draw_scene_picture", "film", "keep_clip"} <= {
        call["tool"] for call in kept["tool_calls"]
    }
    assert "plans" not in kept
    assert json.loads((tmp_path / "record.json").read_text())["sent"] == turned.sent
    text = (tmp_path / "chat.md").read_text()
    assert f"**OWNER:** {NOTE_2}" in text
    assert "Fix plans" not in text


def test_a_scripted_yes_is_typed_as_the_shop_owners_message(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    assembled: ProducedItem,  # noqa: F811
    steps: HeldSteps,
) -> None:
    chat = a_chat()
    fake_model.respond("produce", turn(says="Great."))

    turned = send_notes(chat, Notes([], turns=["yes"]))

    assert turned.sent == [SAY_YES]
    assert Message.objects.filter(role="user").last().text == SAY_YES  # type: ignore[union-attr]


def test_a_crash_is_kept_as_the_cases_error(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    assembled: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = a_chat()

    def broken(*_: object) -> None:
        raise RuntimeError("the producer fell over")

    monkeypatch.setattr(chat, "say", broken)
    turned = send_notes(chat, Notes([NOTE_2]))

    assert turned.error == "RuntimeError: the producer fell over"
    assert Message.objects.filter(text=NOTE_2).count() == 0


def saved_round_4(root: Path) -> Path:
    """A round 4 folder with one ad: a talking scene, then a B-roll scene with a need."""
    (root / "grades.md").write_text(
        "## #8 Toilet cleaner: Molly's Suds Cleaner (https://shop.test/cleaner)\n"
        "## N5 Le Duo: L'ange Le Duo (https://shop.test/le-duo)\n"
    )
    (root / "owner-answers.txt").write_text("#8 [msg4 stock?] -> It's in stock.\n")
    talking = root / "8-toilet-cleaner" / "scene-1-talking"
    broll = root / "8-toilet-cleaner" / "scene-2"
    for folder in (talking, broll):
        folder.mkdir(parents=True)
        (folder / "start-picture.png").write_bytes(folder.name.encode())
        (folder / "clip.mp4").write_bytes(b"clip of " + folder.name.encode())
    (talking / "inputs.txt").write_text(
        "PRODUCT: 8\nSCENE: 1\nLINE: Rings again?\nSHOWS: \nNEEDS: []\n"
    )
    (broll / "inputs.txt").write_text(
        "PRODUCT: 8\nSCENE: 2\nLINE: It fights rings.\nSHOWS: A brush scrubs the ring.\n"
        "BROLL_KIND: does a job\nPERSON_SHOWN: no face\nUSAGE: Scrub.\nRESULT: the ring gone\n"
        "NEEDS: [{'what': 'the gel', 'photos': [2, 7]}]\n\n[step 5 starting_picture finished] \n"
        "PICTURE PROMPT: A white toilet.\nPROMPT REASON: Shows the ring.\n"
        "MOTION PROMPT: The brush scrubs the ring once.\n"
    )
    return root


def a_round_4_of(job: Job, folder: Path) -> SavedAd:
    """The planned job's ad as round 4 would have saved it: a picture of its own for each
    scene, and a yellow clip, the colour the fake makes last."""
    maker = FakeModel()
    made = [
        maker.submit_broll(
            starting_picture=None,
            example_pictures=[],
            seconds=6,
            prompt="r4",
            prompt_enhancement=False,
        )
        for _ in COLOURS
    ]
    yellow = maker.download(url=maker.status(video_id=made[-1]).video_url or "")
    scenes = []
    for scene in job.scenes.order_by("number"):
        saved = folder / f"scene-{scene.number}"
        saved.mkdir(parents=True)
        (saved / "start-picture.png").write_bytes(picture(720, 1280, (scene.number * 60, 9, 9)))
        (saved / "clip.mp4").write_bytes(yellow)
        scenes.append(SavedScene(scene.number, scene.line, shows=scene.shows, folder=saved))
    return SavedAd("mug", folder, "mug", "https://shop.test/mug", [], scenes)


def test_the_first_version_is_made_from_round_4s_pictures_and_clips(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    tmp_path: Path,
) -> None:
    ad = a_round_4_of(Job.objects.get(), tmp_path / "round-4")

    with use_model(OwnerNotesProvider(ad, real=fake_model, fake=fake_model)):
        assemble_through_the_chat(fake_model, steps, say)

    made = ProducedItem.objects.filter(scene__number=2)
    # The direct Producer replays the actual saved media.
    assert read(made.get(kind=ProducedItem.Kind.STARTING_PICTURE).file) == ad.scene(2).picture
    # The fake's own clips for the talking scenes are red and lime.
    assert colour_at(read(made.get(kind=ProducedItem.Kind.CLIP).file), 1.0) == "yellow"


@pytest.mark.parametrize("shows", ["", "The product rests on the counter."])
def test_round_4_short_speech_survives_write_plan_and_films_the_saved_take(
    fake_model: FakeModel, shampoo_page_url: str, steps: HeldSteps, tmp_path: Path, shows: str
) -> None:
    line = "Rings again?"
    saved = SavedScene(1, line, shows=shows, folder=tmp_path)
    (tmp_path / "start-picture.png").write_bytes(picture(720, 1280, (223, 22, 99)))
    (tmp_path / "clip.mp4").write_bytes(a_video(160, 284, sound=True, seconds=5))
    ad = SavedAd("8", tmp_path, "Round 4 product", shampoo_page_url, [], [saved])
    submitted = free_plan_from(
        checked_plan(
            scenes=[
                {
                    "on_screen": "product",
                    "starts_from": "drawn",
                    "sound": "music",
                    "seconds": 5,
                    "shows": "The product on the counter.",
                }
            ],
            person=None,
            voice=None,
            product_colour=None,
            product_photos=[1],
        )
    )
    for box in ("message", "place", "riskiest_shot", "product_container"):
        del submitted[box]
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": ad.url, "target_seconds": None})]),
        turn(calls=[("write_plan", submitted)]),
        turn(calls=[("create_person", {})]),
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
        turn(calls=[("create_music", {"mood": "Light acoustic guitar"})]),
        turn(calls=[draw()]),
        turn(says="I'm making the scene."),
        turn(calls=[film(seconds=5, product_movement="")]),
        turn(says="I'm filming the scene."),
        turn(calls=[keep(1, key_moment_seconds=None), ("assemble_ad", {})]),
        turn(calls=[REVIEW_FIRST_AD]),
        turn(says="Here is your ad."),
    )
    provider = OwnerNotesProvider(ad, real=fake_model, fake=fake_model)
    with provider.replay_first_version():
        make_first_version(Chat(), ad, most_rounds=3)

    write_plan = ToolCall.objects.get(tool="write_plan")
    assert write_plan.answer == "made"
    assert "message" not in write_plan.arguments
    assert "hands" not in write_plan.arguments["scenes"][0]
    job = Job.objects.get()
    assert "plan_detail" not in (job.chosen_plan or {})
    scene = job.scenes.get()
    assert scene.line == line
    assert scene.key_moment_seconds is None
    assert scene.product_setting == scene.distance == scene.product_motion == ""
    assert job.cast and job.cast[0]["voice"]
    assert bool(job.cast[0]["looks"]) is saved.talking
    assert read(job.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE).file) == saved.picture
    assert read(job.produced.get(kind=ProducedItem.Kind.CLIP).file) == saved.clip
    filmed = job.model_calls.get(purpose="make_broll_clip")
    assert filmed.outcome == ModelCall.Outcome.SUCCEEDED
    assert filmed.output == {"video_id": "round4-1"}
    assert filmed.tool_call is not None and filmed.tool_call.tool == "film"
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()


def test_round_4_can_replay_a_visible_presenter_with_off_camera_speech(
    tmp_path: Path, fake_model: FakeModel
) -> None:
    scene = SavedScene(1, "It sits here.", shows="She holds it.", person_shown="has face")
    ad = SavedAd("8", tmp_path, "Round 4 product", "https://shop.test/mug", [], [scene])
    provider = OwnerNotesProvider(ad, real=fake_model, fake=fake_model)
    proposed = {
        "idea": "Show where it fits.",
        "product_photos": [],
        "music_mood": "Quiet guitar",
        "cast": [{"name": "Nina", "looks": "Dark curls", "gender": "woman", "voice": "Soft"}],
    }

    with provider.replay_first_version():
        written = OneAgentWritePlan.model_validate(provider._replay_plan(proposed))

    [shot] = written.scenes
    [presenter, narrator] = written.cast
    assert shot.shows == scene.shows and shot.line == scene.line
    assert shot.product_motion is None
    assert presenter.name == "Nina"
    assert shot.people == [presenter.name] and shot.speaker == narrator.name
    assert (presenter.looks, narrator.voice) == ("Dark curls", "Soft")
    assert shot.for_storage().sound == "voice_over"
