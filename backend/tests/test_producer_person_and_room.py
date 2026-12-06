"""Owner changes to a saved presenter's look, voice, and the scenes' rooms."""

from collections.abc import Callable
from dataclasses import asdict
from typing import Any

import pytest
from django.db.models.signals import post_save

from adforge import file_store
from agents.models import ToolCall
from agents.producer_versions import assembly_inputs
from agents.tasks import restart_dead_producers
from chat import messages
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, turn
from jobs import stale, work
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.pace import h3_clip_seconds
from jobs.work import place_of

from .archived_cards import edit_scene_fields, file_change
from .conftest import (
    MUG_FRONT,
    NO_CHOICES,
    PLAN,
    HeldSteps,
    broll,
    facts_ok,
    given_to_the_producer,
    handoffs,
    paid_for,
    photo,
    producer_turns,
    results_of,
)
from .legacy_ads import archived_broll_checked, save_legacy_ad  # noqa: F401
from .legacy_records import legacy_clip_of_scene_2
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import (
    checked,  # noqa: F401 (a fixture)
    run,
)
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

Say = Callable[..., None]


def answer_of(tool: str) -> str:
    """What the newest call of `tool` handed back."""
    call = ToolCall.objects.filter(tool=tool).last()
    assert call is not None, f"{tool} was called"
    return call.result


def owner_says(fake_model: FakeModel, say: Say, text: str, *calls: tuple[str, Any]) -> None:
    """The shop owner sends `text`; the producer makes `calls` in one turn, then replies."""
    fake_model.respond("produce", turn(calls=list(calls)), turn(says="Done."))
    say(text)


def stale_by_scene() -> list[list[SceneStep.Kind]]:
    return [stale.stale_steps(scene) for scene in Scene.objects.order_by("number")]


# --- "A man": the person made again ------------------------------------------------------------

LOOKS = "A carpenter in his forties with a short grey beard, in a denim shirt."
VOICE = "A calm, low man's voice in his forties with a slight northern accent."
ASKED = "The shop owner wants a man; keep him friendly and plainly dressed."


def test_a_man_remakes_the_look_and_voice_with_the_instruction_and_marks_what_shows_them_stale(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Say,
) -> None:
    paid_before = len(paid_for())
    audio_before = set(
        shown.job.produced.filter(kind__in=["voice", "line_audio"]).values_list("pk", flat=True)
    )
    owner_says(
        fake_model,
        say,
        "Make it a man.",
        (
            "remake_person",
            {
                "remake": "both",
                "gender": "man",
                "looks": LOOKS,
                "voice": VOICE,
                "instruction": ASKED,
            },
        ),
    )

    # Changing the voice asks for approval before changing the presenter.
    quote = ToolCall.objects.filter(tool="remake_person").latest("pk")
    assert "$" not in quote.result
    assert len(paid_for()) == paid_before
    owner_says(
        fake_model,
        say,
        "Yes, change the voice",
        (
            "remake_person",
            {
                "remake": "both",
                "gender": "man",
                "looks": LOOKS,
                "voice": VOICE,
                "instruction": ASKED,
                "approval": quote.pk,
                "confirmation": "Yes, change the voice",
            },
        ),
    )
    assert paid_for()[paid_before:] == ["draw_person"]
    job = Job.objects.get()
    assert job.person_gender == "man"
    assert job.person_voice == f"{VOICE}. {ASKED}"
    portrait = job.produced.get(kind="portrait", version=2)
    drawn = handoffs("draw_person")[-1]["prompt"]
    assert all(part in drawn for part in ("man", LOOKS, ASKED))
    assert Attachment.objects.filter(file=portrait.file, kind="picture").exists()
    audio_after = set(
        job.produced.filter(kind__in=["voice", "line_audio"]).values_list("pk", flat=True)
    )
    assert audio_after == audio_before
    assert not Attachment.objects.filter(kind="sound").exists()
    assert stale_by_scene() == [
        ["starting_picture", "clip"],
        ["clip"],
        ["starting_picture", "clip"],
    ]
    assert not job.scenes.filter(status="finished").exists()
    assert steps.held == []

    # The Producer sees the new portrait directly.
    owner_says(
        fake_model,
        say,
        "Go on",
        ("see", {"scene": None, "what": "person", "number": None}),
    )
    seen = next(
        each
        for each in reversed(given_to_the_producer(producer_turns()))
        if each.get("tool") == "see"
    )
    assert seen["pictures"] == [
        {"label": "The presenter's portrait, version 2", "key": portrait.file}
    ]

    # New filming uses the new portrait and agreed voice words.
    make_scene_clips(fake_model, steps, say, (1,))
    clip = job.produced.filter(kind="clip", scene__number=1).latest("version")
    assert clip.picture is not None and clip.picture.sent is not None
    assert portrait.file in [photo["file"] for photo in clip.picture.sent["photos"]]
    assert VOICE in handoffs("make_broll_clip")[-1]["prompt"]
    assert stale.stale_steps(Scene.objects.get(number=1)) == []


def test_an_owner_photo_remakes_the_presenter_after_the_existing_refilm_quote(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Say,
) -> None:
    old_portrait = Job.objects.get().produced.get(kind="portrait")
    paid_before = len(paid_for())
    proposal = {
        "remake": "both",
        "photo": 1,
        "voice": VOICE,
    }
    fake_model.respond(
        "produce",
        turn(calls=[("remake_person", proposal)]),
        turn(says="Please confirm you want me to refilm it."),
    )
    say("Use the person in this photo and give her a lower voice.", ("person.png", MUG_FRONT))
    quote = ToolCall.objects.filter(tool="remake_person").latest("pk")
    assert "$" not in quote.result
    assert len(paid_for()) == paid_before
    assert Job.objects.get().produced.filter(kind="portrait").latest("version") == old_portrait

    owner_says(
        fake_model,
        say,
        "Yes, please refilm it.",
        (
            "remake_person",
            {**proposal, "approval": quote.pk, "confirmation": "Yes, please refilm it."},
        ),
    )
    job = Job.objects.get()
    portrait = job.produced.filter(kind="portrait").latest("version")
    owner_photo = messages.owner_photos(Session.objects.get())[1].file
    assert portrait != old_portrait
    assert portrait.file == owner_photo
    assert len(paid_for()) == paid_before
    assert stale_by_scene() == [
        ["starting_picture", "clip"],
        ["clip"],
        ["starting_picture", "clip"],
    ]
    assert steps.held == []

    make_scene_clips(fake_model, steps, say, (1,))
    clip = job.produced.filter(kind="clip", scene__number=1).latest("version")
    assert clip.picture is not None and clip.picture.sent is not None
    assert owner_photo in [photo["file"] for photo in clip.picture.sent["photos"]]


def test_an_owner_photo_changes_only_the_look_and_the_next_scene_uses_the_new_portrait(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Say,
) -> None:
    paid_before = len(paid_for())
    voice_before = Job.objects.get().person_voice
    fake_model.respond(
        "produce",
        turn(calls=[("remake_person", {"remake": "look", "photo": 1})]),
        turn(says="The scenes with the presenter need refilming. Shall I go ahead?"),
    )
    say("Use this person as the presenter.", ("person.png", MUG_FRONT))
    job = Job.objects.get()
    portrait = job.produced.filter(kind="portrait").latest("version")
    owner_photo = messages.owner_photos(Session.objects.get())[1].file
    assert (portrait.version, portrait.file) == (2, owner_photo)
    assert job.person_voice == voice_before
    assert len(paid_for()) == paid_before
    assert stale_by_scene() == [["starting_picture", "clip"], [], ["starting_picture", "clip"]]
    assert steps.held == []
    make_scene_clips(fake_model, steps, say, (1,))
    clip = job.produced.filter(kind="clip", scene__number=1).latest("version")
    assert clip.picture is not None and clip.picture.sent is not None
    assert owner_photo in [photo["file"] for photo in clip.picture.sent["photos"]]


@pytest.mark.parametrize(
    ("remake", "photo", "reason"),
    [
        ("look", 2, "owner photo 1"),
        ("look", 0, "owner photo 1"),
    ],
)
def test_a_photo_that_cant_be_used_for_a_remake_is_refused_before_any_paid_work(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
    remake: str,
    photo: int,
    reason: str,
) -> None:
    paid_before = len(paid_for())
    fake_model.respond(
        "produce",
        turn(calls=[("remake_person", {"remake": remake, "photo": photo})]),
        turn(says="Please correct the photo choice."),
    )
    say("Use this photo.", ("person.png", MUG_FRONT))
    assert answer_of("remake_person").startswith("Refused:")
    assert reason in answer_of("remake_person")
    assert len(paid_for()) == paid_before
    assert Job.objects.get().produced.filter(kind="portrait").count() == 1
    assert stale_by_scene() == [[], [], []]


def test_a_new_look_alone_keeps_voice_words_and_face_free_scene(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    paid_before = len(paid_for())
    voice_before = Job.objects.get().person_voice
    owner_says(
        fake_model,
        say,
        "Give her short hair.",
        ("remake_person", {"remake": "look", "instruction": "Short hair.", "voice": VOICE}),
    )

    assert paid_for()[paid_before:] == ["draw_person"]
    assert "pictures" not in handoffs("draw_person")[-1]
    assert "Only the look is remade, so the voice description was left out." in answer_of(
        "remake_person"
    )
    assert Job.objects.get().person_voice == voice_before
    every = ["starting_picture", "clip"]
    assert stale_by_scene() == [every, [], every]


@pytest.mark.parametrize("person_name", [None, "\t presenter "])
def test_a_new_gender_widens_a_look_remake_and_keeps_the_approved_change_on_restart(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
    session_id: str,
    person_name: str | None,
) -> None:
    paid_before = len(paid_for())
    job = shown.job
    spoken_clip = job.produced.filter(kind=ProducedItem.Kind.CLIP, scene__number=2).get()
    spoken_clip.sent = None  # This historical clip predates snapshots of its voice words.
    spoken_clip.save(update_fields=["sent"])
    assert spoken_clip.scene is not None
    assert work.clip_voice_is_current(spoken_clip.scene, spoken_clip)

    proposal = {"remake": "look", "gender": "man", "name": person_name}
    owner_says(fake_model, say, "Make it a man.", ("remake_person", proposal))

    quote = ToolCall.objects.filter(tool="remake_person").latest("pk")
    assert quote.result.startswith("voice-change-quote:v1 ")
    assert 'A new gender is seen and heard, so the remake is "both".' in quote.result
    assert Message.objects.filter(role=Message.Role.AGENT, text__contains="look and voice").exists()
    assert paid_for()[paid_before:] == []
    assert Job.objects.get().person_gender == "woman"

    reply = "Yes, change the look and voice."
    with (
        the_worker_stops(
            post_save,
            ToolCall,
            when=lambda call: "Changed the H3 person." in call.result,
            after_commit=True,
        ),
        pytest.raises(WorkerStopped),
    ):
        owner_says(
            fake_model,
            say,
            reply,
            ("remake_person", proposal | {"approval": quote.pk, "confirmation": reply}),
        )

    applied = ToolCall.objects.filter(tool="remake_person").latest("pk")
    answer = applied.result
    assert not applied.finished
    assert answer.startswith("voice-change-applied:v1 ")
    assert 'A new gender is seen and heard, so the remake is "both".' in answer
    the_producer_died(session_id)
    restart_dead_producers()
    applied.refresh_from_db()
    assert applied.finished
    assert applied.result == answer

    job.refresh_from_db()
    assert job.person_gender == "man"
    assert job.produced.filter(kind="portrait").latest("version").version == 2
    assert not job.scenes.filter(status="finished").exists()
    assert paid_for()[paid_before:] == ["draw_person"]
    assert not work.clip_voice_is_current(spoken_clip.scene, spoken_clip)


def test_a_remake_that_fails_leaves_the_plans_person_as_the_ad_shows_them(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    fake_model.respond("draw_person", ConnectionError("picture service down"))
    owner_says(
        fake_model, say, "Make her older.", ("remake_person", {"remake": "look", "looks": LOOKS})
    )

    assert answer_of("remake_person").startswith("Failed:")
    assert Job.objects.get().person_looks != LOOKS


def test_new_looks_are_left_out_of_an_approved_voice_remake(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    paid_before = len(paid_for())
    old_looks = shown.job.person_looks
    proposal = {"remake": "voice", "looks": LOOKS, "voice": VOICE}
    owner_says(fake_model, say, "Please change the voice.", ("remake_person", proposal))

    quote = ToolCall.objects.filter(tool="remake_person").latest("pk")
    assert quote.result.startswith("voice-change-quote:v1 ")
    assert "Only the voice is remade, so looks were left out." in quote.result
    assert Message.objects.filter(role=Message.Role.AGENT, text__contains="filming").exists()
    reply = "Yes, change the voice."
    owner_says(
        fake_model,
        say,
        reply,
        ("remake_person", proposal | {"approval": quote.pk, "confirmation": reply}),
    )
    answer = answer_of("remake_person")
    assert answer.startswith("voice-change-applied:v1 ")
    assert "Only the voice is remade, so looks were left out." in answer
    assert "Refused" not in answer
    job = Job.objects.get()
    assert job.person_looks == old_looks
    assert job.person_voice == VOICE
    assert paid_for()[paid_before:] == []


@pytest.mark.parametrize("unused_photo", [False, True])
def test_unchanged_presenter_voice_does_nothing_even_with_an_unused_photo(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
    unused_photo: bool,
) -> None:
    job = shown.job
    paid_before = len(paid_for())
    proposal: dict[str, str | int] = {
        "remake": "voice",
        "voice": job.person_voice,
        "gender": job.person_gender,
    }
    if unused_photo:
        proposal["photo"] = 1  # The chat has no such owner photo.
    owner_says(fake_model, say, "Keep her voice.", ("remake_person", proposal))

    answer = answer_of("remake_person")
    assert not answer.startswith("Refused:")
    assert "The voice description and gender are the same as before: nothing changed." in answer
    if unused_photo:
        assert "Only the voice is remade, so photo were left out." in answer
    assert paid_for()[paid_before:] == []
    assert stale_by_scene() == [[], [], []]
    assert Job.objects.get().person_voice == job.person_voice


def test_voice_instructions_are_saved_even_without_spoken_scenes(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    job = shown.job
    job.scenes.update(sound="music")
    paid_before = len(paid_for())
    owner_says(
        fake_model,
        say,
        "Change the voice if the ad later needs it.",
        ("remake_person", {"remake": "voice", "instruction": ASKED}),
    )

    assert Job.objects.get().person_voice == f"{job.person_voice}. {ASKED}"
    assert "The voice words are saved; no spoken scene needs refilming." in answer_of(
        "remake_person"
    )
    assert not Message.objects.filter(
        role=Message.Role.AGENT, text__contains="Would you like me to go ahead?"
    ).exists()
    assert paid_for()[paid_before:] == []


def test_both_with_unchanged_voice_makes_the_new_look_without_a_voice_remake(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    job = shown.job
    paid_before = len(paid_for())
    owner_says(
        fake_model,
        say,
        "Change only what she looks like.",
        ("remake_person", {"remake": "both", "voice": job.person_voice, "looks": LOOKS}),
    )

    answer = answer_of("remake_person")
    assert "The voice and gender are the same as before, so only the look is remade." in answer
    assert paid_for()[paid_before:] == ["draw_person"]
    assert Job.objects.get().person_looks == LOOKS
    assert Job.objects.get().person_voice == job.person_voice
    assert stale_by_scene()[1] == []


# --- "Show her in five different rooms" -------------------------------------------------------

FACE: dict[str, Any] = {"person_shown": "has face", "kind": "talking"}
# The presenter appears in all six checked scenes, including the five whose rooms can change.
ROOMS_PLAN: dict[str, Any] = {
    **PLAN,
    "plan": {
        **PLAN["plan"],
        "scenes": [
            {**PLAN["plan"]["scenes"][0]},
            broll(
                {
                    **FACE,
                    "line": (
                        "Hand-thrown, holds 350 ml, and dishwasher safe for "
                        "everyday drinks every single day."
                    ),
                    "shows": "She lifts the mug to her lips and takes a sip.",
                }
            ),
            broll(
                {
                    **FACE,
                    "talking_style": "talking while doing it",
                    "product_state": "in use",
                    "line": "Every mug is hand-thrown, so each one is its own every single day.",
                    "shows": "She wraps both hands around the mug and smiles.",
                }
            ),
            broll(
                {
                    **FACE,
                    "line": "It holds 350 ml of your favourite hot drink at home every single day.",
                    "shows": "She sets the mug down on a wooden table.",
                }
            ),
            broll(
                {
                    **FACE,
                    "line": "It is dishwasher safe, so cleaning up after your drink takes seconds.",
                    "shows": "She places the mug on the top rack of a dishwasher.",
                }
            ),
            broll(
                {
                    **FACE,
                    "talking_style": "propped",
                    "product_state": "out of the box",
                    "line": "Yours today for just $24.00, get it now from Kiln & Co.",
                    "shows": "She holds the mug out towards the camera.",
                    "overlay": "$24.00",
                }
            ),
        ],
    },
}
SCENES = (1, 2, 3, 4, 5, 6)
ROOMS = (2, 3, 4, 5, 6)
PLACES = {
    2: "A bright kitchen with white tiles and a window over the sink.",
    3: "A cosy living room with a grey sofa and a lamp.",
    4: "A small balcony with plants and a city view.",
    5: "A modern kitchen with dark wood cabinets.",
    6: "A café counter with a coffee machine behind it.",
}


def draw_in_its_room(scene: Scene) -> tuple[str, dict[str, Any]]:
    room = place_of(scene, "room")
    picks: list[dict[str, Any]] = []
    if room is not None:
        picks.append({"picture": room.pk, "take": "Use the light and setting in this room."})
    if scene.people is None and (
        scene.kind == Scene.Kind.TALKING or scene.person_shown == Scene.PersonShown.HAS_FACE
    ):
        picks.append({"person": "presenter", "take": "Use the presenter's current look."})
    return draw(
        scene.number, description=scene.shows or "The presenter talks to camera.", picks=picks
    )


def make_scene_clips(
    fake_model: FakeModel, steps: HeldSteps, say: Say, numbers: tuple[int, ...]
) -> None:
    """Choose each scene's room and film it through the Producer's live tools."""
    scenes = list(Scene.objects.filter(number__in=numbers).order_by("number"))
    remakes = {
        scene.number
        for scene in scenes
        if scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    }
    if remakes:
        requests = {
            number: f"Use the current presenter and room in scene {number}."
            for number in sorted(remakes)
        }
        owner_says(
            fake_model,
            say,
            " ".join(requests.values()),
            *(file_change(number, request) for number, request in requests.items()),
        )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    owner_says(fake_model, say, "Draw the scenes.", *(draw_in_its_room(scene) for scene in scenes))
    assert all(result.startswith("Started") for result in results_of("draw_scene_picture"))
    run(fake_model, steps)

    fake_model.respond("transcribe_line", *({"text": scene.line} for scene in scenes if scene.line))
    owner_says(
        fake_model,
        say,
        "Film the scenes.",
        *(
            film(
                scene.number,
                description=scene.shows or "The presenter talks to camera.",
                owner_asked=scene.number in remakes,
                seconds=h3_clip_seconds(len(scene.line.split())),
            )
            for scene in scenes
        ),
    )
    assert all(result.startswith("Started filming") for result in results_of("film"))
    run(fake_model, steps)
    owner_says(fake_model, say, "Keep the clips.", *(keep(scene.number) for scene in scenes))
    assert all(result.startswith("Kept try 1") for result in results_of("keep_clip"))


def deliver_saved_ad(fake_model: FakeModel, steps: HeldSteps, say: Say) -> ProducedItem:
    """A delivered older ad may have a shared room and picture-led talking clips."""
    job = Job.objects.get()
    portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT)
    job.produced.create(
        kind=ProducedItem.Kind.ROOM_ALONE,
        file=file_store.save("saved-room.png", photo(214)),
        text="A whitewashed kitchen with a window beside the table.",
    )
    owner_says(fake_model, say, "Make the music.", ("create_music", {"mood": "light upbeat lo-fi"}))
    for number in job.scenes.values_list("number", flat=True):
        filmed = legacy_clip_of_scene_2(fake_model, steps, say, prepared=True, scene_number=number)
        scene = filmed.scene
        if scene.kind != Scene.Kind.TALKING:
            continue
        start = scene.produced.create(
            job=job,
            kind=ProducedItem.Kind.STARTING_PICTURE,
            file=file_store.save(f"saved-scene-{number}.png", photo(number)),
            step=scene.steps.create(
                kind=SceneStep.Kind.STARTING_PICTURE,
                status=SceneStep.Status.FINISHED,
                tool_call=filmed.tool_call,
                **SceneStep.snapshot(scene),
            ),
            sent={"photos": [{"file": portrait.file}]},
        )
        filmed.produced.filter(kind=ProducedItem.Kind.CLIP).update(picture=start)
    scenes, music = assembly_inputs(job)
    timeline = work.ad_timeline(scenes, music, job=job)
    first = job.produced.filter(kind=ProducedItem.Kind.CLIP).order_by("scene__number").first()
    assert first is not None and job.session is not None
    ad = job.produced.create(
        kind=ProducedItem.Kind.FINISHED_AD,
        file=file_store.save("saved-room-ad.mp4", file_store.read(first.file)),
        cuts=[asdict(cut) for cut in timeline.cuts],
        seconds=timeline.seconds,
    )
    messages.add(
        job.session,
        role=Message.Role.AGENT,
        ad=job.number,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, ad.file)],
    )
    return ad


@pytest.fixture
def shown(
    fake_model: FakeModel,
    archived_broll_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Say,
) -> ProducedItem:
    return deliver_saved_ad(fake_model, steps, say)


@pytest.fixture
def five_shown(fake_model: FakeModel, page_read: str, steps: HeldSteps, say: Say) -> ProducedItem:
    """A delivered older ad before the owner asks for five different rooms."""
    save_legacy_ad(ROOMS_PLAN)
    fake_model.respond("fact_check", facts_ok(*SCENES))
    owner_says(
        fake_model,
        say,
        "Make the presenter and check the script.",
        ("create_person", {}),
        ("run_planning_checks", NO_CHOICES),
    )
    assert all(scene.fact_checked for scene in Scene.objects.all())
    return deliver_saved_ad(fake_model, steps, say)


def test_five_different_rooms_give_each_scene_its_own_reference_and_new_ad(
    fake_model: FakeModel, five_shown: ProducedItem, steps: HeldSteps, say: Say
) -> None:
    job = five_shown.job
    shared_room = job.produced.get(kind=ProducedItem.Kind.ROOM_ALONE)
    paid_before = len(paid_for())
    owner_says(
        fake_model,
        say,
        "Show her in five different rooms.",
        *[("set_place", {"scene": n, "new_place": PLACES[n]}) for n in ROOMS],
    )

    assert paid_for()[paid_before:] == ["draw_scene_room"] * 5
    rooms = {
        scene.number: scene.produced.get(kind=ProducedItem.Kind.SCENE_ROOM)
        for scene in job.scenes.filter(number__in=ROOMS)
    }
    assert len({room.file for room in rooms.values()}) == 5
    for number, room in rooms.items():
        scene = job.scenes.get(number=number)
        assert scene.place == place_of(scene, "room") == room
        assert PLACES[number] in room.text
        assert Attachment.objects.filter(file=room.file).exists()
    assert place_of(job.scenes.get(number=1), "room") == shared_room
    assert stale_by_scene() == [[], *[["clip"]] * 5]
    for call in ToolCall.objects.filter(tool="set_place"):
        number = call.arguments["scene"]
        assert f"Choose reference picture {rooms[number].pk}" in call.result
        assert "clip is stale now" in call.result
    assert not steps.held

    make_scene_clips(fake_model, steps, say, ROOMS)
    owner_says(fake_model, say, "Join the changed scenes.", ("assemble_ad", {}))

    assert paid_for()[paid_before:].count("make_broll_clip") == 5
    portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT)
    ad = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).latest("version")
    assert ad.version == 2 and ad.cuts[0]["clip"] == five_shown.cuts[0]["clip"]
    cuts = {cut["scene"]: cut["clip"] for cut in ad.cuts}
    for number, room in rooms.items():
        scene = job.scenes.get(number=number)
        clip = scene.produced.filter(kind=ProducedItem.Kind.CLIP).latest("version")
        assert clip.picture is not None and clip.picture.sent is not None
        sent = {entry["file"] for entry in clip.picture.sent["photos"]}
        assert {room.file, portrait.file} <= sent
        assert sent.isdisjoint({other.file for n, other in rooms.items() if n != number})
        assert shared_room.file not in sent
        assert cuts[number] == clip.pk
    assert stale_by_scene() == [[]] * 6


def test_a_small_edit_of_a_scenes_place_uses_its_existing_room(
    fake_model: FakeModel, five_shown: ProducedItem, steps: HeldSteps, say: Say
) -> None:
    shared_room = five_shown.job.produced.get(kind=ProducedItem.Kind.ROOM_ALONE)
    paid_before = len(paid_for())
    owner_says(
        fake_model,
        say,
        "Make scene 3's kitchen brighter.",
        ("set_place", {"scene": 3, "edit": "Make the light brighter."}),
    )

    scene = Scene.objects.get(number=3)
    edited = scene.produced.get(kind=ProducedItem.Kind.SCENE_ROOM)
    assert paid_for()[paid_before:] == ["edit_scene_place"]
    assert handoffs("edit_scene_place")[-1]["pictures"] == [shared_room.file]
    assert scene.place == edited and edited.made_from == shared_room
    assert stale_by_scene() == [[], [], ["clip"], [], [], []]
    assert "Scene 3's clip is stale now" in answer_of("set_place")
    assert not steps.held


def test_a_scene_can_show_only_the_mug_in_its_edited_room(
    fake_model: FakeModel, five_shown: ProducedItem, steps: HeldSteps, say: Say
) -> None:
    owner_says(
        fake_model,
        say,
        "Make the light brighter.",
        ("set_place", {"scene": 3, "edit": "Make the light brighter."}),
    )
    scene = Scene.objects.get(number=3)
    edited = scene.produced.get(kind=ProducedItem.Kind.SCENE_ROOM)
    new_row = edit_scene_fields(
        scene,
        shows="A hand holds the mug in a close-up.",
        people=[],
        speaker="presenter",
        distance="close",
        product_setting="Bright kitchen light crosses the table, with the shelves behind it.",
    )
    owner_says(
        fake_model, say, "Hide her face.", ("edit_scene", {"scene": 3, "scene_plan": new_row})
    )
    assert answer_of("edit_scene").startswith("Changed the plan"), answer_of("edit_scene")
    scene.refresh_from_db()
    assert scene.people == [] and place_of(scene, "room") == edited

    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    owner_says(fake_model, say, "Draw the mug in that room.", draw_in_its_room(scene))
    run(fake_model, steps)
    sent = handoffs("draw_scene_picture")[-1]["pictures"]
    assert edited.file in sent
    assert five_shown.job.produced.get(kind=ProducedItem.Kind.PORTRAIT).file not in sent


def test_a_new_presenter_uses_the_same_edited_room_in_the_next_film(
    fake_model: FakeModel, five_shown: ProducedItem, steps: HeldSteps, say: Say
) -> None:
    job = five_shown.job
    old_portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT)
    owner_says(
        fake_model,
        say,
        "Make the opening brighter.",
        ("set_place", {"scene": 1, "edit": "Make the light brighter."}),
    )
    scene = job.scenes.get(number=1)
    edited = scene.produced.get(kind=ProducedItem.Kind.SCENE_ROOM)
    owner_says(fake_model, say, "Make her younger.", ("remake_person", {"remake": "look"}))
    new_portrait = job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).latest("version")
    assert new_portrait != old_portrait
    assert stale_by_scene() == [["starting_picture", "clip"]] * 6

    make_scene_clips(fake_model, steps, say, (1,))

    assert place_of(scene, "room") == edited
    clip = scene.produced.filter(kind=ProducedItem.Kind.CLIP).latest("version")
    assert clip.picture is not None and clip.picture.sent is not None
    sent = {item["file"] for item in clip.picture.sent["photos"]}
    assert {edited.file, new_portrait.file} <= sent
    assert old_portrait.file not in sent
    assert stale.stale_steps(scene) == []


def test_an_edited_picture_keeps_the_cast_snapshot_until_the_person_changes(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Say,
) -> None:
    scene = Scene.objects.get(number=1)
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    owner_says(fake_model, say, "Draw the opening.", draw_in_its_room(scene))
    run(fake_model, steps)
    original = scene.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    owner_says(
        fake_model,
        say,
        "Join the thumb to the hand.",
        (
            "edit_scene_picture",
            {
                "scene": 1,
                "picture": original.pk,
                "change": "Join the thumb to the hand.",
                "keep": ["the presenter and setting"],
            },
        ),
    )
    run(fake_model, steps)
    edited = scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).latest("version")
    assert edited != original and scene.current_picture() == edited
    owner_says(
        fake_model,
        say,
        "Give the presenter a younger look.",
        (
            "remake_person",
            {"name": "presenter", "remake": "look", "looks": "A woman in her thirties."},
        ),
    )
    assert "portrait" in answer_of("remake_person").lower()
    assert stale.stale_steps(scene) == ["starting_picture"]
    owner_says(fake_model, say, "Film the earlier edit.", film(1, picture=edited.pk))
    assert "starting picture is out of date" in answer_of("film")
    assert not steps.held and not handoffs("make_broll_clip")
