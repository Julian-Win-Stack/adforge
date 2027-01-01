"""Every shot of a clothes ad says how far the camera is and whether it ends on an end picture
(spec #2194). Called directly; the plan through a chat is in test_idea_feeling.py."""

import re
from typing import Any

import pytest

from adforge import file_store, tracing
from agents import one_agent_scenes, plan_tools, tasks
from agents.loop import ToolResult
from agents.models import ToolCall
from agents.producer_scenes import OneAgentEditScene
from chat.models import Session
from jobs import plan_checks, plan_edits, scene_look, scene_pictures, stale, work
from jobs.clothes_ad import CLOTHES_AD, LONGER_SHOTS
from jobs.clothes_ad_notes import END_PICTURE_WHEN
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.picture_rules import CLOTHES_AD_KEEP_MOVING, CLOTHES_AD_STAY_IN_PLACE
from jobs.plan_form import FreeScenePlan, SceneWithPurpose, restore_archived_plan
from jobs.scene_paths import free_scene_path

from .test_free_scene_plan import free_plan

CLOTHES_PLAN = {"idea": {"title": "Out the door", "story_shape": CLOTHES_AD, LONGER_SHOTS: True}}
WEARER = {
    "name": "Mara",
    "looks": "Dark curls",
    "gender": "woman",
    "voice": "",
    "age": "late twenties",
}
END_PICTURE_OWED = re.escape(plan_checks.END_PICTURE_BLANK.format(number=1))


WALK = {
    "shows": "Mara walks past a doorway in the dress.",
    "purpose": "Show the whole piece moving.",
    "people": ["Mara"],
    "seconds": 2.5,
    "text_only": False,
    "product_motion": "moved",
    "photo_showing_shot": "none",
    "photo_this_way": "none",
    "draw_reason": "No shop photo shows this view.",
}


def _shot(**changes: Any) -> SceneWithPurpose:
    return FreeScenePlan.model_validate({**WALK, **changes}).for_storage()


def _clothes_job() -> Job:
    return Job(chosen_plan=CLOTHES_PLAN)


@pytest.mark.parametrize(
    ("boxes", "missing"),
    [
        ({}, [plan_checks.DISTANCE_BLANK, plan_checks.END_PICTURE_BLANK]),
        ({"distance": "wide"}, [plan_checks.END_PICTURE_BLANK]),
        ({"ends_on_end_picture": "no"}, [plan_checks.DISTANCE_BLANK]),
        ({"distance": "wide", "ends_on_end_picture": "no"}, []),
    ],
)
@pytest.mark.parametrize("people", [["Mara"], []], ids=["with a person", "the piece alone"])
def test_a_clothes_ad_shot_is_sent_back_for_each_blank_box(
    boxes: dict[str, str], missing: list[str], people: list[str]
) -> None:
    shot = _shot(people=people, **boxes)
    assert plan_checks.clothes_ad_shot_problems(_clothes_job(), [shot], checking={1}) == [
        problem.format(number=1) for problem in missing
    ]


@pytest.mark.parametrize(
    "shot",
    [_shot(text_only=True), _shot(owner_video=1)],
    ids=["a words page", "the owner's own footage"],
)
def test_a_scene_with_no_drawn_shot_is_not_asked(shot: SceneWithPurpose) -> None:
    assert plan_checks.clothes_ad_shot_problems(_clothes_job(), [shot], checking={1}) == []


@pytest.mark.parametrize("plan", [None, {"idea": {"title": "A gift", "story_shape": "try-on"}}])
def test_another_ad_is_not_asked_and_keeps_no_answer(plan: dict[str, Any] | None) -> None:
    job = Job(chosen_plan=plan)
    assert plan_checks.clothes_ad_shot_problems(job, [_shot()], checking={1}) == []
    answered = _shot(distance="wide", ends_on_end_picture="yes")
    kept = plan_checks.without_unasked_end_picture(job, answered)
    assert kept == answered.model_copy(update={"ends_on_end_picture": None})
    assert plan_checks.without_unasked_end_picture(_clothes_job(), answered) == answered


def test_a_restored_saved_plan_is_not_asked() -> None:
    with restore_archived_plan():
        assert plan_checks.clothes_ad_shot_problems(_clothes_job(), [_shot()], checking={1}) == []


def test_both_boxes_are_on_the_saved_shot_and_read_back() -> None:
    shot = _shot(distance="detail", ends_on_end_picture="yes")
    scene = plan_checks.new_scene(_clothes_job(), 1, shot, free_scene_path(shot))
    assert (scene.distance, scene.ends_on_end_picture) == ("detail", "yes")
    read_back = plan_edits.scene_plan(scene)
    assert isinstance(read_back, SceneWithPurpose)
    assert (read_back.distance, read_back.ends_on_end_picture) == ("detail", "yes")

    unsaid = plan_checks.new_scene(_clothes_job(), 1, _shot(), free_scene_path(shot))
    assert unsaid.ends_on_end_picture == ""
    read_back = plan_edits.scene_plan(unsaid)
    assert isinstance(read_back, SceneWithPurpose) and read_back.ends_on_end_picture is None


def test_the_boxes_help_says_when_a_shot_ends_on_an_end_picture() -> None:
    help_text = FreeScenePlan.model_fields["ends_on_end_picture"].description
    assert help_text is not None and END_PICTURE_WHEN[1:] in help_text


@pytest.fixture
def ad(session_id: str) -> Job:
    job = Job.start(Session.objects.get(pk=session_id))
    job.chosen_plan, job.cast = CLOTHES_PLAN, [WEARER]
    job.save(update_fields=["chosen_plan", "cast"])
    return job


def _saved(job: Job, **boxes: str) -> Scene:
    shot = _shot(**boxes)
    scene = plan_checks.new_scene(job, 1, shot, free_scene_path(shot))
    scene.save()
    return scene


def _edit(job: Job, **changes: Any) -> plan_edits.Edited:
    return plan_edits.edit_form_scene(
        job, 1, _shot(**changes), None, line_change_reason="", person=None, voice=None
    )


@pytest.mark.django_db
def test_a_changed_shot_takes_both_boxes_in_the_same_step(ad: Job) -> None:
    _saved(ad, distance="wide", ends_on_end_picture="no")
    standing = {"shows": "Mara stands by the doorway.", "distance": "close"}
    with pytest.raises(plan_edits.CantEdit, match=END_PICTURE_OWED):
        _edit(ad, **standing)
    _edit(ad, **standing, ends_on_end_picture="yes")
    scene = ad.scenes.get()
    assert (scene.distance, scene.ends_on_end_picture) == ("close", "yes")


@pytest.mark.django_db
def test_an_added_shot_is_asked_too(ad: Job) -> None:
    _saved(ad)
    with pytest.raises(
        plan_edits.CantEdit, match=re.escape(plan_checks.DISTANCE_BLANK.format(number=2))
    ):
        plan_edits.add_form_scene(ad, 2, _shot(), None, person=None, voice=None)


@pytest.mark.django_db
def test_a_shot_saved_before_the_box_is_asked_only_when_its_view_changes(ad: Job) -> None:
    _saved(ad)
    _edit(ad, seconds=2)
    scene = ad.scenes.get()
    assert (scene.seconds, scene.distance, scene.ends_on_end_picture) == (2, "", "")
    with pytest.raises(plan_edits.CantEdit, match=END_PICTURE_OWED):
        _edit(ad, seconds=2, shows="Mara climbs the steps.")


def _filmed(scene: Scene) -> ProducedItem:
    """Its starting picture and the clip made from it, as the steps save them."""
    assert scene.job.session is not None
    call = ToolCall.objects.create(
        session=scene.job.session,
        job=scene.job,
        agent="producer",
        tool="film",
        call_id="film",
        arguments={},
    )
    steps = [
        scene.steps.create(
            tool_call=call,
            kind=kind,
            status=SceneStep.Status.FINISHED,
            **SceneStep.snapshot(scene),
        )
        for kind in (SceneStep.Kind.DRAW_SCENE_PICTURE, SceneStep.Kind.FILM_SCENE)
    ]
    picture = scene.produced.create(
        job=scene.job, step=steps[0], kind=ProducedItem.Kind.STARTING_PICTURE, file="start.png"
    )
    return scene.produced.create(
        job=scene.job, step=steps[1], kind=ProducedItem.Kind.CLIP, file="a.mp4", picture=picture
    )


@pytest.mark.django_db
def test_saying_the_boxes_keeps_a_filmed_shot_of_a_person(ad: Job) -> None:
    """Its picture was not drawn from a distance, so naming one costs no new footage, even while
    the shot is being made or its result waits to be shown."""
    scene = _saved(ad)
    _filmed(scene)
    planned = scene.plan_print()
    scene.steps.create(
        tool_call=ToolCall.objects.get(),
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
        status=SceneStep.Status.RUNNING,
        **SceneStep.snapshot(scene),
    )

    for distance, ends in (("wide", "no"), ("detail", "yes")):
        edited = _edit(ad, distance=distance, ends_on_end_picture=ends)
        scene = ad.scenes.get()
        assert (scene.distance, scene.ends_on_end_picture) == (distance, ends)
        assert edited.stale == [] and stale.stale_steps(scene) == []
        picture = scene.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE)
        assert scene_pictures.matches(picture, scene)
        assert scene.plan_print() == planned
    # What it shows still counts.
    scene.shows = "Mara climbs the steps."
    assert SceneStep.Kind.CLIP in stale.stale_steps(scene)


@pytest.mark.django_db
@pytest.mark.parametrize(("now", "current"), [("close", True), ("wide", False)])
def test_a_picture_drawn_from_a_distance_before_the_box_still_fits_only_that_distance(
    ad: Job, now: str, current: bool
) -> None:
    _filmed(_saved(ad, distance="close"))

    _edit(ad, distance=now, ends_on_end_picture="no")

    scene = ad.scenes.get()
    picture = scene.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert picture.step is not None
    assert scene_pictures.matches(picture, scene) is current
    assert (
        SceneStep.objects.filter(pk=picture.step.pk, **SceneStep.picture_made_for(scene)).exists()
        is current
    )
    assert (stale.stale_steps(scene) == []) is current


def _replanned(scene: Scene, *, kept: bool, blank: tuple[str, ...], **changes: Any) -> list[str]:
    """What a replan of the saved shot still owes, its `blank` boxes taken from the saved shot."""
    shot = plan_tools._StoredReplannedScene(**_shot(**changes).model_dump(), same_as=1)
    saved = plan_tools._SavedPlan.model_construct(scenes=[shot], music_mood="", product_photos=[])
    saved._inherited_boxes = {1: dict.fromkeys(blank)}
    return saved._clothes_ad_problems(scene.job, {1: scene}, {1: scene} if kept else {}, {}, [shot])


@pytest.mark.django_db
def test_a_replanned_shot_takes_over_the_boxes_only_while_its_view_stays(ad: Job) -> None:
    boxes = {"distance": "detail", "ends_on_end_picture": "yes"}
    scene = _saved(ad, **boxes)
    blank = tuple(boxes)
    assert _replanned(scene, kept=False, blank=blank, **boxes, seconds=2) == []
    walking = {**boxes, "shows": "Mara climbs the steps."}
    assert _replanned(scene, kept=False, blank=(), **walking) == []
    assert _replanned(scene, kept=False, blank=blank, **walking) == [
        plan_checks.DISTANCE_BLANK.format(number=1),
        plan_checks.END_PICTURE_BLANK.format(number=1),
    ]


@pytest.mark.django_db
def test_a_kept_shot_from_before_the_box_says_both_or_neither(ad: Job) -> None:
    scene = _saved(ad)
    assert _replanned(scene, kept=True, blank=plan_checks.CLOTHES_AD_BOXES) == []
    assert _replanned(scene, kept=True, blank=("distance",), ends_on_end_picture="yes") == [
        plan_checks.DISTANCE_BLANK.format(number=1)
    ]


@pytest.mark.django_db
def test_an_earlier_version_brings_back_the_boxes_it_was_filmed_with(ad: Job) -> None:
    scene = _saved(ad, distance="wide", ends_on_end_picture="no")
    said = _filmed(scene)
    _edit(ad, distance="detail", ends_on_end_picture="yes")

    def brought_back(clip: ProducedItem) -> tuple[str, str]:
        clip = ProducedItem.objects.get(pk=clip.pk)
        row = work.version_scene_row(work.Version(1, "", clip.picture, clip, None))
        return row["distance"], row["ends_on_end_picture"]

    assert brought_back(said) == ("wide", "no")
    # One filmed before the boxes goes back to not having said them.
    assert said.step is not None
    said.step.said_boxes = {}
    said.step.save(update_fields=["said_boxes"])
    assert brought_back(said) == ("", "")


@pytest.mark.django_db
def test_another_ads_edited_or_added_shot_keeps_no_answer(ad: Job) -> None:
    ad.chosen_plan = {"idea": {"title": "A gift"}}
    ad.save(update_fields=["chosen_plan"])
    _saved(ad)
    answered = {"distance": "wide", "ends_on_end_picture": "no"}
    _edit(ad, **answered)
    plan_edits.add_form_scene(ad, 2, _shot(**answered), None, person=None, voice=None)
    assert list(ad.scenes.values_list("distance", "ends_on_end_picture")) == [("wide", "")] * 2


@pytest.mark.parametrize(
    ("scene", "told"),
    [
        (Scene(distance="wide", ends_on_end_picture="no", saved_person_in_shot=True), ""),
        (
            Scene(distance="wide", ends_on_end_picture="no", saved_person_in_shot=False),
            "Shot distance: wide.",
        ),
        (Scene(distance="wide", saved_person_in_shot=True), "Shot distance: wide."),
        (Scene(), ""),
    ],
    ids=["a person in a clothes ad", "the piece alone", "a person in another ad", "not said"],
)
def test_a_picture_request_says_the_distance_as_before(scene: Scene, told: str) -> None:
    assert scene_look.distance_line(scene) == told


def _plan_call(job: Job, tool: str) -> ToolCall:
    assert job.session is not None
    return ToolCall.objects.create(
        session=job.session,
        job=job,
        agent="producer",
        tool=tool,
        call_id=tool,
        arguments={},
        form_version=OneAgentEditScene.form_version,
    )


def _told_to_stay(answer: str) -> tuple[bool, bool]:
    return CLOTHES_AD_STAY_IN_PLACE in answer, CLOTHES_AD_KEEP_MOVING in answer


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("before", "after", "pictured", "told"),
    [
        ("no", "yes", True, (True, False)),
        ("yes", "no", True, (False, True)),
        ("yes", "yes", True, (False, False)),
        # Its picture is still to be made, and brings the note.
        ("no", "yes", False, (False, False)),
    ],
)
def test_an_answer_changed_after_the_picture_brings_its_own_advice(
    ad: Job, before: str, after: str, pictured: bool, told: tuple[bool, bool]
) -> None:
    scene = _saved(ad, distance="wide", ends_on_end_picture=before)
    if pictured:
        _filmed(scene)
    edit = OneAgentEditScene.model_validate(
        {"scene": 1, "scene_plan": {**WALK, "distance": "wide", "ends_on_end_picture": after}}
    )

    assert _told_to_stay(edit.run(_plan_call(ad, "edit_scene"))) == told


@pytest.mark.django_db
@pytest.mark.parametrize(("before", "after"), [("no", "yes"), ("yes", "no"), ("yes", "yes")])
def test_a_picture_finished_after_the_answer_changed_follows_the_new_one(
    ad: Job, monkeypatch: pytest.MonkeyPatch, before: str, after: str
) -> None:
    scene = _saved(ad, distance="wide", ends_on_end_picture=before)
    row = scene.steps.create(
        tool_call=_plan_call(ad, "draw_starting_picture"),
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
        status=SceneStep.Status.RUNNING,
        **SceneStep.snapshot(scene),
    )
    # Read before the edit, as the drawing step does.
    step = SceneStep.objects.select_related("scene__job", "tool_call__session").get(pk=row.pk)
    made = scene.produced.create(
        job=ad, step=step, kind=ProducedItem.Kind.STARTING_PICTURE, file="start.png"
    )
    _edit(ad, distance="wide", ends_on_end_picture=after)
    monkeypatch.setattr(one_agent_scenes, "result", lambda _: ToolResult("Drawn.", []))
    assert ad.session is not None

    done = tasks.StepWork(make=lambda *_: None, finished=one_agent_scenes.finished)
    tasks._finish(step, done, made, ad.session, tracing.Traced())

    row.refresh_from_db()
    assert (CLOTHES_AD_STAY_IN_PLACE in row.result) is (after == "yes")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("before", "after", "told"),
    [("no", "yes", (True, False)), ("yes", "no", (False, True)), ("yes", "yes", (False, False))],
)
def test_a_replan_that_changes_a_kept_shots_answer_brings_its_own_advice(
    ad: Job, before: str, after: str, told: tuple[bool, bool]
) -> None:
    _filmed(_saved(ad, distance="wide", ends_on_end_picture=before))
    ad.product.page_html_key = file_store.save("dress.html", b"<title>Dress</title>")
    ad.product.save(update_fields=["page_html_key"])
    kept = {**WALK, "same_as": 1, "distance": "wide", "ends_on_end_picture": after}
    replan = plan_tools.OneAgentWritePlan.model_validate(
        free_plan(kept, product_option=None, product_colour="", product_photos=[], cast=[WEARER])
    )

    answer = replan.run(_plan_call(ad, "write_plan"))

    assert "Scene 1 kept earlier scene 1" in answer
    assert _told_to_stay(answer) == told
