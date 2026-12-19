"""Paid runs check every key, source and service before starting, and spot setup refusals."""

from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone
from pytest_django import Settings

from adforge import paid_runs
from evals.judge.command import main as judge_main
from evals.regression.note_cases import NoteCase
from evals.regression.notes import run_notes
from evals.regression.store import Store
from gateway import catalog
from gateway.fake import FakeModel
from gateway.gateway import AZURE_PICTURES, use_model


def test_each_stage_names_every_unset_key_it_needs_and_a_fake_needs_none(
    settings: Settings,
) -> None:
    assert paid_runs.missing_keys("plans") == ["ELEVENLABS_API_KEY is not set"]
    assert paid_runs.missing_keys("pictures") == [
        "ELEVENLABS_API_KEY is not set",
        "OPENAI_API_KEY (pictures are drawn on OpenAI's own API) is not set",
    ]
    assert paid_runs.missing_keys("full") == [
        "ELEVENLABS_API_KEY is not set",
        "OPENAI_API_KEY (pictures are drawn on OpenAI's own API) is not set",
        "CREATIFY_API_ID is not set",
        "CREATIFY_API_KEY is not set",
        "FAL_KEY is not set",
    ]
    settings.AZURE_PICTURES_KEY, settings.AZURE_PICTURES_BASE_URL = "", ""
    settings.OPENAI_TEXT_ON_AZURE = False
    assert paid_runs.missing_keys("judge") == [
        "ADFORGE_AZURE_OPENAI_KEY and ADFORGE_AZURE_OPENAI_BASE_URL are not set (the judge "
        "runs on Azure)"
    ]
    with use_model(FakeModel()):
        assert paid_runs.missing_keys("full") == []


@pytest.mark.parametrize(
    ("error", "setup"),
    [
        ("NotSetUp: ELEVENLABS_API_KEY is not set", True),
        ("RefusedForMoney: You exceeded your current quota", True),
        ("AuthenticationError: Error code: 401 - invalid key", True),
        ("HTTPStatusError: Client error '403 Forbidden' for url 'https://rest.fal.ai/'", True),
        ("HTTPStatusError: Client error '402 Payment Required' for url 'https://x/'", True),
        ("OutsideServiceDown: The model provider was still down after 5 tries", False),
        ("BlockedBySafetyFilter: refused", False),
        ("HTTPStatusError: Client error '404 Not Found' for url 'https://x/'", False),
        (None, False),
    ],
)
def test_a_setup_refusal_is_a_missing_or_wrong_key_or_no_money(
    error: str | None, setup: bool
) -> None:
    assert paid_runs.refused_for_setup(error) is setup


def test_openai_refusing_a_picture_for_money_stops_nothing_when_azure_draws_it(
    tmp_path: Path, settings: Settings
) -> None:
    from decimal import Decimal

    from evals.regression.budget import PaidCalls, RunStopped, SpendLedger
    from gateway.models import ModelCall

    picture_model = next(iter(catalog.PRICE_PER_MILLION_PICTURE_TOKENS))
    refused = "RefusedForMoney: billing hard limit reached"
    ledger = SpendLedger(tmp_path / "spend.json", Decimal("10"))
    calls = PaidCalls(ledger, "case", "run")

    def failed(pk: int, provider: str) -> ModelCall:
        return ModelCall(pk=pk, error=refused, model=picture_model, provider=provider)

    settings.AZURE_PICTURES_KEY = "set"
    calls.recorded(failed(1, "openai"))
    assert ledger.stops() == {}
    # Azure refusing too: every case would fail alike, so the run stops at once.
    with pytest.raises(RunStopped):
        calls.recorded(failed(2, AZURE_PICTURES))
    assert ledger.stops() == {"case": refused}
    settings.AZURE_PICTURES_KEY = ""
    assert paid_runs.refused_for_setup(refused, model=picture_model, provider="openai")
    assert paid_runs.refused_for_setup(refused, model="any-text-model", provider="openai")


def test_a_note_run_without_keys_refuses_to_start(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = Store(tmp_path)
    case = NoteCase(
        id="ridge-s3",
        scenario="ridge-wallet",
        source_run="baseline-2",
        note="n",
        grade="g",
        graded_from="t",
        scenes=(3,),
    )

    assert run_notes(store, [case], name="keys", yes=True, pacing=False) == 1

    lines = capsys.readouterr().out.splitlines()
    assert "Cannot run: CREATIFY_API_KEY is not set" in lines
    assert any(line.startswith("Cannot run: ridge-s3: source run baseline-2") for line in lines)
    assert not store.run_dir("keys").exists()


def test_the_judge_refuses_to_start_without_its_azure_account(
    tmp_path: Path, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    settings.OPENAI_TEXT_ON_AZURE = False
    assert judge_main(["some-run"], store=Store(tmp_path)) == 1
    assert capsys.readouterr().out.startswith("Cannot run: ADFORGE_AZURE_OPENAI_KEY")


@pytest.mark.django_db
def test_an_ad_run_refuses_while_another_ad_is_being_made(settings: Settings) -> None:
    from chat.models import Session

    for name in ("OPENAI_PICTURES_KEY", "CREATIFY_API_ID"):
        setattr(settings, name, "set")
    for name in ("CREATIFY_API_KEY", "FAL_KEY", "ELEVENLABS_API_KEY"):
        setattr(settings, name, "set")
    assert paid_runs.ad_run_problems(idle=True) == []
    Session.objects.create(producer_running=True, producer_seen_at=timezone.now())
    Session.objects.create(
        producer_running=True, producer_seen_at=timezone.now() - timedelta(hours=1)
    )
    assert paid_runs.ad_run_problems(idle=True) == [
        "1 producers and 0 steps are already making ads"
    ]
    assert paid_runs.ad_run_problems(idle=False) == []


_FRESH_PREFLIGHT = """
import sys
from pathlib import Path

from django.apps import apps
from django.conf import settings

from evals.regression import notes, runner
from evals.regression.note_cases import NoteCase
from evals.regression.scenarios import load_scenarios
from evals.regression.store import Store

store = Store(Path(sys.argv[1]))
case = NoteCase(
    id="ridge-s3", scenario="ridge-wallet", source_run="baseline-2",
    scenes=(3,), note="n", grade="g", graded_from="t",
)
for stage in ("plans", "pictures", "full"):
    for line in runner.preflight_problems(store, [load_scenarios()[0]], stage, None, {}):
        print(stage.upper(), line)
for line in notes.preflight_problems(store, [case]):
    print("NOTES", line)
print("PARENT", apps.ready, settings.configured)
"""


def test_run_and_notes_preflight_work_in_a_fresh_process_and_leave_django_unloaded(
    tmp_path: Path,
) -> None:
    """The command's parent process never sets up Django: its forked cases do, with their
    own database, media folder and quality checks, which a parent that had loaded settings
    would freeze to its own values."""
    import os
    import subprocess
    import sys

    keys = {"ELEVENLABS_API_KEY", "FAL_KEY", "CREATIFY_API_KEY", "DJANGO_SETTINGS_MODULE"}
    environment = {k: v for k, v in os.environ.items() if k not in keys}
    finished = subprocess.run(
        [sys.executable, "-c", _FRESH_PREFLIGHT, str(tmp_path)],
        capture_output=True,
        text=True,
        env=environment,
        cwd=Path(__file__).resolve().parents[1],
        timeout=120,
    )
    assert finished.returncode == 0, finished.stderr
    lines = finished.stdout.splitlines()
    for command in ("PLANS", "PICTURES", "FULL", "NOTES"):
        assert f"{command} ELEVENLABS_API_KEY is not set" in lines
    for command in ("FULL", "NOTES"):
        assert f"{command} FAL_KEY is not set" in lines
        assert f"{command} CREATIFY_API_KEY is not set" in lines
    for command in ("PLANS", "PICTURES"):
        assert f"{command} FAL_KEY is not set" not in lines
        assert f"{command} CREATIFY_API_KEY is not set" not in lines
    assert any(line.startswith("FULL ridge-wallet: ") for line in lines)
    assert any(line.startswith("NOTES ridge-s3: source run baseline-2") for line in lines)
    assert lines[-1] == "PARENT False False"


def test_a_key_check_that_cannot_run_refuses_the_run_with_its_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.apps import apps

    from evals.regression import preflight

    monkeypatch.setattr(apps, "ready", False)
    monkeypatch.setenv("DJANGO_SETTINGS_MODULE", "no_such_settings")
    [problem] = preflight.missing_keys("full")
    assert problem.startswith("the key check couldn't run: ")
    assert "no_such_settings" in problem
