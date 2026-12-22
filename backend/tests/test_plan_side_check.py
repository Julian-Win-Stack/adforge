from contextlib import nullcontext
from typing import Any

import pytest
from django.db import connection
from rest_framework.test import APIClient

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents import one_agent_scenes, product_shots
from agents.loop import Refused
from agents.models import ToolCall
from agents.plan_tools import OneAgentWritePlan
from agents.producer_scenes import OneAgentAddScene, OneAgentEditScene
from agents.product_shots import DrawProductShots
from chat.models import Message
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs import (
    library_items,
    notices,
    on_screen_check,
    photo_polish,
    product_edges,
    product_look,
    side_check,
)
from jobs.key_moment import replay_archived_clip
from jobs.library import LookFrame, entry
from jobs.models import Job, LibraryItem, ProducedItem, SceneStep
from jobs.plan_form import FreeScenePlan, restore_archived_plan
from jobs.plan_side_check import SideReview

from .conftest import HeldSteps, recorded
from .test_draw_product_shots import (  # noqa: F401
    redo,
    sent_record,
    shot,
    shots,
    six_scenes,
    start_shots,
    starting_pictures,
)
from .test_free_scene_plan import free_plan, free_scene

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("six_scenes")]

SHOT = "The camera sees the back of the mug."
SEEN = {
    "photo_shows": "the back",
    "shot_needs": "the back",
    "unseen_side": False,
    "why": "The back is visible in this picture.",
}
UNSEEN = {
    "photo_shows": "the front",
    "shot_needs": "the back",
    "unseen_side": True,
    "why": "The back is outside the photo's view.",
}


def tool_call(job: Job, name: str, arguments: dict[str, Any]) -> ToolCall:
    session = job.session
    assert session is not None
    return ToolCall.objects.create(
        session=session, job=job, tool=name, agent="producer", call_id=name, arguments=arguments
    )


def new_plan(job: Job, *, quote: str = "", shows: str = SHOT, **changes: Any) -> str:
    job.scenes.all().delete()
    job.product.page_html_key = file_store.save("mug.html", b"<title>Mug</title>")
    job.product.save(update_fields=["page_html_key"])
    arguments = free_plan(
        free_scene(shows=shows, photo_this_way=1, owner_asked_for=quote),
        product_option=None,
        **changes,
    )
    return OneAgentWritePlan.model_validate(arguments).run(tool_call(job, "write_plan", arguments))


def test_a_bad_side_joins_other_plan_problems_without_saving_the_plan(
    fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    job = Job.objects.get()
    fake_model.respond(side_check.PURPOSE, UNSEEN)

    with pytest.raises(Refused) as refusal:
        new_plan(job, key_moment=2)

    assert "Key moment:" in str(refusal.value)
    line = side_check.refusal_line(1, 1, side_check.SideAnswer.model_validate(UNSEEN))
    assert line in str(refusal.value)
    ways = side_check.refusal(job, [])
    assert str(refusal.value).count(ways) == 1
    assert not job.scenes.exists()
    assert len(recorded(api, session_id, kind=notices.SHOT_SIDE_NOT_IN_PHOTO.name)) == 1


def test_a_draw_reuses_the_plan_question_for_the_same_photo_and_words(
    fake_model: FakeModel, steps: HeldSteps
) -> None:
    job = Job.objects.get()

    def seen() -> dict[str, object]:
        assert not connection.in_atomic_block
        return SEEN

    fake_model.respond(side_check.PURPOSE, seen)
    assert new_plan(job).startswith("Saved 1 scene")
    arguments = shots(1)[1]
    arguments["shots"] = [shot(1, description=SHOT, photo_this_way=1)]
    draw = DrawProductShots.model_validate(arguments)

    assert draw.run(tool_call(job, draw.name, arguments)).startswith("Started scenes 1")
    assert len(steps.held) == 1
    assert ModelCall.objects.filter(purpose=side_check.PURPOSE).count() == 1


def test_an_unanswered_question_leaves_the_plan_and_a_developer_notice(
    fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    fake_model.respond(side_check.PURPOSE, OutsideServiceDown("Vision unavailable"))

    assert new_plan(Job.objects.get()).startswith("Saved 1 scene")
    assert recorded(api, session_id, kind=notices.SIDE_CHECK_UNANSWERED.name)


def test_a_source_that_will_be_kept_and_drawn_around_is_not_asked(
    fake_model: FakeModel,
) -> None:
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": [], "whole_product": True}
    )

    job = Job.objects.get()
    product_edges.mark(job, entry(LibraryItem.objects.get(number=1)))

    assert new_plan(job).startswith("Saved 1 scene")
    assert not ModelCall.objects.filter(purpose=side_check.PURPOSE).exists()
    assert ModelCall.objects.filter(purpose=product_edges.PURPOSE).count() == 1


@pytest.mark.parametrize("saved_edge", [False, True], ids=["unmeasured-edge", "unmeasured-polish"])
def test_keep_eligibility_does_not_commission_edge_or_polish_checks(
    fake_model: FakeModel, saved_edge: bool
) -> None:
    job = Job.objects.get()
    LibraryItem.objects.filter(number=1).update(on_screen=on_screen_check.FAILS)
    if saved_edge:
        fake_model.respond(product_edges.PURPOSE, {"edges_cut": [], "whole_product": True})
        product_edges.mark(job, entry(LibraryItem.objects.get(number=1)))
    plan = FreeScenePlan.model_validate(free_scene(shows=SHOT, photo_this_way=1)).for_storage()
    fake_model.respond(side_check.PURPOSE, SEEN)
    review = SideReview()

    assert review.run(lambda: review.problems(job, [(1, plan)], library_items.originals(job))) == []
    assert ModelCall.objects.filter(purpose=side_check.PURPOSE).count() == 1
    assert ModelCall.objects.filter(purpose=product_edges.PURPOSE).count() == int(saved_edge)
    assert not ModelCall.objects.filter(
        purpose__in=(product_look.BOX_PURPOSE, photo_polish.PURPOSE)
    ).exists()


def test_a_refused_plan_lists_photos_for_its_proposed_option(fake_model: FakeModel) -> None:
    job = Job.objects.get()
    job.product.product_options = ["Old", "New"]
    job.product.page_html_key = file_store.save("mug.html", b"<title>Mug</title>")
    job.product.save(update_fields=["product_options", "page_html_key"])
    Job.objects.filter(pk=job.pk).update(product_option="Old")
    LibraryItem.objects.filter(number=1).update(option="Old")
    LibraryItem.objects.filter(number=2).update(option="New")
    fake_model.respond(side_check.PURPOSE, UNSEEN)
    arguments = free_plan(free_scene(shows=SHOT, photo_this_way=2), product_option="New")

    with pytest.raises(Refused) as refusal:
        OneAgentWritePlan.model_validate(arguments).run(tool_call(job, "write_plan", arguments))

    job.refresh_from_db()
    proposed = library_items.originals_in(
        job, [entry(p) for p in LibraryItem.objects.all()], option="New"
    )
    assert side_check.refusal(job, [], inventory=proposed) in str(refusal.value)
    assert side_check.refusal(job, []) not in str(refusal.value)


def test_a_draft_rechecks_a_kept_photo_if_its_cast_portrait_changes_while_waiting(
    fake_model: FakeModel,
) -> None:
    job = Job.objects.get()
    mia = {"name": "Mia", "gender": "woman", "looks": "Dark curls", "voice": ""}
    job.cast = [mia]
    job.product.page_html_key = file_store.save("mug.html", b"<title>Mug</title>")
    job.product.save(update_fields=["page_html_key"])
    job.save(update_fields=["cast"])
    portrait = job.produced.create(
        kind=ProducedItem.Kind.PORTRAIT,
        file=LibraryItem.objects.get(number=1).file,
        cast_name="Mia",
    )
    LibraryItem.objects.filter(number=1).update(
        source=LookFrame(video=1, second=0, customer=True).model_dump(mode="json")
    )
    first = entry(LibraryItem.objects.get(number=1))
    second = entry(LibraryItem.objects.get(number=2))
    fake_model.respond(product_edges.PURPOSE, {"edges_cut": [], "whole_product": True})
    product_edges.mark(job, first)

    def lose_portrait() -> dict[str, object]:
        assert not connection.in_atomic_block
        job.produced.filter(pk=portrait.pk).update(file="missing-portrait.png")
        return SEEN

    fake_model.respond(side_check.PURPOSE, lose_portrait, UNSEEN)
    arguments = free_plan(
        free_scene(shows=SHOT, photo_this_way=1, people=["Mia"]),
        free_scene(shows="The mug rests on the sill.", photo_this_way=2),
        product_option=None,
        cast=[mia],
    )

    with pytest.raises(Refused) as refusal:
        OneAgentWritePlan.model_validate(arguments).run(tool_call(job, "write_plan", arguments))

    assert side_check.refusal_line(1, 1, side_check.SideAnswer.model_validate(UNSEEN)) in str(
        refusal.value
    )
    assert [
        question.images[0]["key"]
        for question in ModelCall.objects.filter(purpose=side_check.PURPOSE)
    ] == [second.file, first.file]


def test_a_timing_edit_with_the_same_words_and_photo_asks_nothing() -> None:
    job = Job.objects.get()
    original = job.scenes.get(number=1)
    arguments = {
        "scene": 1,
        "scene_plan": free_scene(shows=original.shows, photo_this_way=1, seconds=6),
    }
    edit = OneAgentEditScene.model_validate(arguments)
    edit.run(tool_call(job, edit.name, arguments))

    original.refresh_from_db()
    assert original.seconds == 6
    assert not ModelCall.objects.filter(purpose=side_check.PURPOSE).exists()


def test_an_edit_checks_when_the_same_shot_changes_from_real_to_drawn(
    fake_model: FakeModel,
) -> None:
    job = Job.objects.get()
    job.scenes.filter(number=1).update(starts_from="real_photo", start_photo=1, shows=SHOT)
    fake_model.respond(side_check.PURPOSE, UNSEEN)
    arguments = {"scene": 1, "scene_plan": free_scene(shows=SHOT, photo_this_way=1)}
    edit = OneAgentEditScene.model_validate(arguments)

    with pytest.raises(Refused) as refusal:
        edit.run(tool_call(job, edit.name, arguments))

    assert side_check.refusal_line(1, 1, side_check.SideAnswer.model_validate(UNSEEN)) in str(
        refusal.value
    )
    assert job.scenes.get(number=1).start_photo == 1


@pytest.mark.parametrize("tool", ["edit", "add"])
@pytest.mark.parametrize("refused", [False, True], ids=["seen", "unseen"])
def test_scene_changes_check_the_photo_and_a_blank_edit_keeps_the_saved_photo(
    fake_model: FakeModel, api: APIClient, session_id: str, tool: str, refused: bool
) -> None:
    job = Job.objects.get()
    words = "The camera shows the back of the mug in warm light."
    fake_model.respond(side_check.PURPOSE, UNSEEN if refused else SEEN)
    change: OneAgentEditScene | OneAgentAddScene
    if tool == "edit":
        arguments = {"scene": 1, "scene_plan": free_scene(shows=words, photo_this_way=None)}
        change = OneAgentEditScene.model_validate(arguments)
    else:
        arguments = {"at": 7, "scene_plan": free_scene(shows=words, photo_this_way=1)}
        change = OneAgentAddScene.model_validate(arguments)
    call = tool_call(job, change.name, arguments)

    if refused:
        with pytest.raises(Refused) as refusal:
            change.run(call)
        line = side_check.refusal_line(
            1 if tool == "edit" else 7, 1, side_check.SideAnswer.model_validate(UNSEEN)
        )
        assert line in str(refusal.value)
        assert job.scenes.count() == 6
        assert not job.scenes.filter(shows=words).exists()
        assert recorded(api, session_id, kind=notices.SHOT_SIDE_NOT_IN_PHOTO.name)
    else:
        change.run(call)
        assert job.scenes.get(shows=words).photo_this_way == "1"
    question = ModelCall.objects.get(purpose=side_check.PURPOSE)
    assert question.handoff["shot"] == words
    assert question.images[0]["key"] == LibraryItem.objects.get(number=1).file


def test_the_edit_checks_a_saved_photo_that_changes_while_waiting_for_vision(
    fake_model: FakeModel,
) -> None:
    job = Job.objects.get()

    def changed_photo() -> dict[str, object]:
        assert not connection.in_atomic_block
        job.scenes.filter(number=1).update(photo_this_way="2")
        return UNSEEN

    fake_model.respond(side_check.PURPOSE, changed_photo, SEEN)
    arguments = {"scene": 1, "scene_plan": free_scene(shows=SHOT, photo_this_way=None)}
    edit = OneAgentEditScene.model_validate(arguments)

    edit.run(tool_call(job, edit.name, arguments))

    assert job.scenes.get(number=1).photo_this_way == "2"
    photos = [item.file for item in LibraryItem.objects.order_by("number")]
    assert [
        question.images[0]["key"]
        for question in ModelCall.objects.filter(purpose=side_check.PURPOSE)
    ] == photos


@pytest.mark.parametrize(
    "scene_choices",
    [
        {"text_only": True},
        {"owner_video": 1},
        {"start_photo": 1},
        {"product_motion": "not shown"},
        {"photo_this_way": "none"},
        {"photo_this_way": None},
    ],
)
def test_ineligible_shots_have_no_side_question(scene_choices: dict[str, Any]) -> None:
    job = Job.objects.get()
    scene = FreeScenePlan.model_validate(free_scene(**({"photo_this_way": 1} | scene_choices)))
    review = SideReview()

    assert (
        review.run(
            lambda: review.problems(job, [(1, scene.for_storage())], library_items.originals(job))
        )
        == []
    )
    assert not ModelCall.objects.filter(purpose=side_check.PURPOSE).exists()


@pytest.mark.parametrize("archived", ["plan", "clip", None])
def test_archive_operations_and_the_kill_switch_skip_the_question(
    archived: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from django.conf import settings

    job = Job.objects.get()
    if archived is None:
        monkeypatch.setattr(settings, "SIDE_CHECK_BEFORE_DRAW", False)
    context = (
        restore_archived_plan()
        if archived == "plan"
        else replay_archived_clip()
        if archived == "clip"
        else nullcontext()
    )
    scene = FreeScenePlan.model_validate(free_scene(photo_this_way=1)).for_storage()
    review = SideReview()
    with context:
        assert (
            review.run(lambda: review.problems(job, [(1, scene)], library_items.originals(job)))
            == []
        )
    assert not ModelCall.objects.filter(purpose=side_check.PURPOSE).exists()


OPEN_SHOT = "Show the inside of the closed pack."
HIDDEN = {**SEEN, "hidden_state": True, "what_hidden": "the inside of the pack"}


@pytest.mark.parametrize("entry_point", ["plan", "edit", "add", "draw"])
def test_a_hidden_state_refuses_before_a_picture_is_drawn(
    entry_point: str, fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    job = Job.objects.get()
    fake_model.respond(side_check.PURPOSE, HIDDEN)
    scene = free_scene(shows=OPEN_SHOT, photo_this_way=1)

    with pytest.raises(Refused) as refusal:
        if entry_point == "plan":
            new_plan(job, shows=OPEN_SHOT, key_moment=2)
        elif entry_point == "edit":
            arguments = {"scene": 1, "scene_plan": scene}
            edit = OneAgentEditScene.model_validate(arguments)
            edit.run(tool_call(job, edit.name, arguments))
        elif entry_point == "add":
            arguments = {"at": 7, "scene_plan": scene}
            add = OneAgentAddScene.model_validate(arguments)
            add.run(tool_call(job, add.name, arguments))
        else:
            arguments = shots(shots=[shot(1, description=OPEN_SHOT, photo_this_way=1)])[1]
            draw = DrawProductShots.model_validate(arguments)
            draw.run(tool_call(job, draw.name, arguments))

    number = 7 if entry_point == "add" else 1
    assert f"Scene {number}: the shot shows the inside of the pack" in str(refusal.value)
    assert "Nothing was drawn and nothing was charged." in str(refusal.value)
    assert "front: 1; side: 2" in str(refusal.value)
    assert ("Key moment:" in str(refusal.value)) is (entry_point == "plan")
    assert not job.scenes.filter(shows=OPEN_SHOT).exists()
    assert not SceneStep.objects.exists()
    assert not ModelCall.objects.filter(purpose=product_shots.SHOT_PURPOSE).exists()
    assert ModelCall.objects.get(purpose=side_check.PURPOSE).tool_call_id is None
    assert len(recorded(api, session_id, kind="shot_hidden_state_not_in_photo")) == 1


@pytest.mark.parametrize("source", ["owner request", "agent words", "clipped negation"])
def test_only_an_owner_quote_skips_both_questions(
    source: str, fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    job = Job.objects.get()
    assert job.session is not None
    role = Message.Role.AGENT if source == "agent words" else Message.Role.USER
    text = f"Please do not {OPEN_SHOT.lower()}" if source == "clipped negation" else OPEN_SHOT
    job.session.messages.create(seq=100, text=text, role=role)
    fake_model.respond(
        side_check.PURPOSE,
        {**HIDDEN, **UNSEEN},
    )

    if source != "owner request":
        with pytest.raises(Refused) as refused:
            new_plan(job, quote=OPEN_SHOT, shows=OPEN_SHOT)
        assert "were not found in the owner's messages" in str(refused.value)
        assert "the shot's camera sees the back" in str(refused.value)
        assert "the shot shows the inside of the pack" in str(refused.value)
        assert ModelCall.objects.filter(purpose=side_check.PURPOSE).count() == 1
        assert recorded(api, session_id, kind="shot_owner_quote_not_found")
        return

    answer = new_plan(job, quote=OPEN_SHOT, shows=OPEN_SHOT)

    line = "Scene 1 was drawn as the owner asked."
    assert answer.count(line) == 1
    assert job.scenes.get().owner_asked_for == OPEN_SHOT
    assert not ModelCall.objects.filter(purpose=side_check.PURPOSE).exists()
    assert len(recorded(api, session_id, kind="shot_drawn_on_owner_request")) == 1


def test_old_side_answer_is_reused_without_the_new_fields(fake_model: FakeModel) -> None:
    job = Job.objects.get()
    file = LibraryItem.objects.get(number=1).file
    fake_model.respond(side_check.PURPOSE, SEEN)
    side_check.ask(job, file, SHOT, scene=1)
    ModelCall.objects.filter(purpose=side_check.PURPOSE).update(output=SEEN)

    answer = side_check.ask(job, file, SHOT, scene=1)

    assert answer is not None and answer.hidden_state is False
    assert answer.what_hidden == ""
    assert ModelCall.objects.filter(purpose=side_check.PURPOSE).count() == 1


@pytest.mark.parametrize("redo_draw", [False, True])
def test_a_draw_uses_the_saved_quote_after_a_blank_scene_edit(
    redo_draw: bool, fake_model: FakeModel, steps: HeldSteps, api: APIClient, session_id: str
) -> None:
    job = Job.objects.get()
    assert job.session is not None
    if redo_draw:
        start_shots(shots(1)[1])
        steps.run_held()
    job.session.messages.create(seq=100, text=OPEN_SHOT, role=Message.Role.USER)
    job.scenes.filter(number=1).update(owner_asked_for=OPEN_SHOT)
    arguments = {
        "scene": 1,
        "scene_plan": free_scene(shows=OPEN_SHOT, photo_this_way=1, owner_asked_for="   "),
    }
    edit = OneAgentEditScene.model_validate(arguments)
    edit.run(tool_call(job, edit.name, arguments))
    assert job.scenes.get(number=1).owner_asked_for == OPEN_SHOT
    before = ModelCall.objects.filter(purpose=side_check.PURPOSE).count()

    arguments = redo((1, OPEN_SHOT))[1] if redo_draw else shots(1)[1]
    draw = DrawProductShots.model_validate(arguments)
    draw.run(tool_call(job, draw.name, arguments))
    steps.run_held()

    assert ModelCall.objects.filter(purpose=side_check.PURPOSE).count() == before
    line = side_check.OWNER_LINE.format(scene=1, photo=1)
    assert sent_record(starting_pictures()[1])["code_changes"].count(line) == 1
    assert recorded(api, session_id, kind="shot_drawn_on_owner_request")


@pytest.mark.parametrize("owner_asked", [False, True])
def test_a_saved_draw_around_fallback_checks_hidden_state_unless_the_owner_asked(
    owner_asked: bool,
    fake_model: FakeModel,
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    job = Job.objects.get()
    assert job.session is not None
    if owner_asked:
        job.session.messages.create(seq=100, text=OPEN_SHOT, role=Message.Role.USER)
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": [], "whole_product": True}
    )
    fake_model.respond(side_check.PURPOSE, HIDDEN)
    monkeypatch.setattr(
        one_agent_scenes,
        "draw_around_by_default",
        lambda *_a, **_k: "Could not keep it.",
    )
    arguments = shots(shots=[shot(1, owner_asked_for=OPEN_SHOT if owner_asked else None)])[1]

    # A shot started before Dec 22 2026, when code chose to draw around the plan's photo.
    settings.SIDE_CHECK_BEFORE_DRAW = False
    start_shots(arguments)
    settings.SIDE_CHECK_BEFORE_DRAW = True
    child = ToolCall.objects.get(tool=product_shots.SHOT_TOOL)
    child.arguments = {
        **child.arguments,
        "around_photo": 2,
        "check_side_on_fallback": True,
        **({"fallback_owner_quote": OPEN_SHOT} if owner_asked else {}),
    }
    child.save(update_fields=["arguments"])
    assert not ModelCall.objects.filter(purpose=side_check.PURPOSE).exists()
    steps.run_held()

    if owner_asked:
        assert not ModelCall.objects.filter(purpose=side_check.PURPOSE).exists()
        line = side_check.OWNER_LINE.format(scene=1, photo=1)
        assert sent_record(starting_pictures()[1])["code_changes"].count(line) == 1
    else:
        assert ModelCall.objects.filter(purpose=side_check.PURPOSE).count() == 1
        assert not ModelCall.objects.filter(purpose=product_shots.SHOT_PURPOSE).exists()
        assert "the shot shows the inside of the pack" in SceneStep.objects.get().result


def test_a_quote_from_after_the_tool_call_does_not_skip_the_check(
    fake_model: FakeModel, steps: HeldSteps, api: APIClient, session_id: str
) -> None:
    job = Job.objects.get()
    assert job.session is not None
    job.session.messages.create(seq=100, text=OPEN_SHOT, role=Message.Role.USER)
    arguments = shots(shots=[shot(1, owner_asked_for=OPEN_SHOT)])[1]
    call = tool_call(job, DrawProductShots.name, arguments)
    call.read_up_to = 99
    fake_model.respond(side_check.PURPOSE, SEEN)

    DrawProductShots.model_validate(arguments).run(call)
    steps.run_held()

    assert ModelCall.objects.filter(purpose=side_check.PURPOSE).count() == 1
    line = side_check.QUOTE_NOT_FOUND.format(scene=1)
    assert sent_record(starting_pictures()[1])["code_changes"].count(line) == 1
    assert len(recorded(api, session_id, kind="shot_owner_quote_not_found")) == 1
