"""The fix steps of a clothes ad's product that came out wrong in a shot (spec #2194, solution F).
Called directly."""

from typing import Any

import pytest

from adforge import tracing
from agents import fix_steps, look_check, tasks
from agents.fix_steps import (
    ALL_TAKEN,
    DISTANCE_KEPT,
    DRAW_AT_REST,
    DRAW_CLOSER,
    FAILED,
    FIX_STEPS,
    NOT_TRIED,
    PASSED,
    PICTURE_FIRST,
    PICTURE_FOR_STEP,
    PLANNED,
    STEP_WORDS,
    TRIED,
)
from agents.look_check import SELF, CheckProductLook, Enlarged
from agents.models import AskedChange, AskedChangeFiling, AskedChangeScene, ToolCall
from agents.one_agent_filming import CLIP_TRIES, FilmScene, retry_notes
from agents.one_agent_note import scene_now
from chat.models import Message, Session
from jobs import clip_judge
from jobs.models import (
    BEFORE_FIX_STEP,
    AgentFix,
    AgentFixTry,
    Job,
    ProducedItem,
    Scene,
    SceneAgentRun,
    SceneStep,
)
from jobs.picture_rules import CLOTHES_AD_STAY_IN_PLACE

from .test_clothes_ad_boxes import CLOTHES_PLAN, WEARER, _saved

pytestmark = pytest.mark.django_db

FAULT = "the trim became a plain band"
FAILED_TRY = TRIED.format(outcome=FAILED.format(words=FAULT))
PASSED_TRY = TRIED.format(outcome=PASSED)
PLANNED_TRY = f"{PLANNED}, {FAILED.format(words=FAULT)}"
NEXT = {number: f"Next: step {number}, {words}." for number, words in STEP_WORDS.items()}


@pytest.fixture
def ad(session_id: str) -> Job:
    job = Job.start(Session.objects.get(pk=session_id))
    job.chosen_plan, job.cast = CLOTHES_PLAN, [WEARER]
    job.save(update_fields=["chosen_plan", "cast"])
    return job


def _ruling(went: str) -> dict[str, Any]:
    if went == "another reason":
        seen = {"answer": "yes", "what": "A hand goes through the rail.", "seconds": [1.0]}
        checks = {"product": "pass", "pass_through": "fail"}
        return {"verdict": "fail", "checks": checks, "answers": {"pass_through": [seen]}}
    said = {"verdict": went, "fault": FAULT if went == "fail" else None, "clip_shows": ""}
    return {"verdict": went, "checks": {"product": went}, "answers": {"product": [said]}}


def _film_call(scene: Scene, **boxes: Any) -> ToolCall:
    session = scene.job.session
    assert session is not None
    return ToolCall.objects.create(
        session=session,
        job=scene.job,
        agent="producer",
        tool="film",
        call_id=f"film-{ToolCall.objects.count()}",
        arguments={"scene": scene.number, **boxes},
        form_version=FilmScene.form_version,
    )


def _take(
    scene: Scene,
    went: str = "fail",
    *,
    step: Any = None,
    run: SceneAgentRun | None = None,
) -> AgentFixTry:
    """A finished take as filming saves it: the boxes follow the ticked step, and the take keeps
    them as they were before it and after. `went` "no clip" is a take whose filming failed."""
    before = scene.said_boxes()
    if step is not None:
        fix_steps.tick(scene, int(step))
    call = _film_call(scene, fix_step=step)
    call.scene_run = run
    call.save(update_fields=["scene_run"])
    kept = SceneStep.snapshot(scene)
    if step is not None:
        kept["said_boxes"] = {**kept["said_boxes"], BEFORE_FIX_STEP: before}
    filmed = scene.steps.create(
        tool_call=call, kind=SceneStep.Kind.FILM_SCENE, status=SceneStep.Status.FINISHED, **kept
    )
    fixing = AgentFix.objects.filter(step__scene=scene).first() or AgentFix.objects.create(
        step=filmed, is_scene_agent=True
    )
    number = fixing.tries.count() + 1
    clip = None
    if went != "no clip":
        clip = scene.produced.create(
            job=scene.job,
            step=filmed,
            kind=ProducedItem.Kind.CLIP,
            file="a.mp4",
            version=number,
            ruling=_ruling(went),
        )
    return AgentFixTry.objects.create(
        agent_fix=fixing,
        number=number,
        tool_call=call,
        step=filmed,
        clip=clip,
        sent={"scene_run": run.pk} if run is not None else None,
    )


def _told(take: AgentFixTry) -> str:
    """What the Producer is told after the take, with the shot read again from what is saved."""
    assert take.step is not None
    step = SceneStep.objects.get(pk=take.step.pk)
    failed = take.clip is not None and (take.clip.ruling or {})["verdict"] == "fail"
    return retry_notes(step, take, finding=failed)


@pytest.mark.parametrize("distance", ["close", "detail"])
def test_a_close_shot_whose_product_failed_gets_the_steps_in_order(ad: Job, distance: str) -> None:
    told = _told(_take(_saved(ad, distance=distance, ends_on_end_picture="no")))
    assert FIX_STEPS in told
    assert NEXT[1] in told
    places = [FIX_STEPS.lower().index(words) for words in STEP_WORDS.values()]
    assert places == sorted(places)


def test_the_steps_say_with_each_one_what_it_needs_of_the_starting_picture() -> None:
    lines = FIX_STEPS.splitlines()
    for number, words in STEP_WORDS.items():
        line = next(line for line in lines if line.startswith(f"{number}. "))
        assert words in line.lower() and PICTURE_FOR_STEP[number] in line


@pytest.mark.parametrize(
    ("distance", "went", "plan"),
    [
        ("wide", "fail", CLOTHES_PLAN),
        ("close", "another reason", CLOTHES_PLAN),
        ("close", "pass", CLOTHES_PLAN),
        ("close", "fail", {"idea": {"title": "A gift"}}),
    ],
    ids=["a wide shot", "failed for another reason", "passed", "another ad"],
)
def test_any_other_take_gets_no_steps(
    ad: Job, distance: str, went: str, plan: dict[str, Any]
) -> None:
    ad.chosen_plan = plan
    ad.save(update_fields=["chosen_plan"])
    told = _told(_take(_saved(ad, distance=distance, ends_on_end_picture="no"), went))
    assert FIX_STEPS not in told
    assert NOT_TRIED not in told


def test_the_list_says_how_each_step_went_and_what_is_next(ad: Job) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    _take(scene)

    told = _told(_take(scene, step=1))
    assert f"Step 1: {FAILED_TRY}. Step 2: {NOT_TRIED}. Step 3: {NOT_TRIED}. {NEXT[2]}" in told

    told = _told(_take(scene, step=2))
    assert f"Step 2: {FAILED_TRY}. Step 3: {NOT_TRIED}. {NEXT[3]}" in told
    # Ticking step 2 made the shot end on an end picture; that is not its plan from the start.
    assert PLANNED not in told

    last = _take(scene, step=3)
    told = _told(last)
    assert f"Step 3: {FAILED_TRY}. Next: {ALL_TAKEN}." in told


def test_a_step_that_passed_is_listed_without_a_next_one(ad: Job) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    _take(scene, step=1)
    told = _told(_take(scene, "pass", step=2))
    assert f"Step 1: {FAILED_TRY}. Step 2: {PASSED_TRY}. Step 3: {NOT_TRIED}." in told
    assert "Next:" not in told and FIX_STEPS not in told


def test_a_wide_shot_with_a_step_on_record_keeps_its_list(ad: Job) -> None:
    """Its list says what is next, so today's "a different scene" is left out."""
    scene = _saved(ad, distance="wide", ends_on_end_picture="no")
    _take(scene, step=1)
    told = _told(_take(scene))
    assert f"Step 1: {FAILED_TRY}" in told and NEXT[2] in told
    assert FIX_STEPS not in told and "Try a different scene" not in told


def test_with_no_tries_left_no_step_is_named_next(ad: Job) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    takes = [_take(scene) for _ in range(CLIP_TRIES)]
    assert NEXT[1] in _told(takes[0])
    told = _told(takes[-1])
    assert FIX_STEPS in told and "Next:" not in told


def test_a_close_shot_planned_with_an_end_picture_starts_at_step_3(ad: Job) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="yes")
    told = _told(_take(scene))
    for number in (1, 2):
        assert f"Step {number}: {PLANNED_TRY}." in told
    assert NEXT[3] in told
    # Still so once step 3 is taken.
    told = _told(_take(scene, step=3))
    assert f"Step 2: {PLANNED_TRY}" in told and ALL_TAKEN in told


def test_step_3_on_the_very_first_take_counts_the_planned_steps(ad: Job) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="yes")
    told = _told(_take(scene, step=3))
    assert f"Step 1: {PLANNED}. Step 2: {PLANNED}. Step 3: {FAILED_TRY}." in told


def test_a_shot_made_close_in_the_plan_for_step_3_was_not_planned_close(ad: Job) -> None:
    scene = _saved(ad, distance="wide", ends_on_end_picture="yes")
    _take(scene)
    scene.distance = "close"
    scene.save(update_fields=["distance"])
    told = _told(_take(scene, step=3))
    assert f"Step 1: {NOT_TRIED}. Step 2: {NOT_TRIED}. Step 3: {FAILED_TRY}." in told


def test_an_end_picture_added_to_the_plan_counts_only_once_filmed(ad: Job) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    moving = _take(scene)
    scene.ends_on_end_picture = "yes"
    scene.save(update_fields=["ends_on_end_picture"])
    assert NEXT[1] in _told(moving)
    assert NEXT[3] in _told(_take(scene))


def test_a_step_whose_filming_gave_no_clip_is_not_taken(ad: Job) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    _take(scene)
    _take(scene, "no clip", step=2)
    told = _told(_take(scene))
    assert f"Step 1: {NOT_TRIED}. Step 2: {NOT_TRIED}." in told and NEXT[1] in told


@pytest.mark.parametrize("sent", ["1", 1])
def test_a_step_is_listed_however_its_number_was_sent(ad: Job, sent: Any) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    assert f"Step 1: {FAILED_TRY}" in _told(_take(scene, step=sent))


def test_a_value_that_is_no_step_is_listed_as_none(ad: Job) -> None:
    take = _take(_saved(ad, distance="close", ends_on_end_picture="no"))
    ToolCall.objects.filter(pk=take.tool_call_id).update(arguments={"fix_step": [1]})
    assert f"Step 1: {NOT_TRIED}" in _told(AgentFixTry.objects.get(pk=take.pk))


def _filed(scene: Scene) -> AskedChangeFiling:
    """The shop owner's change, filed with the box that says the product looks wrong at yes."""
    session = scene.job.session
    assert session is not None
    number = session.messages.count() + 1
    message = session.messages.create(
        seq=number, role=Message.Role.USER, text="The trim is blurred."
    )
    change = AskedChange.objects.create(session=session, number=number, description="A clear trim")
    call = _film_call(scene)
    call.tool = "file_scene_change"
    call.save(update_fields=["tool"])
    return AskedChangeFiling.objects.create(
        coverage=AskedChangeScene.objects.create(change=change, scene=scene),
        owner_message=message,
        tool_call=call,
        instruction="Show the trim clearly.",
        product_looks_wrong=True,
    )


def _owner_run(scene: Scene) -> SceneAgentRun:
    """The run the shop owner's change opens, with its own tries."""
    fixing = AgentFix.objects.get()
    number = fixing.scene_runs.count() + 2
    return fixing.scene_runs.create(number=number, clips=1, asked_filing=_filed(scene))


def test_steps_used_up_before_the_owners_change_do_not_end_its_tries(ad: Job) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    for step in STEP_WORDS:
        _take(scene, step=step)
    run = _owner_run(scene)
    assert ALL_TAKEN not in scene_now(scene)
    told = _told(_take(scene, step=1, run=run))
    assert f"Step 3: {FAILED_TRY}" in told
    # Step 2 already made the shot end on an end picture, so that much still holds.
    assert NEXT[3] in told and ALL_TAKEN not in told


def test_the_scene_line_names_the_same_next_step_as_the_list(ad: Job) -> None:
    """Not "a different scene", which today's line says after two tries."""
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    _take(scene, step=1)
    AgentFix.objects.get().scene_runs.create(number=1, clips=2)
    assert NEXT[2] in scene_now(scene)
    _take(scene, "pass", step=2)
    assert "Next: step" not in scene_now(scene)


@pytest.mark.parametrize(
    ("before", "step", "after"),
    [
        (("wide", "no"), 1, ("wide", "no")),
        (("wide", "no"), 2, ("wide", "yes")),
        (("wide", "no"), 3, ("close", "no")),
        # Closer than close already.
        (("detail", "yes"), 3, ("detail", "yes")),
    ],
)
def test_the_boxes_follow_the_ticked_step(
    ad: Job, before: tuple[str, str], step: int, after: tuple[str, str]
) -> None:
    scene = _saved(ad, distance=before[0], ends_on_end_picture=before[1])
    fix_steps.tick(scene, step)
    scene.refresh_from_db()
    assert (scene.distance, scene.ends_on_end_picture) == after


@pytest.mark.parametrize(
    ("ends", "step", "told"),
    [("no", 1, True), ("no", 2, True), ("no", 3, False), ("yes", 1, False), ("yes", 2, False)],
)
def test_only_a_shot_planned_as_moving_is_told_to_be_drawn_at_rest(
    ad: Job, ends: str, step: int, told: bool
) -> None:
    answer = fix_steps.tick(_saved(ad, distance="close", ends_on_end_picture=ends), step)
    assert (DRAW_AT_REST.format(scene=1) in answer) is told
    assert (CLOTHES_AD_STAY_IN_PLACE in answer) is told


def test_a_picture_drawn_from_its_distance_is_not_put_out_of_date(ad: Job) -> None:
    """The piece alone: its picture was drawn from "wide", so zooming in starts in the plan."""
    scene = _saved(ad, distance="wide", ends_on_end_picture="no")
    scene.saved_person_in_shot = False
    scene.save(update_fields=["saved_person_in_shot"])
    answer = fix_steps.tick(scene, 3)
    scene.refresh_from_db()
    assert scene.distance == "wide"
    assert DISTANCE_KEPT.format(scene=1) in answer
    # The take is a close one all the same: it gets the steps, and its texture is checked.
    assert FIX_STEPS in _told(_take(scene, step=3))
    assert clip_judge.excuses_soft_texture(scene)
    assert not clip_judge.excuses_soft_texture(scene, zoomed_in=True)


def test_a_picture_drawn_from_its_distance_before_the_box_keeps_it(ad: Job) -> None:
    scene = _saved(ad, distance="wide")
    picture = _pictured(scene)
    fix_steps.tick(scene, 2, picture=picture)
    answer = fix_steps.tick(scene, 3, picture=picture)
    assert DRAW_CLOSER.format(scene=1) in answer and DISTANCE_KEPT.format(scene=1) in answer
    assert scene.distance == "wide" and scene.current_picture() == picture


@pytest.mark.parametrize(
    ("drawn", "step", "told"),
    [("wide", 3, True), ("close", 3, False), ("detail", 3, False)]
    + [("wide", 1, False), ("wide", 2, False)],
)
def test_zooming_in_on_a_picture_not_drawn_close_is_told_to_draw_a_closer_one(
    ad: Job, drawn: str, step: int, told: bool
) -> None:
    scene = _saved(ad, distance=drawn, ends_on_end_picture="yes")
    picture = _pictured(scene)
    answer = fix_steps.tick(scene, step, picture=picture)
    assert (DRAW_CLOSER.format(scene=1) in answer) is told
    # The tick made the shot close, but the same picture is still not a close one.
    assert (DRAW_CLOSER.format(scene=1) in fix_steps.tick(scene, step, picture=picture)) is told


def test_a_picture_drawn_after_the_shot_became_close_is_a_close_one(ad: Job) -> None:
    scene = _saved(ad, distance="wide", ends_on_end_picture="yes")
    fix_steps.tick(scene, 3, picture=_pictured(scene))
    assert DRAW_CLOSER.format(scene=1) not in fix_steps.tick(scene, 3, picture=_pictured(scene))


@pytest.mark.parametrize("came_by", ["made_from", "picture"], ids=["reused", "edited"])
@pytest.mark.parametrize(("drawn", "told"), [("wide", True), ("close", False)])
def test_a_picture_made_from_another_is_as_close_as_that_one(
    ad: Job, drawn: str, told: bool, came_by: str
) -> None:
    """Not as close as the shot is once it is reused or edited."""
    scene = _saved(ad, distance=drawn, ends_on_end_picture="yes")
    source = _pictured(scene)
    scene.distance = "close" if drawn == "wide" else "wide"
    made = _pictured(scene)
    setattr(made.step, came_by, source)
    answer = fix_steps.tick(scene, 3, picture=made)
    assert (DRAW_CLOSER.format(scene=1) in answer) is told


def test_a_picture_that_kept_no_distance_is_not_known_to_be_close(ad: Job) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="yes")
    picture = _pictured(scene)
    assert picture.step is not None
    picture.step.said_boxes = {}
    assert DRAW_CLOSER.format(scene=1) in fix_steps.tick(scene, 3, picture=picture)


def test_a_take_filmed_from_example_pictures_is_not_told_of_a_starting_picture(ad: Job) -> None:
    scene = _saved(ad, distance="wide", ends_on_end_picture="yes")
    assert fix_steps.tick(scene, 3, picture=None) == ""


def test_another_ad_ignores_a_ticked_step(ad: Job) -> None:
    ad.chosen_plan = {"idea": {"title": "A gift"}}
    scene = _saved(ad, distance="wide")
    assert fix_steps.tick(scene, 2) == "" == fix_steps.tick(scene, 3, picture=_pictured(scene))
    scene.refresh_from_db()
    assert (scene.distance, scene.ends_on_end_picture) == ("wide", "")


@pytest.mark.parametrize(("box", "read"), [(1, 1), ("2", 2), (None, None), (0, None), (7, None)])
def test_no_value_in_the_box_refuses_the_call(box: Any, read: int | None) -> None:
    call = {"scene": 1, "description": "Live-action close shot.", "sounds": "Wind", "fix_step": box}
    assert FilmScene.model_validate(call).fix_step == read


def _pictured(scene: Scene) -> ProducedItem:
    drawn = scene.steps.create(
        tool_call=_film_call(scene),
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
        status=SceneStep.Status.FINISHED,
        **SceneStep.snapshot(scene),
    )
    kind = ProducedItem.Kind.STARTING_PICTURE
    return scene.produced.create(
        job=scene.job,
        step=drawn,
        kind=kind,
        file="start.png",
        version=scene.produced.filter(kind=kind).count() + 1,
    )


@pytest.mark.parametrize(("ends", "told"), [("no", True), ("yes", False)])
def test_a_ticked_take_is_filmed_and_its_answer_holds_what_it_is_told(
    ad: Job, ends: str, told: bool
) -> None:
    scene = _saved(ad, distance="wide", ends_on_end_picture=ends)
    _take(scene)
    fixing = AgentFix.objects.get()
    run = fixing.scene_runs.create(number=1, clips=1)
    _pictured(scene)
    boxes = {"description": "Live-action wide shot.", "sounds": "Wind", "fix_step": 2}
    call = _film_call(scene, **boxes)

    answer = FilmScene.model_validate({"scene": 1, **boxes}).run(call)

    filming = scene.steps.get(
        kind=SceneStep.Kind.FILM_SCENE, status=SceneStep.Status.RUNNING, tool_call=call
    )
    # The take keeps the boxes the step gave the shot, and those the plan had before it.
    now = {"distance": "wide", "ends_on_end_picture": "yes"}
    assert filming.said_boxes == {
        **now,
        BEFORE_FIX_STEP: {"distance": "wide", "ends_on_end_picture": ends},
    }
    assert filming.scene_choices().items() >= now.items()
    assert BEFORE_FIX_STEP not in filming.scene_choices()
    # Choosing the earlier take puts its boxes back.
    run.refresh_from_db()
    changed = {"ends_on_end_picture": [ends, "yes"]} if ends == "no" else {}
    assert run.scene_edits == changed
    assert (DRAW_AT_REST.format(scene=1) in answer) is told
    assert (CLOTHES_AD_STAY_IN_PLACE in answer) is told


def test_a_zoom_in_from_a_wide_picture_is_filmed_and_told_to_draw_a_closer_one(ad: Job) -> None:
    scene = _saved(ad, distance="wide", ends_on_end_picture="yes")
    _take(scene)
    AgentFix.objects.get().scene_runs.create(number=1, clips=1)
    _pictured(scene)
    boxes = {"description": "Live-action close shot.", "sounds": "Wind", "fix_step": 3}
    call = _film_call(scene, **boxes)
    answer = FilmScene.model_validate({"scene": 1, **boxes}).run(call)
    assert scene.steps.filter(status=SceneStep.Status.RUNNING, tool_call=call).exists()
    assert DRAW_CLOSER.format(scene=1) in answer


def test_a_take_finishing_after_the_distance_changed_goes_by_the_new_one(ad: Job) -> None:
    scene = _saved(ad, distance="wide", ends_on_end_picture="no")
    row = scene.steps.create(
        tool_call=_film_call(scene),
        kind=SceneStep.Kind.FILM_SCENE,
        status=SceneStep.Status.RUNNING,
        **SceneStep.snapshot(scene),
    )
    step = SceneStep.objects.select_related("scene__job", "tool_call__session").get(pk=row.pk)
    Scene.objects.filter(pk=scene.pk).update(distance="close")
    assert ad.session is not None
    done = tasks.StepWork(make=lambda *_: None, finished=lambda done, _: done.scene.distance)
    tasks._finish(step, done, None, ad.session, tracing.Traced())
    row.refresh_from_db()
    assert row.result == "close"


# --- The shop owner says the product looks wrong -----------------------------------------------


def _look_checked(scene: Scene, look_line: Any = "right") -> str:
    """What the Producer is told when it answers the look check and nothing is drawn."""
    boxes = {"look_line": look_line, "picture_change": "The trim blurs.", "fix": SELF}
    call = _film_call(scene, **boxes)
    call.tool = CheckProductLook.name
    call.save(update_fields=["tool"])
    answer = CheckProductLook.model_validate({"scene": scene.number, **boxes}).run(call)
    call.refresh_from_db()
    told = answer if isinstance(answer, str) else answer.text
    assert call.result == told
    return told


def test_a_right_look_line_brings_the_steps_and_the_shots_list(ad: Job) -> None:
    """The check passed step 1, but the owner's words decide: the next one is step 2."""
    scene = _saved(ad, distance="wide", ends_on_end_picture="no")
    _take(scene, "pass", step=1)
    filing = _filed(scene)
    told = _look_checked(scene)
    assert FIX_STEPS in told and f"Step 1: {PASSED_TRY}." in told and NEXT[2] in told
    # The picture can be right, so it isn't told to draw a new one whatever it found.
    assert look_check.SELF_TOLD_WITH_STEPS.format(scene=1) in told
    assert look_check.SELF_TOLD.format(scene=1) not in told
    filing.refresh_from_db()
    assert filing.look_checked is not None


def test_a_changed_look_line_brings_todays_answer(ad: Job) -> None:
    ad.product.product_look_status = "ready"
    ad.product.save(update_fields=["product_look_status"])
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    _filed(scene)
    told = _look_checked(scene, [{"part": "parts", "text": "a dress with an open trim"}])
    assert told.endswith(look_check.SELF_TOLD.format(scene=1))
    assert FIX_STEPS not in told


@pytest.mark.parametrize("other", ["another ad", "the owner's own footage", "a words page"])
def test_any_other_scene_gets_todays_answer(ad: Job, other: str) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    if other == "another ad":
        ad.chosen_plan = {"idea": {"title": "A gift"}}
        ad.save(update_fields=["chosen_plan"])
    elif other == "a words page":
        scene.kind = Scene.Kind.TEXT
    else:
        scene.owner_video = 1
    scene.save()
    _filed(scene)
    scene = Scene.objects.get(pk=scene.pk)
    handed, _ = look_check.hand_over(scene, Enlarged(None, []))
    assert look_check.ONLY_THE_VIDEO not in handed
    told = _look_checked(scene)
    assert told.endswith(look_check.SELF_TOLD.format(scene=1))
    assert FIX_STEPS not in told


def test_the_filing_says_what_to_answer_when_only_the_video_is_wrong(ad: Job) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    handed, _ = look_check.hand_over(scene, Enlarged(None, []))
    assert handed.endswith(look_check.ONLY_THE_VIDEO)


@pytest.mark.parametrize(("ends", "upcoming"), [("no", 1), ("yes", 3)])
def test_a_shot_with_no_step_on_record_starts_from_its_plan(
    ad: Job, ends: str, upcoming: int
) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture=ends)
    _take(scene, "pass")
    _filed(scene)
    told = _look_checked(scene)
    assert NEXT[upcoming] in told
    # A person drawn in the middle of a movement is drawn again before being held still.
    assert (DRAW_AT_REST.format(scene=1) in told) is (ends == "no")


def test_a_picture_that_changes_is_settled_before_any_step(ad: Job) -> None:
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    told = fix_steps.after_the_look_check(scene, _filed(scene), picture_changes=True)
    assert FIX_STEPS in told and PICTURE_FIRST in told
    assert NEXT[1] not in told and DRAW_AT_REST.format(scene=1) not in told


def test_a_new_change_is_not_told_every_step_is_used_up(ad: Job) -> None:
    """Steps used up for the owner's earlier change don't end the tries this one gives, but a take
    already filmed for this one counts."""
    scene = _saved(ad, distance="close", ends_on_end_picture="no")
    _take(scene)
    run = _owner_run(scene)
    for step in STEP_WORDS:
        _take(scene, step=step, run=run)
    later = _owner_run(scene)
    assert later.asked_filing is not None
    assert fix_steps.after_the_look_check(scene, later.asked_filing).endswith(NEXT[3])
    _take(scene, step=3, run=later)
    assert fix_steps.after_the_look_check(scene, later.asked_filing).endswith(f"{ALL_TAKEN}.")
