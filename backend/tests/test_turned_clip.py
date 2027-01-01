"""The clip judge's question about a turn to a side the video model was never shown, and the
picture the Producer decides from. The whole way through a chat is in test_clip_pass_through.py."""

import io
from types import SimpleNamespace
from typing import Any, cast

import PIL.Image
import pytest
from pydantic import ValidationError

from adforge import file_store
from agents.scene_agent import product_redraw, turn_sheet
from agents.scene_prompts import (
    BEHIND_THE_PRODUCT,
    VISIBLE_EVENT,
    product_clip_direction,
)
from jobs import clip_judge
from jobs.library import SentList, StartingPicture
from jobs.models import Job, ProducedItem
from jobs.product_look import Box

START = StartingPicture(file="start.jpg")


def sent_list(**parts: Any) -> SentList:
    """A list of what was sent, with only the parts a test needs."""
    return cast(SentList, SimpleNamespace(**parts))


def turn_answer(**changes: Any) -> dict[str, Any]:
    return {
        "faces_in_the_pictures": "The front.",
        "faces_in_the_clip": "The side from 1.2 s.",
        "answer": "yes",
        "second": 1.2,
        "what": "The body turned from the front to the side",
    } | changes


@pytest.mark.parametrize(
    "missing", [{"second": None}, {"second": float("nan")}, {"second": -1}, {"what": " "}]
)
def test_a_yes_has_to_name_its_second_and_what_turned(missing: dict[str, Any]) -> None:
    clip_judge.TurnAnswer.model_validate(turn_answer())
    clip_judge.TurnAnswer.model_validate(turn_answer(answer="no", second=None))
    with pytest.raises(ValidationError):
        clip_judge.TurnAnswer.model_validate(turn_answer(**missing))


def test_the_turn_question_sees_only_what_the_video_model_was_given() -> None:
    sent = sent_list(starting_picture=START, end_picture=None)
    assert [each["key"] for each in clip_judge.video_model_pictures(sent)] == ["start.jpg"]
    sent = sent_list(starting_picture=START, end_picture=StartingPicture(file="end.jpg"))
    assert clip_judge.video_model_pictures(sent) == [
        {"label": clip_judge.STARTING_PICTURE_LABEL, "key": "start.jpg"},
        {"label": clip_judge.END_PICTURE_LABEL, "key": "end.jpg"},
    ]


class _Clip:
    """A clip row with its ruling, and no database."""

    pk = 1

    def __init__(self, ruling: dict[str, Any] | None) -> None:
        self.ruling = ruling
        self.saves = 0

    def save(self, update_fields: list[str]) -> None:
        self.saves += 1


def kept(clip: _Clip) -> None:
    sent = sent_list(starting_picture=START, end_picture=None)
    turn_sheet.keep(cast(Job, None), cast(ProducedItem, clip), sent)


def told(clip: _Clip) -> tuple[str, list[str]]:
    words, pictures = turn_sheet.told(cast(ProducedItem, clip), "Scene 2, try 1")
    return " ".join(words), [picture.key for picture in pictures]


def test_a_flagged_clip_gets_one_picture_once(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[float] = []

    def sheet(job: Job, clip: ProducedItem, sent: SentList, second: float) -> str:
        made.append(second)
        return "sheet.jpg"

    monkeypatch.setattr(turn_sheet, "_sheet", sheet)
    clip = _Clip({"verdict": "pass", "turned": {"second": 1.2, "what": "The body turned"}})
    kept(clip)
    kept(clip)
    assert (made, clip.saves) == ([1.2], 1)
    words, pictures = told(clip)
    assert "1.2 s" in words and "The body turned." in words
    assert pictures == ["sheet.jpg"]
    assert turn_sheet.DECIDE in words
    assert clip.ruling is not None and clip.ruling["verdict"] == "pass"


def test_a_picture_that_cannot_be_made_still_leaves_the_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: Any) -> str:
        raise RuntimeError("no frames")

    monkeypatch.setattr(turn_sheet, "_sheet", broken)
    clip = _Clip({"turned": {"second": 1.2, "what": "The body turned."}})
    kept(clip)
    words, pictures = told(clip)
    assert "1.2 s" in words
    assert turn_sheet.COMPARE not in words
    assert pictures == []


def test_a_failed_clip_is_not_told_it_may_stay() -> None:
    clip = _Clip({"verdict": "fail", "turned": {"second": 1.2, "what": "It turned."}})
    words, _ = told(clip)
    assert turn_sheet.DECIDE not in words
    assert turn_sheet.DECIDE_AFTER_A_FAIL in words


@pytest.mark.parametrize("ruling", [None, {"verdict": "pass"}])
def test_a_clip_with_no_flag_is_told_nothing_more(ruling: dict[str, Any] | None) -> None:
    clip = _Clip(ruling)
    kept(clip)
    assert clip.saves == 0
    assert told(clip) == ("", [])


def test_the_picture_enlarges_the_product_beside_the_whole_frame() -> None:
    frame = PIL.Image.new("RGB", (768, 1376), "white")
    frame.paste("blue", (300, 600, 500, 800))
    box = Box(left=300 / 768, top=600 / 1376, right=500 / 768, bottom=800 / 1376)
    zoom = turn_sheet._enlarged(frame, box)
    assert zoom.size == (turn_sheet.ZOOM_SIDE, turn_sheet.ZOOM_SIDE)
    # The product fills most of its zoom.
    blue = sum(1 for pixel in zoom.convert("L").tobytes() if pixel < 128)
    assert blue / (zoom.width * zoom.height) > 0.7
    # A product nobody found is shown with its whole picture.
    assert turn_sheet._enlarged(frame, None).height == turn_sheet.ZOOM_SIDE
    sheet = turn_sheet.joined("Whole", frame, [(f"Zoom {n}", zoom) for n in range(5)])
    with PIL.Image.open(io.BytesIO(sheet)) as made:
        assert made.height > 2 * turn_sheet.ZOOM_SIDE


@pytest.mark.parametrize("photo", [True, False])
def test_the_picture_goes_from_the_start_to_the_end_and_says_what_is_shown_whole(
    monkeypatch: pytest.MonkeyPatch, photo: bool
) -> None:
    data = io.BytesIO()
    PIL.Image.new("RGB", (90, 160), "white").save(data, "JPEG")
    looked: list[str] = []
    titles: list[str] = []

    def find(job: Job, key: str, *_: Any, **__: Any) -> Box:
        looked.append(key)
        if key == "end.jpg":
            raise RuntimeError("the finder is down")
        return Box(left=0.2, top=0.2, right=0.6, bottom=0.6)

    def joined(title: str, whole: PIL.Image.Image, zooms: list[tuple[str, Any]]) -> bytes:
        titles.extend(name for name, _ in zooms)
        return b""

    monkeypatch.setattr(
        turn_sheet, "_frames", lambda *_: dict.fromkeys((0.9, 1.2, 1.5), data.getvalue())
    )
    monkeypatch.setattr(file_store, "read", lambda _: data.getvalue())
    monkeypatch.setattr(file_store, "save", lambda name, _: name)
    monkeypatch.setattr(product_redraw, "find", find)
    monkeypatch.setattr(turn_sheet, "joined", joined)
    sent = sent_list(
        starting_picture=START,
        end_picture=StartingPicture(file="end.jpg"),
        picture_photos=[SimpleNamespace(file="photo.jpg")] if photo else [],
        pictures=[],
    )
    clip = SimpleNamespace(pk=1, file="clip.mp4")
    turn_sheet._sheet(cast(Job, None), cast(ProducedItem, clip), sent, 1.2)
    order = ["Starting picture", "Clip at 0.9 s", "Clip at 1.2 s", "Clip at 1.5 s", "End picture"]
    assert [title.removesuffix(", shown whole") for title in titles] == order
    whole = [title for title in titles if title.endswith(", shown whole")]
    # With no photo nothing is searched for: the finder could box something else.
    assert len(whole) == (1 if photo else 5)
    assert titles[-1] in whole
    assert bool(looked) is photo


def test_a_pinned_move_keeps_movement_behind_a_product_alone_only() -> None:
    behind = product_clip_direction("push in", "Leaves sway")
    assert f"{BEHIND_THE_PRODUCT}: Leaves sway." in behind
    with_a_hand = product_clip_direction("push in", "The sleeve sways", alone=False)
    assert f"{VISIBLE_EVENT}: The sleeve sways." in with_a_hand
