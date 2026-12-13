"""Fixed scenarios run through the real chat; only paid outside services are faked."""

import itertools
import json
import os
import subprocess
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from django.conf import settings
from django.db import connection
from PIL import Image, ImageDraw
from pytest_httpserver import HTTPServer

from evals.regression import preflight
from evals.regression.budget import SpendLedger
from evals.regression.database import url_for_database
from evals.regression.grading import build_page
from evals.regression.items import graded_items, scenario_context
from evals.regression.pages import save_page
from evals.regression.preflight import words_page_problem
from evals.regression.runner import preflight_problems, run, run_scenario
from evals.regression.scenarios import Scenario, load_scenarios
from evals.regression.store import Store, read_json
from gateway import fake
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import RefusedForMoney, Turn
from jobs import firecrawl as page_firecrawl
from jobs import product_look, words_page
from jobs.models import Job, ProducedItem, SceneStep
from jobs.notices import warnings_for_ad
from jobs.pace import h3_clip_seconds
from jobs.work import why_the_checks_havent_passed

from .conftest import READABLE, FakeFirecrawl, photo, shampoo_picked, shots_for
from .test_write_plan import PEOPLE_SHOT, with_plan_detail

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


WORDS = "Try it today"
WORDS_PAGE = f"<p data-start='0'>{WORDS}</p>"
DIALOGUE = (
    "Meet the Stoneware Mug, made for your morning tea and easy evenings at home.",
    "It holds 350 ml of hot tea, with a hand thrown finish.",
    "Enjoy the Stoneware Mug with your favourite drink, for $24.00 from Kiln & Co.",
)


def fake_words_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the browser's pixels with a small, valid words layer for the real join."""

    def draw(
        html: str, *, output: Path, seconds: float, **_: Any
    ) -> words_page.Drawing[words_page.Draft]:
        assert html == WORDS_PAGE
        picture = output.with_suffix(".png")
        with Image.new("RGBA", (128, 128)) as image:
            paint = ImageDraw.Draw(image)
            paint.rectangle((0, 0, 127, 63), fill="#ff00ff")
            paint.text((16, 20), WORDS, fill="black")
            image.save(picture)
        subprocess.run(
            [
                settings.FFMPEG,
                "-hide_banner",
                "-loglevel",
                "error",
                "-loop",
                "1",
                "-framerate",
                "12",
                "-i",
                str(picture),
                "-t",
                str(seconds),
                "-c:v",
                "qtrle",
                "-pix_fmt",
                "argb",
                str(output),
            ],
            check=True,
        )
        return words_page.Drawing(words_page.Draft(output, {0.0: picture.read_bytes()}, (WORDS,)))

    monkeypatch.setattr(words_page, "draw_words_draft", draw)


@pytest.fixture
def saved_scenario(
    tmp_path: Path,
    shampoo_page_url: str,
    firecrawl: FakeFirecrawl,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Store, Scenario]:
    fake_words_browser(monkeypatch)
    monkeypatch.setattr(preflight, "words_page_problem", lambda: None)
    store = Store(tmp_path / "store")
    scenario = replace(load_scenarios()[0], link=shampoo_page_url)
    second = httpserver.url_for("/second-product-photo.jpg")
    httpserver.expect_request("/second-product-photo.jpg").respond_with_data(
        photo(7), content_type="image/jpeg"
    )
    marks = page_firecrawl.marks_in(firecrawl.marked["data"])
    for image in marks["imgs"]:
        if image["n"] == 16:
            image.update(src=second, srcset="", dataSrc="")
    firecrawl.marked["data"]["actions"]["javascriptReturns"] = [{"value": json.dumps(marks)}]
    fake_model.answer_unscripted("pick_photos", lambda _: shampoo_picked(copies=[]))
    assert save_page(store, scenario)
    return store, scenario


def eval_plan() -> dict[str, Any]:
    arguments = {
        "idea": "One mug fits a full morning tea routine.",
        "key_moment": 1,
        "key_moment_face": "Presenter",
        "cast": [
            {
                "name": "Presenter",
                "looks": "Dark curls",
                "gender": "woman",
                "voice": "Warm",
                "age": "early thirties",
            },
            {
                "name": "Guest",
                "looks": "Round glasses",
                "gender": "man",
                "voice": "Quiet",
                "age": "late forties",
            },
        ],
        "music_mood": "Light acoustic music",
        "product_photos": [1],
        "scenes": [
            {
                "shows": shows,
                "purpose": purpose,
                "people": ["Presenter"] if number != 2 else ["Guest"],
                "speaker": "Presenter",
                "line": DIALOGUE[number - 1],
                "text_only": False,
                "product_motion": "still" if number == 2 else "moved",
                "seconds": h3_clip_seconds(len(DIALOGUE[number - 1].split())),
                **PEOPLE_SHOT,
            }
            for number, (shows, purpose) in enumerate(
                (
                    ("The presenter holds the mug to the lens.", "Introduce the mug's shape."),
                    ("The guest pours tea into the mug.", "Show the mug in use."),
                    (
                        "The presenter drinks tea from the mug.",
                        "Show its role in a morning routine.",
                    ),
                ),
                start=1,
            )
        ],
    }
    return with_plan_detail(arguments)


def read_and_offer_ideas(scenario: Scenario) -> list[Turn]:
    return [
        turn(calls=[("read_page", {"link": scenario.link, "target_seconds": None})]),
        turn(calls=[("show_plan_card", CARD)]),
    ]


def script_plan(fake_model: FakeModel, scenario: Scenario) -> None:
    fake_model.respond("check_page", READABLE)
    # The requested plan stage stops before the next tool starts paid picture work.
    fake_model.respond(
        "produce",
        *read_and_offer_ideas(scenario),
        turn(calls=[("write_plan", eval_plan()), ("create_person", {})]),
    )


def test_a_saved_link_reaches_a_checked_plan_and_durable_outputs_before_any_picture(
    saved_scenario: tuple[Store, Scenario],
    firecrawl: FakeFirecrawl,
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, scenario = saved_scenario
    script_plan(fake_model, scenario)
    calls_before = len(firecrawl.requests)

    def offline(*args: object, **kwargs: object) -> None:
        pytest.fail("A regression scenario must read only its saved page")

    monkeypatch.setattr(httpx, "stream", offline)
    monkeypatch.setattr(httpx, "post", offline)
    ledger = SpendLedger(store.run_dir("first") / "spend.json", Decimal("5"), pacing=False)
    result = run_scenario(
        store,
        "first",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="test-database",
    )
    assert result.status == "done", result.reason
    assert result.job_id is not None
    job = Job.objects.get(pk=result.job_id)
    assert why_the_checks_havent_passed(job) is None
    assert job.scenes.count() == 3
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.PORTRAIT).exists()
    assert not SceneStep.objects.exists()
    # No picture is made but the look line's test pictures, drawn as the page is read.
    assert not (
        ModelCall.objects.filter(model__startswith="gpt-image")
        .exclude(purpose=product_look.TEST_PURPOSE)
        .exists()
    )
    assert job.session is not None
    assert not job.session.producer_running
    assert job.session.messages.filter(answers_plan_card__isnull=False).count() == 2
    assert job.session.tool_calls.filter(tool="write_plan", answer="made").count() == 1
    assert len(firecrawl.requests) == calls_before
    assert store.dump_path("first", scenario.key).stat().st_size > 0
    assert any(store.media_dir("first", scenario.key).rglob("*.jpg"))
    assert store.scenario_done("first", scenario.key)
    answers = store.read_answers("first", scenario.key)
    assert answers["answers"]["plan_has_demo"]["verdict"] == "pass"
    assert answers["answers"]["ad_finishes"]["verdict"] == "not_reached"
    metadata = read_json(store.scenario_dir("first", scenario.key) / "scenario.json")
    assert metadata["model_call_ids"] == ledger.call_ids("test-database")
    assert answers["cost_usd"] == float(ledger.scenario_cost(scenario.key))
    assert (store.scenario_dir("first", scenario.key) / "checkpoints/page/db.dump").is_file()
    exported = store.export_dir("first", scenario.key)
    assert (exported / "results.json").is_file()
    assert (exported / "run.json").is_file()
    assert (exported / scenario.key / "ad.json").is_file()
    items = graded_items(store, "first", scenario.key)
    assert {item.doc_id for item in items} == {f"{scenario.key}__page", f"{scenario.key}__plan"}
    assert all(file.is_file() for item in items for file in item.files)
    context = scenario_context(store, "first", scenario.key)
    assert (context["link"], context["situation"]) == (scenario.link, scenario.situation)
    plan = read_json(exported / scenario.key / "regression.json")
    assert len(plan["scenes"]) == 3
    assert plan["scenes"][1]["line"] == DIALOGUE[1]
    assert not any("clip" in scene or "picture" in scene for scene in plan["scenes"])


def test_the_runner_uses_a_fresh_child_database_and_skips_finished_scenarios_on_resume(
    saved_scenario: tuple[Store, Scenario],
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store, scenario = saved_scenario
    script_plan(fake_model, scenario)
    requests_before = len(firecrawl.requests)
    parent_database = connection.settings_dict["NAME"]

    def offline(*args: object, **kwargs: object) -> None:
        pytest.fail("Child scenario reached the network")

    monkeypatch.setattr(httpx, "stream", offline)
    monkeypatch.setattr(httpx, "post", offline)
    assert run(store, [scenario], name="child", yes=True, parallel=2, pacing=False) == 0
    assert connection.settings_dict["NAME"] == parent_database
    assert not Job.objects.exists()  # The chat was made in the child's own database.
    record = store.read_run("child")
    assert record["scenarios"] == [scenario.key]
    assert record["to"] == "plans"
    assert record["app_commit"]
    assert record["finished_at"]
    metadata = read_json(store.scenario_dir("child", scenario.key) / "scenario.json")
    assert metadata["pid"] != os.getpid()
    assert metadata["execution"].startswith("reg_eval_")
    assert metadata["scenes"] == 3
    assert store.scenario_done("child", scenario.key)
    page = build_page(store, "child")
    assert page.is_file()
    assert f"{scenario.key}__plan" in page.read_text()
    marker = store.scenario_dir("child", scenario.key) / "done"
    before = marker.stat().st_mtime_ns
    spend = record["spend_usd"]
    assert run(store, [scenario], name="child", yes=True, parallel=2, pacing=False) == 0
    assert marker.stat().st_mtime_ns == before
    assert store.read_run("child")["spend_usd"] == spend
    assert len(firecrawl.requests) == requests_before
    output = capsys.readouterr().out
    assert "Estimate" in output
    assert "0 owner questions" in output
    assert "skipped" in output


def test_one_missing_page_refuses_the_whole_run_until_it_is_saved(
    saved_scenario: tuple[Store, Scenario],
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store, scenario = saved_scenario
    missing = replace(scenario, key="missing-page")
    capsys.readouterr()

    assert run(store, [missing, scenario], name="recover", yes=True, parallel=2, pacing=False) == 1

    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith("Cannot run: missing-page: ") for line in lines)
    assert "run save-pages first" in "\n".join(lines)
    assert not store.run_dir("recover").exists()

    script_plan(fake_model, scenario)
    script_plan(fake_model, scenario)
    assert save_page(store, missing)
    assert run(store, [missing, scenario], name="recover", yes=True, parallel=2, pacing=False) == 0
    assert store.scenario_done("recover", missing.key)
    assert store.scenario_done("recover", scenario.key)


def test_full_preflight_requires_an_actual_words_renderer_before_work_starts(
    saved_scenario: tuple[Store, Scenario],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    store, scenario = saved_scenario
    monkeypatch.setattr(preflight, "missing_keys", lambda _: [])
    monkeypatch.setattr(preflight, "database_problem", lambda: None)
    monkeypatch.setattr(preflight, "words_page_problem", words_page_problem)
    monkeypatch.setenv("WORDS_PAGE_CHROMIUM", str(tmp_path / "no-such-chromium"))

    assert not preflight_problems(store, [scenario], "plans", None, {})
    assert not preflight_problems(store, [scenario], "pictures", None, {})
    assert run(store, [scenario], name="no-browser", yes=True, to="full") == 1
    assert "Chromium" in capsys.readouterr().out
    assert not store.run_dir("no-browser").exists()


def test_an_export_failure_is_saved_explicitly_and_cannot_leave_a_done_marker(
    saved_scenario: tuple[Store, Scenario], fake_model: FakeModel
) -> None:
    store, scenario = saved_scenario
    script_plan(fake_model, scenario)
    target = store.export_dir("bad-export", scenario.key)
    target.parent.mkdir(parents=True)
    target.write_text("A file is blocking the output directory.")
    ledger = SpendLedger(store.run_dir("bad-export") / "spend.json", Decimal("5"), pacing=False)
    result = run_scenario(
        store,
        "bad-export",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="export-db",
    )
    assert result.status == "failed"
    assert "export" in result.reason.lower()
    assert not store.scenario_done("bad-export", scenario.key)
    saved = read_json(store.scenario_dir("bad-export", scenario.key) / "result.json")
    assert saved["reason"] == result.reason
    assert store.dump_path("bad-export", scenario.key).is_file()
    assert result.job_id is not None
    assert any(
        warning["kind"] == "regression_scenario_failed"
        for warning in warnings_for_ad(Job.objects.get(pk=result.job_id))
    )


def test_the_run_summary_includes_questions_from_an_unfinished_scenario(
    saved_scenario: tuple[Store, Scenario],
    fake_model: FakeModel,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store, scenario = saved_scenario
    question = "Which size should I choose?"
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": scenario.link, "target_seconds": None})]),
        turn(says=question),
    )
    assert run(store, [scenario], name="count-questions", yes=True, pacing=False) == 1
    result = store.read_run("count-questions")["results"][scenario.key]
    assert result["owner_questions"] == [question]
    assert "1 owner questions" in capsys.readouterr().out


# What fal answered once its balance ran out (regression-4, 2026-11-17).
EXHAUSTED = "fal refused it for money (403): User is locked. Reason: Exhausted balance"


def script_out_of_money_while_planning(fake_model: FakeModel, scenario: Scenario) -> None:
    """The page is read, then a planning call is refused for money. A producer told so
    would take another turn: the scripted one after it, which must never be taken."""
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        *read_and_offer_ideas(scenario),
        RefusedForMoney(EXHAUSTED, service="fal"),
        turn(calls=[("write_plan", eval_plan())]),
    )


def test_an_account_out_of_money_stops_the_scenario_at_once_and_saves_where_it_was(
    saved_scenario: tuple[Store, Scenario], fake_model: FakeModel
) -> None:
    store, scenario = saved_scenario
    script_out_of_money_while_planning(fake_model, scenario)
    ledger = SpendLedger(store.run_dir("broke") / "spend.json", Decimal("5"), pacing=False)

    result = run_scenario(
        store,
        "broke",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="broke-db",
    )

    assert result.status == "stopped"
    assert "Exhausted balance" in result.reason
    assert fake_model.left("produce") == 1  # Not one more paid turn after the refusal.
    assert "Exhausted balance" in ledger.stops()[scenario.key]
    assert not store.scenario_done("broke", scenario.key)
    assert store.dump_path("broke", scenario.key).is_file()


def test_an_account_out_of_money_stops_every_other_running_scenario_at_its_next_paid_call(
    saved_scenario: tuple[Store, Scenario], fake_model: FakeModel
) -> None:
    store, scenario = saved_scenario
    script_plan(fake_model, scenario)
    ledger = SpendLedger(store.run_dir("broke") / "spend.json", Decimal("5"), pacing=False)
    ledger.stop("other-product", f"RefusedForMoney: {EXHAUSTED}", at_once=True)

    result = run_scenario(
        store,
        "broke",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="broke-db",
    )

    assert result.status == "stopped"
    assert "other-product" in result.reason
    assert ledger.call_ids("broke-db") == []


@pytest.mark.parametrize("killed", [False, True])
def test_running_the_same_name_again_resumes_an_unfinished_scenario_where_it_stopped(
    killed: bool,
    saved_scenario: tuple[Store, Scenario],
    fake_model: FakeModel,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, scenario = saved_scenario
    script_out_of_money_while_planning(fake_model, scenario)

    assert run(store, [scenario], name="resume", yes=True, pacing=False) == 1

    output = capsys.readouterr().out
    assert f"STOP: {scenario.key}: RefusedForMoney: {EXHAUSTED}" in output
    first = read_json(store.scenario_dir("resume", scenario.key) / "result.json")
    if killed:
        # The process was killed before it could save where it ended: only the checkpoint
        # taken after the page was read is left.
        (store.scenario_dir("resume", scenario.key) / "result.json").unlink()
        store.dump_path("resume", scenario.key).unlink()
    # The account is topped up. The child is forked from this process, so it starts with
    # only what is scripted now: no page check, so a fresh start would fail.
    fake_model._scripts.clear()
    monkeypatch.setattr(fake, "_call_ids", itertools.count(1000))
    if killed:
        fake_model.respond(
            "produce",
            turn(calls=[("show_plan_card", CARD)]),
        )
    fake_model.respond("produce", turn(calls=[("write_plan", eval_plan())]))

    assert run(store, [scenario], name="resume", yes=True, pacing=False) == 0

    output = capsys.readouterr().out
    point = "the page checkpoint" if killed else "where its last attempt ended"
    assert f"{scenario.key}: resuming from {point}" in output
    assert store.scenario_done("resume", scenario.key)
    second = read_json(store.scenario_dir("resume", scenario.key) / "result.json")
    assert second["session_id"] == first["session_id"]
    assert second["resumed_from"] == point
    purposes = [
        call["purpose"]
        for call in read_json(store.run_dir("resume") / "spend.json")["calls"].values()
        if call["execution"] == second["execution"]
    ]
    assert "check_page" not in purposes
    assert "produce" in purposes
    assert "fact_check" not in purposes


IDEAS = [
    {
        "kind": kind,
        "shots": shots_for(seconds),
        "title": title,
        "story": f"The presenter shows {title.lower()} during their routine.",
        "built_on": f"{title} is what sets it apart.",
        "reason_seen": "The presenter shows how the product fits their routine.",
        "special_shot": "A close view shows the product as they use it.",
        "opens": f"Opens on {title}.",
        "why": "The buyer can see how it fits their routine.",
        "length_reason": "The product demonstration needs room for each step.",
        "who_is_on_screen": "A customer uses the product. No spoken lines.",
        "key_moment": "",
        "face_on_screen": "face_in_view",
        "spoken_lines": 0,
        "who_in_it": "A person",
        "sells": "what it does",
        "feeling": "The customer feels ready to try a simpler routine.",
    }
    for title, seconds, kind in (
        ("Softer hair", 30, "Before and after"),
        ("One wash", 15, "Routine"),
        ("No sulphates", 30, "Ingredients"),
    )
]
CARD = {
    "opening": "Here are three ideas.",
    "buy": "A considered buy for someone's usual routine.",
    "special": "A sulphate-free wash.",
    "buyers": "People who want a simpler hair routine.",
    "buy_reasons": "They look for softer hair.",
    "option_named": "",
    "ideas": IDEAS,
    "ideas_pick": 1,
    "pick_why": "Show the benefit they will use every day.",
    "questions": [],
}


def _run(store: Store, scenario: Scenario, **more: object) -> object:
    ledger = SpendLedger(store.run_dir("first") / "spend.json", Decimal("5"), pacing=False)
    return run_scenario(
        store,
        "first",
        scenario,
        ledger,
        database_url=url_for_database(connection.settings_dict["NAME"]),
        execution="test-database",
        **more,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(("pick", "seconds"), [(None, 30), (2, 15)], ids=["picks", "second"])
def test_a_run_answers_the_plan_card_itself_and_reaches_the_plan(
    pick: int | None,
    seconds: int,
    saved_scenario: tuple[Store, Scenario],
    fake_model: FakeModel,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store, scenario = saved_scenario
    script_plan(fake_model, scenario)

    result = _run(store, scenario, plan=pick)

    assert result.status == "done", result.reason  # type: ignore[attr-defined]
    job = Job.objects.get()
    assert job.chosen_plan is not None
    assert job.chosen_plan["idea"]["seconds"] == seconds
    # With no length from the owner, the saved plan keeps its own length.
    assert job.target_seconds == 20
    assert job.scenes.count() == 3
    said = capsys.readouterr().out
    assert "ideas card: 1. Softer hair, 2. One wash, 3. No sulphates" in said
    assert ("answered: the agent's picks" if pick is None else "answered: idea 2") in said
    first = job.session.messages.order_by("seq").first()  # type: ignore[union-attr]
    assert first is not None and first.text == scenario.first_message


def test_a_run_whose_producer_never_shows_a_plan_card_stops_with_a_notice(
    saved_scenario: tuple[Store, Scenario], fake_model: FakeModel
) -> None:
    store, scenario = saved_scenario
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": scenario.link, "target_seconds": None})]),
        turn(says="I read the page."),
    )

    result = _run(store, scenario)

    assert result.status == "stopped"  # type: ignore[attr-defined]
    assert "no Ideas card" in result.reason  # type: ignore[attr-defined]
    kinds = [warning["kind"] for warning in warnings_for_ad(Job.objects.get())]
    assert "no_plan_card" in kinds
    assert "no Ideas card" in (store.run_dir("first") / "spend.json").read_text()
