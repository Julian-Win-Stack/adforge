"""Picture and full regression scenarios through the actual chat and Producer."""

import io
import itertools
import re
import subprocess
from collections.abc import Sequence
from decimal import Decimal
from threading import Barrier, Lock, get_ident
from typing import Any

import pytest
from django.conf import settings
from django.db import connection
from PIL import Image

from agents.models import ToolCall
from evals.regression.budget import SpendLedger
from evals.regression.database import isolated_database, url_for_database
from evals.regression.runner import run, run_scenario
from evals.regression.scenarios import Scenario
from evals.regression.store import Store, read_json
from gateway import fake
from gateway.fake import FakeModel, turn
from gateway.gateway import running_tool
from gateway.models import ModelCall
from gateway.types import EDITING_FOR, Picture, PictureQuality, RefusedForMoney, Turn
from jobs.models import Job, ProducedItem
from jobs.notices import warnings_for_ad

from .conftest import NO_CHOICES, READABLE, REVIEW_FIRST_AD
from .test_regression_runner import (
    WORDS,
    WORDS_PAGE,
    eval_plan,
    read_and_offer_ideas,
    saved_scenario,  # noqa: F401
)
from .test_write_plan import with_plan_detail

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]
PICTURE_PASSES = {
    "product_same": {"passes": True, "says": "The product matches."},
    "physics": {"passes": True, "says": "Everything is possible."},
    "product_ready": {"passes": True, "says": "The mug is ready to pour into."},
}


def draws(*scenes: int) -> Turn:
    return turn(
        calls=[
            (
                "draw_scene_picture",
                {
                    "scene": number,
                    "real_size": "The whole mug, about a palm high.",
                    "product_words": "none in view",
                    "one_step_because": "no product",
                    "description": "The mug in window light.",
                },
            )
            for number in scenes
        ]
    )


def films(*scenes: int, end_pictures: dict[int, int] | None = None) -> Turn:
    return turn(
        calls=[
            (
                "film",
                {
                    "scene": number,
                    "description": "The view moves towards the mug as it is used.",
                    "sounds": "Quiet room tone",
                    "product_movement": "A reflection crosses the near edge.",
                    **(
                        {
                            "end_picture": end_pictures[number],
                            "end_picture_reason": "Match the finished result.",
                        }
                        if end_pictures
                        else {}
                    ),
                },
            )
            for number in scenes
        ]
    )


def keeps(*, retry_scene: int | None = None) -> Turn:
    return turn(
        calls=[
            (
                "keep_clip",
                {
                    "scene": scene,
                    "try": 2 if scene == retry_scene else 1,
                    "still_wrong": "",
                    "clean_seconds": None,
                    "key_moment_seconds": [0.8, 1.4] if scene == 1 else None,
                },
            )
            for scene in (1, 2, 3)
        ]
    )


def finishing() -> Turn:
    return turn(
        calls=[
            ("write_words_page", {"end_card_line": "Made to last.", "html": WORDS_PAGE}),
            ("assemble_ad", {}),
        ]
    )


def deliver(question: str = "") -> list[Turn]:
    return [finishing(), turn(calls=[REVIEW_FIRST_AD]), turn(says="Here is your ad." + question)]


def script_scenes(*, redraw: bool = False, retry_clip: bool = False) -> list[Turn]:
    draws_and_wait = [draws(1, 2, 3), turn(says="The pictures are being made.")]
    if redraw:
        draws_and_wait.extend((draws(1), turn()))
    films_and_wait = [films(1, 2, 3), turn(says="The scenes are being filmed.")]
    if retry_clip:
        films_and_wait.extend((draws(1), turn(), films(1), turn()))
    return [*draws_and_wait, *films_and_wait]


def script_render(
    fake_model: FakeModel,
    scenario: Scenario,
    *,
    full: bool = False,
    late_music: bool = False,
    question: str = "",
    plan: dict[str, Any] | None = None,
    redraw: bool = False,
    retry_clip: bool = False,
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    if full:

        def heard(_: object) -> dict[str, str]:
            call = running_tool()
            assert call is not None
            filmed = ModelCall.objects.filter(tool_call=call, purpose="make_broll_clip").latest(
                "pk"
            )
            said = re.search(r"<d>\[English\] (.*?)</d>", filmed.handoff["prompt"], re.DOTALL)
            assert said is not None
            return {"text": said[1]}

        fake_model.answer_unscripted("transcribe_line", heard)
    fake_model.respond(
        "produce",
        *read_and_offer_ideas(scenario),
        turn(calls=[("write_plan", with_plan_detail(plan) if plan is not None else eval_plan())]),
        turn(calls=[("create_person", {"name": name}) for name in ("Presenter", "Guest")]),
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
        *(
            [turn(calls=[("create_music", {"mood": "light upbeat"})])]
            if full and not late_music
            else []
        ),
        *script_scenes(redraw=redraw, retry_clip=retry_clip),
        *([keeps(retry_scene=1 if retry_clip else None)] if full else []),
        *(
            [turn(calls=[("create_music", {"mood": "light upbeat"})])]
            if full and late_music
            else []
        ),
        *(deliver(question) if full else []),
    )


@pytest.mark.parametrize("silent_scene", [False, True], ids=["speech", "mixed"])
def test_pictures_stop_after_every_real_picture_check_without_filming_or_owner_failure(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
    silent_scene: bool,
) -> None:
    store, scenario = saved_scenario
    plan = eval_plan()
    if silent_scene:
        plan["product_colour"] = "amber"
        plan["scenes"][-1] = {
            "seconds": 4,
            "shows": "The shampoo bottle sits on the counter.",
            "purpose": "Show the bottle's shape clearly.",
            "text_only": False,
            "product_setting": "On a counter lit from the side, with a shelf behind.",
            "photo_showing_shot": "none",
            "distance": "close",
            "product_motion": "still",
        }
    script_render(fake_model, scenario, plan=plan)
    ledger = SpendLedger(store.run_dir("pictures") / "spend.json", Decimal("25"), pacing=False)

    result = run_scenario(
        store,
        "pictures",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="pictures-db",
        to="pictures",
    )

    assert result.status == "done", result.reason
    assert result.job_id is not None
    job = Job.objects.get(pk=result.job_id)
    pictures = job.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert pictures.count() == 3
    for picture in pictures:
        assert picture.ruling is not None
        assert picture.ruling["status"] == "passed"
    assert not job.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert fake_model.broll_clips_asked == []
    assert not any("gave_up" in warning["kind"] for warning in warnings_for_ad(job))
    assert store.scenario_done("pictures", scenario.key)
    exported = read_json(
        store.export_dir("pictures", scenario.key) / scenario.key / "regression.json"
    )
    assert all("picture" in scene and "clip" not in scene for scene in exported["scenes"])
    assert (
        store.read_answers("pictures", scenario.key)["answers"]["ad_finishes"]["verdict"]
        == "not_reached"
    )


def test_scene_draws_overlap_at_the_paid_service_with_separate_database_connections(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, scenario = saved_scenario
    script_render(fake_model, scenario)
    arrived = Barrier(3)
    lock = Lock()
    threads: set[int] = set()
    connections: set[int] = set()

    original = fake_model.edit

    def simultaneous(
        *,
        model: str,
        prompt: str,
        pictures: Sequence[bytes],
        size: str,
        quality: PictureQuality = "high",
        on_azure: bool = False,
    ) -> Picture:
        if EDITING_FOR.get() == "draw_scene_picture":
            with lock:
                threads.add(get_ident())
                assert connection.connection is not None
                connections.add(connection.connection.info.backend_pid)
            arrived.wait(timeout=10)
        return original(
            model=model,
            prompt=prompt,
            pictures=pictures,
            size=size,
            quality=quality,
            on_azure=on_azure,
        )

    monkeypatch.setattr(fake_model, "edit", simultaneous)
    ledger = SpendLedger(store.run_dir("parallel") / "spend.json", Decimal("25"), pacing=False)
    result = run_scenario(
        store,
        "parallel",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="parallel-db",
        to="pictures",
    )
    assert result.status == "done", result.reason
    assert len(threads) == len(connections) == 3


def test_full_scenario_finishes_and_exports_the_same_round_shape_with_real_video_seconds(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
) -> None:
    store, scenario = saved_scenario
    script_render(fake_model, scenario, full=True)
    # An earlier, stopped attempt of this scenario left a clip in the same export folder.
    stale = store.export_dir("full", scenario.key) / scenario.key / "scene-2" / "remake-2.mp4"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"an earlier attempt's clip")
    ledger = SpendLedger(store.run_dir("full") / "spend.json", Decimal("25"), pacing=False)
    result = run_scenario(
        store,
        "full",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="full-db",
        to="full",
    )
    assert result.status == "done", result.reason
    assert result.job_id is not None
    job = Job.objects.get(pk=result.job_id)
    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert len(ad.cuts) == 3
    assert len(fake_model.broll_clips_asked) == 3
    assert result.video_seconds == sum(clip["seconds"] for clip in fake_model.broll_clips_asked)
    assert store.read_answers("full", scenario.key)["answers"]["ad_finishes"]["verdict"] == "pass"
    exported = store.export_dir("full", scenario.key)
    results = read_json(exported / "results.json")
    assert set(results) == {f"{scenario.key}:{number}" for number in (1, 2, 3)}
    assert all(row["kept"] for row in results.values())
    # The Producer filmed one clip per scene: each scene folder holds that one clip once,
    # named as its first, with nothing left from the earlier attempt.
    assert all([t["remake"] for t in row["tries"]] == [None] for row in results.values())
    for number in (1, 2, 3):
        scene_folder = exported / scenario.key / f"scene-{number}"
        assert sorted(p.name for p in scene_folder.glob("*.mp4")) == ["first.mp4"]
        assert sorted(p.name for p in scene_folder.glob("ruling-*.json")) == ["ruling-first.json"]
    output = exported / scenario.key / "ad.mp4"
    assert output.stat().st_size > 0
    assert job.words_page is not None
    assert job.words_page["text"] == [WORDS]
    assert ToolCall.objects.get(session=job.session, tool="write_words_page", answer="made")
    first_frame = subprocess.run(
        [
            settings.FFMPEG,
            "-v",
            "error",
            "-i",
            str(output),
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-c:v",
            "png",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    with Image.open(io.BytesIO(first_frame)) as frame:
        colour = frame.convert("RGB").getpixel((4, 4))
        assert isinstance(colour, tuple)
        red, green, blue = colour
        assert red > 200 and green < 50 and blue > 200
    manifest = read_json(store.scenario_dir("full", scenario.key) / "kept-pictures.json")
    assert {row["job_id"] for row in manifest} == {str(job.pk)}
    assert {row["clip"] for row in manifest} == {cut["clip"] for cut in ad.cuts}
    assert all(
        "fact_checked" in row["scene_row"] and "shortened_from" in row["scene_row"]
        for row in manifest
    )
    assert all(row["step_row"]["kind"] == "draw_scene_picture" for row in manifest)
    assert all(row["window"]["starting_pictures"] >= 1 for row in manifest)
    assert all(row["fixing_row"]["finished_at"] is None for row in manifest)
    import psycopg

    with isolated_database(
        store.scenario_dir("full", scenario.key) / "checkpoints/plan/db.dump"
    ) as url:
        with psycopg.connect(url) as copied:
            with copied.cursor() as cursor:
                cursor.execute("SELECT kind FROM jobs_produceditem")
                kinds = {row[0] for row in cursor.fetchall()}
    assert {"portrait", "music"} <= kinds
    assert not {"starting_picture", "clip", "finished_ad"} & kinds
    prefix = read_json(
        store.scenario_dir("full", scenario.key) / "checkpoints/plan/prefix-state.json"
    )
    assert prefix["job"]["id"] == str(job.pk)
    assert prefix["library"] and prefix["produced_ids"]


def test_picture_checks_can_redraw_before_the_pre_film_stop(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
) -> None:
    store, scenario = saved_scenario
    script_render(fake_model, scenario, redraw=True)

    def picture_check(_: object) -> dict[str, Any]:
        call = running_tool()
        assert call is not None
        active = call.scene_run
        assert active is not None
        if call.arguments.get("scene") == 1 and active.starting_pictures == 0:
            return {
                **PICTURE_PASSES,
                "product_same": {"passes": False, "says": "The rim has the wrong shape."},
            }
        return PICTURE_PASSES

    fake_model.answer_unscripted(
        "check_scene_picture",
        picture_check,
    )
    ledger = SpendLedger(store.run_dir("redraw") / "spend.json", Decimal("25"), pacing=False)
    result = run_scenario(
        store,
        "redraw",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="redraw-db",
        to="pictures",
    )
    assert result.status == "done", result.reason
    assert result.job_id is not None
    job = Job.objects.get(pk=result.job_id)
    pictures = list(job.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE))
    assert len(pictures) == 4
    assert sum((picture.ruling or {}).get("status") == "failed" for picture in pictures) == 1
    selected = read_json(store.scenario_dir("redraw", scenario.key) / "kept-pictures.json")
    assert len(selected) == 3
    assert all(
        (ProducedItem.objects.get(pk=row["picture"]).ruling or {}).get("status") == "passed"
        for row in selected
    )
    assert fake_model.broll_clips_asked == []


def test_spend_cap_keeps_already_paid_clips_without_starting_their_next_paid_check(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
) -> None:
    from adforge import file_store

    store, scenario = saved_scenario
    script_render(fake_model, scenario, full=True)
    ledger = SpendLedger(store.run_dir("cap") / "spend.json", Decimal("0.25"), pacing=False)
    result = run_scenario(
        store,
        "cap",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="cap-db",
        to="full",
    )
    assert result.status == "stopped"
    assert "1.5 times" in result.reason
    assert result.job_id is not None
    job = Job.objects.get(pk=result.job_id)
    clips = list(job.produced.filter(kind=ProducedItem.Kind.CLIP))
    assert clips and all(file_store.exists(clip.file) for clip in clips)
    assert set(fake_model.clips_submitted) == set(fake_model.clips_downloaded)
    assert not job.model_calls.filter(purpose="transcribe_line").exists()
    assert not store.scenario_done("cap", scenario.key)
    assert store.dump_path("cap", scenario.key).is_file()


@pytest.mark.parametrize("asks", [True, False])
def test_a_producer_question_is_saved_without_an_invented_owner_reply(
    asks: bool,
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
) -> None:
    from chat.models import Message

    store, scenario = saved_scenario
    text = (
        "Could you send another photo?" if asks else "I will use the product photos already here."
    )
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": scenario.link, "target_seconds": None})]),
        turn(says=text),
    )
    ledger = SpendLedger(store.run_dir("question-count") / "spend.json", Decimal("5"), pacing=False)
    result = run_scenario(
        store,
        "question-count",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="question-count-db",
        to="pictures",
    )
    assert result.status == "stopped"
    assert result.session_id is not None
    assert result.owner_questions == ([text] if asks else [])
    saved = read_json(store.scenario_dir("question-count", scenario.key) / "result.json")
    assert saved["owner_questions"] == result.owner_questions
    assert list(
        Message.objects.filter(session_id=result.session_id, role=Message.Role.USER).values_list(
            "text", flat=True
        )
    ) == [scenario.first_message]
    assert "No saved answer" not in result.reason


def test_a_startup_notice_is_counted_even_without_a_question_mark(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
) -> None:
    from chat.models import Message
    from jobs import notices

    store, scenario = saved_scenario
    fake_model.respond(
        "check_page", {"decision": "unreadable", "reason": "The page is only a cookie banner."}
    )
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": scenario.link, "target_seconds": None})]),
        turn(says="The page panel is open."),
    )
    ledger = SpendLedger(store.run_dir("notice-count") / "spend.json", Decimal("5"), pacing=False)
    result = run_scenario(
        store,
        "notice-count",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="notice-count-db",
        to="pictures",
    )
    assert result.job_id is not None
    assert result.session_id is not None
    job = Job.objects.get(pk=result.job_id)
    expected = [
        w["text"] for w in warnings_for_ad(job) if w["kind"] == notices.PAGE_UNREADABLE.name
    ]
    assert expected and all("?" not in text for text in expected)
    assert result.owner_questions == expected
    assert all(
        Message.objects.filter(
            session_id=result.session_id, role=Message.Role.NOTICE, text=text
        ).exists()
        for text in result.owner_questions
    )


def test_clips_refused_for_money_stop_the_run_and_resume_without_redrawing_pictures(
    saved_scenario: tuple[Store, Scenario],  # noqa: F811
    fake_model: FakeModel,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # regression-4, 2026-11-17: fal's storage ran out of money as the first clips were sent.
    store, scenario = saved_scenario
    script_render(fake_model, scenario, full=True)
    exhausted = "fal refused it for money (403): User is locked. Reason: Exhausted balance"
    fake_model.respond("make_clip", RefusedForMoney(exhausted, service="fal"))

    assert run(store, [scenario], name="broke", yes=True, pacing=False, to="full") == 1

    assert f"STOP: {scenario.key}: RefusedForMoney: {exhausted}" in capsys.readouterr().out
    folder = store.scenario_dir("broke", scenario.key)
    assert (folder / "checkpoints/latest/done").is_file()
    first = read_json(folder / "result.json")
    assert first["status"] == "stopped"

    # Topped up. Only selection and delivery are scripted: planning again would fail.
    # The first attempt's turns were numbered in its own process: number these after them.
    fake_model._scripts.clear()
    monkeypatch.setattr(fake, "_call_ids", itertools.count(1000))
    fake_model.respond(
        "produce",
        keeps(),
        *deliver(),
    )
    assert run(store, [scenario], name="broke", yes=True, pacing=False, to="full") == 0

    assert f"{scenario.key}: resuming from where its last attempt ended" in (
        capsys.readouterr().out
    )
    second = read_json(folder / "result.json")
    assert second["session_id"] == first["session_id"]
    purposes = [
        call["purpose"]
        for call in read_json(store.run_dir("broke") / "spend.json")["calls"].values()
        if call["execution"] == second["execution"]
    ]
    assert "make_broll_clip" in purposes
    assert "check_scene_picture" not in purposes
    assert "fact_check" not in purposes
