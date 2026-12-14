"""A whole Producer chat keeps its earlier turns as it makes and delivers three ads."""

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import timedelta
from itertools import count, pairwise
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import plan_card
from agents.models import ProducerSummary
from chat.models import Session
from gateway import anthropic_adapter
from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import (
    Happened,
    ModelRequest,
    ModelRequestFailed,
    Said,
    StepFinished,
    Summary,
    ToolUse,
    Turn,
)
from jobs import library, photo_pieces
from jobs.models import Job, LibraryItem, PlanCard, ProducedItem, SceneStep
from jobs.plan_form import SHOTS_FROM_PHOTOS

from .conftest import (
    LABELLED,
    REVIEW_FIRST_AD,
    FakeFirecrawl,
    ScriptedProducer,
    given_to_the_producer,
    producer_turns,
    recorded,
    results_of,
    scripted_turns,
)
from .test_dropped_ads import ad_1_planned, more_ads  # noqa: F401 (a fixture)
from .test_dropped_ads import draw as draw_for
from .test_ideas_ads import OWNERS_15, plan
from .test_note_photos import NOTES, filed, labelled, sending_notes  # noqa: F401 (a fixture)
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_plan_card import _answer, _card_shown, _the_card
from .test_producer_see import _library_picture, _see
from .test_producer_summary import _BLOCK, _check, _summary_reply
from .test_scene_pictures import PICTURE_PASSES
from .test_shop_gallery_read import (
    SHOP_LIST,
    picked_with_records,
    shop_lists_four_photos,  # noqa: F401 (a fixture)
)
from .test_steering_rows import Watched, watched  # noqa: F401 (a fixture)
from .test_use_shop_photo_pieces import thing
from .test_write_plan import MIXED_SCENES, free_scene_from

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.usefixtures("producer_starts_page_read", "shop_lists_four_photos")
@pytest.mark.parametrize("split_fails", [False, True])
def test_the_photo_list_in_the_owners_go_is_frozen(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    api: APIClient,
    session_id: str,
    settings: Settings,
    split_fails: bool,
) -> None:
    firecrawl.shop_records["detox-shampoo"]["images"] = SHOP_LIST[:3]
    fake_model.respond("pick_photos", picked_with_records([1, 2, 3]))
    _card_shown(producer, shampoo_page_url)
    before = fake_model.turns_taken[-1].handoff.conversation
    card_id = _the_card(api, session_id)["id"]

    settings.FAL_KEY = "fal-test-key"
    things = [
        thing("first jar", (100, 100, 500, 900)),
        thing("  second   jar ", (600, 100, 1000, 900), covered_by="A hand on its lid."),
        thing("hand", (650, 100, 950, 400), product=False),
    ]
    split_photos: set[int] = set()

    def list_things(request: ModelRequest[Any]) -> dict[str, Any]:
        number = request.handoff.model_dump()["photo"]
        split_photos.add(number)
        if number == 3 and split_fails:
            raise ModelRequestFailed("The split service rejected the photo.")
        return {"things": {1: things, 2: things[1:2], 3: []}[number]}

    def split_before_the_go() -> None:
        assert split_photos == {1, 2, 3}

    fake_model.answer_unscripted(photo_pieces.LIST_PURPOSE, list_things)
    fake_model.respond("produce", meanwhile(split_before_the_go, turn(says="I’ll start planning.")))
    answered = _answer(api, session_id, card_id, ideas=[0], choices=OWNERS_15)
    assert answered.status_code == 201, answered.json()
    with_go = fake_model.turns_taken[-1].handoff.conversation
    assert as_sent(with_go)[: len(as_sent(before))] == as_sent(before)
    go = next(
        item.text for item in reversed(with_go) if isinstance(item, Said) and item.by == "user"
    )
    first, paragraph, *photos = go.strip().removesuffix("]").splitlines()[-5:]
    assert first + "]" == plan_card._for_producer(PlanCard.objects.get(pk=card_id))
    assert paragraph == (
        "Every shop photo below can hold the shop's real product in a shot "
        "(use_shop_photo with real_product_in_scene; code cuts the product out of it when the "
        "picture is made). Before writing the shots: a shot that shows the product holds the "
        "shop's real product when it sees the product the way one of these photos shows it. "
        f"{SHOTS_FROM_PHOTOS} "
        "A photo of several separate things of the product lists them as its pieces, by "
        "letter: use_shop_photo pastes every piece together as photographed, or only those "
        "named in photo_pieces; the photo's props never come along."
    )
    assert len(photos) == 3
    openings = [f"Library photo {n}: usable; shows {LABELLED['label']}" for n in range(1, 4)]
    cover = (
        "Part of second jar is hidden in the photo (a hand on its lid), so that part is missing "
        "from the paste: it looks whole only in a shot that covers the same spot again; "
        "elsewhere that part shows as missing."
    )
    assert photos[0] == f"{openings[0]} Pieces: a) first jar, b) second jar. {cover}"
    assert photos[1] == f"{openings[1]} {cover}"
    assert go.endswith("]")

    job = Job.objects.get(session_id=session_id)
    first_photo, _, third_photo = library.library_of(job)
    if split_fails:
        assert (
            photos[2]
            == f"{openings[2]} Its pieces are not read yet: use_shop_photo's answer names them."
        )
        [(level, warning)] = recorded(api, session_id, kind="photo_split_failed")
        assert level == "problem"
        assert warning.startswith("Library photo 3 wasn't split into its separate things: ")
        fake_model.answer_unscripted(photo_pieces.LIST_PURPOSE, lambda _: {"things": things})
        photo_pieces.split(job, third_photo.file, third_photo.number)
    else:
        assert photos[2] == openings[2]
    settings.FAL_KEY = ""
    label = library.PictureLabel.model_validate(LABELLED)
    library.add_to_library(job, first_photo.file, label, library.PagePhoto(photo=1))
    producer.told("Use soft light.", "I’ll use soft light.")
    later = fake_model.turns_taken[-1].handoff.conversation
    assert as_sent(later)[: len(as_sent(with_go))] == as_sent(with_go)


def test_three_ads_keep_the_whole_conversation(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    settings: Settings,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    anthropic_client: MagicMock,
) -> None:
    settings.ONE_AD_AT_A_TIME = True
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]
    first = Job.objects.get(session_id=session_id)
    details = {_library_picture(first, number) for number in range(1, 52)}
    numbers = list(
        LibraryItem.objects.filter(file__in=details)
        .order_by("number")
        .values_list("number", flat=True)
    )
    assert len(numbers) == 51
    note = "Keep the light soft, please."
    talking = {
        **MIXED_SCENES[0],
        "line": "I reach for this stoneware mug every single morning before I leave for work.",
    }
    calls: list[tuple[str, dict[str, Any]]] = []
    for ad, voice, mood, look in (
        (1, "Warm and clear", "Acoustic guitar", "Dark curls"),
        (2, "Low and bright", "Bright strings", "Round glasses"),
        (3, "Easy and upbeat", "Soft piano", "Short auburn hair"),
    ):
        calls.extend(
            [
                (
                    "write_plan",
                    plan(
                        ad=ad,
                        scenes=[talking],
                        voice=voice,
                        music_mood=mood,
                        person={"looks": look, "gender": "woman"},
                    ),
                ),
                ("create_person", {"ad": ad}),
                ("run_planning_checks", {"ad": ad}),
                ("create_music", {"ad": ad}),
                draw(ad=ad),
            ]
        )

    def look_at(numbers: list[int]) -> Turn:
        return turn(calls=[_see("library_item", number=number) for number in numbers])

    fake_model.respond(
        "produce",
        replace(
            turn(calls=calls),
            reasoning_items=(
                {"type": "thinking", "thinking": "Plan each approved idea.", "signature": "signed"},
            ),
        ),
        # The note stops that turn before its calls; the next turn reads it and asks again.
        meanwhile(lambda: say(note), look_at(numbers[:17])),
        look_at(numbers[:17]),
        look_at(numbers[17:34]),
        look_at(numbers[34:]),
        turn(says="I will keep the light soft in all three ads."),
    )
    answered = _answer(api, session_id, card_id, ideas=[0, 1, 2], choices=OWNERS_15)
    assert answered.status_code == 201, answered.json()
    assert fake_model.left("produce") == 0
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("transcribe_line", lambda _: {"text": talking["line"]})

    def next_step_for(ad: int) -> None:
        step = SceneStep.objects.get(pk__in=producer.steps.held, scene__job__number=ad)
        producer.steps.held.remove(step.pk)
        producer.steps.held.insert(0, step.pk)

    for ad in (1, 2, 3):
        next_step_for(ad)
        producer.woken(film(ad=ad), f"I’m filming ad {ad}.")
        next_step_for(ad)
        if ad == 3:
            fake_model.INPUT_TOKENS = 300_000
        producer.woken(
            keep(1, ad=ad),
            ("assemble_ad", {"ad": ad}),
            ("see", {**REVIEW_FIRST_AD[1], "ad": ad}),
            f"Here is ad {ad}.",
        )

    turns = [request for request in fake_model.turns_taken if request.purpose == "produce"]
    assert len(turns) >= 3
    compared = 0
    for earlier, later in pairwise(turns):
        history = earlier.handoff.conversation
        assert later.handoff.conversation[: len(history)] == history
        assert later.instructions == earlier.instructions
        assert later.tools == earlier.tools
        # What Claude is sent: the earlier request's messages with only more at the end, and
        # no status note after them (#1426). A next call with no thinking of its own is sent
        # beside the earlier turn's calls, so only a later request that starts its new part
        # otherwise is compared block by block.
        if not starts_a_tool_turn_without_thinking(later.handoff.conversation[len(history) :]):
            sent = as_sent(history)
            assert as_sent(later.handoff.conversation)[: len(sent)] == sent
            compared += 1
    assert compared >= 3
    assert all(not request.handoff.snapshot for request in turns)
    final = turns[-1].handoff.conversation
    seen = [picture.key for item in final for picture in item.pictures]
    assert details.issubset(seen)
    assert len(seen) == len(set(seen))
    assert any(isinstance(item, Said) and item.by == "user" and item.text == note for item in final)
    files = list(
        ProducedItem.objects.filter(job__session_id=session_id, kind=ProducedItem.Kind.FINISHED_AD)
        .order_by("job__number")
        .values_list("file", flat=True)
    )
    assert len(files) == 3
    delivered = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert all(
        any(
            file in attachment["url"]
            for message in delivered
            for attachment in message["attachments"]
        )
        for file in files
    )

    session = Session.objects.get(pk=session_id)
    block = {**_BLOCK, "content": f'The owner requested, "{note}"'}
    uploads = count()
    anthropic_client.files.upload.side_effect = lambda **_: SimpleNamespace(
        id=f"file_{next(uploads)}"
    )
    create = anthropic_client.beta.messages.create
    create.return_value = _summary_reply(block)
    original_now = timezone.now
    monkeypatch.setattr(timezone, "now", lambda: original_now() + timedelta(seconds=240))
    _check(session)
    create.assert_called_once()
    summary = ProducerSummary.objects.get(session=session)
    assert summary.block == block
    ((kind, pk),) = summary.cut_source.items()
    cut = next(i for i, each in enumerate(final) if each.source_id == f"{kind}:{pk}")
    first_after = len(fake_model.turns_taken)
    change = "Make only ad two a little shorter."
    producer.told(
        change,
        ("set_cut_windows", {"ad": 2, "windows": [{"scene": 1, "length": 3.25}]}),
        ("assemble_ad", {"ad": 2}),
        "Here is the shorter ad two.",
    )
    after = [
        request.handoff.conversation
        for request in fake_model.turns_taken[first_after:]
        if request.purpose == "produce"
    ]
    summary_item, *rest = after[0]
    assert isinstance(summary_item, Summary) and summary_item.block == block
    kept = final[cut:]
    assert rest[: len(kept)] == kept
    last_reply, recovery_note, owner_change, *told_again = rest[len(kept) :]
    # The changing facts whose telling the summary cut away are told again once (#1423).
    assert told_again and all(
        isinstance(each, StepFinished) and each.passive for each in told_again
    )
    assert isinstance(last_reply, Said) and last_reply.text == "Here is ad 3."
    assert isinstance(recovery_note, StepFinished)
    assert recovery_note.system_note_id == summary.recovery_note_id
    assert any(photo.label.startswith("Library picture") for photo in recovery_note.pictures)
    assert summary.tip_files == []
    assert isinstance(owner_change, Said) and owner_change.text == change
    for earlier_history, later_history in pairwise(after):
        assert later_history[: len(earlier_history)] == earlier_history
        if not starts_a_tool_turn_without_thinking(later_history[len(earlier_history) :]):
            sent = as_sent(earlier_history)
            assert as_sent(later_history)[: len(sent)] == sent
    counts = [
        Job.objects.get(session=session, number=ad)
        .produced.filter(kind=ProducedItem.Kind.FINISHED_AD)
        .count()
        for ad in (1, 2, 3)
    ]
    assert counts == [1, 2, 1]


def starts_a_tool_turn_without_thinking(added: Sequence[Happened]) -> bool:
    return bool(added) and isinstance(added[0], ToolUse) and not added[0].reasoning


def as_sent(conversation: Sequence[Happened]) -> list[tuple[str, dict[str, Any]]]:
    """Each block of the messages Claude is sent for `conversation`, with its role, in order,
    without the cache marks that move to the end of each request."""
    ids = {picture.key: f"file_{picture.key}" for item in conversation for picture in item.pictures}
    messages, _ = anthropic_adapter._messages(conversation, ids)
    return [
        (message["role"], {key: value for key, value in block.items() if key != "cache_control"})
        for message in messages
        for block in message["content"]
    ]


PLAN_EDITS: dict[str, tuple[str, dict[str, Any]]] = {
    "remove": ("remove_scene", {"ad": 1, "scene": 1}),
    "add in the middle": (
        "add_scene",
        {"ad": 1, "at": 1, "scene_plan": free_scene_from(MIXED_SCENES[2])},
    ),
    "reorder": ("reorder_scenes", {"ad": 1, "order": [3, 1, 2]}),
}


@pytest.mark.usefixtures("producer_starts_page_read")
@pytest.mark.parametrize("edit", PLAN_EDITS)
def test_a_plan_edit_keeps_the_scene_results_already_given(
    ad_1_planned: None,  # noqa: F811 (the fixture)
    producer: ScriptedProducer,
    fake_model: FakeModel,
    session_id: str,
    edit: str,
) -> None:
    """Scenes renumbered after their results were given keep their old notes word for word:
    the Producer reads the new numbers from the edit's answer."""
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    more_ads(session_id, 1)
    producer.told(
        "Draw scenes 2 and 3 of ad 1.",
        draw_for(2, ad=1),
        draw_for(3, ad=1),
        "I'm making those pictures.",
    )
    producer.woken("The first picture is ready.")
    producer.woken("Both pictures are ready.")
    before = given_to_the_producer(producer_turns())
    finished = [item["text"] for item in before if item["kind"] == "step_finished"]
    assert any(text.startswith("Ad 1, scene 2: ") for text in finished), finished
    assert any(text.startswith("Ad 1, scene 3: ") for text in finished), finished

    tool, arguments = PLAN_EDITS[edit]
    producer.told("Change the plan of ad 1.", (tool, arguments), "Done.")
    assert results_of(tool)[-1].startswith("Changed the plan"), results_of(tool)[-1]
    after = given_to_the_producer(producer_turns())
    assert after[: len(before)] == before


def test_a_second_ad_keeps_the_label_of_a_photo_already_given(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811 (the fixture)
    labelled: None,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,
) -> None:
    """A photo sent with a scene's note in a one-ad chat keeps its label after a second ad
    starts: only files given after that name their ad."""
    fake_model.respond("produce", *scripted_turns(*filed(1), reply="Scene 2 uses your photo."))
    sending_notes(api, session_id, NOTES, [2])
    before = given_to_the_producer(producer_turns())
    label = "[Attached 1 picture: owner photo 1 (chat picture 2), sent with the Scene 2 note]"
    assert any(item.get("text", "").endswith(label) for item in before), before

    more_ads(session_id, 1)
    producer.told("How is it going?", "Ad 2 is waiting for its plan.")
    after = given_to_the_producer(producer_turns())
    assert after[: len(before)] == before
