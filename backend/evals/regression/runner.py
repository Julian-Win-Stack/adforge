"""Run fixed saved inputs through the app inside isolated scenario processes."""

import argparse
import multiprocessing
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from . import preflight
from .budget import PaidCalls, SpendLedger, SpendLimitReached
from .database import child_environment, dump_database, isolated_database
from .estimates import estimate as estimate
from .estimates import estimated_video_seconds as estimated_video_seconds
from .replay import MissingPrefix
from .resume import ResumePoint, carry_on, resume_point
from .scenarios import Scenario, select_scenarios
from .store import Store, atomic_write_text, read_json, write_json

if TYPE_CHECKING:
    from django.db.models import Model
    from rest_framework.test import APIClient

    from agents.loop import Agent
    from agents.models import ToolCall
    from jobs.models import AgentFix, Job, ProducedItem

    from .replay import ReplaySource, Stage


class PlanReached(BaseException):
    """The requested successful terminal stage, not a failure for the app or owner."""


class ScenarioStopped(BaseException):
    """The eval needs an input or reached its explicit terminal boundary."""


class NoPlanCard(ScenarioStopped):
    """The Producer stopped after reading the page without showing the Ideas card."""


class PictureReached(BaseException):
    """One scene reached its real, checked pre-film boundary."""


@dataclass
class ScenarioResult:
    scenario: str
    status: Literal["done", "stopped", "failed"] = "failed"
    reason: str = ""
    session_id: str | None = None
    job_id: str | None = None
    scenes: int = 0
    cost_usd: float = 0
    video_seconds: float = 0
    replayed_from: dict[str, str] | None = None
    resumed_from: str | None = None
    execution: str = ""
    model_call_ids: list[int] = field(default_factory=list)
    owner_questions: list[str] = field(default_factory=list)
    pid: int = field(default_factory=os.getpid)


@dataclass
class Dispatch:
    producers: list[str] = field(default_factory=list)
    scenes: list[int] = field(default_factory=list)


@contextmanager
def held_dispatch() -> Iterator[Dispatch]:
    """Queue the same tasks a worker would receive, without starting another worker."""
    from agents import tasks

    dispatch = Dispatch()
    producer_delay, scene_delay = tasks.run_producer.delay, tasks.run_scene_step.delay
    tasks.run_producer.delay = dispatch.producers.append  # type: ignore[method-assign,assignment]
    tasks.run_scene_step.delay = dispatch.scenes.append  # type: ignore[method-assign,assignment]
    try:
        yield dispatch
    finally:
        tasks.run_producer.delay = producer_delay  # type: ignore[method-assign]
        tasks.run_scene_step.delay = scene_delay  # type: ignore[method-assign]


def _save_media(into: Path, *, only_new: bool = False) -> None:
    """Copy every media file into `into`; `only_new` skips each one already there, as a
    checkpoint saved again and again does."""
    from django.conf import settings

    source = Path(settings.MEDIA_ROOT)
    into.mkdir(parents=True, exist_ok=True)
    if source.exists() and source.resolve() != into.resolve():
        shutil.copytree(
            source, into, dirs_exist_ok=True, copy_function=_copy_new if only_new else shutil.copy2
        )


def _copy_new(source: str, target: str) -> object:
    if os.path.isfile(target) and os.path.getsize(target) == os.path.getsize(source):
        return target
    return shutil.copy2(source, target)


def _fields(row: Model) -> dict[str, Any]:
    return {field.attname: getattr(row, field.attname) for field in row._meta.concrete_fields}


def _json_fields(value: dict[str, Any]) -> dict[str, Any]:
    import json

    from django.core.serializers.json import DjangoJSONEncoder

    ready: dict[str, Any] = json.loads(json.dumps(value, cls=DjangoJSONEncoder))
    return ready


class PlansBoundary:
    """Run the app's real script checks before rendering at a plans-only boundary."""

    RENDER_TOOLS = {
        "create_person",
        "remake_person",
        "create_music",
        "set_place",
        "make_picture",
        "draw_scene_picture",
        "edit_scene_picture",
        "use_shop_photo",
        "make_end_picture",
        "film",
        "correct_owner_part",
        "write_words_page",
        "assemble_ad",
    }
    PLAN_EDITS = {"write_plan", "edit_scene", "add_scene", "remove_scene", "reorder_scenes"}

    def __init__(self, folder: Path, database_url: str) -> None:
        self.folder, self.database_url = folder, database_url
        self.checking = False
        self.replay_stage: Stage | None = None

    def before_tool(self, agent: Agent, call: ToolCall) -> str | None:
        from .replay import before_tool

        if reason := before_tool(self.replay_stage, agent, call):
            return reason
        if agent.name == "producer" and call.tool in self.RENDER_TOOLS:
            return (
                "This eval ends at the checked plan. Finish its planning checks before rendering."
            )
        return None

    def after_tool(self, agent: Agent, call: ToolCall) -> None:
        from agents import loop
        from agents.models import ToolCall
        from agents.producer import PRODUCER
        from jobs.work import why_the_checks_havent_passed

        if agent.name != "producer":
            return
        job = call.session.jobs.first()
        if call.tool == "read_page":
            if job is None or not job.product.page_html_key:
                raise ScenarioStopped(
                    "saved page read failed; see the scenario's developer notices"
                )
            self.checkpoint("page", str(call.session_id))
        if job is None or not job.scenes.exists():
            return
        if (
            call.tool == "run_planning_checks"
            and not job.scenes.filter(fact_checked=False).exists()
            and why_the_checks_havent_passed(job) is None
        ):
            raise PlanReached()
        if self.checking or call.tool not in self.PLAN_EDITS:
            return
        # The stored form already checked layout, timing and resources. Settle the
        # ordinary fact checks before ending this stage or doing paid rendering.
        self.checking = True
        try:
            checked = ToolCall.objects.create(
                session=call.session,
                job=job,
                agent="producer",
                tool="run_planning_checks",
                call_id=f"eval-check-{uuid4().hex}",
                arguments={},
                why="Code checks the plan at the eval's requested terminal stage.",
            )
            loop.settle(PRODUCER, checked, counted=False)
        finally:
            self.checking = False

    def defer_owner_parts(self, job: Job) -> bool:
        return True

    def before_film(
        self,
        call: ToolCall,
        fixing: AgentFix,
        picture: ProducedItem | None,
        end_picture: ProducedItem | None,
    ) -> None:
        raise ScenarioStopped("A plans-only run cannot start a scene's filming work")

    def checkpoint(
        self,
        name: str,
        session_id: str,
        *,
        prefix_state: dict[str, Any] | None = None,
        only_new_media: bool = False,
    ) -> None:
        folder = self.folder / "checkpoints" / name
        (folder / "done").unlink(missing_ok=True)
        # The database first: scenes may still be saving pictures, and every file it names
        # must be in the media copied after it.
        dump_database(self.database_url, folder / "db.dump")
        _save_media(folder / "media", only_new=only_new_media)
        write_json(folder / "scenario.json", {"session_id": session_id})
        if prefix_state is not None:
            write_json(folder / "prefix-state.json", prefix_state)
        atomic_write_text(folder / "done", "")


class RenderBoundary(PlansBoundary):
    """Observe real rendering, optionally ending after each checked starting picture."""

    def __init__(self, folder: Path, database_url: str, *, pictures_only: bool) -> None:
        super().__init__(folder, database_url)
        self.pictures_only = pictures_only
        self.selections: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.page_saved = False
        self.plan_saved = False

    def before_tool(self, agent: Agent, call: ToolCall) -> str | None:
        from .replay import before_tool

        return before_tool(self.replay_stage, agent, call)

    def after_tool(self, agent: Agent, call: ToolCall) -> None:
        if agent.name == "producer" and call.tool == "read_page" and not self.page_saved:
            job = call.session.jobs.first()
            if job is None or not job.product.page_html_key:
                raise ScenarioStopped(
                    "saved page read failed; see the scenario's developer notices"
                )
            self.checkpoint("page", str(call.session_id))
            self.page_saved = True

    def defer_owner_parts(self, job: Job) -> bool:
        return False

    def before_film(
        self,
        call: ToolCall,
        fixing: AgentFix,
        picture: ProducedItem | None,
        end_picture: ProducedItem | None,
    ) -> None:
        from jobs.models import Scene

        scene = Scene.objects.get(pk=fixing.step.scene_id)
        selection = {
            "job_id": str(scene.job_id),
            "scene": scene.number,
            "scene_id": str(scene.pk),
            "step": fixing.step_id,
            "fixing": fixing.pk,
            "call": str(call.pk),
            "picture": picture.pk if picture is not None else None,
            "end_picture": end_picture.pk if end_picture is not None else None,
            "arguments": call.arguments,
            "scene_row": _fields(scene),
            "at": _now(),
        }
        window = call.scene_run
        if window is None or window.agent_fix_id != fixing.pk:
            raise ScenarioStopped("The film call has no saved scene run")
        selection["step_row"] = _fields(fixing.step)
        selection["window"] = _fields(window)
        selection["fixing_row"] = _fields(fixing)
        with self.lock:
            self.selections.append(_json_fields(selection))
            write_json(self.folder / "film-selections.json", self.selections)
            # A resumed run carries on from the same starting picture or example choices.
            self.checkpoint("latest", str(call.session_id), only_new_media=True)
        if self.pictures_only:
            raise PictureReached()

    def prepare(self, step_ids: Sequence[int], session_id: str) -> None:
        """Save the checked plan before its first scene picture or film starts."""
        from agents.one_agent_scenes import MAKING_STEPS
        from jobs.models import Job, SceneStep

        if (
            self.plan_saved
            or not SceneStep.objects.filter(pk__in=step_ids, kind__in=MAKING_STEPS).exists()
        ):
            return
        self.save_plan(Job.objects.get(session_id=session_id))

    def save_plan(self, job: Job) -> None:
        if self.plan_saved:
            return
        self.checkpoint(
            "plan",
            str(job.session_id),
            prefix_state=_json_fields(
                {
                    "job": {**_fields(job), "side_photos": job.product.side_photos},
                    "library": list(job.product.library.order_by("number").values()),
                    "produced_ids": list(job.produced.values_list("pk", flat=True)),
                }
            ),
        )
        self.plan_saved = True

    def save_kept(self, job: Job) -> None:
        from agents.reusable_media import _original_clip
        from jobs.models import AgentFixTry, ProducedItem

        ad = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).order_by("-version").first()
        own = [row for row in self.selections if row["job_id"] == str(job.pk)]
        kept = []
        if ad is None:
            for scene in job.scenes.order_by("number"):
                selected = next(
                    (row for row in reversed(own) if row["scene_id"] == str(scene.pk)), None
                )
                if selected is not None:
                    kept.append(selected)
        else:
            by_film = {(row["call"], row["picture"]): row for row in own}
            for cut in ad.filmed_cuts:
                clip = ProducedItem.objects.select_related("scene", "step").get(pk=cut["clip"])
                original = _original_clip(clip)
                scene_id = original.scene_id
                if scene_id is None:
                    raise ValueError(f"Kept clip {clip.pk} has no originating scene")
                # Going back copies the file and filming step, but gives the take a new ID
                # and may give it a new picture ID. Find the try from the original footage.
                filmed = AgentFixTry.objects.filter(
                    clip__scene_id=scene_id,
                    clip__step_id=original.step_id,
                    clip__file=original.file,
                ).first()
                selected = (
                    by_film.get((str(filmed.tool_call_id), filmed.picture_id)) if filmed else None
                )
                if original != clip:
                    assert clip.scene is not None
                    kept.append(
                        {
                            **(selected or {}),
                            "clip": clip.pk,
                            "ad": ad.pk,
                            "reused_from_clip": original.pk,
                            "kept_scene_id": str(clip.scene_id),
                            "kept_scene_row": _json_fields(_fields(clip.scene)),
                        }
                    )
                elif selected is None:
                    raise ValueError(f"No saved pre-film selection for kept clip {clip.pk}")
                else:
                    kept.append({**selected, "clip": clip.pk, "ad": ad.pk})
        write_json(self.folder / "kept-pictures.json", kept)


def run_scene_batch(dispatch: Dispatch) -> None:
    """A worker's independently connected scene tasks, concurrently in this child."""
    from django.db import close_old_connections

    from agents import tasks

    steps = list(dict.fromkeys(dispatch.scenes))
    dispatch.scenes.clear()
    if not steps:
        return

    def execute(step_id: int) -> None:
        close_old_connections()
        try:
            tasks.run_scene_step(step_id)
        except PictureReached:
            pass
        finally:
            close_old_connections()

    errors: list[BaseException] = []
    with ThreadPoolExecutor(max_workers=len(steps)) as pool:
        futures = [pool.submit(copy_context().run, execute, step) for step in steps]
        for future in as_completed(futures):
            try:
                future.result()
            except BaseException as error:
                errors.append(error)
    if errors:
        raise errors[0]


def _drive(
    api: APIClient,
    session_id: str,
    scenario: Scenario,
    dispatch: Dispatch,
    boundary: PlansBoundary,
    *,
    to: Literal["plans", "pictures", "full"],
    plan: int | None = None,
) -> None:
    from agents import plan_card, tasks
    from jobs.models import Job, Scene

    while True:
        while dispatch.producers:
            tasks.run_producer(dispatch.producers.pop(0))
        if dispatch.scenes:
            if isinstance(boundary, RenderBoundary):
                boundary.prepare(dispatch.scenes, session_id)
            run_scene_batch(dispatch)
            if isinstance(boundary, RenderBoundary) and boundary.pictures_only:
                job = Job.objects.get(session_id=session_id)
                reached = {selection["scene_id"] for selection in boundary.selections}
                if all(
                    str(scene.pk) in reached for scene in job.scenes.exclude(kind=Scene.Kind.TEXT)
                ):
                    return
            continue
        if (
            to == "full"
            and Job.objects.filter(session_id=session_id, produced__kind="finished_ad").exists()
        ):
            return
        if _answer_the_card(api, session_id, plan):
            continue
        made = Job.objects.filter(session_id=session_id).first()
        if (
            isinstance(boundary, RenderBoundary)
            and boundary.pictures_only
            and made is not None
            and made.status == Job.Status.READY_TO_RENDER
            and made.scenes.exists()
            and not made.scenes.exclude(kind=Scene.Kind.TEXT).exists()
        ):
            boundary.save_plan(made)
            return
        if (
            made is not None
            and plan_card.page_read(made)
            and made.chosen_plan is None
            and not made.scenes.exists()
        ):
            raise NoPlanCard("the Producer stopped with no Ideas card to answer")
        raise ScenarioStopped("producer stopped before the requested stage was finished")


_SAID: set[str] = set()


def _answer_the_card(api: APIClient, session_id: str, plan: int | None) -> bool:
    """Answer the session's open Ideas card as a shop owner pressing "Use the agent's picks"
    would, or picking plan number `plan` (from 1), through the chat's own answer, and print
    the card and the answer. Gives whether there was a card to answer."""
    from agents import plan_card
    from chat.models import Session

    card = plan_card.open_card(Session.objects.get(pk=session_id))
    if card is None:
        return False
    import os

    if (say := os.environ.get("PROTO_SAY_TO_CARD")) and session_id not in _SAID:
        _SAID.add(session_id)
        _send(api, session_id, say)
        print(f"ideas card answered by typing: {say}", flush=True)
        return True
    [plans] = [q for q in card.card["questions"] if q["key"] == "plan"]
    titles = ", ".join(f"{n}. {p['title']}" for n, p in enumerate(plans["choices"], start=1))
    sent: dict[str, object] = (
        {"use_picks": True} if plan is None else {"choices": {"plan": plan - 1}}
    )
    answered = api.post(
        f"/api/sessions/{session_id}/plan-cards/{card.pk}/answer/", sent, format="json"
    )
    if answered.status_code != 201:
        raise RuntimeError(f"the Ideas card's answer was refused ({answered.status_code})")
    print(
        f"ideas card: {titles}; answered: "
        + ("the agent's picks" if plan is None else f"idea {plan}"),
        flush=True,
    )
    return True


def _send(api: APIClient, session_id: str, text: str) -> None:
    sent = api.post(f"/api/sessions/{session_id}/messages/", {"text": text}, format="json")
    if sent.status_code != 201:
        raise RuntimeError(f"chat message was refused ({sent.status_code})")


def _owner_questions(question_starts: dict[str, datetime]) -> list[str]:
    """Count owner-facing asks written in this attempt, including failed scenarios.

    The copied chat's prefix and replayed messages belong to earlier work, so only
    questions written after each session's start are counted. Notice kinds carry
    their asking intent even when the text has no question mark.
    """
    from chat.models import Message
    from jobs import notices
    from jobs.models import Job
    from jobs.notices import warnings_for_ad

    asking = {kind.name for kind in notices.KINDS if kind.for_owner and kind.asks}
    questions: list[tuple[datetime, str]] = []
    for session_id, since in question_starts.items():
        for job in Job.objects.filter(session_id=session_id):
            questions.extend(
                (datetime.fromisoformat(warning["at"]), warning["text"])
                for warning in warnings_for_ad(job)
                if warning.get("kind") in asking and datetime.fromisoformat(warning["at"]) >= since
            )
        questions.extend(
            (message.created_at, message.text)
            for message in Message.objects.filter(
                session_id=session_id, role=Message.Role.AGENT, created_at__gte=since
            )
            if "?" in message.text or "？" in message.text
        )
    return [text for _, text in sorted(questions, key=lambda entry: entry[0])]


def run_scenario(
    store: Store,
    run: str,
    scenario: Scenario,
    ledger: SpendLedger,
    *,
    database_url: str,
    execution: str,
    to: Literal["plans", "pictures", "full"] = "plans",
    replay: ReplaySource | None = None,
    resume: ResumePoint | None = None,
    plan: int | None = None,
) -> ScenarioResult:
    """Drive one real in-process chat in the caller's already isolated database: a new
    one, or the one restored from `replay`'s baseline or from `resume`, this run's own save
    of the scenario, which carries on where it was. The Ideas card is answered with the
    agent's picks, or with idea number `plan` (from 1)."""
    from rest_framework.test import APIClient

    from agents.execution_boundary import use_execution_boundary
    from chat.models import Message, Session
    from evals.round_export import export_run
    from gateway.call_observer import use_call_observer
    from jobs import notices
    from jobs.models import Job
    from jobs.page_source import use_page_source

    from .answers import answer_job
    from .grading_records import export_job
    from .pages import SavedPageSource

    result = ScenarioResult(
        scenario.key, execution=execution, replayed_from=replay.provenance if replay else None
    )
    started_at = datetime.now(UTC)
    question_starts: dict[str, datetime] = {}
    folder = store.scenario_dir(run, scenario.key)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "done").unlink(missing_ok=True)
    boundary = (
        PlansBoundary(folder, database_url)
        if to == "plans"
        else RenderBoundary(folder, database_url, pictures_only=to == "pictures")
    )
    if replay is not None:
        boundary.replay_stage = replay.stage
        if isinstance(boundary, RenderBoundary):
            boundary.page_saved = True
            boundary.plan_saved = replay.stage != "plan"
    if resume is not None and isinstance(boundary, RenderBoundary):
        boundary.page_saved = True
        boundary.plan_saved = boundary.plan_saved or (folder / "checkpoints/plan/done").is_file()
        boundary.selections = read_json(folder / "film-selections.json", [])
    try:
        from .replay import ReplayedPageSource

        source = ReplayedPageSource() if replay else SavedPageSource(store.page_dir(scenario.key))
        with (
            use_page_source(source),
            use_execution_boundary(boundary),
            use_call_observer(PaidCalls(ledger, scenario.key, execution)),
            held_dispatch() as dispatch,
        ):
            api = APIClient()
            if resume is not None:
                carry_on(resume.session_id)
                result.session_id, result.resumed_from = resume.session_id, resume.label
                question_starts[result.session_id] = started_at
            elif replay is None:
                made = api.post("/api/sessions/", {}, format="json")
                if made.status_code != 201:
                    raise RuntimeError(f"chat session could not start ({made.status_code})")
                result.session_id = str(made.json()["id"])
                question_starts[result.session_id] = started_at
                _send(api, result.session_id, scenario.first_message)
            else:
                from agents import tasks

                from .replay import prepare

                prepare(replay, folder, needs_ad=to == "full")
                result.session_id = replay.session_id
                question_starts[result.session_id] = started_at
                tasks.wake_producer(result.session_id)
            _drive(api, result.session_id, scenario, dispatch, boundary, to=to, plan=plan)
            result.status = "done"
    except PlanReached:
        result.status = "done"
    except NoPlanCard as stopped:
        result.status, result.reason = "stopped", str(stopped)
        ledger.stop(scenario.key, result.reason)
        if job_now := Job.objects.filter(session_id=str(result.session_id)).first():
            notices.post_notice(job_now, notices.NO_PLAN_CARD, result.reason, Message.Level.PROBLEM)
    except (SpendLimitReached, ScenarioStopped) as stopped:
        result.status, result.reason = "stopped", str(stopped)
    except MissingPrefix as stopped:
        result.status, result.reason = "stopped", str(stopped)
        ledger.stop(scenario.key, result.reason)
    except Exception as error:
        result.status, result.reason = "failed", f"{type(error).__name__}: {error}"
    finally:
        if result.session_id is not None:
            Session.objects.filter(pk=result.session_id).update(
                producer_running=False, producer_copy=None, producer_beat_at=None
            )

    job = Job.objects.filter(session_id=result.session_id).first() if result.session_id else None
    result.owner_questions = _owner_questions(question_starts)
    result.cost_usd = float(ledger.scenario_cost(scenario.key))
    result.video_seconds = ledger.video_seconds(scenario.key)
    result.model_call_ids = ledger.call_ids(execution)
    if job is not None:
        result.job_id, result.scenes = str(job.pk), job.scenes.count()
        if result.status != "done":
            notices.post_notice(
                job, notices.REGRESSION_SCENARIO_FAILED, result.reason, Message.Level.PROBLEM
            )
        answers = answer_job(
            job,
            scenario=scenario.key,
            run=run,
            to=to,
            photo_labels=store.read_photo_labels().get(scenario.key, {}),
            model_call_ids=result.model_call_ids,
            cost_usd=result.cost_usd,
        )
    else:
        answers = {
            "scenario": scenario.key,
            "run": run,
            "answers": {},
            "first_try": {"scenes": 0, "first_passed": 0, "clips": 0},
            "cost_usd": result.cost_usd,
        }
    dump_database(database_url, store.dump_path(run, scenario.key))
    _save_media(store.media_dir(run, scenario.key))
    if job is not None and result.session_id is not None:
        try:
            exported = store.export_dir(run, scenario.key)
            # The export is this run's alone: an earlier attempt of the scenario wrote into the
            # same folder, and its clips would show as this run's takes.
            if exported.exists():
                shutil.rmtree(exported)
            identity = {
                "key": scenario.key,
                # Every scenario makes a full ad; older saved runs also hold "picture" ones.
                "kind": "full",
                "link": scenario.link,
                "situation": scenario.situation,
            }
            if isinstance(boundary, RenderBoundary):
                boundary.save_kept(job)
            export_run({scenario.key: result.session_id}, exported, run)
            export_job(job, exported / scenario.key, scenario=identity)
        except Exception as error:
            result.status = "failed"
            failure = f"Could not save export: {type(error).__name__}: {error}"
            result.reason = "; ".join(text for text in (result.reason, failure) if text)
            notices.post_notice(
                job, notices.REGRESSION_SCENARIO_FAILED, result.reason, Message.Level.PROBLEM
            )
            # Keep the developer notice in the durable database as well as result.json.
            dump_database(database_url, store.dump_path(run, scenario.key))
    # Re-answering reads the kind; older saved runs also hold "picture" scenarios.
    write_json(folder / "scenario.json", {**asdict(result), "kind": "full"})
    store.write_answers(run, scenario.key, answers)
    write_json(folder / "result.json", asdict(result))
    if result.status == "done":
        store.mark_done(run, scenario.key)
    return result


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _app_commit() -> str:
    return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()


def _initialize_child(database_url: str, media: Path) -> None:
    """Initialize only this child, including the test case where Django was forked ready."""
    import django
    from django.apps import apps

    was_ready = apps.ready
    os.environ.update(child_environment(database_url, media))
    django.setup()
    if was_ready:
        import dj_database_url
        from django.conf import settings
        from django.db import connections

        connections.close_all()
        config = dj_database_url.parse(database_url)
        settings.DATABASES["default"] = config
        connections.settings["default"] = config
        connections.configure_settings(connections.settings)
        try:
            del connections["default"]
        except AttributeError:
            pass


def _scenario_process(
    store_root: Path,
    run_name: str,
    scenario: Scenario,
    estimate_usd: Decimal,
    pacing: bool,
    response: Path,
    to: Literal["plans", "pictures", "full"],
    from_stage: Stage | None = None,
    baseline: str | None = None,
    plan: int | None = None,
) -> None:
    result = ScenarioResult(scenario.key)
    try:
        from .replay import source_for

        replay = (
            source_for(Store(store_root), scenario, from_stage, baseline=baseline)
            if from_stage
            else None
        )
        resume = resume_point(
            Store(store_root), run_name, scenario.key, replayed=from_stage is not None
        )
        start = resume or replay
        with tempfile.TemporaryDirectory(prefix="regression-media-") as temporary:
            media = Path(temporary)
            if start is not None:
                shutil.copytree(start.media, media, dirs_exist_ok=True)
            with isolated_database(start.dump if start else None) as url:
                _initialize_child(url, media)
                from django.core.management import call_command
                from django.db import connections
                from django.test import override_settings

                from adforge import celery_app

                celery_app.conf.update(task_always_eager=True, task_eager_propagates=True)
                with override_settings(
                    MEDIA_ROOT=media,
                    QUALITY_CHECKS=True,
                    ONE_AD_AT_A_TIME=False,
                    ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"],
                ):
                    call_command("migrate", verbosity=0)
                    store = Store(store_root)
                    ledger = SpendLedger(
                        store.run_dir(run_name) / "spend.json", estimate_usd, pacing=pacing
                    )
                    result = run_scenario(
                        store,
                        run_name,
                        scenario,
                        ledger,
                        database_url=url,
                        execution=url.rsplit("/", 1)[-1],
                        to=to,
                        replay=replay,
                        resume=resume,
                        plan=plan,
                    )
                    connections.close_all()
    except (SpendLimitReached, ScenarioStopped) as stopped:
        result.status, result.reason = "stopped", str(stopped)
    except preflight.setup_errors() as stopped:
        result.status, result.reason = "stopped", str(stopped) or type(stopped).__name__
        ledger_path = Store(store_root).run_dir(run_name) / "spend.json"
        SpendLedger(ledger_path, estimate_usd).stop(scenario.key, result.reason)
    except Exception as error:
        result.status, result.reason = "failed", f"{type(error).__name__}: {error}"
    write_json(response, asdict(result))


def preflight_problems(
    store: Store,
    scenarios: Sequence[Scenario],
    to: Literal["plans", "pictures", "full"],
    from_stage: Stage | None,
    baselines: dict[str, str | None],
) -> list[str]:
    """Every reason any scenario can't run, found before any paid work."""
    from jobs.page_source import SavedPageMissing

    from .pages import SavedPageSource
    from .replay import source_for

    problems = preflight.missing_keys(to)
    if to == "full" and (browser := preflight.words_page_problem()):
        problems.append(browser)
    if database := preflight.database_problem():
        problems.append(database)
    for scenario in scenarios:
        try:
            if from_stage:
                source_for(store, scenario, from_stage, baseline=baselines.get(scenario.key, ""))
            else:
                SavedPageSource(store.page_dir(scenario.key))
        except (MissingPrefix, SavedPageMissing) as error:
            problems.append(f"{scenario.key}: {error}")
    return problems


def run(
    store: Store,
    scenarios: Sequence[Scenario],
    *,
    name: str,
    yes: bool = False,
    parallel: int = 6,
    pacing: bool = True,
    to: Literal["plans", "pictures", "full"] = "plans",
    from_stage: Stage | None = None,
    plan: int | None = None,
) -> int:
    """Run the selected scenarios in separate fresh databases and save each as it ends. Each
    plan card is answered with the agent's picks, or with plan number `plan` (from 1)."""
    if parallel < 1:
        raise ValueError("--parallel must be at least one")
    if not scenarios:
        raise ValueError("Select at least one scenario")
    if from_stage in ("pictures", "clips") and to == "plans":
        raise ValueError("--from must precede the --to stage")
    if from_stage == "clips" and to != "full":
        raise ValueError(f"--from {from_stage} requires --to full")
    record = store.read_run(name)
    keys = [scenario.key for scenario in scenarios]
    if record and (
        record.get("to") != to
        or record.get("from") != from_stage
        or set(keys) - set(record["scenarios"])
    ):
        raise ValueError("A saved run has different inputs or stage; choose a new --name")
    if record and record.get("app_commit") != _app_commit():
        raise ValueError("This run was started at another app commit; choose a new --name")
    pending = [scenario for scenario in scenarios if not store.scenario_done(name, scenario.key)]
    for scenario in scenarios:
        if store.scenario_done(name, scenario.key):
            print(f"{scenario.key}: skipped (already done)", flush=True)
    if not pending:
        print(f"{name}: all selected scenarios already done; no paid work started")
        return 0
    baselines = record.get("baselines", {}) if record else {}
    if preflight.refuse(preflight_problems(store, pending, to, from_stage, baselines)):
        return 1
    estimate_usd = (
        Decimal(str(record["estimate_usd"]))
        if record
        else estimate(store, scenarios, to=to, from_stage=from_stage)
    )
    print(
        f"Estimate: ${estimate_usd:.2f}; "
        f"stop new paid work at ${estimate_usd * Decimal('1.5'):.2f}.",
        flush=True,
    )
    if to == "full":
        seconds = estimated_video_seconds(store, scenarios, to=to, from_stage=from_stage)
        print(f"Estimated Creatify: {seconds:g} seconds ({seconds * 0.4:g} credits).", flush=True)
    if not yes and input("Type yes to start: ").strip().lower() != "yes":
        print("Not started.")
        return 1
    if not record:
        record = {
            "name": name,
            "app_commit": _app_commit(),
            "to": to,
            "from": from_stage,
            "baselines": {key: store.read_baselines().get(key) for key in keys}
            if from_stage
            else {},
            "started_at": _now(),
            "finished_at": None,
            "estimate_usd": float(estimate_usd),
            "spend_usd": 0.0,
            "scenarios": keys,
        }
    record["finished_at"] = None
    store.write_run(name, record)
    ledger = SpendLedger(store.run_dir(name) / "spend.json", estimate_usd, pacing=pacing)
    ledger.clear_stops()
    stops: set[str] = set()
    # Close idle parent connections before fork: closing a copied live socket in the child
    # would otherwise terminate the parent's connection too. Settings are never repointed.
    from django.apps import apps

    if apps.ready:
        from django.db import connections

        connections.close_all()
    context = multiprocessing.get_context("fork")
    running: dict[str, tuple[BaseProcess, Scenario, Path]] = {}
    results: dict[str, dict[str, object]] = dict(record.get("results", {}))
    while pending or running:
        preflight.report_stops(store, name, ledger, stops)
        while (
            pending
            and len(running) < parallel
            and (ledger.can_start() or estimate_usd == 0)
            and not stops
        ):
            scenario = pending.pop(0)
            if point := resume_point(store, name, scenario.key, replayed=from_stage is not None):
                print(f"{scenario.key}: resuming from {point.label}", flush=True)
            response = store.run_dir(name) / "attempts" / f"{scenario.key}-{uuid4().hex}.json"
            process: BaseProcess = context.Process(
                target=_scenario_process,
                args=(
                    store.root,
                    name,
                    scenario,
                    estimate_usd,
                    pacing,
                    response,
                    to,
                    from_stage,
                    record.get("baselines", {}).get(scenario.key),
                    plan,
                ),
            )
            process.start()
            running[scenario.key] = process, scenario, response
        if not running:
            break
        for key, (process, _scenario, response) in list(running.items()):
            if process.is_alive():
                continue
            process.join()
            result = (
                read_json(response)
                if response.exists()
                else asdict(
                    ScenarioResult(
                        key, reason=f"child exited without saved output (exit {process.exitcode})"
                    )
                )
            )
            results[key] = result
            del running[key]
            record["results"], record["spend_usd"] = results, float(ledger.spend_usd)
            store.write_run(name, record)
            print(
                f"{key}: {result['status']}; {result['scenes']} plan scenes; "
                f"${float(result['cost_usd']):.2f}; "
                f"{float(result.get('video_seconds', 0)):.1f} Creatify seconds"
                + (f"; {result['reason']}" if result["reason"] else ""),
                flush=True,
            )
        if running:
            time.sleep(0.05)
    preflight.report_stops(store, name, ledger, stops)
    if pending:
        record["stopped_why"] = (
            "a scenario stopped for a setup reason (see STOP); no new scenario started"
            if stops
            else "spend reached 1.5 times the estimate; no new scenario started"
        )
        print(record["stopped_why"], flush=True)
    record.update(finished_at=_now(), spend_usd=float(ledger.spend_usd), results=results)
    store.write_run(name, record)
    count = sum(store.scenario_done(name, scenario.key) for scenario in scenarios)
    question_count = sum(
        len(questions)
        for result in results.values()
        if isinstance(questions := result.get("owner_questions"), list)
    )
    print(
        f"{name}: total ${ledger.spend_usd:.2f}; "
        f"{ledger.video_seconds():.1f} Creatify seconds; "
        f"{question_count} owner questions; "
        f"{count}/{len(scenarios)} done.",
        flush=True,
    )
    return int(any(not store.scenario_done(name, scenario.key) for scenario in scenarios))


def main(argv: Sequence[str], *, store: Store) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.regression run")
    parser.add_argument("--to", choices=["plans", "pictures", "full"], required=True)
    parser.add_argument("--from", dest="from_stage", choices=["plan", "pictures", "clips"])
    parser.add_argument("--only", nargs="+")
    parser.add_argument("--name", default=None)
    parser.add_argument("--parallel", type=int, default=6)
    parser.add_argument("--yes", action="store_true")
    parser.add_argument(
        "--plan",
        type=int,
        choices=[1, 2, 3],
        help="answer each Ideas card with this Idea instead of the agent's picks",
    )
    args = parser.parse_args(argv)
    name = args.name or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    keys = args.only
    if keys is None and (record := store.read_run(name)):
        keys = record["scenarios"]
    try:
        scenarios = select_scenarios(keys)
        return run(
            store,
            scenarios,
            name=name,
            yes=args.yes,
            parallel=args.parallel,
            to=args.to,
            from_stage=args.from_stage,
            plan=args.plan,
        )
    except (ValueError, EOFError) as error:
        print(f"Cannot run: {error}")
        return 1
