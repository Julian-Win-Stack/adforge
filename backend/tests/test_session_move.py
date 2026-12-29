"""Move chats from one deployment to another (#1394): `export_sessions` writes chosen sessions
to a folder, every row and every file they name; `import_sessions` reads that folder into
another deployment's database and file store, where they open like any other chat."""

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ReadProgress
from chat import messages, session_copy, session_import
from chat.models import Folder, Message, PictureProgress, Session, SharedVideo, StepLine
from jobs.models import Job, ProducedItem, Product, SceneStep
from jobs.notices import warnings_for_ad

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
        for live in (StepLine, PictureProgress, SharedVideo, ReadProgress):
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


MOVED = re.compile(r"moved/[0-9a-f-]{36}/")


def as_before_the_move(value: Any) -> Any:
    """`value` with each file link as it was before the import saved it under moved/<id>/."""
    if isinstance(value, dict):
        return {key: as_before_the_move(item) for key, item in value.items()}
    if isinstance(value, list):
        return [as_before_the_move(item) for item in value]
    if isinstance(value, str):
        return MOVED.sub("", value)
    return value


def as_another_deployments(folder: Path, session_id: str, other_id: str) -> None:
    """Make the export in `folder` another deployment's chat: the same row ids and file keys
    as `session_id`'s here, other bytes, under a session id of its own."""
    for path in folder.rglob("*"):
        if path.is_file() and path.suffix in (".json", ".jsonl"):
            path.write_text(path.read_text().replace(session_id, other_id))
    (folder / "sessions" / session_id).rename(folder / "sessions" / other_id)
    for path in (folder / "files").rglob("*"):
        if path.is_file():
            path.write_bytes(b"theirs: " + path.read_bytes())


OTHER_ID = "0d6a1e55-0000-4000-8000-000000000001"


def test_a_moved_chat_opens_as_it_was_with_every_file(
    made_card_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    tmp_path: Path,
) -> None:
    session = Session.objects.get()
    Session.objects.filter(pk=session.pk).update(
        folder=Folder.objects.create(name="Round 15", owner=shop_owner())
    )
    # Page work queued in the chat it came from is never started again here.
    Product.objects.filter(session=session).update(page_branding_queued_at=timezone.now())
    before = what_the_owner_sees(api, str(session.pk))
    links = file_links(before)
    assert any(link.endswith(".mp4") for link in links)
    files_before = bytes_behind(links)
    # The ad the Producer joined got its preview copy, though nothing shows it to anyone.
    marked = file_store.read(ProducedItem.objects.get(pk=made_card_ad.pk).preview_file)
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
    after = what_the_owner_sees(api, str(moved.pk))
    assert as_before_the_move(after) == before
    assert {
        as_before_the_move(link): data for link, data in bytes_behind(file_links(after)).items()
    } == files_before
    moved_ad = ProducedItem.objects.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert file_store.read(moved_ad.preview_file) == marked
    assert Product.objects.get(session=moved).page_branding_queued_at is None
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
    as_another_deployments(folder, str(here.pk), OTHER_ID)
    seen_here = what_the_owner_sees(api, str(here.pk))
    files_here = bytes_behind(file_links(seen_here))

    imported(folder)

    assert what_the_owner_sees(api, str(here.pk)) == seen_here
    assert bytes_behind(file_links(seen_here)) == files_here
    theirs = what_the_owner_sees(api, OTHER_ID)
    their_links = file_links(theirs)
    assert their_links and not their_links & file_links(seen_here)
    assert all(data.startswith(b"theirs: ") for data in bytes_behind(their_links).values())
    mine = session_copy.rows_of(here)
    for model, pks in session_copy.rows_of(Session.objects.get(pk=OTHER_ID)).items():
        assert not pks & mine.get(model, set()), model


def test_who_sent_a_message_moves_by_email_never_by_id(tmp_path: Path) -> None:
    owner = User.objects.create_user("shop@move.test", "shop@move.test")
    helper = User.objects.create_user("helper@move.test", "helper@move.test")
    gone = User.objects.create_user("gone@move.test", "gone@move.test")
    session = Session.objects.create(owner=owner, name="Mug")
    for sender in (owner, helper, gone):
        messages.add(session, role=Message.Role.USER, text=sender.email, sent_by=sender)
    folder = tmp_path / "export"
    export(folder, "--session", str(session.pk))
    remove_for_good(session)
    # Here the same ids are other accounts.
    for one in (helper, gone):
        User.objects.filter(pk=one.pk).update(email=f"other{one.pk}@move.test")
    here = User.objects.create_user("helper@here.test", "Helper@move.test")

    imported(folder)

    sent = Message.objects.filter(session__name="Mug").order_by("seq")
    assert [one.sent_by for one in sent] == [owner, here, None]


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


def test_a_file_the_export_lacks_never_names_a_file_of_another_chat_here(
    made_card_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    here = Session.objects.get()
    folder = tmp_path / "moved"
    export(folder, "--session", str(here.pk))
    as_another_deployments(folder, str(here.pk), OTHER_ID)
    ad = ProducedItem.objects.get(kind=ProducedItem.Kind.FINISHED_AD)
    (folder / "files" / ad.file).unlink()

    imported(folder, "--dry-run")
    assert f"no file in the export, named as a missing file here: {ad.file}" in (
        capsys.readouterr().out
    )
    imported(folder)

    theirs = ProducedItem.objects.get(kind=ProducedItem.Kind.FINISHED_AD, job__session_id=OTHER_ID)
    assert theirs.file == f"moved/{OTHER_ID}/missing/{ad.file}"
    assert not file_store.exists(theirs.file)
    assert file_store.exists(ad.file)


def test_a_file_key_leaving_the_export_is_refused_before_writing(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
) -> None:
    session = Session.objects.get()
    folder = tmp_path / "moved"
    export(folder, "--email", shop_owner().email)
    remove_for_good(session)
    manifest = json.loads((folder / "manifest.json").read_text())
    manifest["sessions"][0]["files"].append("../../outside.txt")
    (folder / "manifest.json").write_text(json.dumps(manifest))
    rows, files = every_row(), stored_files()

    with pytest.raises(CommandError, match="leaves the export"):
        imported(folder)

    assert every_row() == rows
    assert stored_files() == files


def test_an_owner_named_with_no_account_here_is_refused(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
) -> None:
    session = Session.objects.get()
    folder = tmp_path / "moved"
    export(folder, "--email", shop_owner().email)
    remove_for_good(session)

    with pytest.raises(CommandError, match="nobody@here.test"):
        imported(folder, "--owner", "nobody@here.test")

    assert not Session.objects.exists()


def test_a_row_id_naming_no_row_of_the_moved_chat_is_cleared_with_a_notice(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Here such an id could name another chat's row."""
    session = Session.objects.get()
    Job.objects.filter(session=session).update(
        ad_warnings=[{"kind": "an_old_warning", "scene_id": 987654}]
    )
    folder = tmp_path / "moved"
    export(folder, "--email", shop_owner().email)
    remove_for_good(session)

    imported(folder)

    job = Job.objects.get()
    assert job.ad_warnings[0]["scene_id"] is None
    cleared = [w for w in warnings_for_ad(job) if w["kind"] == "import_cleared_old_ids"]
    assert cleared and "987654" in cleared[0]["text"]
