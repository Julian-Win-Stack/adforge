"""Sets of saved chats for the test bench (#1591): `bench_save` writes chosen chats to a folder,
`bench_load` brings them into a fresh database and file store, even after a migration landed."""

import io
import json
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test.utils import override_settings

from adforge import file_store
from chat import session_copy, session_export
from chat.models import Session
from jobs.models import PlanCard, ProducedItem

from .archived_cards import checked_cards, made_card_ad  # noqa: F401 (fixtures)

pytestmark = [pytest.mark.django_db(transaction=True)]

# A migration package that stands in for one landing on main after the set was saved.
LATER = "tests.bench_later_migration"
MOVED_ON = " (moved on)"


@pytest.fixture
def allowed(monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    monkeypatch.setenv("BENCH_ALLOWED", "1")
    settings.AD_LIMIT_FROM = ""


def run(command: str, *args: str) -> str:
    out = io.StringIO()
    call_command(command, *args, stdout=out)
    return out.getvalue()


def rows(session: Session) -> dict[str, list[dict[str, Any]]]:
    """Every row of the session, every field, by table, and its owner's account."""
    found = {
        model._meta.label: list(model._base_manager.filter(pk__in=pks).order_by("pk").values())
        for model, pks in session_copy.rows_of(session).items()
    }
    owner = session.owner
    found["owner"] = [{"id": owner.pk, "email": owner.email}] if owner else []
    return found


def files_named(found: dict[str, list[dict[str, Any]]]) -> dict[str, bytes]:
    """Every stored file the rows name, with its bytes."""
    named: set[str] = set()
    for table in found.values():
        for row in table:
            session_export._find_keys(row, {}, named, set())
    return {key: file_store.read(key) for key in sorted(named)}


def fresh_database_and_store(settings: Any, tmp_path: Path) -> None:
    """Another machine's bench: every table emptied (as a new database is) and an empty file
    store."""
    with connection.cursor() as cursor:
        tables = [
            name
            for name in connection.introspection.table_names(cursor)
            if name not in {"django_migrations", "django_content_type", "auth_permission"}
        ]
        cursor.execute(
            "TRUNCATE " + ", ".join(connection.ops.quote_name(t) for t in tables) + " CASCADE"
        )
    settings.MEDIA_ROOT = tmp_path / "other-machine-media"
    assert not Session.objects.exists()


def test_a_saved_set_loads_into_a_fresh_database_as_the_same_chats(
    allowed: None,
    made_card_ad: ProducedItem,  # noqa: F811
    settings: Any,
    tmp_path: Path,
) -> None:
    original = Session.objects.get()
    before = rows(original)
    files = files_named(before)
    assert any(key.endswith(".mp4") for key in files)
    folder = tmp_path / "set"

    said = run("bench_save", str(folder), "--session", str(original.pk))

    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["sessions"] == [
        {"id": str(original.pk), "name": original.name, "waits_at_ideas_card": False}
    ]
    assert manifest["clips"] is True
    assert manifest["migrations"]["chat"]
    assert str(original.pk) in said

    fresh_database_and_store(settings, tmp_path)
    said = run("bench_load", str(folder))

    loaded = Session.objects.get()
    assert f"{original.pk}  {original.name}" in said
    assert rows(loaded) == before
    assert files_named(rows(loaded)) == files

    # The loaded chat is copied as any chat is, and the copy's files can be read.
    copied = session_copy.copy(loaded)
    copied_files = files_named(rows(copied))
    assert copied_files == files


def test_a_set_saved_before_a_migration_landed_still_loads(
    allowed: None, session_id: str, settings: Any, tmp_path: Path
) -> None:
    PlanCard.objects.create(session_id=session_id, card={"opening": "Three ideas."})
    folder = tmp_path / "set"
    run("bench_save", str(folder), "--session", session_id)
    manifest = json.loads((folder / "manifest.json").read_text())
    assert "bench" not in manifest["migrations"]
    assert manifest["sessions"][0]["waits_at_ideas_card"] is True
    fresh_database_and_store(settings, tmp_path)
    try:
        with override_settings(MIGRATION_MODULES={"bench": LATER}):
            # The receiving machine already runs the newer code, as setup.sh leaves it.
            call_command("migrate", verbosity=0)

            said = run("bench_load", str(folder))

        loaded = Session.objects.get(pk=session_id)
        assert loaded.name.endswith(MOVED_ON)
        assert session_id in said
        assert MigrationRecorder.Migration.objects.filter(app="bench").exists()
    finally:
        MigrationRecorder.Migration.objects.filter(app="bench").delete()


def test_a_set_without_clips_leaves_videos_out_and_still_loads(
    allowed: None,
    made_card_ad: ProducedItem,  # noqa: F811
    settings: Any,
    tmp_path: Path,
) -> None:
    original = Session.objects.get()
    videos = [key for key in files_named(rows(original)) if key.endswith(".mp4")]
    assert videos
    folder = tmp_path / "set"

    said = run("bench_save", str(folder), "--session", str(original.pk), "--no-clips")

    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["clips"] is False
    assert sorted(manifest["left_out_files"]) == sorted(videos)
    assert not list((folder / "files").rglob("*.mp4"))
    assert "without clips" in said

    fresh_database_and_store(settings, tmp_path)
    run("bench_load", str(folder))

    loaded = Session.objects.get()
    assert loaded.pk == original.pk
    assert not any(file_store.exists(key) for key in videos)


def test_the_commands_refuse_outside_a_bench(
    session_id: str, monkeypatch: pytest.MonkeyPatch, settings: Any, tmp_path: Path
) -> None:
    folder = tmp_path / "set"
    monkeypatch.delenv("BENCH_ALLOWED", raising=False)
    settings.AD_LIMIT_FROM = ""
    for command, args in (
        ("bench_save", [str(folder), "--session", session_id]),
        ("bench_load", [str(folder)]),
    ):
        with pytest.raises(CommandError, match="BENCH_ALLOWED=1"):
            run(command, *args)

    monkeypatch.setenv("BENCH_ALLOWED", "1")
    settings.AD_LIMIT_FROM = "2026-12-10"
    for command, args in (
        ("bench_save", [str(folder), "--session", session_id]),
        ("bench_load", [str(folder)]),
    ):
        with pytest.raises(CommandError, match="AD_LIMIT_FROM"):
            run(command, *args)
    assert not folder.exists()

    settings.AD_LIMIT_FROM = ""
    Session.objects.filter(pk=session_id).update(producer_running=True)
    with pytest.raises(CommandError, match="still working"):
        run("bench_save", str(folder), "--session", session_id)

    Session.objects.filter(pk=session_id).update(producer_running=False)
    run("bench_save", str(folder), "--session", session_id)
    with pytest.raises(CommandError, match="already holds 1 chat"):
        run("bench_load", str(folder))
    assert Session.objects.count() == 1

    fresh_database_and_store(settings, tmp_path)
    User.objects.create_user("someone", "someone@shop.test")
    with pytest.raises(CommandError, match="already holds 1 account"):
        run("bench_load", str(folder))
    User.objects.all().delete()

    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest_path.write_text(
        json.dumps({**manifest, "migrations": {**manifest["migrations"], "chat": ["9999_gone"]}})
    )
    with pytest.raises(CommandError, match="migrations this code doesn.t have.*chat.9999_gone"):
        run("bench_load", str(folder))
    manifest_path.write_text(json.dumps(manifest))

    (folder / "files" / "uploads").mkdir(parents=True)
    (folder / "files" / "uploads" / "photo.png").write_bytes(b"the set's photo")
    file_store.save("uploads/photo.png", b"another photo")
    with pytest.raises(CommandError, match="already holds uploads/photo.png with other bytes"):
        run("bench_load", str(folder))
    assert not Session.objects.exists()
