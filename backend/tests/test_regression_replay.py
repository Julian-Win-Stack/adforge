"""Later-stage regression runs reuse real saved prefixes, never paid stand-ins."""

from decimal import Decimal
from pathlib import Path
from typing import Literal

import httpx
import pytest
from django.db import connection, transaction

from evals.regression.budget import SpendLedger
from evals.regression.database import url_for_database
from evals.regression.runner import run, run_scenario
from evals.regression.scenarios import Scenario
from evals.regression.store import Store, read_json
from gateway.fake import FakeModel, turn
from gateway.gateway import running_tool

from .conftest import CLIP_PRODUCT_OK, READABLE, shop_owner, signed_in_client
from .test_clip_judge import product
from .test_regression_full_runner import deliver, draws, films, keeps, script_render, script_scenes
from .test_regression_runner import (
    CARD,
    eval_plan,
    saved_scenario,  # noqa: F401
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_from_plan_restores_the_page_but_takes_a_new_plan_and_only_new_costs(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, scenario = saved_scenario
    fake_model.respond("check_page", READABLE)
    # The page checkpoint also contains these unstarted same-turn future calls.
    fake_model.respond(
        "produce",
        turn(
            calls=[
                ("read_page", {"link": scenario.link, "target_seconds": None}),
                ("show_plan_card", CARD),
            ]
        ),
        turn(calls=[("write_plan", eval_plan()), ("create_person", {})]),
    )
    baseline = run_scenario(
        store,
        "baseline",
        scenario,
        SpendLedger(store.run_dir("baseline") / "spend.json", Decimal("25"), pacing=False),
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="baseline",
    )
    assert baseline.status == "done", baseline.reason
    store.write_baselines({scenario.key: "baseline"})
    # Later-stage runs need the baseline outputs, even after the raw page snapshot is archived.
    import shutil

    shutil.rmtree(store.page_dir(scenario.key))

    def offline(*args: object, **kwargs: object) -> None:
        pytest.fail("A later-stage run cannot read the live page")

    monkeypatch.setattr(httpx, "stream", offline)
    monkeypatch.setattr(httpx, "post", offline)
    changed = eval_plan()
    changed["scenes"][0]["line"] = changed["scenes"][0]["line"].replace("Meet", "Try")
    fake_model.respond(
        "produce",
        turn(calls=[("show_plan_card", CARD)]),
        turn(calls=[("write_plan", changed), ("create_person", {})]),
    )

    assert (
        run(
            store,
            [scenario],
            name="new-plan",
            yes=True,
            parallel=1,
            pacing=False,
            to="plans",
            from_stage="plan",
        )
        == 0
    )

    record = store.read_run("new-plan")
    assert record["from"] == "plan"
    assert record["results"][scenario.key]["status"] == "done"
    exported = read_json(
        store.export_dir("new-plan", scenario.key) / scenario.key / "regression.json"
    )
    assert exported["scenes"][0]["line"].startswith("Try the Stoneware Mug")
    calls = read_json(store.run_dir("new-plan") / "spend.json")["calls"].values()
    assert all(
        call["purpose"] not in {"check_page", "filter_page_text", "pick_photos", "label_photo"}
        for call in calls
    )
    metadata = read_json(store.scenario_dir("new-plan", scenario.key) / "scenario.json")
    assert metadata["replayed_from"] == {"run": "baseline", "stage": "plan"}
    assert store.read_answers("new-plan", scenario.key)["cost_usd"] == pytest.approx(
        sum(float(call["cost_usd"]) for call in calls)
    )


def check_scene_one_clip(fake_model: FakeModel, finding: str | None) -> None:
    def judge(_: object) -> dict[str, object]:
        nonlocal finding
        call = running_tool()
        assert call is not None
        if finding is not None and call.arguments.get("scene") == 1:
            result = product("fail", finding)
            finding = None
            return result
        return CLIP_PRODUCT_OK

    fake_model.answer_unscripted("check_clip_product", judge)


def test_from_clips_refuses_redrawing_a_kept_picture_and_redraws_after_a_new_failed_check(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jobs.models import Job, ProducedItem

    store, scenario = saved_scenario
    script_render(fake_model, scenario, full=True, retry_clip=True)
    check_scene_one_clip(fake_model, "The rim changes shape.")
    baseline = run_scenario(
        store,
        "baseline",
        scenario,
        SpendLedger(store.run_dir("baseline") / "spend.json", Decimal("30"), pacing=False),
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="baseline",
        to="full",
    )
    assert baseline.status == "done", baseline.reason
    assert baseline.job_id is not None
    job = Job.objects.get(pk=baseline.job_id)
    kept = read_json(store.scenario_dir("baseline", scenario.key) / "kept-pictures.json")
    assert any(
        selected["picture"]
        != job.scenes.get(pk=selected["scene_id"])
        .produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
        .earliest("created_at", "pk")
        .pk
        for selected in kept
    )
    store.write_baselines({scenario.key: "baseline"})

    def offline(*args: object, **kwargs: object) -> None:
        pytest.fail("A clip replay cannot read the live page")

    monkeypatch.setattr(httpx, "stream", offline)
    monkeypatch.setattr(httpx, "post", offline)
    check_scene_one_clip(fake_model, "The handle floats.")
    fake_model.respond(
        "produce",
        draws(1),  # Refused before animation because the kept picture is current.
        films(1, 2, 3),
        turn(),
        draws(1),
        turn(),
        films(1),
        turn(),
        keeps(retry_scene=1),
        *deliver(),
    )
    assert (
        run(
            store,
            [scenario],
            name="new-clips",
            yes=True,
            parallel=1,
            pacing=False,
            to="full",
            from_stage="clips",
        )
        == 0
    )
    calls = list(read_json(store.run_dir("new-clips") / "spend.json")["calls"].values())
    assert sum(call["purpose"] == "make_broll_clip" for call in calls) == 4
    assert sum(call["purpose"] == "draw_scene_picture" for call in calls) == 1
    assert not any(
        call["purpose"]
        in {"fact_check", "draw_person", "make_person_in_room", "make_room_alone", "make_music"}
        for call in calls
    )
    new_kept = read_json(store.scenario_dir("new-clips", scenario.key) / "kept-pictures.json")
    same = sum(
        selected["picture"]
        == next(row["picture"] for row in kept if row["scene"] == selected["scene"])
        for selected in new_kept
    )
    assert same == 2
    assert (
        store.read_answers("new-clips", scenario.key)["answers"]["ad_finishes"]["verdict"] == "pass"
    )


def test_from_pictures_replaces_scene_work_and_keeps_shared_plan_outputs(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
) -> None:
    from jobs.models import Job

    store, scenario = saved_scenario
    script_render(fake_model, scenario, full=True, late_music=True)
    baseline = run_scenario(
        store,
        "baseline",
        scenario,
        SpendLedger(store.run_dir("baseline") / "spend.json", Decimal("30"), pacing=False),
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="baseline",
        to="full",
    )
    assert baseline.status == "done", baseline.reason
    assert baseline.job_id is not None
    job = Job.objects.get(pk=baseline.job_id)
    shared = set(
        job.produced.filter(scene__isnull=True)
        .exclude(kind="finished_ad")
        .values_list("file", flat=True)
    )
    prefix = read_json(
        store.scenario_dir("baseline", scenario.key) / "checkpoints/plan/prefix-state.json"
    )
    assert job.produced.get(kind="music").pk not in prefix["produced_ids"]
    # Exercise the actual lazy cut-out cache created by scene picture input preparation.
    from agents.models import ToolCall
    from evals.regression.database import dump_database
    from evals.regression.runner import _save_media
    from gateway.gateway import charged_to
    from jobs import library, product_only

    photo = job.product.library.first()
    assert photo is not None
    photo.alone = "no"
    photo.save(update_fields=["alone"])
    assert baseline.session_id is not None
    draw = ToolCall.objects.filter(
        session_id=baseline.session_id, tool="draw_scene_picture"
    ).first()
    assert draw is not None
    with charged_to(draw):
        product_only.for_clip(job, library.entry(photo))
    assert job.product.library.count() > len(prefix["library"])
    dump_database(
        url_for_database(connection.settings_dict["NAME"]),
        store.dump_path("baseline", scenario.key),
    )
    _save_media(store.media_dir("baseline", scenario.key))
    store.write_baselines({scenario.key: "baseline"})
    fake_model.respond(
        "produce",
        *script_scenes(),
        keeps(),
        *deliver(),
    )
    assert (
        run(
            store,
            [scenario],
            name="new-pictures",
            yes=True,
            parallel=1,
            pacing=False,
            to="full",
            from_stage="pictures",
        )
        == 0
    )
    calls = list(read_json(store.run_dir("new-pictures") / "spend.json")["calls"].values())
    assert sum(row["purpose"] == "draw_scene_picture" for row in calls) == 3
    assert sum(row["purpose"] == "make_broll_clip" for row in calls) == 3
    assert not any(
        row["purpose"]
        in {
            "fact_check",
            "draw_person",
            "make_person_in_room",
            "make_room_alone",
            "make_music",
            "check_page",
        }
        for row in calls
    )
    records = read_json(
        store.export_dir("new-pictures", scenario.key) / scenario.key / "grading-records.json"
    )
    assert shared <= {row["file"] for row in records["shared"]}

    # The on-screen check's answers are kept on a picture once it is first shown.
    kept = {"created_at", "on_screen", "on_screen_note"}
    assert [
        {key: value for key, value in row.items() if key not in kept} for row in records["library"]
    ] == [
        {key: value for key, value in row.items() if key not in kept} for row in prefix["library"]
    ]


def test_missing_baseline_refuses_to_start_any_paid_work(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store, scenario = saved_scenario
    capsys.readouterr()
    assert (
        run(
            store,
            [scenario],
            name="missing",
            yes=True,
            parallel=1,
            pacing=False,
            to="full",
            from_stage="clips",
        )
        == 1
    )
    assert (
        f"Cannot run: {scenario.key}: no baseline; run it from the start first"
        in capsys.readouterr().out.splitlines()
    )
    assert not store.run_dir("missing").exists()


def test_later_starting_stages_estimate_less(saved_scenario: tuple[Store, Scenario]) -> None:  # noqa: F811
    from evals.regression.estimates import estimate, estimated_video_seconds

    store, scenario = saved_scenario
    estimates = [
        estimate(store, [scenario], to="full", from_stage=stage)
        for stage in (None, "plan", "pictures", "clips")
    ]
    assert all(before > after for before, after in zip(estimates, estimates[1:], strict=False))
    assert estimates[-1] > 0
    assert estimated_video_seconds(store, [scenario], to="full", from_stage="clips") == 55
    invalid: list[tuple[Literal["pictures", "clips"], Literal["plans", "pictures"]]] = [
        ("pictures", "plans"),
        ("clips", "pictures"),
    ]
    for stage, to in invalid:
        with pytest.raises(ValueError, match="--from"):
            run(store, [scenario], name="invalid", yes=True, to=to, from_stage=stage)


def test_replay_reset_removes_the_summary_of_the_old_history(tmp_path: Path) -> None:
    from agents.models import ProducerSummary
    from chat.models import Session
    from evals.regression.replay import ReplaySource, prepare
    from gateway.models import ModelCall
    from jobs.models import Job

    session = Session.objects.create(owner=shop_owner())
    job = Job.start(session)

    def record(purpose: str) -> ModelCall:
        return ModelCall.objects.create(
            session=session,
            purpose=purpose,
            model="claude-opus-5-5",
            provider="anthropic",
            outcome=ModelCall.Outcome.SUCCEEDED,
            attempt=1,
            duration_ms=1,
            handoff={},
        )

    producer = record("produce")
    summary = record("summarize_producer")
    unrelated = record("check_page")
    ProducerSummary.objects.create(
        session=session,
        after_turn=producer,
        model_call=summary,
        reason=ProducerSummary.Reason.AFTER_DELIVERY,
        outcome=ProducerSummary.Outcome.SAVED,
        input_tokens_before=300_000,
        block={"type": "compaction", "content": "Earlier baseline work", "signature": "opaque"},
    )
    folder = tmp_path / "baseline"
    folder.mkdir()
    dump = folder / "db.dump"
    dump.write_bytes(b"baseline database archive")
    source = ReplaySource("baseline", "plan", folder, dump, folder / "media", str(session.pk))

    assert prepare(source, tmp_path / "replay") == job

    assert not session.producer_summaries.exists()
    assert list(session.model_calls.values_list("pk", flat=True)) == [unrelated.pk]
    assert dump.read_bytes() == b"baseline database archive"


def test_prefilm_receipt_follows_example_only_films_restored_takes_and_clip_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agents import reusable_media
    from agents.models import ToolCall
    from chat.models import Session
    from evals.regression.replay import _keep_pictures
    from evals.regression.runner import PictureReached, RenderBoundary
    from jobs import work
    from jobs.models import AgentFix, Job, ProducedItem, Product, Scene, SceneStep

    session = Session.objects.create(owner=shop_owner())
    product = Product.objects.create(session=session, product_url="https://shop.test/mug")
    job = Job.objects.create(session=session, product=product, status=Job.Status.READY_TO_RENDER)
    source = job.scenes.create(number=1, kind=Scene.Kind.SILENT, seconds=5)
    destination = job.scenes.create(number=2, kind=Scene.Kind.SILENT, seconds=5)
    film = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="film",
        call_id="film-examples",
        arguments={"scene": 1, "examples": [1]},
    )
    step = source.steps.create(
        kind=SceneStep.Kind.FILM_SCENE,
        status=SceneStep.Status.FINISHED,
        tool_call=film,
        **SceneStep.snapshot(source),
    )
    fixing = AgentFix.objects.create(step=step)
    window = fixing.scene_runs.create(number=1)
    film.scene_run = window
    film.agent_fix = fixing
    film.save(update_fields=["scene_run", "agent_fix"])
    boundary = RenderBoundary(tmp_path, "unused", pictures_only=True)
    checkpoints: list[str] = []
    monkeypatch.setattr(boundary, "checkpoint", lambda name, *_a, **_kw: checkpoints.append(name))

    with pytest.raises(PictureReached):
        boundary.before_film(film, fixing, picture=None, end_picture=None)

    [receipt] = read_json(tmp_path / "film-selections.json")
    assert receipt["picture"] is None
    assert receipt["arguments"]["examples"] == [1]
    assert checkpoints == ["latest"]

    footage = source.produced.create(
        job=job, kind=ProducedItem.Kind.CLIP, step=step, file="film-v1.mp4", seconds=5
    )
    fixing.tries.create(number=1, tool_call=film, step=step, clip=footage)
    restored = work.bring_back_clip(footage, back_to=1)
    reuse = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="reuse_clip",
        call_id="reuse-examples",
        arguments={"scene": 2, "clip": restored.pk},
    )
    with transaction.atomic():
        reused = reusable_media.use_clip(reuse, destination, restored)
    destination.status = Scene.Status.FINISHED
    destination.save(update_fields=["status"])
    job.produced.create(
        kind=ProducedItem.Kind.FINISHED_AD,
        file="ad.mp4",
        cuts=[{"clip": restored.pk}, {"clip": reused.pk}],
    )

    boundary.save_kept(job)

    direct, adopted = read_json(tmp_path / "kept-pictures.json")
    assert direct["clip"] == restored.pk != footage.pk
    assert adopted["clip"] == reused.pk
    assert direct["call"] == adopted["call"] == str(film.pk)
    assert direct["scene_id"] == adopted["scene_id"] == str(source.pk)
    assert adopted["kept_scene_id"] == str(destination.pk)
    assert adopted["reused_from_clip"] == restored.pk

    with transaction.atomic():
        _keep_pictures(job, [direct, adopted])

    assert list(source.steps.values_list("pk", flat=True)) == [step.pk]
    assert not destination.steps.exists()
    assert list(job.scenes.values_list("status", flat=True)) == [Scene.Status.PLANNED] * 2
    assert not job.produced.exists()


def test_picture_stage_completes_a_checked_text_only_plan_without_scene_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    from chat.models import Session
    from evals.regression.runner import Dispatch, RenderBoundary, ScenarioStopped, _drive
    from evals.regression.scenarios import load_scenarios
    from jobs.models import Job, Product, Scene

    session = Session.objects.create(owner=shop_owner())
    product = Product.objects.create(session=session, product_url="https://shop.test/mug")
    job = Job.objects.create(session=session, product=product, status=Job.Status.PLANNED)
    job.scenes.create(number=1, kind=Scene.Kind.TEXT, seconds=5)
    boundary = RenderBoundary(tmp_path, "unused", pictures_only=True)
    saved: list[str] = []
    monkeypatch.setattr(boundary, "checkpoint", lambda name, *_a, **_kw: saved.append(name))
    options = (signed_in_client(), str(session.pk), load_scenarios()[0], Dispatch(), boundary)

    with pytest.raises(ScenarioStopped):
        _drive(*options, to="pictures")
    assert not saved

    job.status = Job.Status.READY_TO_RENDER
    job.save(update_fields=["status"])
    _drive(*options, to="pictures")

    assert saved == ["plan"]
    assert not boundary.selections


@pytest.mark.parametrize("full_baseline", [False, True], ids=["picture-baseline", "ad-baseline"])
def test_clip_replay_preserves_edited_ancestors_end_pair_and_exact_scene_window(
    full_baseline: bool,
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
) -> None:
    from datetime import datetime, timedelta

    import psycopg

    from adforge import file_store
    from agents.one_agent_filming import FilmScene
    from evals.regression.database import dump_database, isolated_database
    from evals.regression.store import write_json
    from jobs.models import HISTORICAL_SCENE_WORK, Job, ProducedItem, SceneAgentRun, SceneStep

    store, scenario = saved_scenario
    script_render(fake_model, scenario, full=True)
    baseline = run_scenario(
        store,
        "baseline",
        scenario,
        SpendLedger(store.run_dir("baseline") / "spend.json", Decimal("30"), pacing=False),
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="baseline",
        to="full" if full_baseline else "pictures",
    )
    assert baseline.status == "done", baseline.reason
    assert baseline.job_id is not None
    job = Job.objects.get(pk=baseline.job_id)
    kept = read_json(store.scenario_dir("baseline", scenario.key) / "kept-pictures.json")
    ancestors = {}
    for row in kept:
        # Historic receipts could include an edit chain, a paired end frame and
        # a later run. Keep those immutable pictures while rerunning the footage.
        selected = job.produced.get(pk=row["picture"])
        selected.version = 2
        selected.save(update_fields=["version"])
        source = job.produced.create(
            kind=ProducedItem.Kind.STARTING_PICTURE,
            scene=selected.scene,
            step=selected.step,
            file=file_store.save(
                f"archived-start-{selected.pk}.png", file_store.read(selected.file)
            ),
        )
        ProducedItem.objects.filter(pk=source.pk).update(
            created_at=selected.created_at - timedelta(seconds=1)
        )
        selected.sent = {**(selected.sent or {}), "edited_from": source.pk}
        selected.save(update_fields=["sent"])
        end = job.produced.create(
            kind=ProducedItem.Kind.END_PICTURE,
            scene=selected.scene,
            step=selected.step,
            made_from=selected,
            file=file_store.save(f"archived-end-{selected.pk}.png", file_store.read(selected.file)),
        )
        ancestors[selected.pk] = source.pk
        row["end_picture"] = end.pk
        row["step_row"]["kind"] = HISTORICAL_SCENE_WORK
        SceneStep.objects.filter(pk=row["step"]).update(kind=HISTORICAL_SCENE_WORK)
        SceneAgentRun.objects.filter(pk=row["window"]["id"]).update(number=2, end_pictures=1)
        row["window"].update(number=2, end_pictures=1)
        first = SceneAgentRun.objects.create(
            agent_fix_id=row["fixing"],
            number=1,
            instruction="Earlier completed work",
            finished_at=datetime.fromisoformat(row["at"]),
            clips=6,
            starting_pictures=6,
        )
        SceneAgentRun.objects.filter(pk=first.pk).update(
            created_at=datetime.fromisoformat(row["window"]["created_at"]) - timedelta(seconds=1)
        )
        SceneAgentRun.objects.create(
            agent_fix_id=row["fixing"],
            number=3,
            instruction="Later unused window",
            clips=6,
            starting_pictures=6,
        )
    write_json(store.scenario_dir("baseline", scenario.key) / "kept-pictures.json", kept)
    for scene in job.scenes.all():
        old = scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).latest(
            "created_at", "pk"
        )
        old.pk = None
        old.version += 1
        old.save()
        scene.line = "A later unused scene edit."
        scene.save(update_fields=["line"])
    from evals.regression.runner import _save_media

    _save_media(store.media_dir("baseline", scenario.key))
    dump_database(
        url_for_database(connection.settings_dict["NAME"]),
        store.dump_path("baseline", scenario.key),
    )
    store.write_baselines({scenario.key: "baseline"})
    fake_model._scripts["produce"].clear()
    end_pictures = (
        {row["scene"]: row["end_picture"] for row in kept}
        if "end_picture" in FilmScene.model_fields
        else None
    )
    fake_model.respond(
        "produce", films(1, 2, 3, end_pictures=end_pictures), turn(), keeps(), *deliver()
    )
    assert (
        run(
            store,
            [scenario],
            name="chains",
            yes=True,
            parallel=1,
            pacing=False,
            to="full",
            from_stage="clips",
        )
        == 0
    )
    calls = list(read_json(store.run_dir("chains") / "spend.json")["calls"].values())
    assert not any(
        row["purpose"] in {"draw_scene_picture", "edit_scene_picture", "make_end_picture"}
        for row in calls
    )
    assert sum(row["purpose"] == "make_broll_clip" for row in calls) == 3
    new = read_json(store.scenario_dir("chains", scenario.key) / "kept-pictures.json")
    for before, after in zip(
        sorted(kept, key=lambda row: row["scene"]),
        sorted(new, key=lambda row: row["scene"]),
        strict=True,
    ):
        assert before["picture"] == after["picture"]
        assert before["scene_row"]["line"] == after["scene_row"]["line"]
        assert before["window"]["starting_pictures"] == after["window"]["starting_pictures"]
        assert before["window"]["end_pictures"] == after["window"]["end_pictures"]
        assert after["window"]["number"] == 2
        if end_pictures:
            assert before["end_picture"] == after["end_picture"]
    with (
        isolated_database(store.dump_path("chains", scenario.key)) as url,
        psycopg.connect(url) as db,
    ):
        for row in kept:
            pair = db.execute(
                "SELECT id, made_from_id FROM jobs_produceditem WHERE id = ANY(%s)",
                ([row["end_picture"], ancestors[row["picture"]]],),
            ).fetchall()
            assert dict(pair) == {
                row["end_picture"]: row["picture"],
                ancestors[row["picture"]]: None,
            }


def test_missing_saved_prefix_or_media_stops_before_payment(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
    capsys: pytest.CaptureFixture[str],
) -> None:

    store, scenario = saved_scenario
    script_render(fake_model, scenario, full=True)
    baseline = run_scenario(
        store,
        "baseline",
        scenario,
        SpendLedger(store.run_dir("baseline") / "spend.json", Decimal("30"), pacing=False),
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="baseline",
        to="full",
    )
    assert baseline.status == "done", baseline.reason
    store.write_baselines({scenario.key: "baseline"})
    folder = store.scenario_dir("baseline", scenario.key)
    kept = read_json(folder / "kept-pictures.json")
    from jobs.models import ProducedItem

    picture = ProducedItem.objects.get(pk=kept[0]["picture"])
    missing: list[tuple[Literal["plan", "pictures", "clips"], Path, str]] = [
        ("plan", folder / "checkpoints/page/done", "page checkpoint"),
        ("pictures", folder / "checkpoints/plan/prefix-state.json", "plan prefix"),
        ("clips", folder / "kept-pictures.json", "kept-picture manifest"),
        ("clips", folder / "media" / picture.file, "missing saved media"),
    ]
    for number, (stage, path, reason) in enumerate(missing):
        saved = path.read_bytes()
        path.unlink()
        try:
            name = f"missing-{number}"
            assert (
                run(
                    store,
                    [scenario],
                    name=name,
                    yes=True,
                    parallel=1,
                    pacing=False,
                    to="full",
                    from_stage=stage,
                )
                == 1
            )
            said = capsys.readouterr().out
            if stage != "clips" or path.name == "kept-pictures.json":
                # Found before the run starts: nothing is started.
                assert f"Cannot run: {scenario.key}: " in said and reason in said
                assert not store.run_dir(name).exists()
                continue
            # Found only once the case restores its media: the run hands out no new case.
            result = store.read_run(name)["results"][scenario.key]
            assert result["status"] == "stopped"
            assert reason in result["reason"]
            assert result["cost_usd"] == 0
            assert not read_json(store.run_dir(name) / "spend.json").get("calls")
            stop = (store.run_dir(name) / "STOP").read_text()
            assert stop.startswith(f"STOP: {scenario.key}: ") and reason in stop
        finally:
            path.write_bytes(saved)


def test_picture_prefix_without_music_cannot_silently_buy_it_for_an_ad_suffix(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
) -> None:
    store, scenario = saved_scenario
    script_render(fake_model, scenario)
    baseline = run_scenario(
        store,
        "pictures",
        scenario,
        SpendLedger(store.run_dir("pictures") / "spend.json", Decimal("30"), pacing=False),
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="pictures",
        to="pictures",
    )
    assert baseline.status == "done", baseline.reason
    store.write_baselines({scenario.key: "pictures"})
    assert (
        run(
            store,
            [scenario],
            name="missing-music",
            yes=True,
            parallel=1,
            pacing=False,
            to="full",
            from_stage="clips",
        )
        == 1
    )
    result = store.read_run("missing-music")["results"][scenario.key]
    assert result["status"] == "stopped"
    assert "no saved music" in result["reason"]
    assert result["cost_usd"] == 0
    assert not read_json(store.run_dir("missing-music") / "spend.json").get("calls")
