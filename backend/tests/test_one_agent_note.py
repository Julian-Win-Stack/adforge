"""The producer's note comes from the saved ad instead of the chat's claims."""

from typing import Any

import pytest
from django.utils import timezone
from pytest_django import Settings

from agents import one_agent_note, playbooks, snapshot
from agents.models import ToolCall
from chat import messages
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel
from jobs.models import AgentFix, Job, ProducedItem, Scene, SceneAgentRun, SceneStep

from .conftest import ScriptedProducer, handoffs
from .test_plan_idea_and_purpose import IDEA, PURPOSES, a_plan
from .test_write_plan import write_through_chat


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.ONE_AGENT = True


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_next_producer_turn_gets_the_saved_idea_and_scenes_once(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, a_plan())

    replacement = "Use a new idea about a midnight train."
    producer.told(replacement, "I have read the change.")
    note = handoffs("produce")[-1]["snapshot"]

    assert note.count(f"IDEA: {IDEA}\n") == 1
    assert note.count("\nSCENES\n") == 1
    assert replacement not in note
    assert all(purpose in note for purpose in PURPOSES)


@pytest.fixture
def ad() -> Job:
    session = Session.objects.create(one_agent=True)
    job = Job.start(session)
    job.product.product_name = "Travel mug"
    job.product.page_html_key = "product.html"
    job.product.save(update_fields=["product_name", "page_html_key"])
    job.idea = IDEA
    job.product_option = "Large"
    job.end_card_price = "$25"
    job.save(update_fields=["idea", "product_option", "end_card_price"])
    return job


def _plan(ad: Job, number: int = 1, **fields: Any) -> Scene:
    return ad.scenes.create(
        **{
            "number": number,
            "kind": Scene.Kind.SILENT,
            "line": "",
            "on_screen": "product",
            "starts_from": "drawn",
            "sound": "music",
            "seconds": 5,
            "shows": "The mug rests on the window ledge.",
            "purpose": "Show the real size against a familiar thing.",
            **fields,
        }
    )


def _note(ad: Job) -> str:
    assert ad.session is not None
    return snapshot.ad_as_it_stands(ad.session, 100)


def _call(ad: Job, tool: str, *, number: int = 1, **fields: Any) -> ToolCall:
    return ad.tool_calls.create(
        **{
            "session": ad.session,
            "agent": "producer",
            "tool": tool,
            "call_id": f"{tool}-{number}",
            "arguments": {},
            **fields,
        }
    )


def _stage(
    scene: Scene, kind: SceneStep.Kind, call: ToolCall, *, running: bool = False
) -> SceneStep:
    return scene.steps.create(
        kind=kind,
        status=SceneStep.Status.RUNNING if running else SceneStep.Status.FINISHED,
        tool_call=call,
        **SceneStep.snapshot(scene),
    )


def _run(scene: Scene, used: int) -> SceneAgentRun:
    step = _stage(scene, SceneStep.Kind.DRAW_SCENE_PICTURE, _call(scene.job, "draw_scene_picture"))
    agent_fix = AgentFix.objects.create(step=step)
    return agent_fix.scene_runs.create(number=1, clips=used)


def _media(ad: Job, kind: ProducedItem.Kind, name: str, **fields: Any) -> ProducedItem:
    return ad.produced.create(kind=kind, file=name, version=1, **fields)


@pytest.mark.django_db
def test_planning_note_reports_only_saved_product_facts(ad: Job) -> None:
    note = _note(ad)
    assert f"Today: {timezone.localdate().isoformat()}. Product: Travel mug, Large, $25." in note
    assert "No scenes saved." in note
    assert "NOW: planning" in note
    assert all(word in note for word in playbooks.reminders("planning"))
    assert playbooks.read("planning", one_agent=True) not in note


@pytest.mark.django_db
def test_the_scene_line_marks_only_the_saved_key_moment(ad: Job) -> None:
    _plan(ad)
    moment = _plan(ad, 2, purpose="Show the hands relax as the task gets easier.")
    ad.key_moment = moment
    ad.save(update_fields=["key_moment"])

    (marked,) = [line for line in _note(ad).splitlines() if "[key moment]" in line]
    assert marked.startswith("2 [key moment]") and moment.purpose in marked


@pytest.mark.django_db
def test_the_note_names_the_saved_presenter_and_their_available_picture(ad: Job) -> None:
    ad.person_looks = "A presenter with dark curls"
    ad.save(update_fields=["person_looks"])
    _media(ad, ProducedItem.Kind.PORTRAIT, "presenter.png")
    assert ad.session is not None
    messages.add(
        ad.session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.PICTURE, "presenter.png")],
    )

    assert "People: A presenter with dark curls (picture 1)." in _note(ad)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("fields", "step", "book"),
    [
        ({"line": "It fits in my bag."}, "making a speaking scene", "talking-scene"),
        ({"saved_person_in_shot": True}, "making a scene with a person", "people"),
        ({}, "making a product shot", "product-shot"),
    ],
)
def test_unmade_scene_names_its_step(
    ad: Job, fields: dict[str, Any], step: str, book: playbooks.Playbook
) -> None:
    _plan(ad, **fields)

    note = _note(ad)

    assert "1 (purpose: Show the real size against a familiar thing.): The mug rests" in note
    assert "Not made." in note
    assert f"NOW: {step}" in note
    assert all(word in note for word in playbooks.reminders(book))
    assert playbooks.read(book, one_agent=True) not in note


@pytest.mark.django_db
def test_each_unmade_scene_step_is_named_once(ad: Job) -> None:
    _plan(ad, 1, line="It fits in my bag.")
    _plan(ad, 2, line="I can carry it.")
    _plan(ad, 3)

    note = _note(ad)

    assert note.count("NOW:") == 1
    assert note.count("making a speaking scene") == 1
    assert note.count("making a product shot") == 1


@pytest.mark.django_db
def test_a_picture_and_running_film_come_from_the_saved_scene_steps(ad: Job) -> None:
    scene = _plan(ad)
    run = _run(scene, 0)
    picture = _media(
        ad,
        ProducedItem.Kind.STARTING_PICTURE,
        "window.png",
        scene=scene,
        step=run.agent_fix.step,
        ruling={"status": "passed"},
    )
    assert f"Picture {picture.pk}. Picture check: passed." in _note(ad)
    _stage(scene, SceneStep.Kind.FILM_SCENE, _call(ad, "film", scene_run=run), running=True)
    assert "Filming." in _note(ad)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("used", "next_step"),
    [
        (0, "the scene as written, try 1 of 2"),
        (1, "the scene as written, try 2 of 2"),
        (2, "a different scene with the same purpose, try 1 of 2"),
        (3, "a different scene with the same purpose, try 2 of 2"),
        (4, "keep the best take or give up"),
    ],
)
def test_the_next_try_comes_from_the_saved_run_not_the_chat(
    ad: Job, used: int, next_step: str
) -> None:
    _run(_plan(ad), used)

    assert f"Tries: {used}/4. Next: {next_step}." in _note(ad)


@pytest.mark.django_db
def test_the_latest_attempt_and_the_kept_clip_keep_the_check_finding(ad: Job) -> None:
    scene = _plan(ad)
    run = _run(scene, 2)
    picture = _media(
        ad,
        ProducedItem.Kind.STARTING_PICTURE,
        "window.png",
        scene=scene,
        step=run.agent_fix.step,
    )
    call = _call(ad, "film", number=2, scene_run=run)
    step = _stage(scene, SceneStep.Kind.CLIP, call)
    fault = "The lid moves past the handle."
    clip = _media(
        ad,
        ProducedItem.Kind.CLIP,
        "window.mp4",
        scene=scene,
        step=step,
        picture=picture,
        remake=2,
        ruling={
            "verdict": "fail",
            "checks": {"product": "fail"},
            "answers": {"product": [{"verdict": "fail", "fault": fault}]},
        },
    )
    run.agent_fix.tries.create(
        number=2, tool_call=call, clip=clip, step=step, sent={"scene_run": run.pk}
    )
    assert "Try 2: failed: The lid moves past the handle." in _note(ad)

    run.kept = clip
    run.save(update_fields=["kept"])
    kept = ad.produced.create(
        kind=ProducedItem.Kind.CLIP,
        file=clip.file,
        version=2,
        scene=scene,
        step=step,
        picture=picture,
        ruling=clip.ruling,
    )
    scene.status = Scene.Status.FINISHED
    scene.save(update_fields=["status"])

    note = _note(ad)
    assert "Kept try 2. Check: failed: The lid moves past the handle." in note
    assert f"Clip {kept.pk}." in note
    assert f"Picture {picture.pk}." in note
    scene.shows = "The mug tilts against the light."
    scene.save(update_fields=["shows"])
    rewritten = _note(ad)
    assert "Kept try 2" not in rewritten and fault not in rewritten
    assert "NOW: making a product shot" in rewritten


@pytest.mark.django_db
def test_a_give_up_displays_its_saved_alternative(ad: Job) -> None:
    scene = _plan(ad)
    run = _run(scene, 4)
    run.finished_at = timezone.now()
    run.save(update_fields=["finished_at"])
    _call(
        ad,
        "give_up",
        scene_run=run,
        answer="made",
        arguments={"scene": 1, "alternative": "Show the detail in the opening."},
    )

    note = _note(ad)

    assert "Given up: Show the detail in the opening." in note
    assert "keep the best take or give up" not in note
    assert "NOW:" not in note
    assert one_agent_note.scene_settled(scene)

    scene.kind = Scene.Kind.TEXT
    scene.save(update_fields=["kind"])
    assert "Words only. Given up: Show the detail in the opening." in _note(ad)
    scene.kind = Scene.Kind.BROLL
    scene.save(update_fields=["kind"])

    scene.shows = "A completely different shot."
    scene.save(update_fields=["shows"])
    assert not one_agent_note.scene_settled(scene)
    rewritten = _note(ad)
    assert "Given up" not in rewritten
    # Rewriting the scene doesn't give it four new tries (#1130).
    assert "Tries: 4/4" in rewritten
    assert "NOW: making a product shot" in rewritten


@pytest.mark.django_db
def test_an_alternate_keeps_the_open_run_budget_without_repeating_the_old_check(ad: Job) -> None:
    scene = _plan(ad)
    run = _run(scene, 2)
    call = _call(ad, "film", number=2, scene_run=run)
    step = _stage(scene, SceneStep.Kind.CLIP, call)
    clip = _media(
        ad, ProducedItem.Kind.CLIP, "old.mp4", scene=scene, step=step, ruling={"verdict": "pass"}
    )
    run.agent_fix.tries.create(
        number=2, tool_call=call, clip=clip, step=step, sent={"scene_run": run.pk}
    )
    assert "Try 2: clean" in _note(ad)

    scene.shows = "A closer view of the same action."
    scene.save(update_fields=["shows"])
    note = _note(ad)
    assert "Try 2: clean" not in note
    assert "Tries: 2/4. Next: a different scene with the same purpose, try 1 of 2." in note


@pytest.mark.django_db
def test_ready_scene_leads_to_editing_until_its_join_is_shown(ad: Job) -> None:
    _plan(ad, kind=Scene.Kind.TEXT, on_screen="text", status=Scene.Status.FINISHED)
    music = _media(ad, ProducedItem.Kind.MUSIC, "music.mp3")
    editing = _note(ad)
    assert "Words only." in editing
    assert "Music: ready. Words on screen: not written. Joined ad: none." in editing
    assert "NOW: editing" in editing
    assert all(word in editing for word in playbooks.reminders("edit"))
    assert playbooks.read("edit", one_agent=True) not in editing

    finished = _media(
        ad,
        ProducedItem.Kind.FINISHED_AD,
        "joined.mp4",
        made_from=music,
        cuts=[{"clip": None, "start": 0, "end": 5, "overlay": ""}],
    )
    assert ad.session is not None
    messages.add(
        ad.session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, finished.file)],
    )

    delivered = _note(ad)
    assert "Joined ad: version 1." in delivered
    assert "NOW:" not in delivered


@pytest.mark.django_db
def test_a_saved_words_page_has_a_separate_status(ad: Job) -> None:
    ad.words_page = {"html": "<p>The mug</p>", "end_card_seconds": 3}
    ad.save(update_fields=["words_page"])
    _plan(ad)

    assert "Words on screen: saved." in _note(ad)


@pytest.mark.django_db
def test_two_ads_keep_their_own_idea_and_scene_list(ad: Job) -> None:
    _plan(ad, shows="The cup rests on the ledge.")
    assert ad.session is not None
    other = Job.start(ad.session)
    other.idea = "The lid opens before the lift."
    other.save(update_fields=["idea"])
    _plan(other, shows="The lid opens at the press of a thumb.")

    first, second = _note(ad).split("Ad 2\n", maxsplit=1)
    assert "Ad 1\n" in first and IDEA in first and "The cup rests on the ledge." in first
    assert other.idea in second and "The lid opens at the press of a thumb." in second
    assert all(part.count("SCENES") == 1 for part in (first, second))


@pytest.mark.django_db
def test_five_planned_scenes_keep_the_note_under_three_hundred_words(ad: Job) -> None:
    for number in range(1, 6):
        _plan(ad, number)
    ad.person_looks = "A short-haired presenter"
    ad.save(update_fields=["person_looks"])

    note = _note(ad).split("Today:")[1]
    assert len(note.split()) < 300
