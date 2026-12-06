"""The Producer sees media when it asks through the chat."""

import io
from collections.abc import Callable
from typing import Any

import PIL.Image
import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from adforge import file_store
from agents import picture_budget
from agents.models import ToolCall
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import Turn
from jobs.library import OwnerPart, PictureLabel, add_to_library
from jobs.models import AgentFix, AgentFixTry, Job, ProducedItem, Scene, SceneStep

from .conftest import chat, given_to_the_producer, producer_turns
from .sent_lists import holding_the_fixture, piece
from .test_scene_step_lines import _line
from .test_scene_step_lines import _step as _step_text

pytestmark = pytest.mark.django_db(transaction=True)


def _png(colour: tuple[int, int, int]) -> bytes:
    made = io.BytesIO()
    PIL.Image.new("RGB", (30, 40), colour).save(made, format="PNG")
    return made.getvalue()


def _saved(name: str, colour: tuple[int, int, int]) -> str:
    return file_store.save(name, _png(colour))


def _step(scene: Scene, kind: str, call: ToolCall, **fields: Any) -> SceneStep:
    return SceneStep.objects.create(
        scene=scene,
        kind=kind,
        status=SceneStep.Status.FINISHED,
        tool_call=call,
        line=scene.line,
        shows=scene.shows,
        **fields,
    )


def _version(scene: Scene, call: ToolCall, number: int, note: str = "") -> ProducedItem:
    """A starting picture made for `note` and its clip, judged as passed with two kept
    frames. Gives the clip."""
    picture_step = _step(scene, SceneStep.Kind.STARTING_PICTURE, call, note=note)
    picture = ProducedItem.objects.create(
        job=scene.job,
        scene=scene,
        step=picture_step,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        version=number,
        file=_saved(f"s{scene.number}_v{number}.png", (10 * number, 20, 30)),
        change=note,
    )
    clip_step = _step(
        scene,
        SceneStep.Kind.CLIP,
        call,
        picture=picture,
        picture_step=picture_step,
        motion_prompt=f"A hand squeezes the press, take {number}.",
    )
    frames = [
        {"times": [0.0], "key": _saved(f"s{scene.number}_v{number}_f0.png", (1, 2, 3))},
        {"times": [0.2], "key": _saved(f"s{scene.number}_v{number}_f1.png", (4, 5, 6))},
    ]
    return ProducedItem.objects.create(
        job=scene.job,
        scene=scene,
        step=clip_step,
        kind=ProducedItem.Kind.CLIP,
        version=number,
        file=f"s{scene.number}_v{number}.mp4",
        picture=picture,
        ruling={"verdict": "pass", "checks": {}, "pictures": {"frames": frames, "sides": []}},
        change=note,
    )


@pytest.fixture
def ad(session_id: str) -> Job:
    """The chat's ad, with clips: scene 1 talks to camera; scene 2 shows the product, made
    first, then again for a red press."""
    session = Session.objects.get(pk=session_id)
    job = Job.start(session, product_url="https://shop.example/products/press")
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="make_clip",
        call_id="c0",
        arguments={},
        finished_at=timezone.now(),
    )
    talking = Scene.objects.create(job=job, number=1, line="Meet the press.", fact_checked=True)
    _version(talking, call, 1)
    pressing = Scene.objects.create(
        job=job,
        number=2,
        kind=Scene.Kind.BROLL,
        line="One squeeze and it's done.",
        shows="A hand squeezes a clove in the press.",
        broll_kind=Scene.BrollKind.DOES_A_JOB,
        person_shown=Scene.PersonShown.NO_FACE,
        fact_checked=True,
    )
    _version(pressing, call, 1)
    _version(pressing, call, 2, note="red press")
    return job


@pytest.fixture
def owner_asks(fake_model: FakeModel, say: Callable[..., None]) -> Callable[..., None]:
    """The shop owner's message once the ad has a clip, answered by the producer with
    `turns`."""

    def asking(text: str, *turns: Any) -> None:
        fake_model.respond("produce", *turns)
        say(text)

    return asking


def _answers() -> list[dict[str, Any]]:
    return [each for each in given_to_the_producer(producer_turns()) if each.get("tool") == "see"]


def _see(
    what: str, scene: int | None = None, number: int | None = None
) -> tuple[str, dict[str, Any]]:
    return "see", {"scene": scene, "what": what, "number": number}


def test_the_producer_sees_the_finished_clip_on_its_own_turn(
    ad: Job,
    owner_asks: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    scene = ad.scenes.get(number=2)
    clip = scene.produced.get(kind=ProducedItem.Kind.CLIP, version=2)
    sent = holding_the_fixture(clip)

    owner_asks(
        "Is the press opening in scene 2?",
        turn(calls=[_see("clip", scene=2)]),
        turn(says="It never opens."),
    )

    [answer] = _answers()
    labels = [picture["label"] for picture in answer["pictures"]]
    named = "Scene 2, v2 red press (the current version)"
    assert labels[:9] == [f"{named}, Image {each.image}: {each.label}" for each in sent.pictures]
    assert labels[-2:] == [
        "Scene 2, clip of v2 red press (the current version), Frame at 0 s",
        "Scene 2, clip of v2 red press (the current version), Frame at 0.2 s",
    ]
    assert clip.ruling is not None
    assert [each["key"] for each in answer["pictures"][-2:]] == [
        each["key"] for each in clip.ruling["pictures"]["frames"]
    ]
    assert sent.prompt in answer["result"]
    assert list(ModelCall.objects.values_list("purpose", flat=True)) == ["produce", "produce"]
    assert chat(api, session_id)[-1] == ("agent", "It never opens.")


@pytest.mark.parametrize("broken", [False, True], ids=["readable clip", "broken clip"])
def test_the_waiting_bubble_follows_a_look_at_a_clip(
    ad: Job,
    owner_asks: Callable[..., None],
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
    broken: bool,
) -> None:
    clip = ad.scenes.get(number=2).produced.get(kind=ProducedItem.Kind.CLIP, version=2)
    clip.file = file_store.save("unwatched.mp4", b"not an mp4" if broken else piece(1))
    clip.ruling = None
    clip.save(update_fields=["file", "ruling"])
    assert clip.picture is not None
    starting_picture = clip.picture.file
    read = file_store.read
    seen: dict[str, dict[str, str] | None] = {}

    def watch(key: str) -> bytes:
        if key in (clip.file, starting_picture) and key not in seen:
            seen[key] = _line(api, session_id)
        return read(key)

    def after_the_look() -> Turn:
        assert _line(api, session_id) is None
        return turn(says="I've checked the clip.")

    monkeypatch.setattr(file_store, "read", watch)
    owner_asks(
        "Can you see the press opening?",
        turn(calls=[_see("clip", scene=2, number=9)]),
        after_the_look,
    )

    action = _step_text("Looking at scene 2's clip")
    assert seen == (
        {clip.file: action} if broken else {clip.file: action, starting_picture: action}
    )
    [answer] = _answers()
    if broken:
        assert answer["result"].startswith("Failed:")
    else:
        assert any("Frame at" in picture["label"] for picture in answer["pictures"])
        assert "the clip, the person and the place take no number." in answer["result"]
    assert _line(api, session_id) is None


def _library_picture(job: Job, number: int) -> str:
    file = _saved(f"press-{number}.png", (number, 25, 35))
    entry = add_to_library(
        job,
        file,
        PictureLabel(
            kind="side", side="top", alone="yes", colour="red", label=f"Press detail {number}."
        ),
        OwnerPart(part=f"detail {number}"),
    )
    return entry.file


def test_the_producer_can_see_a_full_size_library_picture_and_show_the_sheets_again(
    ad: Job, owner_asks: Callable[..., None]
) -> None:
    file = _library_picture(ad, 1)
    _library_picture(ad, 2)
    owner_asks(
        "Can you see the details of the press?",
        turn(
            calls=[
                ("see", _see("library_item", number=1)[1] | {"fix_number": 3, "scene_run": 7}),
                _see("library", number=0),
            ]
        ),
        turn(says="I can see the first detail."),
    )

    whole, sheets = _answers()
    assert whole["pictures"] == [{"label": "Library item 1: Press detail 1.", "key": file}]
    assert [pic["label"] for pic in sheets["pictures"]] == [
        "Library pictures 1 to 2 (each numbered and labelled under it)"
    ]
    assert "Press detail 2." in sheets["result"]
    assert "Code changed: the library starts at 1." in sheets["result"]
    assert "Code changed: fix_number was ignored; it is only for marked fixes." in whole["result"]
    assert "Code changed: scene_run was ignored; it is only for a try." in whole["result"]


def test_the_producer_can_see_the_presenter_the_place_and_an_earlier_scene_version(
    ad: Job, owner_asks: Callable[..., None]
) -> None:
    portrait = ProducedItem.objects.create(
        job=ad, kind=ProducedItem.Kind.PORTRAIT, file=_saved("person.png", (50, 20, 0))
    )
    room = ProducedItem.objects.create(
        job=ad, kind=ProducedItem.Kind.ROOM_ALONE, file=_saved("room.png", (90, 50, 30))
    )
    scene = ad.scenes.get(number=2)
    first = scene.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE, version=1)
    owner_asks(
        "Show the presenter, the place and the first version of scene 2.",
        turn(
            calls=[
                _see("person", number=5),
                _see("place", scene=2, number=5),
                _see("version", scene=2, number=1),
            ]
        ),
        turn(says="I can see all three."),
    )

    person, place, version = _answers()
    assert [pic["key"] for pic in person["pictures"]] == [portrait.file]
    assert [pic["key"] for pic in place["pictures"]] == [room.file]
    for view in (person, place):
        assert (
            "Code changed: number was ignored; the clip, the person and the place take no number."
            in view["result"]
        )
    assert version["pictures"][0]["key"] == first.file
    assert version["pictures"][0]["label"] == "Scene 2, v1 first version, starting picture"
    assert "A hand squeezes the press, take 1." in version["result"]
    assert "The judge's verdict: pass." in version["result"]


def test_seeing_a_clip_skips_a_newer_still_only_version(
    ad: Job, owner_asks: Callable[..., None]
) -> None:
    scene = ad.scenes.get(number=2)
    latest_still = ProducedItem.objects.create(
        job=ad,
        scene=scene,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        version=3,
        file=_saved("newer-press.png", (23, 42, 153)),
        change="another angle",
    )
    owner_asks(
        "Compare the last filmed take to the latest picture.",
        turn(calls=[_see("clip", scene=2), _see("version", scene=2, number=3)]),
        turn(says="I can see both."),
    )

    filmed, still = _answers()
    assert filmed["pictures"][-1]["label"] == "Scene 2, clip of v2 red press, Frame at 0.2 s"
    assert [pic["key"] for pic in still["pictures"]] == [latest_still.file]


def test_the_producer_can_see_the_frames_of_a_fix_try(
    ad: Job, owner_asks: Callable[..., None]
) -> None:
    scene = ad.scenes.get(number=2)
    failed = scene.produced.get(kind=ProducedItem.Kind.CLIP, version=2)
    assert failed.step is not None
    fixing = AgentFix.objects.create(
        step=failed.step, door=AgentFix.Door.JUDGE, first_clip=failed, ruling={"verdict": "fail"}
    )
    tried = _version(scene, failed.step.tool_call, 3, note="press opens")
    AgentFixTry.objects.create(
        agent_fix=fixing,
        number=1,
        tool_call=failed.step.tool_call,
        step=tried.step,
        picture=tried.picture,
        clip=tried,
    )
    sent = holding_the_fixture(tried)
    owner_asks(
        "Did the new try open the press?",
        turn(calls=[_see("try", scene=2, number=1)]),
        turn(says="I can see the try."),
    )

    [answer] = _answers()
    labels = [each["label"] for each in answer["pictures"]]
    assert labels[:9] == [
        f"Scene 2, try 1, Image {each.image}: {each.label}" for each in sent.pictures
    ]
    assert labels[-1] == "Scene 2, try 1, clip, Frames at 0 s, 0.2 s, left to right"
    assert sent.prompt in answer["result"]


def test_a_large_clip_answer_joins_frame_times_without_dropping_references(
    ad: Job, owner_asks: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(picture_budget, "MOST_SEE_PICTURES", 12)
    clip = ad.scenes.get(number=2).produced.get(kind=ProducedItem.Kind.CLIP, version=2)
    sent = holding_the_fixture(clip)
    owner_asks(
        "Inspect every part of this scene.",
        turn(calls=[_see("clip", scene=2)]),
        turn(says="I can see the frames."),
    )

    [answer] = _answers()
    named = "Scene 2, v2 red press (the current version)"
    labels = [each["label"] for each in answer["pictures"]]
    assert labels[:9] == [f"{named}, Image {each.image}: {each.label}" for each in sent.pictures]
    piece_one, piece_two, frames = labels[9:]
    assert piece_one.startswith(f"{named}, Video 1, Frames at 0 s, 0.2 s, ")
    assert piece_two.startswith(f"{named}, Video 2, Frames at 0 s, 0.2 s, ")
    assert frames == (
        "Scene 2, clip of v2 red press (the current version), Frames at 0 s, 0.2 s, left to right"
    )


def test_older_see_answers_drop_their_pictures_while_the_latest_answer_stays_whole(
    ad: Job, owner_asks: Callable[..., None]
) -> None:
    for number in range(1, 35):
        _library_picture(ad, number)
    owner_asks(
        "Compare the library with the scene.",
        turn(
            calls=[
                _see("library_item", number=1),
                *[_see("library_item", number=number) for number in range(1, 35)],
            ]
        ),
        turn(calls=[_see("library"), _see("version", scene=2, number=1)]),
        turn(says="I can still see the library and the first version."),
    )

    *earlier, library, newest = _answers()
    assert sum(len(each.get("pictures", [])) for each in earlier) == 30
    assert not earlier[0].get("pictures")
    assert "Call see again with" in earlier[0]["result"]
    assert '"library_item"' in earlier[0]["result"]
    assert "shown again with a later answer" not in earlier[0]["result"]
    assert len(library["pictures"]) == 9
    assert len(newest["pictures"]) == 3


def test_resuming_an_old_chat_redirects_picture_requests_to_see(
    ad: Job, owner_asks: Callable[..., None]
) -> None:
    _library_picture(ad, 1)
    assert ad.session is not None
    ToolCall.objects.create(
        session=ad.session,
        job=ad,
        agent="producer",
        tool="make_picture",
        call_id="made-before-see",
        arguments={},
        answer="made",
        result="Made library item 1. Look at it (look, library_item 1) before filming.",
        finished_at=timezone.now(),
    )
    ToolCall.objects.create(
        session=ad.session,
        job=ad,
        agent="producer",
        tool="look",
        call_id="finished-before-see",
        arguments={},
        answer="made",
        result="The look at library item 1 said it was red.",
        fold_line="look: made (The look at library item 1 said it was red.)",
        finished_at=timezone.now(),
    )
    ToolCall.objects.create(
        session=ad.session,
        job=ad,
        agent="producer",
        tool="look",
        call_id="waiting-before-see",
        arguments={"what": "library_item", "number": 1, "scene": None, "question": "Is it red?"},
    )
    owner_asks(
        "See the picture of the press.",
        turn(calls=[("read_earlier_call", {"call_id": "made-before-see"})]),
        turn(calls=[_see("library_item", number=1)]),
        turn(says="I can see it."),
    )

    answers = [each for each in given_to_the_producer(producer_turns()) if "tool" in each]
    given = {each["tool"]: each for each in answers}
    saved, resumed = [each["result"] for each in answers if each["tool"] == "look"]
    assert saved.startswith("Earlier media inspection: made")
    assert "Earlier media inspection of library item 1" in saved
    assert "(look," not in given["make_picture"]["result"]
    assert "Call see with what library_item and number 1" in given["read_earlier_call"]["result"]
    assert "call see to show the pictures" in resumed
    assert given["see"]["pictures"]
    assert not ModelCall.objects.exclude(purpose="produce").exists()
