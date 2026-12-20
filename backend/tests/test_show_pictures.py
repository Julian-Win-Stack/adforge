"""show_pictures (spec #1761): the Producer posts the starting and end pictures it names into
the chat, in its order, and is answered with their chat picture numbers. A new starting or end
picture the chat didn't post tells the Producer so: a starting picture shows when it is filmed
(spec #1970). Direct, no model calls."""

import uuid

import pytest
from django.utils import timezone

from adforge import tracing
from agents import loop, one_agent_scenes, show_pictures, tasks
from agents.loop import Refused
from agents.models import PLAN_DETAIL, ToolCall
from agents.picture_budget import SCENE_STEP_REFERENCE
from agents.producer import PRODUCER, ReadPage
from agents.producer_common import ReadEarlierCall
from agents.producer_scenes import ReadAd
from agents.see import See
from chat import messages
from chat.models import Attachment, Message, Session
from jobs import plan_edits, work
from jobs.models import Job, ProducedItem, Product, Scene, SceneStep
from jobs.picture_rules import (
    BEFORE_FILM_FACT,
    BEFORE_IDEAS,
    MAIN_BEFORE_IDEAS,
    OLD_BEFORE_IDEAS,
    PEOPLE_BEFORE_FILM,
    PEOPLE_FILM_FACT,
)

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
    session = scene.job.session
    assert session is not None
    return ProducedItem.objects.create(
        job=scene.job,
        scene=scene,
        kind=ProducedItem.Kind.CLIP,
        step=a_step(scene, session),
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
    assert [files[0].version, files[2].version] == [
        work.version_label(start_2),
        work.version_label(start_1),
    ]
    # The Producer is told each picture's chat picture number, in its order.
    numbers = messages.chat_picture_numbers(message)
    assert [numbers[each.pk] for each in files] == [2, 3, 4]
    said = [
        answer.index(f"{picture.pk}{messages.as_chat_pictures([number])}")
        for picture, number in ((start_2, 2), (end_1, 3), (start_1, 4))
    ]
    assert said == sorted(said)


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
    with pytest.raises(Refused, match=show_pictures.EMPTY):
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


@pytest.mark.parametrize("field", ["paused_at", "on_hold_since"])
def test_the_pause_and_the_hold_let_it_run_since_it_starts_no_work(
    session: Session, field: str
) -> None:
    Session.objects.filter(pk=session.pk).update(**{field: timezone.now()})
    call = ToolCall.objects.create(
        session=session, agent="producer", tool="show_pictures", arguments={}, call_id="c"
    )
    assert not loop._held_by_the_pause(PRODUCER, call, show_pictures.ShowPictures)
    assert loop._held_by_the_pause(PRODUCER, call, ReadPage)


# --- Told when a new picture isn't in the chat -------------------------------------------------


def finish(step: SceneStep, made: ProducedItem, *, filmed: bool) -> str:
    session = step.scene.job.session
    assert session is not None
    if filmed:
        a_clip(step.scene, made)
    tasks._finish(step, tasks.STEP_WORK[step.kind], made, session, tracing.Traced())
    step.refresh_from_db()
    return step.result


@pytest.fixture
def no_wake(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "wake_producer", lambda _session: None)


@pytest.mark.usefixtures("no_wake")
@pytest.mark.parametrize("filmed", [False, True], ids=["first", "filmed-scene"])
def test_a_new_starting_picture_is_not_posted_and_says_it_shows_when_filmed(
    session: Session, filmed: bool
) -> None:
    scene = a_scene(an_ad(session))
    step = a_step(scene, session, SceneStep.Status.RUNNING)
    made = a_picture(scene, step=step)
    result = finish(step, made, filmed=filmed)
    assert result.endswith(
        show_pictures.shows_when_filmed(f"Starting picture {made.pk}") + f"\n\n{BEFORE_FILM_FACT}"
    )
    # No picture in the chat: only the wordless notice that tells its card it is made.
    [notice] = posted(session)
    assert notice.role == Message.Role.NOTICE and not notice.text
    assert notice.step_state == Message.StepState.MADE and notice.step_scene == scene.number
    assert not Attachment.objects.exists()


@pytest.mark.usefixtures("no_wake")
def test_a_picture_finished_after_a_reorder_uses_its_moved_hands_box(session: Session) -> None:
    job = an_ad(session)
    scene = a_scene(job)
    scene.kind = Scene.Kind.SILENT
    scene.save(update_fields=["kind"])
    a_scene(job, 2)
    job.chosen_plan = {PLAN_DETAIL: {"scenes": [{"hands": "A hand holds the mug"}, {"hands": ""}]}}
    job.save(update_fields=["chosen_plan"])
    step = a_step(scene, session, SceneStep.Status.RUNNING)
    made = a_picture(scene, step=step)
    plan_edits.reorder(job, [2, 1])

    result = finish(step, made, filmed=False)

    assert result.startswith("Scene 2's starting picture is ready.")
    assert result.endswith(PEOPLE_FILM_FACT)


@pytest.mark.parametrize(
    ("field", "value"),
    [("kind", Scene.Kind.TEXT), ("product_motion", "not shown"), ("owner_video", 1)],
    ids=["text-only", "product-not-shown", "owner-footage"],
)
def test_a_scene_without_a_new_product_shot_gets_no_before_filming_fact(
    session: Session, field: str, value: str | int
) -> None:
    scene = a_scene(an_ad(session))
    setattr(scene, field, value)
    step = a_step(scene, session)
    made = a_picture(scene, step=step)

    assert BEFORE_FILM_FACT not in one_agent_scenes.finished(step, made)


@pytest.mark.parametrize(
    ("fields", "closing"),
    [
        ({"saved_person_in_shot": True}, PEOPLE_FILM_FACT),
        ({"saved_person_in_shot": True, "product_motion": "not shown"}, PEOPLE_BEFORE_FILM),
        ({}, BEFORE_FILM_FACT),
        ({"kind": Scene.Kind.TALKING, "saved_person_in_shot": True}, BEFORE_FILM_FACT),
        ({"kind": Scene.Kind.TEXT, "saved_person_in_shot": True}, None),
        ({"owner_video": 1, "saved_person_in_shot": True}, None),
        ({"product_motion": "not shown"}, None),
    ],
    ids=["product-and-people", "people", "product", "talking", "text", "owner-footage", "neither"],
)
def test_a_starting_picture_closes_with_the_facts_that_apply(
    fields: dict[str, str | int | bool], closing: str | None
) -> None:
    scene = Scene(job=Job(), number=1, **({"kind": Scene.Kind.BROLL} | fields))
    answer = one_agent_scenes.with_before_film_fact(scene, "Picture ready.")
    expected = f"Picture ready.\n\n{closing}" if closing else "Picture ready."
    assert answer == expected


@pytest.mark.usefixtures("no_wake")
def test_reading_a_scene_or_seeing_its_saved_picture_does_not_repeat_the_fact(
    session: Session,
) -> None:
    scene = a_scene(an_ad(session))
    step = a_step(scene, session, SceneStep.Status.RUNNING)
    made = a_picture(scene, step=step)
    assert finish(step, made, filmed=False).endswith(BEFORE_FILM_FACT)

    see = See(what="starting_picture", scene=scene.number, number=made.version)
    read = ReadAd(scene=scene.number)
    seen = see.run(ToolCall(session=session, job=scene.job, tool=see.name))
    read_ad = read.run(ToolCall(session=session, job=scene.job, tool=read.name))
    assert [picture.key for picture in seen.pictures] == [made.file]
    assert f"Picture {made.pk}" in read_ad
    assert BEFORE_FILM_FACT not in seen.text and BEFORE_FILM_FACT not in read_ad


@pytest.mark.usefixtures("no_wake")
@pytest.mark.parametrize(
    ("kind", "product_motion", "closing"),
    [
        (Scene.Kind.TALKING, "", BEFORE_FILM_FACT),
        (Scene.Kind.BROLL, "still", PEOPLE_FILM_FACT),
        (Scene.Kind.BROLL, "not shown", PEOPLE_BEFORE_FILM),
    ],
    ids=["product", "product-and-people", "people"],
)
def test_explicitly_rereading_an_answer_only_leaves_out_the_film_fact(
    session: Session, kind: str, product_motion: str, closing: str
) -> None:
    scene = a_scene(an_ad(session))
    scene.kind = kind
    scene.saved_person_in_shot = True
    scene.product_motion = product_motion
    scene.save(update_fields=["kind", "saved_person_in_shot", "product_motion"])
    step = a_step(scene, session, SceneStep.Status.RUNNING)
    made = a_picture(scene, step=step)
    answer = finish(step, made, filmed=False)
    assert answer.endswith(closing)
    caller = ToolCall(session=session, agent="producer")

    background = ReadEarlierCall(call_id=f"{SCENE_STEP_REFERENCE}{step.pk}").run(caller)
    assert background.pictures[0].key == made.file
    assert closing not in background.text
    step.refresh_from_db()
    assert step.result.endswith(closing)

    inline = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="use_shop_photo",
        call_id="fitted",
        arguments={},
        result=f"Fitted.\n\n{closing}",
        finished_at=timezone.now(),
        pictures=step.pictures,
    )
    reread = ReadEarlierCall(call_id=inline.call_id).run(caller)
    assert reread.pictures[0].key == made.file
    assert reread.text.endswith("Fitted.")
    inline.refresh_from_db()
    assert inline.result.endswith(closing)

    page = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="read_page",
        call_id="page",
        arguments={},
        result=f"Read the page.\n\n{BEFORE_IDEAS}",
        finished_at=timezone.now(),
    )
    for closing in (BEFORE_IDEAS, MAIN_BEFORE_IDEAS, OLD_BEFORE_IDEAS):
        page.result = f"Read the page.\n\n{closing}"
        page.save(update_fields=["result"])

        assert ReadEarlierCall(call_id=page.call_id).run(caller).text.endswith(closing)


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


@pytest.mark.usefixtures("no_wake")
def test_resume_posts_no_held_starting_picture_and_says_it_shows_when_filmed(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    Session.objects.filter(pk=session.pk).update(on_hold_since=timezone.now())
    scene = a_scene(an_ad(session))
    step = a_step(scene, session, SceneStep.Status.RUNNING)
    made = a_picture(scene, step=step)
    finish(step, made, filmed=True)
    # Still the scene's newest and its plan unchanged: what resume would show.
    monkeypatch.setattr(tasks, "_why_not_shown", lambda _step, _made: None)
    held = tasks.show_held_results(session)
    assert held.shown == []
    assert held.not_in_chat == [show_pictures.shows_when_filmed(f"Starting picture {made.pk}")]
    assert not Attachment.objects.exists()
