"""The words page's previews reach the Producer once while unchanged: one frame 720 px wide,
or a filmed scene's three frames 400 px wide each, side by side."""

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import PIL.Image
import pytest
from django.utils import timezone

from adforge import file_store
from agents.loop import SHOWN_EARLIER
from agents.models import ToolCall
from agents.producer_words import WriteWordsPage
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.types import Summary, ToolUse
from jobs import assembly, words_page
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .conftest import ScriptedProducer, recorded
from .test_ad_words import _ready_ad
from .test_assembly import clip
from .test_mixed_assembly import _finished_clip
from .test_producer_summary import _BLOCK, _READ, _check, _summary_reply

pytestmark = pytest.mark.django_db(transaction=True)

STRIP = "End card first second, left to right"
SCENE_1 = "Scene 1 words at 0.5, 1 and 1.5 seconds, left to right"
SCENE_2 = "Scene 2 words at 0.5, 1 and 1.5 seconds, left to right"
SCENE_STRIP = (3 * 400 + 2 * 8, 711)


def _frame(colour: tuple[int, int, int, int], size: tuple[int, int] = (1080, 1920)) -> bytes:
    with BytesIO() as saved:
        PIL.Image.new("RGBA", size, colour).save(saved, format="PNG")
        return saved.getvalue()


SCENE_WORDS = {
    "<p>One</p><p>Two</p>": {1: (255, 255, 255, 255), 2: (0, 0, 255, 255)},
    "<p>One</p><p>Two, new</p>": {1: (255, 255, 255, 255), 2: (255, 0, 0, 255)},
}


def _drawing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The browser and ffmpeg faked: each page draws the same sample frames and end card,
    and words over scenes 1 and 2 coloured by what the page says there."""

    def draw(html: str, *, output: Path, **_: Any) -> words_page.Drawing[words_page.Draft]:
        output.write_bytes(b"the words layer")
        colours = SCENE_WORDS[html]
        return words_page.Drawing(
            words_page.Draft(
                output,
                {0.0: _frame((0, 0, 0, 0)), 3.0: _frame((0, 0, 0, 1))},
                ("One",),
                card_previews=(
                    ("End card held", _frame((240, 230, 210, 255))),
                    (STRIP, _frame((240, 230, 210, 255), (648, 384))),
                ),
                scene_previews=tuple(
                    (scene, tuple((second, _frame(colour)) for second in (0.5, 1.0, 1.5)))
                    for scene, colour in colours.items()
                ),
            )
        )

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    monkeypatch.setattr(
        assembly,
        "picture_at_words_time",
        lambda *_: _frame((40, 120, 40, 255)),
    )


def _write(html: str, ad: int = 1) -> tuple[str, dict[str, Any]]:
    return "write_words_page", {"ad": ad, "html": html}


def _answers(fake_model: FakeModel) -> list[ToolUse]:
    """The words-page answers as the Producer's latest turn was given them."""
    return [
        item
        for item in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(item, ToolUse) and item.tool == "write_words_page"
    ]


def _size(key: str) -> tuple[int, int]:
    with PIL.Image.open(BytesIO(file_store.read(key))) as picture:
        return picture.size


@pytest.fixture
def ready(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Job:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    _drawing(monkeypatch)
    return job


def test_the_same_page_again_sends_none_of_its_previews_again(
    ready: Job, producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    page = "<p>One</p><p>Two</p>"
    producer.told("Put the words on.", _write(page), _write(page), "The words are on.")

    first, second = _answers(fake_model)
    labels = [
        "Words page at 0 seconds",
        "Words page at 3 seconds",
        "End card held",
        STRIP,
        SCENE_1,
        SCENE_2,
    ]
    assert [picture.label for picture in first.pictures] == labels
    assert not second.pictures
    assert all(f"{label} {SHOWN_EARLIER}" in second.result for label in labels)
    stored = ToolCall.objects.filter(tool="write_words_page").order_by("pk")
    assert stored[0].pictures == stored[1].pictures
    sizes = {picture.label: _size(picture.key) for picture in first.pictures}
    assert sizes == {label: (720, 1280) for label in labels} | {
        STRIP: (648, 384),
        SCENE_1: SCENE_STRIP,
        SCENE_2: SCENE_STRIP,
    }
    assert (
        "Words pictures for scenes 1 and 2: the shot with its words when they have arrived, in "
        "the middle and at the last moment they are on, left to right. Check the words against "
        "the product in every frame"
    ) in first.result


def test_a_picture_repeated_within_one_answer_is_sent_once_and_named(
    ready: Job, producer: ScriptedProducer, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn = words_page.draw_words_draft

    def still(html: str, **options: Any) -> words_page.Drawing[words_page.Draft]:
        drawing = drawn(html, **options)
        assert drawing.value is not None
        frame = drawing.value.frames[0.0]
        return words_page.Drawing(replace(drawing.value, frames={0.0: frame, 3.0: frame}))

    monkeypatch.setattr(words_page, "draw_words_draft", still)
    producer.told("Put the words on.", _write("<p>One</p><p>Two</p>"), "The words are on.")

    [answer] = _answers(fake_model)
    labels = [picture.label for picture in answer.pictures]
    assert "Words page at 0 seconds" in labels and "Words page at 3 seconds" not in labels
    assert "Words page at 3 seconds: the same picture as Words page at 0 seconds." in (
        answer.result
    )
    assert SHOWN_EARLIER not in answer.result


def test_only_the_changed_scene_preview_is_sent_again(
    ready: Job, producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    producer.told(
        "Put the words on, then change scene two's.",
        _write("<p>One</p><p>Two</p>"),
        _write("<p>One</p><p>Two, new</p>"),
        "Scene two has new words.",
    )

    first, second = _answers(fake_model)
    assert len(first.pictures) == 6
    assert [picture.label for picture in second.pictures] == [SCENE_2]
    assert second.pictures[0].key not in {picture.key for picture in first.pictures}
    assert f"{SCENE_1} {SHOWN_EARLIER}" in second.result
    assert f"End card held {SHOWN_EARLIER}" in second.result


def test_a_rerun_call_returns_the_same_keys_and_labels(
    ready: Job, producer: ScriptedProducer
) -> None:
    producer.told("Put the words on.", _write("<p>One</p><p>Two</p>"), "Done.")
    call = ToolCall.objects.get(tool="write_words_page")
    again = WriteWordsPage(ad=1, html="<p>One</p><p>Two</p>").run(call)
    assert [{"label": picture.label, "key": picture.key} for picture in again.pictures] == (
        call.pictures
    )


def test_two_ads_with_the_same_previews_keep_their_own_pictures(
    ready: Job, producer: ScriptedProducer, tmp_path: Path
) -> None:
    second = Job.objects.create(
        session=ready.session, product=ready.product, number=2, target_seconds=30
    )
    for number in (1, 2):
        shot = Scene.objects.create(job=second, number=number, line="It holds 350 ml.")
        _finished_clip(shot, clip(tmp_path, f"other-{number}", seconds=4), 4, last_word=1.8)
    second.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file=ready.produced.get(kind=ProducedItem.Kind.MUSIC).file,
        seconds=18,
    )
    page = "<p>One</p><p>Two</p>"
    producer.told("Put the same words on both.", _write(page), _write(page, ad=2), "Done.")

    one, two = ToolCall.objects.filter(tool="write_words_page").order_by("pk")
    assert {picture["label"] for picture in one.pictures} == {
        picture["label"] for picture in two.pictures
    }
    assert not {picture["key"] for picture in one.pictures} & {
        picture["key"] for picture in two.pictures
    }


def test_unchanged_previews_are_sent_again_once_a_summary_removed_them(
    ready: Job,
    fake_model: FakeModel,
    say: Callable[..., None],
    anthropic_client: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = "<p>One</p><p>Two</p>"

    def work(*tools: tuple[str, dict[str, Any]]) -> None:
        for number, tool in enumerate(tools):
            fake_model.respond(
                "produce",
                replace(
                    turn(calls=[tool]),
                    reasoning_items=(
                        {"type": "thinking", "thinking": f"Step {number}", "signature": "s"},
                    ),
                ),
            )
        fake_model.respond("produce", turn(says="The words are on."))

    fake_model.INPUT_TOKENS = 300_000
    work(_write(page), _READ, _write(page), _READ)
    say("Put the words on.")
    first, repeat = _answers(fake_model)
    assert first.pictures and not repeat.pictures
    anthropic_client.files.upload.return_value.id = "file_words_preview"
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)
    later = timezone.now() + timedelta(seconds=240)
    monkeypatch.setattr(timezone, "now", lambda: later)
    # The plan's scene steps are done, so the chat is quiet enough to summarize.
    SceneStep.objects.update(finished_at=later)
    session = Session.objects.get(jobs=ready)
    _check(session)

    work(_write(page))
    say("Put them on again.")

    after = fake_model.turns_taken[-1].handoff.conversation
    assert isinstance(after[0], Summary)
    *_, again = _answers(fake_model)
    assert [picture.key for picture in again.pictures] == [
        picture.key for picture in first.pictures
    ]


def test_a_clip_that_cannot_be_read_shows_the_words_alone_and_is_recorded(
    ready: Job,
    producer: ScriptedProducer,
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    api: Any,
) -> None:
    def unreadable(*_: Any) -> bytes:
        raise assembly.AssemblyFailed("no picture")

    monkeypatch.setattr(assembly, "picture_at_words_time", unreadable)
    producer.told("Put the words on.", _write("<p>One</p><p>Two</p>"), "The words are on.")

    [answer] = _answers(fake_model)
    scene = next(picture for picture in answer.pictures if picture.label == SCENE_1)
    with PIL.Image.open(BytesIO(file_store.read(scene.key))) as picture:
        assert picture.size == SCENE_STRIP
        assert picture.convert("RGBA").getpixel((20, 20)) == (255, 255, 255, 255)
    assert [
        text for _, text in recorded(api, producer.session_id, kind="words_page_preview_failed")
    ] == [
        "Scene 1's clip could not be shown under the words preview: no picture",
        "Scene 2's clip could not be shown under the words preview: no picture",
    ]
