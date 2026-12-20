"""Before the Producer joins an ad whose words page shows words over filmed shots, it answers
for each of those shots whether the words are off the product or the product fills the frame.
A blank is refused; an answer is never judged (spec #1494, ticket #1496)."""

from pathlib import Path
from typing import Any

import pytest

from agents.models import ToolCall
from agents.producer_versions import WORDS_AND_PRODUCT_HELP, assembled_again
from chat.models import Session
from gateway.fake import FakeModel
from jobs import words_page
from jobs.models import Job, ProducedItem, Scene

from .conftest import ScriptedProducer, paid_for, results_of
from .test_ad_words import _direct_plan, _ready_ad, _stub_join
from .test_assembly import clip
from .test_mixed_assembly import _finished_clip
from .test_write_plan import MIXED_SCENES

pytestmark = pytest.mark.django_db(transaction=True)

OFF = "the words are off the product"
FILLS = "the product fills the frame"


def _three_shots() -> dict[str, Any]:
    shot = {**MIXED_SCENES[1], "line": None, "sound": "music", "seconds": 5}
    return _direct_plan(
        person=None,
        voice=None,
        scenes=[
            {**shot, "shows": f"View {number} of the product in the afternoon light."}
            for number in range(1, 4)
        ],
    )


@pytest.fixture
def without_words(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, ...]]:
    """The browser and ffmpeg faked. Each page drawn is reviewed with the next entry's filmed
    scenes as those without words (the last one repeats)."""
    bare: list[tuple[int, ...]] = [(2,)]

    def draw(html: str, *, output: Path, **_: Any) -> words_page.Drawing[words_page.Draft]:
        output.write_bytes(b"the words layer")
        scenes = bare.pop(0) if len(bare) > 1 else bare[0]
        review = words_page.Review(True, ("$24.00",), scenes, ())
        return words_page.Drawing(words_page.Draft(output, {}, ("A line",), review))

    def join(*arguments: str) -> None:
        Path(arguments[-1]).write_bytes(b"the joined ad")

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    _stub_join(monkeypatch, join)
    return bare


@pytest.fixture
def ready(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    without_words: list[tuple[int, ...]],
) -> Job:
    return _ready_ad(producer, fake_model, product_page_url, tmp_path, ad_plan=_three_shots())


def _page(html: str = "<p>A line</p>") -> tuple[str, dict[str, Any]]:
    return "write_words_page", {"end_card_line": "Made to last.", "ad": 1, "html": html}


def _join(*answers: tuple[int, str], **more: Any) -> tuple[str, dict[str, Any]]:
    arguments: dict[str, Any] = {"ad": 1, **more}
    if answers:
        arguments["words_and_product"] = [
            {"scene": scene, "answer": answer} for scene, answer in answers
        ]
    return "assemble_ad", arguments


def _finished_ads(job: Job) -> int:
    return job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count()


def test_a_join_without_answers_for_the_shots_with_words_is_refused_before_joining(
    ready: Job, producer: ScriptedProducer
) -> None:
    paid = paid_for()
    producer.told("Put a line on the first and last shots.", _page(), _join(), "Not yet.")

    refused = results_of("assemble_ad")[-1]
    assert refused.startswith("Refused:")
    assert "scenes 1 and 3" in refused
    assert OFF in refused and FILLS in refused
    assert _finished_ads(ready) == 0
    assert paid_for() == paid


def test_either_answer_joins_and_holds_until_the_page_is_written_again(
    ready: Job, producer: ScriptedProducer
) -> None:
    paid = paid_for()
    mix = {"under_voice": 0.2, "alone": 0.5, "moments": []}
    producer.told(
        "Put a line on the first and last shots, then make the music quieter.",
        _page(),
        _join((1, OFF), (3, FILLS)),
        _join(music_mix=mix),
        _page("<p>A new line</p>"),
        _join(),
        "Here it is.",
    )

    first, quieter, asked = results_of("assemble_ad")
    assert first.startswith("Assembled the ad")
    assert quieter.startswith("Assembled the ad")
    assert asked.startswith("Refused:") and "scenes 1 and 3" in asked
    assert _finished_ads(ready) == 2
    assert paid_for() == paid


def test_a_changed_cut_window_asks_again_for_that_scene_only(
    ready: Job, producer: ScriptedProducer
) -> None:
    producer.told(
        "Put a line on the first and last shots, then trim the last one.",
        _page(),
        _join((1, FILLS), (3, FILLS)),
        ("set_cut_windows", {"ad": 1, "windows": [{"scene": 3, "start": 0, "length": 3}]}),
        _join(),
        _join((3, OFF)),
        "Here it is.",
    )

    _, asked, joined = results_of("assemble_ad")
    assert asked.startswith("Refused:")
    assert "scene 3" in asked and "scene 1" not in asked and "scenes" not in asked
    assert joined.startswith("Assembled the ad")
    assert _finished_ads(ready) == 2


@pytest.mark.parametrize(
    "page",
    [None, (1, 2, 3)],
    ids=["no words page", "words only on the end card"],
)
def test_an_ad_without_words_over_its_shots_needs_no_answer(
    ready: Job,
    producer: ScriptedProducer,
    without_words: list[tuple[int, ...]],
    page: tuple[int, ...] | None,
) -> None:
    steps: list[tuple[str, dict[str, Any]]] = []
    if page is not None:
        without_words[:] = [page]
        steps.append(_page())
    producer.told("Join the ad.", *steps, _join(), "Here it is.")

    assert results_of("assemble_ad")[-1].startswith("Assembled the ad")


def test_a_page_with_no_review_needs_no_answer(
    ready: Job, producer: ScriptedProducer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def draw(html: str, *, output: Path, **_: Any) -> words_page.Drawing[words_page.Draft]:
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {}, ("A line",)))

    monkeypatch.setattr(words_page, "draw_words_draft", draw)
    producer.told("Join the ad.", _page(), _join(), "Here it is.")

    assert results_of("assemble_ad")[-1].startswith("Assembled the ad")


def test_a_text_only_cut_needs_no_answer(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    without_words: list[tuple[int, ...]],
) -> None:
    plan = _three_shots()
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path, ad_plan=plan)
    job.scenes.filter(number=2).update(kind=Scene.Kind.TEXT)
    for kind in (ProducedItem.Kind.TRANSCRIPT, ProducedItem.Kind.CLIP):
        ProducedItem.objects.filter(scene__number=2, kind=kind).delete()
    without_words[:] = [(1, 3)]
    producer.told("Put a line on the middle card.", _page(), _join(), "Here it is.")

    assert results_of("assemble_ad")[-1].startswith("Assembled the ad")


def test_answers_for_scenes_that_need_none_are_accepted(
    ready: Job, producer: ScriptedProducer
) -> None:
    producer.told(
        "Put a line on the first and last shots.",
        _page(),
        _join((1, OFF), (2, FILLS), (3, OFF), (9, OFF)),
        "Here it is.",
    )

    assert results_of("assemble_ad")[-1].startswith("Assembled the ad")


def test_a_join_made_by_code_never_asks(ready: Job, producer: ScriptedProducer) -> None:
    producer.told(
        "Put a line on the first and last shots.",
        _page(),
        _join((1, OFF), (3, OFF)),
        _page("<p>A new line</p>"),
        "The new words are ready.",
    )

    said = assembled_again(Session.objects.get(), ready)

    assert said.startswith(" The ad was assembled again with it")
    assert _finished_ads(ready) == 2


def test_a_join_saved_before_the_box_still_joins_after_a_restart(
    ready: Job, producer: ScriptedProducer
) -> None:
    producer.told("Put a line on the first and last shots.", _page(), "The words are ready.")
    ToolCall.objects.create(
        session=Session.objects.get(),
        agent="producer",
        tool="assemble_ad",
        call_id="call-saved-before-the-words-box",
        arguments={"ad": 1},
        why="The words are ready.",
    )
    producer.told("Carry on.", "Joining.")

    assert results_of("assemble_ad")[-1].startswith("Assembled the ad")
    assert _finished_ads(ready) == 1


def test_the_join_form_shows_the_box_and_its_meaning(
    ready: Job, producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    producer.told("Hello.", "Hi.")

    offered = next(tool for tool in fake_model.turns_taken[-1].tools if tool.name == "assemble_ad")
    box = offered.arguments.model_json_schema()["properties"]["words_and_product"]
    assert box["description"] == WORDS_AND_PRODUCT_HELP
    entry = offered.arguments.model_json_schema()["$defs"]["WordsAndProduct"]
    assert entry["properties"]["answer"]["enum"] == [OFF, FILLS]


def test_answers_given_with_a_refused_join_are_kept(ready: Job, producer: ScriptedProducer) -> None:
    producer.told(
        "Put a line on the first and last shots.",
        _page(),
        _join((1, OFF)),
        _join((3, FILLS)),
        "Here it is.",
    )

    asked, joined = results_of("assemble_ad")
    assert asked.startswith("Refused:") and "scene 3" in asked and "scene 1" not in asked
    assert joined.startswith("Assembled the ad")


def test_a_new_clip_asks_again_for_that_scene_only(
    ready: Job, producer: ScriptedProducer, tmp_path: Path
) -> None:
    producer.told(
        "Put a line on the first and last shots.",
        _page(),
        _join((1, OFF), (3, OFF)),
        "Here it is.",
    )
    _finished_clip(
        ready.scenes.get(number=3),
        clip(tmp_path, "new-take", seconds=4),
        4,
        last_word=1.8,
        version=2,
    )
    producer.told("Use the new take.", _join(), "Not yet.")

    asked = results_of("assemble_ad")[-1]
    assert asked.startswith("Refused:")
    assert "scene 3" in asked and "scene 1" not in asked


def test_words_moved_over_a_scene_by_a_cut_change_ask_for_it_at_that_join(
    ready: Job, producer: ScriptedProducer, without_words: list[tuple[int, ...]]
) -> None:
    # The page as written has no words over scene 2; drawn again for the trimmed scene 1,
    # its fixed-time words fall over scene 2 too.
    without_words[:] = [(2,), ()]
    producer.told(
        "Put a line on the first and last shots, then trim the first one.",
        _page(),
        _join((1, OFF), (3, OFF)),
        ("set_cut_windows", {"ad": 1, "windows": [{"scene": 1, "start": 0, "length": 3}]}),
        _join((1, OFF)),
        "Not yet.",
    )

    asked = results_of("assemble_ad")[-1]
    assert asked.startswith("Refused:")
    assert "scene 2" in asked and "scenes" not in asked
