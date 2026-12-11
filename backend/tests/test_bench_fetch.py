"""Download a chat from a test machine over the app's own address (#1598): the staff-only
`bench-set` call streams what `bench_save` writes, and `bench_fetch` unpacks it as a set that
`bench_load` loads."""

import io
import json
import tarfile
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.http import FileResponse
from rest_framework.test import APIClient

from chat.models import Session
from jobs.models import ProducedItem

from .archived_cards import checked_cards, made_card_ad  # noqa: F401 (fixtures)
from .conftest import shop_owner, signed_in_client
from .test_bench_sets import allowed, files_named, fresh_database_and_store, rows  # noqa: F401

pytestmark = [pytest.mark.django_db(transaction=True)]

KEY = "test-machine-key"


@pytest.fixture
def machine_key(settings: Any, monkeypatch: pytest.MonkeyPatch) -> str:
    settings.ADFORGE_MACHINE_KEY = KEY
    monkeypatch.setenv("ADFORGE_MACHINE_KEY", KEY)
    return KEY


def as_machine() -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {KEY}")
    return client


def downloaded(client: APIClient, session_id: str, query: str = "") -> tarfile.TarFile:
    answer = client.get(f"/api/sessions/{session_id}/bench-set/{query}")
    assert answer.status_code == 200, answer.content
    assert isinstance(answer, FileResponse)
    return tarfile.open(fileobj=io.BytesIO(b"".join(answer.streaming_content)))


def manifest_of(archive: tarfile.TarFile) -> dict[str, Any]:
    member = archive.extractfile("manifest.json")
    assert member is not None
    found: dict[str, Any] = json.load(member)
    return found


def run(command: str, *args: str) -> str:
    out = io.StringIO()
    call_command(command, *args, stdout=out)
    return out.getvalue()


def test_a_chat_fetched_from_the_machine_loads_as_the_same_chat(
    allowed: None,  # noqa: F811
    machine_key: str,
    made_card_ad: ProducedItem,  # noqa: F811
    live_server: Any,
    settings: Any,
    tmp_path: Path,
) -> None:
    original = Session.objects.get()
    before = rows(original)
    files = files_named(before)
    assert any(key.endswith(".mp4") for key in files)
    folder = tmp_path / "fetched"

    said = run("bench_fetch", live_server.url, str(original.pk), str(folder))

    assert "bytes" in said and " s" in said
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["sessions"][0]["id"] == str(original.pk)
    assert manifest["clips"] is True
    assert manifest["working"] == []

    fresh_database_and_store(settings, tmp_path)
    run("bench_load", str(folder))

    loaded = Session.objects.get()
    assert rows(loaded) == before
    assert files_named(rows(loaded)) == files


def test_staff_get_the_set_and_the_temporary_file_is_gone(
    machine_key: str,
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Session.objects.get()
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", None)
    staff = User.objects.create(username="staff@adforge.test", is_staff=True)

    archive = downloaded(signed_in_client(staff), str(session.pk))

    names = archive.getnames()
    assert "manifest.json" in names
    assert any(name.startswith("rows/") for name in names)
    assert any(name.startswith("files/") and name.endswith(".mp4") for name in names)
    assert manifest_of(archive)["sessions"][0]["id"] == str(session.pk)
    assert not list((tmp_path / "tmp").iterdir())


def test_shop_owners_and_strangers_are_refused(
    machine_key: str,
    session_id: str,
) -> None:
    owner = shop_owner()
    assert Session.objects.get(pk=session_id).owner == owner

    assert signed_in_client(owner).get(f"/api/sessions/{session_id}/bench-set/").status_code == 403
    assert APIClient().get(f"/api/sessions/{session_id}/bench-set/").status_code == 401
    wrong = APIClient()
    wrong.credentials(HTTP_AUTHORIZATION="Bearer not-the-key")
    assert wrong.get(f"/api/sessions/{session_id}/bench-set/").status_code == 401


def test_without_clips_the_videos_stay_out(
    machine_key: str,
    made_card_ad: ProducedItem,  # noqa: F811
) -> None:
    session = Session.objects.get()

    archive = downloaded(as_machine(), str(session.pk), "?clips=0")

    manifest = manifest_of(archive)
    assert manifest["clips"] is False
    assert manifest["left_out_files"]
    assert not any(name.endswith(".mp4") for name in archive.getnames())


def test_a_working_chat_is_refused_unless_asked_for_while_working(
    machine_key: str,
    session_id: str,
) -> None:
    Session.objects.filter(pk=session_id).update(producer_running=True)

    refused = as_machine().get(f"/api/sessions/{session_id}/bench-set/")

    assert refused.status_code == 409
    assert "still working" in refused.json()["detail"]

    archive = downloaded(as_machine(), session_id, "?while_working=1")

    assert manifest_of(archive)["working"] == [session_id]
    assert Session.objects.get(pk=session_id).producer_running


def test_a_missing_chat_is_not_found(machine_key: str) -> None:
    answer = as_machine().get("/api/sessions/00000000-0000-0000-0000-000000000000/bench-set/")
    assert answer.status_code == 404


def test_a_machine_serving_shop_owners_hands_out_no_chat(
    machine_key: str, session_id: str, settings: Any
) -> None:
    settings.AD_LIMIT_FROM = "2026-12-10"

    answer = as_machine().get(f"/api/sessions/{session_id}/bench-set/")

    assert answer.status_code == 404


def test_fetch_from_an_address_that_answers_nothing_says_so_plainly(
    allowed: None,  # noqa: F811
    machine_key: str,
    tmp_path: Path,
) -> None:
    with pytest.raises(CommandError, match="Can't reach http://127.0.0.1:9"):
        run("bench_fetch", "http://127.0.0.1:9", "some-chat", str(tmp_path / "f"))


def test_fetch_with_a_wrong_or_missing_key_says_so_plainly(
    allowed: None,  # noqa: F811
    machine_key: str,
    session_id: str,
    live_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    folder = tmp_path / "fetched"
    monkeypatch.setenv("ADFORGE_MACHINE_KEY", "not-the-key")
    with pytest.raises(CommandError, match="key for .* is missing or wrong"):
        run("bench_fetch", live_server.url, session_id, str(folder))

    monkeypatch.delenv("ADFORGE_MACHINE_KEY")
    with pytest.raises(CommandError, match="key for .* is missing or wrong"):
        run("bench_fetch", live_server.url, session_id, str(folder))
    assert not folder.exists() or not any(folder.iterdir())


def test_fetch_refuses_outside_a_bench(
    session_id: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("BENCH_ALLOWED", raising=False)
    with pytest.raises(CommandError, match="BENCH_ALLOWED=1"):
        run("bench_fetch", "https://test.example", session_id, str(tmp_path / "f"))
