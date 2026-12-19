"""Picture evidence sent with box messages and filed owner changes."""

import pytest
from django.utils import timezone

from agents import picture_fixes
from agents.loop import ToolResult
from agents.models import SystemNote
from agents.one_agent_changes import FileSceneChange
from chat.models import Attachment, MarkedVideo, Message, Session
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.picture_rules import PICTURE_FIX_FACTS
from jobs.real_pictures import LIST_HEADING

from .library_photos import label, page_photo

pytestmark = pytest.mark.django_db


@pytest.fixture
def scene(session_id: str) -> Scene:
    job = Job.start(Session.objects.get(pk=session_id))
    return job.scenes.create(number=1, kind=Scene.Kind.SILENT)


def starting_picture(scene: Scene, *, version: int = 1) -> ProducedItem:
    session = scene.job.session
    assert session is not None
    call = session.tool_calls.create(
        job=scene.job,
        agent="producer",
        tool="draw_scene_picture",
        call_id="draw",
        arguments={"scene": scene.number},
    )
    step = scene.steps.create(
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
        status=SceneStep.Status.FINISHED,
        tool_call=call,
    )
    return scene.produced.create(
        job=scene.job,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        step=step,
        file="starting-picture.png",
        version=version,
    )


def test_picture_fix_facts_match_the_agreed_text() -> None:
    assert PICTURE_FIX_FACTS == (
        "A fault in how the product or a shot looks is mostly in the starting picture. "
        "The same picture mostly gives the same result, and new words alone mostly don't fix it. "
        "The picture model copies what a picture shows and guesses the rest, so look first for a "
        "real picture that shows the product the way this shot needs it: keep it as the shot, draw "
        "the scene around it (use_shop_photo with method draw_around), paste the real product "
        "into a drawn scene (use_shop_photo with real_product_in_scene, when the product is "
        "seen whole and on its own, not worn, held or bent), or start a new drawing from it. "
        "When none shows it, changing the shot in the plan with edit_scene to a view "
        "a real picture shows comes before drawing it again from words. Other ways: a new "
        "starting picture with another description, or new start and end pictures. You choose "
        "which."
    )


@pytest.mark.parametrize(
    ("text", "boxed"),
    [
        ("Please make scene 1 brighter.", False),
        ("One more thing:\nScene 1: Make it brighter.", True),
        ("ad 2, SCENE 1: Make it brighter.", True),
        ("Whole ad: Please change the music.", True),
        ("One more thing:\nAD 2, WHOLE AD: Change the music.", True),
        pytest.param(f"Scene {'9' * 4500}: Make it brighter.", False, id="too-long-for-a-scene"),
    ],
)
def test_box_message_formats(session_id: str, text: str, boxed: bool) -> None:
    message = Message.objects.create(
        session_id=session_id, role=Message.Role.USER, seq=1, text=text
    )
    assert picture_fixes.is_box_message(message) is boxed


def test_a_note_attachment_or_marked_video_is_a_box_message(scene: Scene) -> None:
    session = scene.job.session
    assert session is not None
    message = session.messages.create(role=Message.Role.USER, seq=1)
    assert not picture_fixes.is_box_message(message)
    message.attachments.create(
        position=1, kind=Attachment.Kind.PICTURE, file="photo.png", note_for=scene
    )
    assert picture_fixes.is_box_message(message)

    marked = session.messages.create(role=Message.Role.USER, seq=2)
    MarkedVideo.objects.create(message=marked, ad=1, length=3, finished_ad=True, newest=True)
    assert picture_fixes.is_box_message(marked)


def test_a_box_message_waits_for_a_starting_picture_and_stays_with_its_ask(scene: Scene) -> None:
    session = scene.job.session
    assert session is not None
    session.messages.create(seq=1, role=Message.Role.USER, text="Scene 1: Keep it centered.")
    picture_fixes.note_waiting(session)
    notes = session.system_notes.filter(kind=SystemNote.Kind.PICTURE_FIX)
    assert not notes.exists()

    picture = starting_picture(scene)
    picture_fixes.note_waiting(session)
    note = notes.get()
    original = f"Scene 1's current starting picture is {picture.pk}.\n\n{PICTURE_FIX_FACTS}"
    assert note.text == original

    updated = {"form": {"start_from": 4}}
    picture.sent = updated
    picture.save(update_fields=["sent"])
    session.producer_read_up_to = 1
    session.messages.create(seq=2, role=Message.Role.USER, text="Whole ad: Brighten the colors.")
    picture_fixes.note_waiting(session)
    waiting = notes.get()
    assert waiting.pk == note.pk
    frozen = (
        f"Scene 1's current starting picture is {picture.pk}, "
        f"which was drawn starting from library photo 4.\n\n{PICTURE_FIX_FACTS}"
    )
    assert waiting.text == frozen

    notes.update(read_at=timezone.now())
    session.messages.filter(seq__lte=2).update(producer_given_at=timezone.now())
    session.producer_read_up_to = 2
    picture.sent = {}
    picture.save(update_fields=["sent"])
    session.messages.create(seq=3, role=Message.Role.USER, text="The music can stay.")
    picture_fixes.note_waiting(session)
    assert notes.get().text == frozen

    session.messages.create(seq=4, role=Message.Role.USER, text="Whole ad: More contrast.")
    picture_fixes.note_waiting(session)
    assert notes.get(pk=note.pk).text == frozen
    assert notes.get(read_at__isnull=True).text == PICTURE_FIX_FACTS


@pytest.mark.parametrize("change", ["edit", "withdraw"])
def test_a_waiting_note_follows_its_box_message_after_a_cut(scene: Scene, change: str) -> None:
    session = scene.job.session
    assert session is not None
    starting_picture(scene)
    message = session.messages.create(
        seq=1, role=Message.Role.USER, text="Scene 1: Keep it centered."
    )
    picture_fixes.note_waiting(session)
    notes = session.system_notes.filter(kind=SystemNote.Kind.PICTURE_FIX)
    original = notes.get()

    # Gathering advanced the mark, but the worker stopped before settling the turn.
    session.producer_read_up_to = 1
    picture_fixes.note_waiting(session)
    assert notes.get().text == original.text
    assert notes.get().created_at == original.created_at

    # A cut puts the box message back among the waiting messages.
    session.producer_read_up_to = 0
    if change == "edit":
        message.text = "Keep it centered."
    else:
        message.role = Message.Role.WITHDRAWN
    message.save(update_fields=["role", "text"])
    session.messages.create(seq=2, role=Message.Role.USER, text="The music can stay.")
    picture_fixes.note_waiting(session)
    assert not notes.exists()


def test_the_scene_line_names_the_picture_the_clip_used_before_the_newest_draw(
    scene: Scene,
) -> None:
    picture = scene.produced.create(
        job=scene.job, kind=ProducedItem.Kind.STARTING_PICTURE, file="earlier-picture.png"
    )
    scene.produced.create(
        job=scene.job, kind=ProducedItem.Kind.CLIP, file="clip.mp4", picture=picture
    )
    assert starting_picture(scene, version=2).pk != picture.pk

    assert picture_fixes.scene_line(scene) == (
        f"Scene 1's current clip was filmed from starting picture {picture.pk}."
    )


def test_each_ad_named_in_a_repair_has_its_own_list(scene: Scene) -> None:
    session = scene.job.session
    assert session is not None
    starting_picture(scene)
    other = Job.start(session)
    page_photo(scene.job, label("side", "front", "green", "The front of the mug."))
    session.messages.create(
        seq=1,
        role=Message.Role.USER,
        text="Scene 1: Keep it centered.\nAd 2, Whole ad: Use gentler light.",
    )

    picture_fixes.note_waiting(session)

    note = session.system_notes.get(kind=SystemNote.Kind.PICTURE_FIX)
    assert f"{PICTURE_FIX_FACTS}\n\nAd {scene.job.number}. {LIST_HEADING}" in note.text
    assert f"\n\nAd {other.number}. {LIST_HEADING}" in note.text


@pytest.mark.parametrize(
    ("text", "has_picture", "gets_facts"),
    [
        ("Please keep it centered.", True, True),
        ("Scene 1: Please keep it centered.", True, False),
        ("Please keep it centered.", False, False),
    ],
)
def test_filing_only_tells_picture_facts_for_a_typed_ask_with_a_picture(
    scene: Scene, text: str, has_picture: bool, gets_facts: bool
) -> None:
    session = scene.job.session
    assert session is not None
    picture = starting_picture(scene) if has_picture else None
    page_photo(scene.job, label("side", "front", "green", "The front of the mug."))
    message = session.messages.create(role=Message.Role.USER, seq=1, text=text)
    for number in (1, 2):
        tool = FileSceneChange(
            scene=scene.number,
            instruction="Keep it centered.",
            quotes=[text],
            product_looks_wrong=False,
            new_asked_change="Keep it centered." if number == 1 else None,
            asked_change=1 if number == 2 else None,
        )
        call = session.tool_calls.create(
            job=scene.job,
            agent="producer",
            tool=tool.name,
            call_id=f"file-{number}",
            read_up_to=message.seq,
            arguments=tool.model_dump(),
        )
        answer = tool.run(call)
        assert isinstance(answer, ToolResult)
        assert answer.text.startswith("Filed the owner's change")
        if gets_facts:
            assert picture is not None
            assert (
                f"Scene 1's current starting picture is {picture.pk}.\n\n{PICTURE_FIX_FACTS}"
                f"\n\n{LIST_HEADING}" in answer.text
            )
            assert "The front of the mug." in answer.text
        else:
            assert answer.text.endswith(
                "This message gives one run. Keep the earlier clip if the new takes fall short."
            )
