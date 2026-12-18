"""Old pictures leave the Producer's conversation when its request would carry too many
pictures on GPT or too many picture bytes on Bedrock."""

import json
from collections.abc import Callable, Sequence
from typing import Any

import pytest
from django.db import connection
from django.utils import timezone
from pytest_django import Settings

from adforge import file_store
from agents import picture_budget, picture_room
from agents.models import PictureLeft, ProducerSummary, SystemNote, ToolCall
from agents.producer_common import ReadEarlierCall
from agents.producer_summary import with_summaries
from chat.models import Message, Session
from gateway import anthropic_adapter, gateway
from gateway.models import ModelCall
from gateway.types import Happened, LoadedImage, Said, Shown, StepFinished, ToolUse
from jobs import notices
from jobs.models import Job, ProducedItem, Product, Scene

_MB = 1_000_000


def _see(pk: int, *keys: str, reasoning: bool = False) -> ToolUse:
    return ToolUse(
        call_id=f"call_{pk}",
        tool="see",
        arguments={"what": "scene", "scene": pk},
        result=f"Scene {pk}.",
        pictures=[Shown(label=f"Picture {key}", key=key) for key in keys],
        reasoning=[{"type": "thinking", "thinking": "Look.", "signature": "s"}]
        if reasoning
        else [],
        source_id=f"tool:{pk}",
    )


def _keys(history: Sequence[Happened]) -> list[str]:
    return [picture.key for item in history for picture in item.pictures]


def _choose(
    history: Sequence[Happened], *, groups: dict[str, int] | None = None
) -> list[str] | None:
    leaving = picture_room.choose(
        history,
        weigh=lambda _: 4 * _MB,
        most=24 * _MB,
        floors={
            picture_room.JUDGED_ONCE: 12 * _MB,
            picture_room.REPLACED: 12 * _MB,
            picture_room.OTHER: 12 * _MB,
            picture_room.CURRENT_DONE: 18 * _MB,
            picture_room.CURRENT: 24 * _MB,
        },
        group=lambda _, picture: (groups or {}).get(picture.key, picture_room.OTHER),
    )
    return leaving.keys if leaving is not None else None


def test_nothing_leaves_while_the_request_fits() -> None:
    assert _choose([_see(1, *"abcdef")]) is None


def test_the_oldest_leave_down_to_the_lower_size() -> None:
    history = [_see(1, "a", "b"), _see(2, "c", "d"), _see(3, "e", "f", "g")]
    # 7 pictures of 4 MB = 28 MB: the oldest four leave, 12 MB is left.
    assert _choose(history) == ["a", "b", "c", "d"]


def test_a_picture_that_stays_is_skipped_and_a_repeat_weighs_once() -> None:
    history = [_see(1, "shop", "b"), _see(2, "c", "d", "b"), _see(3, "e", "f", "g")]
    assert _choose(history, groups={"shop": picture_room.STAYS}) == ["b", "c", "d", "e"]


def test_pictures_leave_by_group_and_a_current_drawing_only_down_to_its_line() -> None:
    history = [_see(1, "draw1", "old1", "frame"), _see(2, "draw2", "other", "draw3")]
    groups = {
        "draw1": picture_room.CURRENT_DONE,
        "draw2": picture_room.CURRENT_DONE,
        "draw3": picture_room.CURRENT,
        "old1": picture_room.REPLACED,
        "frame": picture_room.JUDGED_ONCE,
    }
    # 6 pictures of 4 MB: 24 MB fits.
    assert _choose(history, groups=groups) is None
    history.append(_see(3, "draw4"))
    groups["draw4"] = picture_room.STAYS
    # 28 MB: the frame, then the replaced drawing, then the other picture leave. 16 MB is
    # left, under the 18 MB line, so every current drawing stays.
    assert _choose(history, groups=groups) == ["frame", "old1", "other"]
    history.append(_see(4, "draw5", "draw6", "draw7"))
    groups |= dict.fromkeys(["draw5", "draw6", "draw7"], picture_room.STAYS)
    # 40 MB: the three leave (28 MB), the drawings of finished scenes down to 18 MB (20 MB:
    # both go), then a drawing of a scene being made only while over 24 MB: none.
    assert _choose(history, groups=groups) == ["frame", "old1", "other", "draw1", "draw2"]
    history.append(_see(5, "new1", "new2"))
    groups |= {"new1": picture_room.STAYS, "new2": picture_room.STAYS}
    # 48 MB: after the rest, 28 MB is left, so the scene being made gives its drawing.
    assert _choose(history, groups=groups) == [
        "frame",
        "old1",
        "other",
        "draw1",
        "draw2",
        "draw3",
    ]


def _step(pk: int, label: str) -> StepFinished:
    return StepFinished(
        text="[System note] Drawn.",
        pictures=[Shown(label=label, key=f"k{pk}")],
        scene_step_id=pk,
        source_id=f"step:{pk}",
    )


@pytest.mark.parametrize(
    ("order", "leaving"),
    [
        # The clip frames, then scene 1's replaced first drawing. 6 MB is left: scene 1's
        # newest (its clip is kept) stays at its 6 MB line, and scene 2 is still being made.
        ("groups", ["k3", "k1"]),
        # The switch back: oldest first, whatever each picture is, down to 3 MB.
        ("oldest", ["k1", "k2", "k3"]),
    ],
)
@pytest.mark.parametrize("by_count", [False, True], ids=["megabytes", "picture-count"])
def test_a_scenes_newest_drawing_is_current_and_its_older_ones_replaced(
    settings: Settings, order: str, leaving: list[str], by_count: bool
) -> None:
    settings.PRODUCER_PICTURES_LEAVE_ORDER = order
    settings.PRODUCER_PICTURES_MOST_MB = 9
    settings.PRODUCER_PICTURES_LEFT_MB = 3
    settings.PRODUCER_PICTURES_CURRENT_MB = 6
    settings.PRODUCER_PICTURES_MOST_COUNT = 3
    settings.PRODUCER_PICTURES_LEFT_COUNT = 1
    settings.PRODUCER_PICTURES_CURRENT_COUNT = 2
    history: list[Happened] = [
        _step(1, "Starting picture 1"),
        _step(2, "Starting picture 2"),
        _step(3, "Try 1, new clip, Frames at 0 s, 1 s, left to right"),
        _step(4, "Starting picture 3"),
        ToolUse(call_id="c", tool="keep_clip", arguments={"ad": 1, "scene": 1}, result="Kept."),
    ]
    scenes = {1: (1, 1), 2: (1, 1), 3: (1, 1), 4: (1, 2)}
    kinds = picture_room.Kinds.of(
        history,
        history,
        seen={"k1", "k2", "k3", "k4"},
        owner_photos=set(),
        scene_of=lambda item: scenes.get(getattr(item, "scene_step_id", 0) or 0),
    )
    chosen = picture_room.choose_step(
        history, kinds, weigh=lambda _: 1 if by_count else 3 * _MB, by_count=by_count
    )
    assert chosen is not None
    assert chosen.keys == leaving


def test_a_scenes_start_stays_current_beside_its_end_and_under_a_close_frames_label(
    settings: Settings,
) -> None:
    settings.PRODUCER_PICTURES_MOST_MB = 8
    settings.PRODUCER_PICTURES_LEFT_MB = 3
    settings.PRODUCER_PICTURES_CURRENT_MB = 6
    history: list[Happened] = [
        ToolUse(
            call_id="o",
            tool="see",
            arguments={},
            result="Old.",
            pictures=[Shown(label="Picture z", key="kz")],
        ),
        ToolUse(
            call_id="c",
            tool="close_frame",
            arguments={},
            result="Close.",
            pictures=[Shown(label="Whole starting picture 1", key="k1")],
        ),
        _step(1, "Starting picture 1"),
        _step(2, "End picture 1"),
    ]
    kinds = picture_room.Kinds.of(
        history,
        history,
        seen={"kz", "k1", "k2"},
        owner_photos=set(),
        scene_of=lambda item: (1, 1) if isinstance(item, StepFinished) else None,
    )
    chosen = picture_room.choose_step(history, kinds, weigh=lambda _: 3 * _MB)
    assert chosen is not None
    # The end picture replaces no start, and the start is current wherever it is shown.
    assert chosen.keys == ["kz"]


@pytest.fixture
def session(db: None) -> Session:
    return Session.objects.create()


@pytest.fixture(autouse=True)
def _kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every picture's file is kept, but those named "gone"."""
    monkeypatch.setattr(file_store, "exists", lambda key: not key.startswith("gone"))


@pytest.fixture
def inline(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    settings.PRODUCER_PICTURES_MOST_MB = 24
    settings.PRODUCER_PICTURES_LEFT_MB = 12
    monkeypatch.setattr(picture_room, "request_bytes", lambda *_: 1_000)
    monkeypatch.setattr(picture_room, "sends_pictures_inline", lambda: True)
    monkeypatch.setattr(gateway, "inline_size", lambda _: 4 * _MB)


def _turn(session: Session, history: list[Happened]) -> tuple[bool, list[Happened]]:
    """What before_turn does: make room, then render the request, which Claude answers."""
    made = picture_room.make_room(session, history, with_summaries(session, history))
    sent = with_summaries(session, history)
    _answered(session, sent)
    return made, sent


def _answered(session: Session, sent: Sequence[Happened]) -> None:
    ModelCall.objects.create(
        session=session,
        purpose="produce",
        model=gateway.producer_model(session),
        handoff={},
        images=[
            {"label": picture.label, "key": picture.key}
            for item in sent
            for picture in item.pictures
        ],
        attempt=1,
        duration_ms=1,
        outcome=ModelCall.Outcome.SUCCEEDED,
    )


@pytest.mark.usefixtures("inline")
def test_old_pictures_leave_once_and_each_place_says_so(session: Session) -> None:
    history: list[Happened] = [
        _see(1, "a", "b", reasoning=True),
        _see(2, "c", "d"),
        Said(by="agent", text="Here.", source_id="message:1"),
        _see(3, "e", "f", "g", reasoning=True),
    ]
    _answered(session, history[:3])
    made, sent = _turn(session, history)
    assert made
    assert _keys(sent) == ["e", "f", "g"]
    first = sent[0]
    assert isinstance(first, ToolUse)
    asked = history[0]
    assert isinstance(asked, ToolUse)
    assert first.result == "Scene 1.\n" + picture_room.left_line(
        ["Picture a", "Picture b"], picture_budget.recovery_hint(asked)
    )
    assert recorded_kinds(session) == [notices.PICTURES_LEFT_FOR_ROOM.name]
    # Claude refuses thinking written before the conversation's start changed.
    assert Session.objects.get(pk=session.pk).producer_thinking_left_through == 3

    # The next turn adds 12 MB: not over 24 MB, nothing more leaves and the start is the same.
    history.append(_see(4, "h", "i", "j"))
    made, later = _turn(session, history)
    assert not made
    assert later[: len(sent)] == [*sent[:-1], history[3]]
    assert _keys(later) == list("efghij")
    assert len(recorded_kinds(session)) == 1


@pytest.mark.usefixtures("inline")
def test_shop_photos_and_the_answers_about_to_be_read_stay(session: Session) -> None:
    owner = Message.objects.create(session=session, seq=1, role=Message.Role.USER, text="Mine.")
    owner.attachments.create(position=1, kind="picture", file="owner.jpg")
    history: list[Happened] = [
        Said(
            by="user",
            text="Mine.",
            pictures=[Shown(label="Owner photo 1", key="owner.jpg")],
            source_id=f"message:{owner.pk}",
        ),
        _see(1, "a"),
        Said(by="agent", text="Next.", source_id="message:900"),
        _see(2, *"bcdefg"),
    ]
    _answered(session, history[:3])
    made, sent = _turn(session, history)
    assert made
    # The newest reply's 6 pictures (24 MB) alone pass 12 MB, and still stay.
    assert _keys(sent) == ["owner.jpg", *"bcdefg"]


@pytest.mark.parametrize("azure", [True, False], ids=["azure", "direct"])
def test_gpt_counts_pictures_and_leaves_in_one_step(
    session: Session, settings: Settings, azure: bool
) -> None:
    settings.CLAUDE_BEDROCK_API_KEY = "bedrock-test-key"
    settings.OPENAI_API_KEY = "openai-test-key"
    settings.AZURE_PICTURES_KEY = "azure-test-key"
    settings.OPENAI_TEXT_ON_AZURE = azure
    session.producer_model = "gpt-6.3-astra"
    session.save(update_fields=["producer_model"])
    owner = Message.objects.create(session=session, seq=1, role=Message.Role.USER, text="Mine.")
    owner.attachments.create(position=1, kind="picture", file="owner.jpg")
    sheet = Shown(label="Library pictures 1 to 6", key="product/sheets/first.jpg")
    photos = Said(
        by="user",
        text="Mine.",
        pictures=[Shown(label="Owner photo 1", key="owner.jpg"), sheet],
        source_id=f"message:{owner.pk}",
    )
    old = [f"old-{i}" for i in range(48)]
    first = _see(1, *old, reasoning=True)
    repeated = _see(2, old[0])
    history: list[Happened] = [photos, first, repeated]
    made, sent = _turn(session, history)
    assert not made
    assert len(_keys(sent)) == 50

    history.append(_see(3, "new"))
    made, sent = _turn(session, history)
    assert made
    assert _keys(sent) == ["owner.jpg", sheet.key, *old[26:], "new"]
    assert isinstance(line := sent[1], ToolUse)
    assert "Picture old-0" in line.result and picture_budget.recovery_hint(first) in line.result
    assert isinstance(repeat := sent[2], ToolUse)
    assert "Picture old-0" in repeat.result
    assert picture_budget.recovery_hint(repeated) in repeat.result
    assert Session.objects.get(pk=session.pk).producer_thinking_left_through == 3
    assert recorded_kinds(session) == [notices.PICTURES_LEFT_FOR_ROOM.name]

    history.append(_see(4, *(f"later-{i}" for i in range(25))))
    made, sent = _turn(session, history)
    assert not made
    assert len(_keys(sent)) == 50
    assert len(recorded_kinds(session)) == 1


@pytest.mark.parametrize(
    ("sheets", "other", "kept"),
    [
        (1, 6, ["product/sheets/0.jpg", "new-2", "new-3", "new-4", "new-5"]),
        (6, 1, [f"product/sheets/{i}.jpg" for i in range(1, 6)]),
    ],
    ids=["new-pictures", "shop-photos-alone"],
)
def test_gpt_last_net_keeps_the_request_within_the_picture_limit(
    session: Session, settings: Settings, sheets: int, other: int, kept: list[str]
) -> None:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    settings.PRODUCER_PICTURES_MOST_COUNT = 5
    photos = _see(1).model_copy(
        update={
            "pictures": [
                Shown(label=f"Library pictures {i + 1}", key=f"product/sheets/{i}.jpg")
                for i in range(sheets)
            ]
        }
    )
    history: list[Happened] = [photos, _see(2, *(f"new-{i}" for i in range(other)))]

    made, sent = _turn(session, history)

    assert made
    assert _keys(sent) == kept
    warnings = notices.warnings_for(session)
    assert [warning["kind"] for warning in warnings] == [notices.PICTURES_LEFT_AT_THE_NET.name]
    assert "7 pictures before, 5 pictures after" in warnings[0]["text"]


@pytest.mark.parametrize("in_summary", [False, True], ids=["ordinary-note", "summary-note"])
def test_gpt_last_net_leaves_note_pictures_with_a_call_to_show_them_again(
    session: Session, settings: Settings, in_summary: bool
) -> None:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    settings.PRODUCER_PICTURES_MOST_COUNT = 5
    photos = [f"product/sheets/{i}.jpg" for i in range(6)]
    pictures = [Shown(label=f"Library pictures {i + 1}", key=key) for i, key in enumerate(photos)]
    note = session.system_notes.create(
        kind=SystemNote.Kind.SUMMARY_RECOVERY if in_summary else SystemNote.Kind.PAGE_PASTED,
        text="The photos in use follow.",
        pictures=[picture.model_dump() for picture in pictures],
        read_at=timezone.now(),
    )
    history: list[Happened] = [_see(1), _see(2)]
    if in_summary:
        session.producer_summaries.create(
            reason=ProducerSummary.Reason.SAFETY_LINE,
            outcome=ProducerSummary.Outcome.SAVED,
            input_tokens_before=800_000,
            cut_source={"tool": 2},
            end_source={"tool": 2},
            block={},
            recovery_note=note,
            saved_at=timezone.now(),
        )
    else:
        history.append(
            StepFinished(
                text=note.text,
                source_id=f"note:{note.pk}",
                system_note_id=note.pk,
                pictures=pictures,
            )
        )
    history.append(_see(3, "new"))

    made, sent = _turn(session, history)

    assert made
    assert _keys(sent) == photos[1:]
    assert isinstance(recovery := sent[2], StepFinished)
    note_call = f"{picture_budget.SYSTEM_NOTE_PICTURES}{note.pk}"
    assert picture_budget.saved_pictures_hint(note_call) in recovery.text
    answer = ReadEarlierCall(call_id=note_call).run(ToolCall(session=session, agent="producer"))
    assert [picture.key for picture in answer.pictures] == photos


@pytest.mark.parametrize("missing", [False, True], ids=["over-the-limit", "missing-file"])
@pytest.mark.django_db(transaction=True)
def test_pictures_stay_on_replay_if_saving_the_thinking_boundary_fails(
    session: Session, settings: Settings, missing: bool
) -> None:
    settings.PRODUCER_MODEL = "gpt-6.3-astra"
    settings.PRODUCER_PICTURES_MOST_COUNT = 1
    settings.PRODUCER_PICTURES_LEFT_COUNT = 1
    old = "gone-old" if missing else "old"
    history: list[Happened] = [_see(1, old, reasoning=True), _see(2, "new")]
    _answered(session, history[:1])

    def fail_the_boundary(execute: Callable[..., Any], sql: str, *args: Any) -> Any:
        if sql.startswith('UPDATE "chat_session"') and '"producer_thinking_left_through"' in sql:
            raise RuntimeError("Worker stopped while keeping the reasoning boundary")
        return execute(sql, *args)

    with (
        connection.execute_wrapper(fail_the_boundary),
        pytest.raises(RuntimeError, match="Worker stopped"),
    ):
        picture_room.make_room(session, history, with_summaries(session, history))

    assert with_summaries(session, history) == history
    session.refresh_from_db()
    assert session.producer_thinking_left_through == 0


@pytest.mark.usefixtures("inline")
def test_a_picture_shown_again_after_it_left_is_shown_and_weighed(session: Session) -> None:
    history: list[Happened] = [_see(1, *"abcd"), _see(2, *"efg")]
    _answered(session, history)
    history.append(_see(4, "h"))
    assert _turn(session, history)[0]
    history.append(_see(3, "a"))
    made, sent = _turn(session, history)
    assert not made
    assert _keys(sent) == ["f", "g", "h", "a"]
    assert sent[-1] == history[-1]


@pytest.mark.usefixtures("inline")
def test_a_later_repeat_of_a_picture_that_left_leaves_too(session: Session) -> None:
    history: list[Happened] = [_see(1, *"abcd"), _see(2, "a", "e"), _see(3, *"fg")]
    _answered(session, history)
    assert _turn(session, history)[0]
    sent = with_summaries(session, history)
    assert "a" not in _keys(sent)
    second = sent[1]
    assert isinstance(second, ToolUse) and "Picture a has left" in second.result


@pytest.mark.usefixtures("inline")
def test_the_last_net_takes_even_new_pictures_when_the_whole_request_is_too_big(
    session: Session, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    settings.PRODUCER_REQUEST_MOST_MB = 30
    # The words alone take 18 MB, so the pictures have 12 MB.
    monkeypatch.setattr(picture_room, "request_bytes", lambda *_: 18 * _MB)
    history: list[Happened] = [_see(1, "a"), _see(2, *"bcdef", reasoning=True)]
    _answered(session, history[:1])
    made, sent = _turn(session, history)
    # 24 MB of pictures is not over their line, but the request is: a goes, then new b and c.
    assert made
    assert _keys(sent) == list("def")
    assert recorded_kinds(session, notices.PICTURES_LEFT_AT_THE_NET) == [
        notices.PICTURES_LEFT_AT_THE_NET.name
    ]


@pytest.mark.usefixtures("inline")
def test_a_scene_drawing_that_left_names_the_see_call_for_that_picture(session: Session) -> None:
    product = Product.objects.create(session=session)
    job = Job.objects.create(session=session, product=product, number=2)
    scene = Scene.objects.create(job=job, number=3, line="Scene 3.")
    ProducedItem.objects.create(
        job=job, scene=scene, kind=ProducedItem.Kind.STARTING_PICTURE, version=4, file="d.png"
    )
    step = StepFinished(
        text="[System note] Scene 3 drawn.",
        pictures=[Shown(label="Starting picture 9", key="d.png"), *_see(5, *"abcdef").pictures],
        scene_step_id=41,
        source_id="step:41",
    )
    history: list[Happened] = [step, Said(by="agent", text="Ok.", source_id="message:2")]
    _answered(session, history)
    assert _turn(session, history)[0]
    sent = with_summaries(session, history)[0]
    assert isinstance(sent, StepFinished)
    see = json.dumps({"what": "starting_picture", "ad": 2, "scene": 3, "number": 4})
    assert see in sent.text
    assert sent.text.endswith(picture_budget.step_recovery_hint(41))


def test_nothing_leaves_where_pictures_go_by_file(
    session: Session, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    settings.CLAUDE_BEDROCK_API_KEY = ""
    monkeypatch.setattr(gateway, "inline_size", lambda _: 100 * _MB)
    history: list[Happened] = [_see(1, *"abc"), _see(2, *"de")]
    assert not picture_room.make_room(session, history, history)
    assert not PictureLeft.objects.exists()


@pytest.mark.usefixtures("inline")
def test_a_step_picture_says_to_read_its_step_again(session: Session) -> None:
    step = StepFinished(
        text="[System note] Scene 1 drawn.",
        pictures=[Shown(label=f"Drawing {key}", key=key) for key in "abcdefg"],
        scene_step_id=41,
        source_id="step:41",
    )
    history: list[Happened] = [step, Said(by="agent", text="Ok.", source_id="message:2")]
    _answered(session, history)
    assert _turn(session, history)[0]
    sent = with_summaries(session, history)[0]
    assert isinstance(sent, StepFinished)
    assert sent.text.endswith(picture_budget.step_recovery_hint(41))


def test_a_picture_weighs_what_it_takes_inside_the_request() -> None:
    import base64
    import io

    import PIL.Image

    picture = io.BytesIO()
    PIL.Image.new("RGB", (64, 32), (200, 10, 10)).save(picture, format="PNG")
    loaded = LoadedImage(
        label="Picture", key="p.png", media_type="image/png", data=picture.getvalue()
    )
    sent = anthropic_adapter._inline_pictures([loaded], None)["p.png"]["data"]
    assert anthropic_adapter.inline_size(loaded) == len(sent)
    assert base64.b64decode(sent)[:2] == b"\xff\xd8"


def recorded_kinds(
    session: Session, kind: notices.Kind = notices.PICTURES_LEFT_FOR_ROOM
) -> list[str]:
    return [
        warning["kind"] for warning in notices.warnings_for(session) if warning["kind"] == kind.name
    ]


def test_a_picture_with_a_label_longer_than_its_column_still_leaves(session: Session) -> None:
    long = "Picture " + "x" * 600
    item = ToolUse(
        call_id="call_1",
        tool="see",
        arguments={},
        result="Scene 1.",
        pictures=[Shown(label=long, key="a")],
        source_id="tool:1",
    )
    picture_room._save(session, [item], [item], ["a"])
    assert PictureLeft.objects.get().label == long[:500]


@pytest.mark.parametrize(
    ("model", "inline"),
    [("claude-opus-5-5", True), ("claude-opus-5-5", False), ("gpt-6.3-astra", True)],
    ids=["bedrock", "anthropic", "gpt"],
)
def test_a_picture_whose_file_was_deleted_leaves_saying_how_to_see_it_again(
    session: Session, monkeypatch: pytest.MonkeyPatch, settings: Settings, model: str, inline: bool
) -> None:
    settings.PRODUCER_MODEL = model
    monkeypatch.setattr(picture_room, "sends_pictures_inline", lambda: inline)
    monkeypatch.setattr(gateway, "inline_size", lambda _: 1_000)
    history: list[Happened] = [_see(1, "a", "gone1", reasoning=True), _see(2, "gone1", "b")]
    _answered(session, history)
    made, sent = _turn(session, history)
    assert made
    assert _keys(sent) == ["a", "b"]
    first = sent[0]
    asked = history[0]
    assert isinstance(first, ToolUse) and isinstance(asked, ToolUse)
    assert first.result == "Scene 1.\n" + picture_room.left_line(
        ["Picture gone1"], picture_budget.recovery_hint(asked)
    )
    assert recorded_kinds(session, notices.PICTURE_FILE_MISSING) == [
        notices.PICTURE_FILE_MISSING.name
    ]
    # Gone once, it stays out: the next turn leaves the conversation as it is.
    made, later = _turn(session, history)
    assert not made
    assert later == sent
