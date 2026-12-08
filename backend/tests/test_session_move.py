"""Move chats from one deployment to another (#1394): `export_sessions` writes chosen sessions
to a folder, every row and every file they name; `import_sessions` reads that folder into
another deployment's database and file store, where they open like any other chat."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from rest_framework.test import APIClient

from adforge import file_store
from chat import session_copy, session_import
from chat.models import Folder, PictureProgress, Session, SharedVideo, StepLine
from jobs.models import ProducedItem, SceneStep

from .archived_cards import checked_cards, made_card_ad  # noqa: F401 (fixtures)
from .conftest import shop_owner

pytestmark = [pytest.mark.django_db(transaction=True)]


def export(to: Path, *args: str) -> str:
    call_command("export_sessions", str(to), *args)
    return to.as_posix()


def imported(folder: Path, *args: str) -> None:
    call_command("import_sessions", str(folder), *args)


def every_row() -> dict[str, int]:
    return {model._meta.label: model._base_manager.count() for model in session_copy.MODELS}


def stored_files() -> set[str]:
    root = Path(settings.MEDIA_ROOT)
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def remove_for_good(session: Session) -> None:
    """Delete every row of `session` from the database, as if it was never made here."""
    rows = session_copy.rows_of(session)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")
        for live in (StepLine, PictureProgress, SharedVideo):
            live._base_manager.all().delete()
        for model, pks in rows.items():
            model._base_manager.filter(pk__in=pks)._raw_delete(connection.alias)


def what_the_owner_sees(api: APIClient, session_id: str) -> dict[str, Any]:
    """The chat and its scene cards as the app shows them, every row id left out, as an
    imported row gets a new one; file links kept."""
    row_ids = {"id", "clip", "scene_run", "folder"}

    def without_ids(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: without_ids(item)
                for key, item in value.items()
                if key not in row_ids and not key.endswith("_id")
            }
        if isinstance(value, list):
            return [without_ids(item) for item in value]
        return value

    chat = api.get(f"/api/sessions/{session_id}/")
    cards = api.get(f"/api/sessions/{session_id}/scenes/")
    assert chat.status_code == 200 and cards.status_code == 200
    seen: dict[str, Any] = without_ids({"chat": chat.json(), "cards": cards.json()})
    return seen


def file_links(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set().union(*(file_links(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(file_links(item) for item in value))
    if isinstance(value, str) and value.startswith("/media/"):
        return {value}
    return set()


def bytes_behind(links: set[str]) -> dict[str, bytes]:
    root = Path(settings.MEDIA_ROOT)
    return {link: (root / link.removeprefix("/media/")).read_bytes() for link in links}


def test_a_moved_chat_opens_as_it_was_with_every_file(
    made_card_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    tmp_path: Path,
) -> None:
    session = Session.objects.get()
    Session.objects.filter(pk=session.pk).update(
        folder=Folder.objects.create(name="Round 15", owner=shop_owner())
    )
    before = what_the_owner_sees(api, str(session.pk))
    links = file_links(before)
    assert any(link.endswith(".mp4") for link in links)
    files_before = bytes_behind(links)
    rows_before = {
        model._meta.label: len(pks) for model, pks in session_copy.rows_of(session).items()
    }
    folder = tmp_path / "moved"

    export(folder, "--email", "OWNER@shop.test")
    remove_for_good(session)
    Folder.objects.all().delete()
    shutil.rmtree(settings.MEDIA_ROOT)
    assert not Session.objects.exists()
    imported(folder)

    moved = Session.objects.get()
    assert moved.pk == session.pk
    assert moved.owner == shop_owner()
    assert moved.folder is not None and moved.folder.name == "Round 15"
    assert moved.folder.owner == shop_owner()
    assert not moved.producer_running
    assert what_the_owner_sees(api, str(moved.pk)) == before
    assert bytes_behind(links) == files_before
    assert {
        model._meta.label: len(pks) for model, pks in session_copy.rows_of(moved).items()
    } == rows_before
    listed = api.get("/api/sessions/").json()
    assert str(moved.pk) in json.dumps(listed)
    # Every table that belongs to a session is in the export, so a table added later and
    # left out of session_copy.MODELS fails the guard in test_session_copy.
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["tables"] == [model._meta.label for model in session_copy.MODELS]


def test_an_import_beside_rows_and_files_with_the_same_ids_and_keys_leaves_both_intact(
    made_card_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    tmp_path: Path,
) -> None:
    here = Session.objects.get()
    folder = tmp_path / "moved"
    export(folder, "--session", str(here.pk))
    # The other deployment's chat: the same row ids and file keys as the one here, other
    # bytes, under a session id of its own.
    other_id = "0d6a1e55-0000-4000-8000-000000000001"
    for path in folder.rglob("*"):
        if path.is_file() and path.suffix in (".json", ".jsonl"):
            path.write_text(path.read_text().replace(str(here.pk), other_id))
    (folder / "sessions" / str(here.pk)).rename(folder / "sessions" / other_id)
    for path in (folder / "files").rglob("*"):
        if path.is_file():
            path.write_bytes(b"theirs: " + path.read_bytes())
    seen_here = what_the_owner_sees(api, str(here.pk))
    files_here = bytes_behind(file_links(seen_here))

    imported(folder)

    assert what_the_owner_sees(api, str(here.pk)) == seen_here
    assert bytes_behind(file_links(seen_here)) == files_here
    theirs = what_the_owner_sees(api, other_id)
    their_links = file_links(theirs)
    assert their_links and not their_links & file_links(seen_here)
    assert all(data.startswith(b"theirs: ") for data in bytes_behind(their_links).values())
    mine = session_copy.rows_of(here)
    for model, pks in session_copy.rows_of(Session.objects.get(pk=other_id)).items():
        assert not pks & mine.get(model, set()), model


def test_a_dry_run_writes_nothing(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    session = Session.objects.get()
    folder = tmp_path / "moved"
    export(folder, "--email", shop_owner().email)
    remove_for_good(session)
    rows, files = every_row(), stored_files()

    imported(folder, "--dry-run")

    assert every_row() == rows
    assert stored_files() == files
    said = capsys.readouterr().out
    assert "jobs.ProducedItem" in said
    assert shop_owner().email in said
    assert "Nothing was written" in said


def test_a_failed_import_leaves_no_rows_and_no_files(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Session.objects.get()
    folder = tmp_path / "moved"
    export(folder, "--email", shop_owner().email)
    remove_for_good(session)
    rows, files = every_row(), stored_files()

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(session_import, "_relink", broken)
    with pytest.raises(RuntimeError, match="went away"):
        imported(folder)

    assert every_row() == rows
    assert stored_files() == files


def test_importing_the_same_export_twice_adds_nothing(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    session = Session.objects.get()
    folder = tmp_path / "moved"
    export(folder, "--email", shop_owner().email)
    remove_for_good(session)
    imported(folder)
    rows, files = every_row(), stored_files()

    imported(folder)

    assert every_row() == rows
    assert stored_files() == files
    assert "already here" in capsys.readouterr().out


def test_an_owner_with_no_account_here_stops_the_import_before_writing(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
) -> None:
    session = Session.objects.get()
    folder = tmp_path / "moved"
    export(folder, "--email", shop_owner().email)
    remove_for_good(session)
    User.objects.filter(pk=shop_owner().pk).update(email="someone@else.test")
    rows, files = every_row(), stored_files()

    with pytest.raises(CommandError, match="owner@shop.test"):
        imported(folder)

    assert every_row() == rows
    assert stored_files() == files

    imported(folder, "--owner", "someone@else.test")

    assert Session.objects.get().owner == User.objects.get(email="someone@else.test")


@pytest.mark.parametrize("running", ["producer", "scene"])
def test_a_session_still_working_is_refused_at_export_with_its_reason(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
    running: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    busy = Session.objects.get()
    idle = session_copy.copy(busy)
    if running == "producer":
        Session.objects.filter(pk=busy.pk).update(producer_running=True)
    else:
        step = SceneStep.objects.filter(scene__job__session=busy).latest("pk")
        SceneStep.objects.filter(pk=step.pk).update(status=SceneStep.Status.RUNNING)
    folder = tmp_path / "moved"

    export(folder, "--session", str(busy.pk), "--session", str(idle.pk))

    manifest = json.loads((folder / "manifest.json").read_text())
    assert [one["id"] for one in manifest["sessions"]] == [str(idle.pk)]
    assert [one["id"] for one in manifest["refused"]] == [str(busy.pk)]
    assert "still" in manifest["refused"][0]["reason"]
    assert "still" in capsys.readouterr().out
    assert not (folder / "sessions" / str(busy.pk)).exists()


def test_an_export_from_tables_of_another_shape_is_refused(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
) -> None:
    session = Session.objects.get()
    folder = tmp_path / "moved"
    export(folder, "--email", shop_owner().email)
    remove_for_good(session)
    manifest = json.loads((folder / "manifest.json").read_text())
    manifest["migrations"]["jobs"].append("9999_a_column_from_elsewhere")
    manifest["migrations"]["chat"].remove(manifest["migrations"]["chat"][-1])
    (folder / "manifest.json").write_text(json.dumps(manifest))
    rows = every_row()

    with pytest.raises(CommandError) as refused:
        imported(folder)

    assert "9999_a_column_from_elsewhere" in str(refused.value)
    assert "chat" in str(refused.value)
    assert every_row() == rows


def test_the_export_runs_piped_into_the_shell_on_code_without_the_command(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The prototype deployment is exported by piping the module into `manage.py shell`."""
    session = Session.objects.get()
    folder = tmp_path / "moved"
    monkeypatch.setenv("ADFORGE_EXPORT_TO", str(folder))
    monkeypatch.setenv("ADFORGE_EXPORT_EMAIL", shop_owner().email)
    source = (Path(settings.BASE_DIR) / "chat" / "session_export.py").read_text()

    call_command("shell", command=source)

    manifest = json.loads((folder / "manifest.json").read_text())
    assert [one["id"] for one in manifest["sessions"]] == [str(session.pk)]
    assert manifest["files"]
    for key in manifest["files"]:
        assert (folder / "files" / key).read_bytes() == file_store.read(key)
