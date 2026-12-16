"""show_pictures (spec #1761): the Producer posts the starting and end pictures it names into
the chat, in its order, and is answered with their chat picture numbers. A new starting or end
picture the chat didn't post tells the Producer it isn't in the chat. Direct, no model calls."""

import uuid

import pytest
from django.utils import timezone

from adforge import tracing
from agents import show_pictures, tasks
from agents.loop import Refused
from agents.models import ToolCall
from chat import messages
from chat.models import Attachment, Message, Session
from jobs.models import Job, ProducedItem, Product, Scene, SceneStep

pytestmark = pytest.mark.django_db

START = ProducedItem.Kind.STARTING_PICTURE
END = ProducedItem.Kind.END_PICTURE


@pytest.fixture
def session() -> Session:
    return Session.objects.create()


def an_ad(session: Session, number: int = 1) -> Job:
    product, _ = Product.objects.get_or_create(session=session)
    return Job.objects.create(session=session, product=product, number=number)


def a_scene(job: Job, number: int = 1) -> Scene:
    return Scene.objects.create(job=job, number=number, line=f"Scene {number}.")


def a_step(scene: Scene, session: Session, status: str = SceneStep.Status.FINISHED) -> SceneStep:
    call = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="draw_scene_picture",
        arguments={},
        call_id=str(uuid.uuid4()),
    )
    return SceneStep.objects.create(
        scene=scene,
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
        tool_call=call,
        status=status,
        line=scene.line,
        taken_at=timezone.now(),
    )


def a_picture(
    scene: Scene, kind: str = START, file: str = "", step: SceneStep | None = None
) -> ProducedItem:
    session = scene.job.session
    assert session is not None
    count = ProducedItem.objects.count() + 1
    return ProducedItem.objects.create(
        job=scene.job,
        scene=scene,
        kind=kind,
        step=step or a_step(scene, session),
        version=count,
        file=file or f"{kind}-{count}.png",
    )


def a_clip(scene: Scene, picture: ProducedItem) -> ProducedItem:
    return ProducedItem.objects.create(
        job=scene.job,
        scene=scene,
        kind=ProducedItem.Kind.CLIP,
        step=picture.step,
        picture=picture,
        version=1,
        file="clip.mp4",
    )


def show(session: Session, *pictures: int) -> str:
    call = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="show_pictures",
        arguments={},
        call_id=str(uuid.uuid4()),
    )
    answer = show_pictures.ShowPictures(pictures=list(pictures)).run(call)
    assert isinstance(answer, str)
    return answer


def posted(session: Session) -> list[Message]:
    return list(session.messages.order_by("seq"))


def test_it_posts_one_message_with_the_pictures_in_the_order_given_and_names_their_numbers(
    session: Session,
) -> None:
    messages.add(
        session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.PICTURE, "earlier.png")],
    )
    scene_1, scene_2 = a_scene(job := an_ad(session)), a_scene(job, 2)
    start_2 = a_picture(scene_2)
    start_1 = a_picture(scene_1)
    end_1 = a_picture(scene_1, END)

    answer = show(session, start_2.pk, end_1.pk, start_1.pk)

    [_, message] = posted(session)
    assert message.role == Message.Role.AGENT and message.text == ""
    files = list(message.attachments.order_by("position"))
    assert [each.file for each in files] == [start_2.file, end_1.file, start_1.file]
    assert {each.kind for each in files} == {Attachment.Kind.PICTURE}
    # A starting picture is labelled as the chat labels one, by its scene and version; an
    # end picture carries no scene, so the scene card never takes it for a starting picture.
    assert [each.scene for each in files] == [2, None, 1]
    assert files[0].version and files[2].version
    assert answer == (
        f"Posted in the chat, so the shop owner sees them: starting picture {start_2.pk} "
        f"(chat picture 2), end picture {end_1.pk} (chat picture 3) and starting picture "
        f"{start_1.pk} (chat picture 4)."
    )


def test_an_older_starting_picture_is_posted_without_its_scene_so_the_card_keeps_the_newest(
    session: Session,
) -> None:
    scene = a_scene(an_ad(session))
    old = a_picture(scene)
    a_picture(scene)
    show(session, old.pk)
    [file] = posted(session)[0].attachments.all()
    assert file.file == old.file and file.scene is None


def test_a_picture_already_in_the_chat_is_posted_again(session: Session) -> None:
    picture = a_picture(a_scene(an_ad(session)))
    show(session, picture.pk)
    show(session, picture.pk)
    assert [len(each.attachments.all()) for each in posted(session)] == [1, 1]


def test_each_picture_carries_its_own_ad(session: Session) -> None:
    first = a_picture(a_scene(an_ad(session, 1)))
    second = a_picture(a_scene(an_ad(session, 2)))
    show(session, second.pk, first.pk)
    [message] = posted(session)
    assert [each.ad for each in message.attachments.order_by("position")] == [2, 1]


def test_an_empty_list_is_refused_and_nothing_is_posted(session: Session) -> None:
    with pytest.raises(Refused, match="pictures is empty"):
        show(session)
    assert not posted(session)


def test_a_number_that_isnt_a_picture_of_this_chat_is_refused_and_nothing_is_posted(
    session: Session,
) -> None:
    scene = a_scene(an_ad(session))
    mine = a_picture(scene)
    clip = a_clip(scene, mine)
    elsewhere = a_picture(a_scene(an_ad(Session.objects.create())))
    unfiled = a_picture(scene, file="x.png")
    ProducedItem.objects.filter(pk=unfiled.pk).update(file="")
    for wrong in (clip.pk, elsewhere.pk, unfiled.pk, 999_999):
        with pytest.raises(Refused, match=str(wrong)):
            show(session, mine.pk, wrong)
    assert not posted(session)


def test_it_runs_while_paused_or_on_hold_since_it_starts_no_work() -> None:
    assert show_pictures.ShowPictures.runs_while_paused


# --- Told when a new picture isn't in the chat -------------------------------------------------


def finish(step: SceneStep, made: ProducedItem, *, filmed: bool) -> str:
    session = step.scene.job.session
    assert session is not None
    work = tasks.STEP_WORK[step.kind]
    shown_work = tasks.StepWork(
        make=work.make,
        finished=lambda _step, _made: "Scene 1's starting picture is ready.",
        shown=work.shown,
    )
    if filmed:
        a_clip(step.scene, made)
    tasks._finish(step, shown_work, made, session, tracing.Traced())
    step.refresh_from_db()
    return step.result


@pytest.fixture
def no_wake(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "wake_producer", lambda _session: None)


@pytest.mark.usefixtures("no_wake")
def test_a_new_starting_picture_of_a_filmed_scene_says_it_isnt_in_the_chat(
    session: Session,
) -> None:
    scene = a_scene(an_ad(session))
    step = a_step(scene, session, SceneStep.Status.RUNNING)
    made = a_picture(scene, step=step)
    result = finish(step, made, filmed=True)
    assert result.endswith(show_pictures.not_in_chat(f"Starting picture {made.pk}"))
    assert not posted(session)


@pytest.mark.usefixtures("no_wake")
def test_a_new_starting_picture_the_chat_posted_says_nothing_of_it(session: Session) -> None:
    scene = a_scene(an_ad(session))
    step = a_step(scene, session, SceneStep.Status.RUNNING)
    made = a_picture(scene, step=step)
    result = finish(step, made, filmed=False)
    assert "show_pictures" not in result
    assert len(posted(session)) == 1


@pytest.mark.usefixtures("no_wake")
def test_a_picture_that_finished_on_hold_keeps_its_own_line(session: Session) -> None:
    Session.objects.filter(pk=session.pk).update(on_hold_since=timezone.now())
    scene = a_scene(an_ad(session))
    step = a_step(scene, session, SceneStep.Status.RUNNING)
    made = a_picture(scene, step=step)
    result = finish(step, made, filmed=True)
    assert result.startswith(tasks.FINISHED_ON_HOLD) and "show_pictures" not in result


@pytest.mark.usefixtures("no_wake")
def test_a_new_end_picture_says_it_isnt_in_the_chat(session: Session) -> None:
    scene = a_scene(an_ad(session))
    step = a_step(scene, session, SceneStep.Status.RUNNING)
    SceneStep.objects.filter(pk=step.pk).update(kind=SceneStep.Kind.END_SCENE_PICTURE)
    step.refresh_from_db()
    made = a_picture(scene, END, step=step)
    work = tasks.StepWork(
        make=lambda _step: made,
        finished=lambda _step, _made: "Scene 1. End picture ready.",
        shown=tasks.STEP_WORK[SceneStep.Kind.END_SCENE_PICTURE].shown,
    )
    tasks._finish(step, work, made, session, tracing.Traced())
    step.refresh_from_db()
    assert step.result.endswith(show_pictures.not_in_chat(f"End picture {made.pk}"))
