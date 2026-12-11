"""The test bench's re-send (spec #1590, ticket #1592): a faked ad is made through the chat,
then the saved request for one of its starting pictures is sent again, as it was or edited,
and each new picture is checked as the saved one was. Also the bench's listing, its sheet,
and its refusal to run where it isn't allowed."""

import io
import json
import subprocess
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import PIL.Image
import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.models import Max, Sum
from pytest_django import Settings as SettingsWrapper

from adforge import file_store
from bench import resend as bench_resend
from bench import run_folder, sheet
from chat import session_copy
from chat.models import Session
from gateway import catalog, gateway
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs.models import ProducedItem

from .archived_cards import PICTURE_PASSES, checked_cards, made_card_ad  # noqa: F401 (fixtures)
from .conftest import HeldSteps
from .test_producer_broll import calling

pytestmark = [pytest.mark.django_db(transaction=True)]

FAILS_PRODUCT = {
    **PICTURE_PASSES,
    "product_same": {"passes": False, "says": "The handle is on the wrong side."},
}


@pytest.fixture(autouse=True)
def bench_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BENCH_ALLOWED", "1")


def snapshot(session: Session) -> dict[str, list[dict[str, Any]]]:
    return {
        model._meta.label: list(model._base_manager.filter(pk__in=pks).order_by("pk").values())
        for model, pks in session_copy.rows_of(session).items()
    }


def scene_2_picture() -> ProducedItem:
    return ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=2)


def saved_request(picture: ProducedItem) -> dict[str, Any]:
    call = ModelCall.objects.get(output__file=picture.file)
    handoff: dict[str, Any] = call.handoff
    return handoff


def run_command(name: str, *args: str) -> str:
    """What the command prints."""
    printed = io.StringIO()
    call_command(name, *args, stdout=printed)
    return printed.getvalue()


def resend(out: Path, *args: str) -> str:
    return run_command("bench_resend", *args, "--out", str(out))


def run_of(folder: Path) -> dict[str, Any]:
    kept: dict[str, Any] = json.loads((folder / "run.json").read_text())
    return kept


def test_a_resend_with_no_edit_sends_the_saved_request_and_checks_each_new_picture(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    tmp_path: Path,
) -> None:
    picture = scene_2_picture()
    session = picture.job.session
    assert session is not None
    before = snapshot(session)
    saved = saved_request(picture)
    assert saved["pictures"], "the scene's picture was drawn from the shop's photos"
    last_call = ModelCall.objects.aggregate(last=Max("pk"))["last"]
    edits_before = len(fake_model.edits_sent)
    saved_sizes = {
        size for purpose, size in fake_model.edits_asked if purpose == "draw_scene_picture"
    }
    fake_model.answer_unscripted("check_scene_picture", lambda _: FAILS_PRODUCT)

    printed = resend(tmp_path, str(picture.pk), "--label", "old", "--times", "3")

    sent = fake_model.edits_sent[edits_before:]
    photos = [file_store.read(key) for key in saved["pictures"]]
    assert sent == [(saved["prompt"], photos)] * 3
    # Drawn at the size the app drew the saved picture at.
    assert saved_sizes == {gateway.EDIT_SIZE}
    assert [size for _, size in fake_model.edits_asked[edits_before:]] == [gateway.EDIT_SIZE] * 3
    folder = tmp_path / "old"
    run = run_of(folder)
    assert {
        key: run[key] for key in ("label", "command", "session", "ad", "scene", "what", "times")
    } == {
        "label": "old",
        "command": "resend",
        "session": str(session.pk),
        "ad": 1,
        "scene": 2,
        "what": "picture",
        "times": 3,
    }
    assert set(run["commit"]) == {"sha", "dirty"}
    assert run["seconds"] >= 0
    assert [item["file"] for item in run["items"]] == [f"pictures/0{n}.png" for n in (1, 2, 3)]
    for item in run["items"]:
        assert (folder / item["file"]).is_file()
        assert item["kind"] == "picture"
        assert item["same_as_saved"] is True
        assert item["differences"] == []
        assert item["error"] is None
        assert item["check"] == {
            "product_same": "fail",
            "reason": "The handle is on the wrong side.",
        }
    # Each check was shown its new picture where the saved check was shown the saved one.
    new_calls = ModelCall.objects.filter(pk__gt=last_call)
    made = set(
        new_calls.filter(purpose="draw_scene_picture").values_list("output__file", flat=True)
    )
    checks = [request for request in fake_model.asked if request.purpose == "check_scene_picture"]
    assert {request.images[0].key for request in checks[-3:]} == made
    assert len(made) == 3
    # The run's calls are kept apart from the saved chat, and are what the run cost.
    assert not new_calls.filter(session__isnull=False).exists()
    assert not new_calls.filter(tool_call__isnull=False).exists()
    assert not new_calls.filter(job__isnull=False).exists()
    assert Decimal(str(run["cost_usd"])) == new_calls.aggregate(cost=Sum("cost_usd"))["cost"]
    assert snapshot(session) == before
    assert "old, 3 tries, product same: 0 of 3" in printed


def test_a_resend_with_edits_sends_the_edited_request(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    tmp_path: Path,
) -> None:
    picture = scene_2_picture()
    saved = saved_request(picture)
    first_line = saved["prompt"].splitlines()[0]
    added = tmp_path / "extra.png"
    PIL.Image.new("RGB", (40, 40), "purple").save(added)
    before = len(fake_model.edits_sent)

    resend(
        tmp_path,
        str(picture.pk),
        "--label",
        "new",
        "--times",
        "2",
        "--replace",
        first_line,
        "Image 1: the mug, exactly.",
        "--append",
        "Keep the mug small.",
        "--drop-picture",
        "1",
        "--add-picture",
        str(added),
        "Image 3: another view of the mug.",
    )

    prompt = "\n".join(
        [
            saved["prompt"].replace(first_line, "Image 1: the mug, exactly.").rstrip(),
            "Keep the mug small.",
            "Image 3: another view of the mug.",
        ]
    )
    pictures = [file_store.read(key) for key in saved["pictures"][1:]] + [added.read_bytes()]
    assert fake_model.edits_sent[before:] == [(prompt, pictures)] * 2
    item = run_of(tmp_path / "new")["items"][0]
    assert item["same_as_saved"] is False
    assert f"- {first_line}" in item["differences"]
    assert "+ Image 1: the mug, exactly." in item["differences"]
    assert "+ Keep the mug small." in item["differences"]
    assert f"- picture: {saved['pictures'][0]}" in item["differences"]

    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("Draw the mug on a kitchen table.")
    resend(
        tmp_path,
        str(picture.pk),
        "--label",
        "whole",
        "--times",
        "1",
        "--prompt-file",
        str(prompt_file),
    )
    assert fake_model.edits_sent[-1] == (
        "Draw the mug on a kitchen table.",
        [file_store.read(key) for key in saved["pictures"]],
    )


def test_a_replace_that_matches_nothing_or_twice_sends_nothing(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    tmp_path: Path,
) -> None:
    picture = scene_2_picture()
    prompt = saved_request(picture)["prompt"]
    twice = next(word for word in prompt.split() if prompt.count(word) == 2)
    before = len(fake_model.edits_sent)

    for old in ("no such words in the prompt", twice):
        with pytest.raises(CommandError, match="not once") as refused:
            resend(tmp_path, str(picture.pk), "--label", "x", "--replace", old, "new words")
        assert prompt in str(refused.value)

    assert len(fake_model.edits_sent) == before
    assert not (tmp_path / "x").exists()


def test_a_failed_try_records_its_error_and_the_run_completes(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    tmp_path: Path,
) -> None:
    picture = scene_2_picture()
    last_call = ModelCall.objects.aggregate(last=Max("pk"))["last"]
    fake_model.respond("draw_scene_picture", BlockedBySafetyFilter("content_policy_violation"))

    printed = resend(tmp_path, str(picture.pk), "--label", "old", "--times", "3")

    run = run_of(tmp_path / "old")
    failed = [item for item in run["items"] if item["error"] is not None]
    assert len(failed) == 1
    assert failed[0]["file"] is None
    assert "content_policy_violation" in failed[0]["error"]
    assert failed[0]["check"]["product_same"] == "not asked"
    passed = [item for item in run["items"] if item["error"] is None]
    assert [item["check"]["product_same"] for item in passed] == ["pass", "pass"]
    cost = ModelCall.objects.filter(pk__gt=last_call).aggregate(cost=Sum("cost_usd"))["cost"]
    assert Decimal(str(run["cost_usd"])) == cost
    assert "product same: 2 of 2" in printed and "1 failed" in printed


def test_the_bench_refuses_where_it_is_not_allowed(
    monkeypatch: pytest.MonkeyPatch, settings: SettingsWrapper, tmp_path: Path
) -> None:
    for command in ("bench_list", "bench_resend"):
        args = ["any"] if command == "bench_list" else ["1", "--label", "x", "--out", str(tmp_path)]
        monkeypatch.delenv("BENCH_ALLOWED")
        with pytest.raises(CommandError, match="BENCH_ALLOWED"):
            call_command(command, *args)
        monkeypatch.setenv("BENCH_ALLOWED", "1")
        settings.AD_LIMIT_FROM = "2026-12-10"
        with pytest.raises(CommandError, match="AD_LIMIT_FROM"):
            call_command(command, *args)
        settings.AD_LIMIT_FROM = ""


def listed(session: str, *flags: str) -> str:
    return run_command("bench_list", session, *flags)


def test_the_list_shows_every_picture_and_clip_and_flagged_only_failed_ones(
    made_card_ad: ProducedItem,  # noqa: F811
) -> None:
    session = str(made_card_ad.job.session_id)
    pictures = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
    clips = ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP)
    flagged = scene_2_picture()
    flagged.ruling = {"status": "failed", "answers": FAILS_PRODUCT}
    flagged.save(update_fields=["ruling"])

    everything = listed(session)

    assert "Ad 1" in everything
    for number in (1, 2, 3):
        assert f"Scene {number}:" in everything
    for item in [*pictures, *clips]:
        line = next(
            line for line in everything.splitlines() if line.strip().startswith(f"{item.pk} ")
        )
        assert item.kind in line and "current" in line
        assert item.step is not None and f"tool call {item.step.tool_call_id}" in line
    assert f"{flagged.pk} starting_picture v1" in everything
    assert "product same FAIL" in everything
    assert everything.count("product same pass") == 2

    only_flagged = listed(session, "--flagged")

    shown = [
        line.strip().split()[0] for line in only_flagged.splitlines() if line.startswith("    ")
    ]
    assert shown == [str(flagged.pk)]
    assert "Scene 2:" in only_flagged and "Scene 1:" not in only_flagged


def test_the_sheet_lays_two_runs_side_by_side(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    tmp_path: Path,
) -> None:
    picture = str(scene_2_picture().pk)
    resend(tmp_path, picture, "--label", "old", "--times", "2")
    fake_model.respond("draw_scene_picture", BlockedBySafetyFilter("content_policy_violation"))
    resend(tmp_path, picture, "--label", "new", "--times", "2", "--append", "Smaller mug.")
    lines = run_command(
        "bench_sheet",
        str(tmp_path / "old"),
        str(tmp_path / "new"),
        "--out",
        str(tmp_path / "s.jpg"),
    ).splitlines()
    assert lines[0].startswith("old, 2 tries, product same: 2 of 2, $")
    assert lines[0].endswith("0 of 2 differ from the saved request")
    assert lines[1].startswith("new, 2 tries, product same: 1 of 1, 1 failed, $")
    assert lines[1].endswith("2 of 2 differ from the saved request")
    with PIL.Image.open(tmp_path / "s.jpg") as written:
        assert written.format == "JPEG"
        assert (
            written.height == 2 * (sheet.TITLE_HEIGHT + sheet.CELL_HEIGHT + sheet.GAP) + sheet.GAP
        )


def test_the_sheet_layout_leaves_a_failed_try_an_empty_cell() -> None:
    tall = PIL.Image.new("RGB", (90, 160), "red")
    wide = PIL.Image.new("RGB", (160, 90), "blue")

    drawn = sheet.compose(
        [
            sheet.Row("old", [[tall], [tall]]),
            sheet.Row("new", [[wide], "BlockedBySafetyFilter: content_policy_violation"]),
        ]
    )

    cell = sheet.CELL_HEIGHT
    tall_width = round(90 * cell / 160)
    wide_width = round(160 * cell / 90)
    assert drawn.width == wide_width + sheet.EMPTY_WIDTH + 3 * sheet.GAP
    assert drawn.height == 2 * (sheet.TITLE_HEIGHT + cell + sheet.GAP) + sheet.GAP
    top = sheet.GAP + sheet.TITLE_HEIGHT
    assert drawn.getpixel((sheet.GAP + tall_width // 2, top + cell // 2)) == (255, 0, 0)
    assert drawn.getpixel((2 * sheet.GAP + tall_width + 5, top + 5)) == (255, 0, 0)
    bottom = top + cell + sheet.GAP + sheet.TITLE_HEIGHT
    assert drawn.getpixel((sheet.GAP + 5, bottom + 5)) == (0, 0, 255)
    empty_left = 2 * sheet.GAP + wide_width
    assert drawn.getpixel((empty_left + sheet.EMPTY_WIDTH - 3, bottom + cell - 3)) == sheet.EMPTY
    # The error's first words are written in the empty cell.
    ink = [
        drawn.getpixel((x, y))
        for x in range(empty_left, empty_left + sheet.EMPTY_WIDTH)
        for y in range(bottom, bottom + 60)
    ]
    assert (0, 0, 0) in ink


def test_an_end_picture_is_checked_again_as_its_own_check_asked(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    tmp_path: Path,
) -> None:
    calling(
        fake_model,
        say,
        ("make_end_picture", {"scene": 2, "change": "The mug is lifted.", "keep": ["the mug"]}),
    )
    steps.run_held()
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    start = scene_2_picture()
    assert end.made_from_id == start.pk
    saved_check = ModelCall.objects.filter(purpose="check_scene_picture").latest("pk")
    assert [shown["key"] for shown in saved_check.images[:2]] == [end.file, start.file]
    last_call = ModelCall.objects.aggregate(last=Max("pk"))["last"]

    resend(tmp_path, str(end.pk), "--label", "end", "--times", "1")

    run = run_of(tmp_path / "end")
    assert run["what"] == "end-picture"
    assert run["items"][0]["check"]["product_same"] == "pass"
    made = ModelCall.objects.get(pk__gt=last_call, purpose=saved_check.purpose)
    new_end = (
        ModelCall.objects.filter(pk__gt=last_call, output__file__isnull=False)
        .values_list("output__file", flat=True)
        .get()
    )
    assert [shown["key"] for shown in made.images] == [
        new_end,
        *(shown["key"] for shown in saved_check.images[1:]),
    ]
    assert made.handoff == saved_check.handoff

    # The end picture's check shows the starting picture too, after it: a re-send of the
    # starting picture is still checked as the starting picture's own check asked.
    last_call = ModelCall.objects.aggregate(last=Max("pk"))["last"]

    resend(tmp_path, str(start.pk), "--label", "start", "--times", "1")

    checked = ModelCall.objects.get(pk__gt=last_call, purpose="check_scene_picture")
    assert "scene_kind" in checked.handoff
    assert checked.images[0]["label"] == "The starting picture to check:"


def test_a_picture_drawn_from_words_alone_is_drawn_again_and_left_unchecked(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    tmp_path: Path,
) -> None:
    portrait = ProducedItem.objects.get(kind=ProducedItem.Kind.PORTRAIT)
    prompt = saved_request(portrait)["prompt"]
    edits_before = len(fake_model.edits_sent)

    resend(tmp_path, str(portrait.pk), "--label", "portrait", "--times", "2")

    assert fake_model.draws_sent[-2:] == [prompt, prompt]
    assert len(fake_model.edits_sent) == edits_before
    for item in run_of(tmp_path / "portrait")["items"]:
        assert item["file"] and item["error"] is None
        assert item["check"] == {
            "product_same": "not asked",
            "reason": "The saved picture was never checked.",
        }


def test_a_check_that_fails_leaves_the_picture_unchecked_with_why(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    tmp_path: Path,
) -> None:
    def broken(_: object) -> dict[str, Any]:
        raise BlockedBySafetyFilter("content_policy_violation")

    fake_model.answer_unscripted("check_scene_picture", broken)

    resend(tmp_path, str(scene_2_picture().pk), "--label", "old", "--times", "1")

    item = run_of(tmp_path / "old")["items"][0]
    assert item["file"] and item["error"] is None
    assert item["check"]["product_same"] == "not asked"
    assert item["check"]["reason"].startswith("The check failed: ")
    assert "content_policy_violation" in item["check"]["reason"]


def test_an_edit_that_changes_nothing_is_still_not_the_saved_request(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
) -> None:
    picture = scene_2_picture()
    first_line = saved_request(picture)["prompt"].splitlines()[0]

    resend(
        tmp_path,
        str(picture.pk),
        "--label",
        "x",
        "--times",
        "1",
        "--replace",
        first_line,
        first_line,
    )

    item = run_of(tmp_path / "x")["items"][0]
    assert item["same_as_saved"] is False
    assert item["differences"] == []


def picture_file(colour: str, size: tuple[int, int]) -> str:
    made = io.BytesIO()
    PIL.Image.new("RGB", size, colour).save(made, format="PNG")
    return file_store.save("bench-test.png", made.getvalue())


def test_a_picture_drawn_at_its_first_pictures_shape_is_sent_at_that_shape_again() -> None:
    wide_photo = picture_file("red", (400, 200))
    shaped = catalog.edit_size(400, 200)
    width, height = (int(side) for side in shaped.split("x"))

    def saved(drawn: tuple[int, int], size: str | None = None) -> bench_resend.Request:
        call = ModelCall(
            purpose="recolour_picture",
            handoff={"prompt": "Recolour it.", "pictures": [wide_photo], "size": size},
            output={"file": picture_file("blue", drawn)},
        )
        return bench_resend.request_of(call)

    assert saved((width, height)).keep_shape is True
    assert saved((1152, 2048)).keep_shape is False
    assert saved((width, height), size="1536x1024").keep_shape is False


@pytest.mark.real_ffmpeg
def test_the_sheet_shows_clips_as_three_frames_and_one_sheet_per_chat(tmp_path: Path) -> None:
    folders = []
    for number, session in enumerate(("aaaaaaaa-1", "bbbbbbbb-2"), start=1):
        folder = run_folder.new_folder(tmp_path, f"run{number}")
        (folder / "clips").mkdir()
        subprocess.run(
            [settings.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=90x160:d=1"]
            + ["-pix_fmt", "yuv420p", str(folder / "clips" / "01.mp4")],
            check=True,
        )
        run_folder.write(
            folder,
            run_folder.Run(
                label=f"run{number}",
                command="redo",
                session=session,
                ad=1,
                scene=1,
                what="clip",
                commit={"sha": "x", "dirty": False},
                times=1,
                cost_usd=0.0,
                seconds=1.0,
                items=[run_folder.Item(file="clips/01.mp4", kind="clip")],
            ),
        )
        folders.append(str(folder))

    printed = run_command("bench_sheet", *folders, "--out", str(tmp_path / "s.jpg"))

    assert printed.splitlines()[:2] == ["run1, 1 tries, $0.00, 1 s", "run2, 1 tries, $0.00, 1 s"]
    for chat in ("aaaaaaaa", "bbbbbbbb"):
        with PIL.Image.open(tmp_path / f"s-{chat}.jpg") as written:
            frame = round(90 * sheet.CELL_HEIGHT / 160)
            assert written.width == 3 * frame + 2 * (sheet.GAP // 2) + 2 * sheet.GAP
            assert written.height == sheet.TITLE_HEIGHT + sheet.CELL_HEIGHT + 2 * sheet.GAP
