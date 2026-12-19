"""draw_product_shots (#1559, spec #1688 part 16): an ad's product shots, each drawn alone at
full size with the product bare and whole, then what touches it added in a second picture edit,
plus the look line; no wide guide picture. A bad shot is redone alone. Outside services faked."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from django.db.models import F
from rest_framework.test import APIClient

from adforge import file_store
from agents import one_agent_scenes, product_shots, tasks
from agents.loop import Refused
from agents.models import ToolCall
from agents.one_agent_scenes import NONE_IN_VIEW
from agents.producer import PRODUCER
from agents.replan_go import MAKING_A_REPLAN
from agents.scene_agent import page_views
from agents.scene_prompts import PRODUCT_DESIGN_LINE
from bench.redo import redo as redo_on_bench
from chat.models import Session
from gateway import catalog
from gateway.fake import FakeModel, turn
from gateway.types import BlockedBySafetyFilter, StepFinished, UnusableReply
from jobs import body_measure, notices, product_edges, product_look
from jobs.as_the_product import LINE as PRODUCT_LINE
from jobs.library import PagePhoto, PictureLabel, Side, add_to_library
from jobs.models import (
    Job,
    LibraryItem,
    ProducedItem,
    Product,
    Scene,
    SceneAgentRun,
    SceneStep,
)
from jobs.picture_rules import BEFORE_FILM_FACT

from .conftest import (
    LOOK_WRITTEN,
    MUG_FRONT,
    MUG_SIDE,
    HeldSteps,
    WorkerStopped,
    handoffs,
    recorded,
    results_of,
)
from .test_one_agent_film import film
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

PEOPLE = "No people. A pale wooden windowsill in soft morning light."
SIZE = "about 10 cm tall, about the height of a hand; the whole mug shows"


@pytest.fixture
def six_scenes(session_id: str, fake_model: FakeModel) -> None:
    """An ad planned with six product scenes and two real photos of the product."""
    job = Job.start(Session.objects.get(pk=session_id))
    job.product.product_name = "Stoneware mug"
    job.product.save(update_fields=["product_name"])
    photos: tuple[tuple[Side, bytes], ...] = (("front", MUG_FRONT), ("side", MUG_SIDE))
    for number, (side, data) in enumerate(photos, 1):
        file = file_store.save(f"mug-{side}.png", data)
        job.product.photos.create(position=number, file=file)
        label = PictureLabel(
            kind="side", side=side, alone="yes", colour="green", label=f"The mug from the {side}."
        )
        add_to_library(job, file, label, PagePhoto(photo=number))
    job.status = Job.Status.PLANNED
    job.product_photos = [1]
    job.save(update_fields=["status", "product_photos"])
    for number in range(1, 7):
        job.scenes.create(
            number=number,
            kind=Scene.Kind.BROLL,
            shows=f"The mug, shot {number}.",
            line="Look at the details.",
            on_screen="product",
            starts_from="drawn",
            sound="voice_over",
            seconds=5,
            saved_person_in_shot=False,
        )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    # The drawing and redo reference tests use a close-up whose edge can't be painted around.
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": ["right"], "whole_product": False}
    )


def shot(scene: int, **details: Any) -> dict[str, Any]:
    return {
        "scene": scene,
        "description": f"Shot {scene}: the mug alone on the sill, close, handle to the right.",
        "real_size": SIZE,
        "product_words": NONE_IN_VIEW,
        "on_product": "nothing",
        # Fix 9: every drawn product shot names its one shop photo.
        "photo_this_way": 1,
        **details,
    }


def shots(*scenes: int, **details: Any) -> tuple[str, dict[str, Any]]:
    return "draw_product_shots", {
        "people_place_light": PEOPLE,
        "shots": [shot(scene) for scene in scenes],
        **details,
    }


def redo(*changes: tuple[int, str]) -> tuple[str, dict[str, Any]]:
    return "draw_product_shots", {
        "people_place_light": PEOPLE,
        "redo": [{"scene": scene, "change": change} for scene, change in changes],
    }


def drawn(fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, *calls: Any) -> None:
    fake_model.respond("produce", turn(calls=list(calls)))
    say("Draw the product shots.")
    steps.run_held()


def start_shots(arguments: dict[str, Any]) -> str:
    job = Job.objects.get()
    session = job.session
    assert session is not None
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="draw_product_shots",
        call_id="test-product-shots",
        arguments=arguments,
    )
    return product_shots.DrawProductShots.model_validate(arguments).run(call)


def add_back_photo() -> str:
    job = Job.objects.get()
    back = file_store.save("mug-back.png", MUG_FRONT)
    job.product.photos.create(position=3, file=back)
    add_to_library(
        job,
        back,
        PictureLabel(kind="side", side="back", alone="yes", colour="green", label="The back."),
        PagePhoto(photo=3),
    )
    return back


def sizes(fake_model: FakeModel, purpose: str) -> list[str]:
    return [size for asked, size in fake_model.edits_asked if asked == purpose]


def starting_pictures() -> dict[int, ProducedItem]:
    return {
        item.scene.number: item  # type: ignore[union-attr]
        for item in ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
        .select_related("scene")
        .order_by("pk")
    }


def sent_record(picture: ProducedItem) -> dict[str, Any]:
    assert picture.sent is not None
    return dict(picture.sent)


def form(picture: ProducedItem) -> dict[str, Any]:
    return dict(sent_record(picture)["form"])


def bare_key(picture: ProducedItem) -> str:
    return str(form(picture)["bare_first"]["bare_key"])


HAND = "A hand holds the mug by its handle."
LEMON = "A slice of lemon rests on the rim."


def touched(*on: str) -> tuple[str, dict[str, Any]]:
    """Shots 1, 2, ... with these on_product words."""
    return "draw_product_shots", {
        "people_place_light": PEOPLE,
        "shots": [shot(scene, on_product=words) for scene, words in enumerate(on, 1)],
    }


# --- One call: each shot bare first, then what touches it added -------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_each_shot_is_drawn_bare_then_what_touches_it_is_added_with_no_wide_picture(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, touched(HAND, "nothing", LEMON))

    assert {purpose for purpose, _ in fake_model.edits_asked} == {
        product_shots.SHOT_PURPOSE,
        product_shots.ADD_PURPOSE,
    }
    firsts = handoffs(product_shots.SHOT_PURPOSE)
    assert sizes(fake_model, product_shots.SHOT_PURPOSE) == ["1152x2048"] * 3
    for request in firsts:
        assert product_shots.BARE_LINE in request["prompt"].splitlines()
        assert "guide for this shot" not in request["prompt"]
        assert HAND not in request["prompt"] and LEMON not in request["prompt"]
        assert set(request["details"]) >= {"group", "scene"}
        assert not {"panel_key", "wide_key", "panel_index"} & set(request["details"])
    assert len({request["details"]["group"] for request in firsts}) == 1
    adds = handoffs(product_shots.ADD_PURPOSE)
    assert [add["details"]["scene"] for add in adds] == [1, 3]
    real = [LibraryItem.objects.get(number=1).file]
    look = product_look.DRAWING_LINE.format(look=Product.objects.get().product_look)
    pictures = starting_pictures()
    assert sorted(pictures) == [1, 2, 3]
    assert len(handoffs("check_scene_picture")) == 3
    for add, words in zip(adds, (HAND, LEMON), strict=True):
        scene = add["details"]["scene"]
        assert add["pictures"][0] == add["details"]["bare_key"] == bare_key(pictures[scene])
        assert add["pictures"][1:] == real
        assert 1 <= len(add["pictures"][1:]) <= product_shots.ADD_PHOTOS
        lines = add["prompt"].splitlines()
        assert lines[0] == product_shots.ADD_KEEP_LINE
        assert lines[1] == f"Add only this: {words}"
        assert lines[2] == product_shots.ADD_PHOTO_LINE.format(number=2)
        assert add["prompt"].rstrip().endswith(f"{look}\n{PRODUCT_DESIGN_LINE}")
        assert add["details"]["group"] == firsts[0]["details"]["group"]
        assert pictures[scene].file != bare_key(pictures[scene])
        assert form(pictures[scene])["bare_first"]["on_product"] == words
    assert pictures[2].file == bare_key(pictures[2])
    assert form(pictures[2])["bare_first"]["on_product"] == "nothing"
    for picture in pictures.values():
        sent = {photo["file"] for photo in sent_record(picture)["photos"]}
        assert bare_key(picture) not in sent
        assert set(form(picture)["wide"]) == {"group", "index", "redo_change"}
    # The saved request holds call 1's words, then call 2's.
    first_saved = pictures[1].text
    assert (
        first_saved == f"{firsts[0]['prompt']}\n\n{product_shots.THEN_EDITED}\n{adds[0]['prompt']}"
    )
    assert pictures[2].text == firsts[1]["prompt"]


@pytest.mark.usefixtures("six_scenes")
def test_call_one_sends_the_product_photos_then_the_owners_photo_with_no_panel_between(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    Scene.objects.filter(number=1).update(scene_pictures=[{"number": 2, "for": "content"}])
    Scene.objects.filter(number=2).update(photo_this_way="none")
    back = add_back_photo()
    Scene.objects.filter(number=3).update(
        photo_this_way="2", scene_pictures=[{"number": 3, "for": "content"}]
    )
    fake_model.answer_unscripted(
        product_look.PURPOSE, lambda _: {**LOOK_WRITTEN, "longest_side_mm": 100}
    )
    drawn(
        fake_model,
        say,
        steps,
        shots(
            shots=[shot(1), shot(2, photo_this_way=999), shot(3, photo_this_way=1, on_product=HAND)]
        ),
    )

    look = product_look.DRAWING_LINE.format(look=Product.objects.get().product_look)
    real = LibraryItem.objects.get(number=1).file
    side = LibraryItem.objects.get(number=2).file
    first, second, from_photo = handoffs(product_shots.SHOT_PURPOSE)
    assert first["pictures"][:2] == [real, side]
    lines = first["prompt"].splitlines()
    assert lines[0].startswith("Image 1:") and PRODUCT_LINE in lines[0]
    assert lines[1].startswith("Image 2:")
    words = lines[2:]
    assert words[0] == "Draw this one shot as one complete, sharp vertical phone photo."
    assert words[1] == f"People, place and light: {PEOPLE}"
    assert words[2].startswith("This shot: Shot 1:")
    assert words[3] == product_shots.BARE_LINE
    assert words[4] == f"Real size in this shot: {SIZE}"
    assert first["prompt"].rstrip().endswith(f"{look}\n{PRODUCT_DESIGN_LINE}")
    assert side not in second["pictures"]
    assert not handoffs(product_shots.ADD_PURPOSE)
    assert side in {photo["file"] for photo in sent_record(starting_pictures()[1])["photos"]}
    assert from_photo["pictures"][:3] == [side, real, back]
    assert from_photo["prompt"].splitlines()[:2] == [
        product_shots.START_PHOTO_LINE,
        f"Image 2: {PRODUCT_LINE}",
    ]
    assert from_photo["prompt"].splitlines()[2].startswith("Image 3:")
    assert product_shots.BARE_LINE not in from_photo["prompt"].splitlines()
    assert product_shots.START_PHOTO_MOMENT in from_photo["prompt"].splitlines()
    assert (
        product_shots.ON_PRODUCT_LINE.format(on_product=HAND) in from_photo["prompt"].splitlines()
    )
    assert form(starting_pictures()[3])["start_from"] == 2
    assert Scene.objects.get(number=3).photo_this_way == "2"
    sent = sent_record(starting_pictures()[3])
    fallback = one_agent_scenes.CUT_NOT_LAID.format(
        scene=3, photo=2, why="cuts the product off (right)", whole=""
    )
    assert fallback in sent["code_changes"]
    assert any(
        warning["kind"] == notices.CUT_OFF_NOT_DRAWN_AROUND.name and warning["text"] == fallback
        for warning in notices.warnings_for_ad(Job.objects.get())
    )
    assert sent["photos"][0]["file"] == side
    assert len(handoffs(body_measure.PURPOSE)) == 2
    assert (
        product_shots.START_PHOTO_LEFT_OUT.format(
            scene=2, photo=999, why=product_shots.START_PHOTO_UNAVAILABLE
        )
        in results_of("draw_product_shots")[0]
    )
    assert any(
        warning["kind"] == notices.SHOT_START_PHOTO_LEFT_OUT.name
        for warning in notices.warnings_for_ad(Job.objects.get())
    )


@pytest.mark.parametrize(
    ("most", "start_photo", "other", "drawn_ok"),
    [(2, "", 2, True), (1, "", 2, False), (2, "2", 3, False), (2, "2", 2, True)],
)
@pytest.mark.usefixtures("six_scenes")
def test_the_reference_limit_counts_no_panel(
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
    most: int,
    start_photo: str,
    other: int,
    drawn_ok: bool,
) -> None:
    """The owner's photo and product photo take two slots. The start photo takes one more."""
    if other == 3:
        add_back_photo()
    monkeypatch.setattr(page_views, "MOST_PICTURES", most)
    Scene.objects.filter(number=1).update(
        photo_this_way=start_photo, scene_pictures=[{"number": other, "for": "content"}]
    )
    if drawn_ok:
        start_shots(shots(1)[1])
        steps.run_held()
        assert sorted(starting_pictures()) == [1]
        [request] = handoffs(product_shots.SHOT_PURPOSE)
        assert len(request["pictures"]) == len(set(request["pictures"])) == 2
        return
    with pytest.raises(Refused, match=f"The picture model takes at most {most} reference photos"):
        start_shots(shots(1)[1])
    assert not SceneStep.objects.exists()
    assert not handoffs(product_shots.SHOT_PURPOSE)


@pytest.mark.parametrize("extra", ["piece", "part"])
@pytest.mark.usefixtures("six_scenes")
def test_a_sourced_shot_reserves_space_for_its_product_evidence(
    monkeypatch: pytest.MonkeyPatch, extra: str
) -> None:
    monkeypatch.setattr(page_views, "MOST_PICTURES", 2)
    Scene.objects.filter(number=1).update(photo_this_way="2")
    if extra == "piece":
        add_back_photo()
        given = shot(1, product_photo=3)
    else:
        Scene.objects.filter(number=1).update(
            owner_part={"what": "Lid", "source": "invented", "looks": "A flat green lid."},
        )
        given = shot(1)

    with pytest.raises(Refused, match="The picture model takes at most 2 reference photos"):
        start_shots(shots(shots=[given])[1])
    assert not SceneStep.objects.exists()
    assert not handoffs(product_shots.SHOT_PURPOSE)


@pytest.mark.usefixtures("six_scenes")
def test_six_shots_are_one_group_each_drawn_on_its_own(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2, 3, 4, 5, 6))

    firsts = handoffs(product_shots.SHOT_PURPOSE)
    assert len(firsts) == 6
    assert len({request["details"]["group"] for request in firsts}) == 1
    pictures = starting_pictures()
    assert sorted(pictures) == [1, 2, 3, 4, 5, 6]
    assert [form(pictures[n])["wide"]["index"] for n in range(1, 7)] == [0, 1, 2, 3, 4, 5]


@pytest.mark.parametrize(
    "words",
    [
        '"nothing"',
        "'Nothing.'",
        "\u201cnone\u201d.",
        "\u2018n/a.\u2019",
        '"Nothing touches it".',
        "nothing",
        "Nothing.",
        "  NONE ",
        "no",
        "N/A",
        "Nothing touches it.",
        "nothing on it",
        "",
    ],
)
def test_nothing_on_the_product_makes_no_second_call(words: str) -> None:
    assert not product_shots.adds_on_product(words)


@pytest.mark.parametrize(
    "words", [HAND, "Nothing touches the box. A hand holds a slice.", "nothing..", "a lid"]
)
def test_anything_else_on_the_product_is_added(words: str) -> None:
    assert product_shots.adds_on_product(words)


@pytest.mark.parametrize("words", ["Nothing.", "none", "N/A", '"nothing"'])
@pytest.mark.usefixtures("six_scenes")
def test_a_shot_with_nothing_on_the_product_is_drawn_in_one_call(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, words: str
) -> None:
    drawn(fake_model, say, steps, touched(words, "Nothing touches the box. A hand holds a slice."))

    assert [add["details"]["scene"] for add in handoffs(product_shots.ADD_PURPOSE)] == [2]
    assert sorted(starting_pictures()) == [1, 2]


# --- The Producer gets each shot as a drawn picture -------------------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_the_producer_sees_each_shot_with_its_findings_and_films_it(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": [], "whole_product": True}
    )
    Scene.objects.filter(number=1).update(photo_this_way="2")
    drawn(
        fake_model,
        say,
        steps,
        shots(shots=[shot(1, photo_this_way=1, on_product=HAND), shot(2)]),
    )
    first = starting_pictures()[1]
    assert form(first)["how"] == "drawn_around"
    assert form(first)["real_photo"] == 2
    assert form(first)["by_default"] is True
    [widened] = handoffs("draw_around_real_photo")
    assert shot(1)["description"] in widened["prompt"]
    assert PEOPLE in widened["prompt"]
    [second] = handoffs(product_shots.SHOT_PURPOSE)
    assert first.file in second["pictures"]
    assert Scene.objects.get(number=1).photo_this_way == "2"
    fake_model.respond("produce", turn(calls=[film(1)]))
    say("Film the first shot.")

    seen = [
        event
        for event in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(event, StepFinished) and "starting picture is ready" in event.text
    ]
    assert len(seen) == 2
    assert one_agent_scenes.KEPT_AROUND.format(scene=1, photo=2) in seen[0].text
    assert (
        one_agent_scenes.AROUND_IGNORED.format(boxes="on_product, real_size", scene=1)
        in seen[0].text
    )
    assert all("Starting picture" in event.text and event.pictures for event in seen)
    assert SIZE in seen[1].text
    assert all(event.text.endswith(BEFORE_FILM_FACT) for event in seen)
    [answer] = results_of("film")
    assert answer.startswith("Started"), answer
    [call] = results_of("draw_product_shots")
    assert "Started scenes 1, 2" in call
    assert one_agent_scenes.PLAN_KEPT.format(scene=1, photo=2) in call

    Scene.objects.filter(number=2).update(photo_this_way="2")
    fake_model.respond("produce", turn(calls=[redo((2, "Leave more space above the mug."))]))
    say("Redo the second shot.")
    # Run only the redo while the first shot's clip is still queued.
    [_, redo_step] = steps.held
    steps.held.remove(redo_step)
    tasks.run_scene_step(redo_step)
    assert form(starting_pictures()[2])["real_photo"] == 2
    assert "Leave more space above the mug." in handoffs("draw_around_real_photo")[-1]["prompt"]


@pytest.mark.usefixtures("six_scenes")
def test_the_producers_conversation_holds_only_its_own_call(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    fake_model.respond("produce", turn(says="Both shots are drawn."))
    say("How are they?")

    used = [
        getattr(event, "tool", None) for event in fake_model.turns_taken[-1].handoff.conversation
    ]
    assert used.count("draw_product_shots") == 1
    assert product_shots.SHOT_TOOL not in used


# --- A bad shot redone alone ------------------------------------------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_a_redo_draws_only_that_shot_again_bare_with_the_change_then_adds_again(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, touched("nothing", HAND, "nothing"))
    before = starting_pictures()

    drawn(fake_model, say, steps, redo((2, "Turn the handle to the left.")))

    *_, again = handoffs(product_shots.SHOT_PURPOSE)
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 4
    assert again["details"]["scene"] == 2
    change = product_shots.REDO_CHANGE_LINE.format(change="Turn the handle to the left.")
    assert change in again["prompt"].splitlines()
    assert product_shots.BARE_LINE in again["prompt"]
    first_add, second_add = handoffs(product_shots.ADD_PURPOSE)
    after = starting_pictures()
    assert second_add["pictures"][0] == bare_key(after[2]) != first_add["pictures"][0]
    assert f"Add only this: {HAND}" in second_add["prompt"]
    assert after[2].pk != before[2].pk
    assert form(after[2])["wide"]["redo_change"] == "Turn the handle to the left."
    assert after[1].pk == before[1].pk and after[3].pk == before[3].pk

    drawn(
        fake_model,
        say,
        steps,
        ("draw_product_shots", {"redo": [{"scene": 2, "change": "Lift it.", "photo_this_way": 2}]}),
    )

    *_, from_photo = handoffs(product_shots.SHOT_PURPOSE)
    assert from_photo["pictures"][0] == LibraryItem.objects.get(number=2).file
    assert product_shots.START_PHOTO_REDO_CHANGE.format(change="Lift it.") in from_photo["prompt"]
    assert product_shots.REDO_CHANGE_LINE.format(change="Lift it.") not in from_photo["prompt"]
    assert len(handoffs(product_shots.ADD_PURPOSE)) == 2
    assert form(starting_pictures()[2])["start_from"] == 2
    assert Scene.objects.get(number=2).photo_this_way == "2"

    ask = "Keep the mug upright and move it to the middle."
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "file_scene_change",
                    {
                        "scene": 2,
                        "instruction": ask,
                        "quotes": [ask],
                        "new_asked_change": ask,
                        "product_looks_wrong": False,
                    },
                ),
                redo((2, ask)),
                (
                    "draw_product_shots",
                    {
                        "redo": [
                            {"scene": 2, "change": ask, "same_picture_reason": "The pose fits."}
                        ]
                    },
                ),
            ]
        ),
    )
    say(ask)

    refused, started = results_of("draw_product_shots")[-2:]
    assert product_shots.SAME_PICTURE_REASON_BLANK.format(scene=2, photo=2) in refused
    refused_call = ToolCall.objects.filter(
        tool="draw_product_shots", result__startswith="Refused"
    ).get()
    assert refused_call.form_version == product_shots.DRAW_AROUND_FORM_VERSION
    assert refused_call.arguments["redo"] == [{"scene": 2, "change": ask}]
    assert started.startswith("Started scenes 2")
    assert len(steps.held) == 1
    steps.run_held()
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 6
    assert form(starting_pictures()[2])["start_from"] == 2


@pytest.mark.usefixtures("six_scenes")
def test_the_bench_can_redo_a_saved_product_shot(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    session_id: str,
    tmp_path: Path,
) -> None:
    drawn(fake_model, say, steps, shots(shots=[shot(1, photo_this_way=2, on_product=HAND)]))

    _, run, _ = redo_on_bench(
        session_id, ad=1, scene=1, what="picture", label="from-photo", times=1, out=tmp_path
    )

    [item] = run.items
    assert item.error is None
    assert item.same_as_saved is True


@pytest.mark.usefixtures("six_scenes")
def test_a_redo_straight_after_the_call_is_not_refused_for_a_wide_picture(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.respond("produce", turn(calls=[shots(1, 2)]))
    say("Draw the product shots.")
    fake_model.respond("produce", turn(calls=[redo((1, "Lift it."))]))
    say("Redo the first.")

    *_, answer = results_of("draw_product_shots")
    # Refused only because scene 1's first draw is still running, never for a wide picture.
    assert "wide picture" not in answer and "isn't drawn yet" not in answer
    assert "already has work in progress" in answer
    steps.run_held()
    drawn(fake_model, say, steps, redo((1, "Lift it.")))
    assert results_of("draw_product_shots")[-1].startswith("Started scenes 1")


@pytest.mark.usefixtures("six_scenes")
def test_a_redo_naming_scenes_of_two_calls_is_refused(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    drawn(fake_model, say, steps, shots(3))
    drawn(fake_model, say, steps, redo((1, "Lift it."), (3, "Lift it.")))

    *_, answer = results_of("draw_product_shots")
    assert product_shots.NO_WIDE.format(scenes="1, 3") in answer
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 3


@pytest.mark.usefixtures("six_scenes")
def test_a_redo_of_a_shot_saved_before_the_box_draws_in_one_call(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, touched(HAND, HAND))
    # As saved before on_product existed: the group's shots carry no such box.
    for child in ToolCall.objects.filter(tool=product_shots.SHOT_TOOL):
        for each in child.arguments["wide"]["shots"]:
            each.pop("on_product")
        child.save(update_fields=["arguments"])
    adds = len(handoffs(product_shots.ADD_PURPOSE))

    drawn(fake_model, say, steps, redo((2, "Lift it.")))

    assert len(handoffs(product_shots.ADD_PURPOSE)) == adds
    *_, again = handoffs(product_shots.SHOT_PURPOSE)
    assert product_shots.BARE_LINE in again["prompt"]
    picture = starting_pictures()[2]
    assert picture.file == bare_key(picture)
    assert form(picture)["bare_first"]["on_product"] == ""


@pytest.mark.usefixtures("six_scenes")
def test_restarting_an_old_product_shot_call_keeps_its_saved_source_choice(
    fake_model: FakeModel, steps: HeldSteps
) -> None:
    job = Job.objects.get()
    job.scenes.filter(number=1).update(photo_this_way="2")
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": [], "whole_product": True}
    )
    _, arguments = shots(shots=[shot(1, photo_this_way=1)])
    assert job.session is not None
    call = ToolCall.objects.create(
        session=job.session,
        job=job,
        agent="producer",
        tool="draw_product_shots",
        call_id="pre-draw-around-call",
        arguments=arguments,
        form_version=product_shots.SAME_PICTURE_REASON_FORM_VERSION,
    )
    product_shots.DrawProductShots.model_validate(arguments, context={"restarted": True}).run(call)
    steps.run_held()

    [ordinary] = handoffs(product_shots.SHOT_PURPOSE)
    assert ordinary["details"]["start_from"] == 1
    assert not handoffs("draw_around_real_photo")


# --- Call 2 refused, or picked up after a restart ----------------------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_an_add_call_the_safety_filter_refuses_refuses_the_shot_and_is_asked_once(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
) -> None:
    fake_model.respond(product_shots.ADD_PURPOSE, BlockedBySafetyFilter("content_policy"))
    drawn(fake_model, say, steps, touched(HAND))

    [step] = SceneStep.objects.filter(tool_call__tool=product_shots.SHOT_TOOL)
    refused = product_shots.ADD_REFUSED.format(scene=1)
    assert refused in step.result
    assert BEFORE_FILM_FACT not in step.result
    assert not starting_pictures()
    assert (
        "problem",
        notices.refused_by_the_filter(
            "the scene's bare picture", "nothing was added to the product"
        ),
    ) in recorded(api, session_id)
    assert len(handoffs(product_shots.ADD_PURPOSE)) == 1

    # The step run again asks nothing again.
    SceneStep.objects.filter(pk=step.pk).update(status=SceneStep.Status.RUNNING)
    with pytest.raises(Refused) as again:
        product_shots.draw_shot(SceneStep.objects.get(pk=step.pk))
    assert str(again.value) == refused
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 1
    assert len(handoffs(product_shots.ADD_PURPOSE)) == 1


@pytest.mark.usefixtures("six_scenes")
def test_a_run_picked_up_after_call_one_asks_only_call_two(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_add = product_shots._add_on_product
    stops = [WorkerStopped()]

    def stopping(*arguments: Any) -> tuple[str, str]:
        if stops:
            raise stops.pop()
        return real_add(*arguments)

    monkeypatch.setattr(product_shots, "_add_on_product", stopping)
    fake_model.respond("produce", turn(calls=[touched(HAND)]))
    say("Draw the product shots.")
    with pytest.raises(WorkerStopped):
        steps.run_next()
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 1

    tasks.carry_on_after_the_worker_starts()
    steps.run_held()

    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 1
    assert len(handoffs(product_shots.ADD_PURPOSE)) == 1
    picture = starting_pictures()[1]
    assert picture.file != bare_key(picture)


@pytest.mark.usefixtures("six_scenes")
def test_one_draw_of_two_calls_counts_as_one_starting_picture_try(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, touched(HAND))

    [step] = SceneStep.objects.filter(tool_call__tool=product_shots.SHOT_TOOL)
    run = step.tool_call.scene_run
    assert run is not None and run.starting_pictures == 1


# --- What is refused, with a plain line -------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "says"),
    [
        ({"people_place_light": PEOPLE}, "either shots"),
        (
            {
                "people_place_light": PEOPLE,
                "shots": [shot(1)],
                "redo": [{"scene": 1, "change": "x"}],
            },
            "either shots",
        ),
        ({"people_place_light": " ", "shots": [shot(1), shot(2)]}, "people_place_light"),
        ({"people_place_light": PEOPLE, "shots": [shot(1, description=" "), shot(2)]}, "Scene 1"),
        ({"people_place_light": PEOPLE, "shots": [shot(1), shot(2, real_size="")]}, "Scene 2"),
        ({"people_place_light": PEOPLE, "shots": [shot(1), shot(1)]}, "once"),
        (
            {"people_place_light": PEOPLE, "redo": [{"scene": 1, "change": "Lift it."}]},
            product_shots.NO_WIDE.format(scenes="1"),
        ),
        (
            {
                "people_place_light": PEOPLE,
                "shots": [shot(1), shot(2, on_product="  "), shot(3)],
            },
            product_shots.BLANK_ON_PRODUCT.format(scene=2),
        ),
        (
            {
                "people_place_light": PEOPLE,
                "shots": [shot(1), {k: v for k, v in shot(2).items() if k != "on_product"}],
            },
            product_shots.BLANK_ON_PRODUCT.format(scene=2),
        ),
    ],
)
@pytest.mark.usefixtures("six_scenes")
def test_a_contradictory_or_blank_call_is_refused_with_a_plain_line(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    arguments: dict[str, Any],
    says: str,
) -> None:
    drawn(fake_model, say, steps, ("draw_product_shots", arguments))

    [answer] = results_of("draw_product_shots")
    assert says in answer
    assert not steps.held
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()
    assert not ToolCall.objects.filter(tool=product_shots.SHOT_TOOL).exists()
    assert not fake_model.edits_asked


@pytest.mark.usefixtures("six_scenes")
def test_a_blank_change_is_refused(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.respond("produce", turn(calls=[shots(1, 2)]))
    say("Draw the product shots.")
    fake_model.respond("produce", turn(calls=[redo((1, " "))]))
    say("Redo the first.")

    [blank] = results_of("draw_product_shots")[1:]
    assert "change" in blank


@pytest.mark.usefixtures("six_scenes")
def test_a_scene_whose_starting_picture_tries_are_used_up_is_refused_as_a_drawing_is(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    SceneAgentRun.objects.update(starting_pictures=F("starting_picture_limit"))

    drawn(fake_model, say, steps, redo((1, "Lift it.")))

    *_, answer = results_of("draw_product_shots")
    assert "starting-picture tries of this run have been used" in answer
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 2


# --- A set of different pieces; the look line --------------------------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_a_shot_naming_a_pieces_photo_sends_that_photo_as_the_product(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(
        fake_model,
        say,
        steps,
        (
            "draw_product_shots",
            {"people_place_light": PEOPLE, "shots": [shot(1), shot(2, product_photo=2)]},
        ),
    )

    side = LibraryItem.objects.get(number=2).file
    first, second = handoffs(product_shots.SHOT_PURPOSE)
    assert second["pictures"][0] == side
    assert product_shots.PIECE_LINE.format(what="shot", number=2) in second["prompt"]
    assert side not in first["pictures"]


@pytest.mark.usefixtures("six_scenes")
def test_with_a_failed_look_line_the_shots_are_drawn_without_it(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    def refuse(_: Any) -> dict[str, Any]:
        raise UnusableReply("The writer couldn't answer.", input_tokens=1, output_tokens=1)

    fake_model.answer_unscripted(product_look.PURPOSE, refuse)
    drawn(fake_model, say, steps, shots(1, 2))

    assert Product.objects.get().product_look_status == product_look.FAILED
    start = product_look.DRAWING_LINE.split("{", 1)[0]
    requests = [*handoffs(product_shots.SHOT_PURPOSE), *handoffs(product_shots.ADD_PURPOSE)]
    assert len(requests) == 2
    assert all(start not in each["prompt"] for each in requests)
    assert len(starting_pictures()) == 2


# --- What the Producer is told ----------------------------------------------------------------


def test_the_producer_has_the_tool_and_is_told_the_facts_with_their_reasons() -> None:
    tools = {tool.name: tool for tool in PRODUCER.tools}
    told = " ".join(str(tools["draw_product_shots"].__doc__).split())

    assert "draw_product_shots" in MAKING_A_REPLAN
    assert told == " ".join(product_shots.TOLD.split())
    assert "wide picture" not in told.replace("no wide guide picture", "")


def test_the_catalog_has_the_add_call_and_no_wide_picture_purpose() -> None:
    assert (
        catalog.MODEL_FOR_PURPOSE[product_shots.ADD_PURPOSE]
        == (catalog.MODEL_FOR_PURPOSE[product_shots.SHOT_PURPOSE])
    )
    assert catalog.MODEL_FOR_PURPOSE[product_shots.SHOT_PURPOSE] == "gpt-image-2.6-sunburst"
    assert "draw_product_shots" not in catalog.MODEL_FOR_PURPOSE


@pytest.mark.usefixtures("six_scenes")
def test_the_started_answer_says_the_product_is_drawn_bare(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))

    [answer] = results_of("draw_product_shots")
    assert answer.startswith(product_shots.STARTED.format(scenes="1, 2"))


@pytest.mark.usefixtures("six_scenes")
def test_a_pause_cancels_shots_not_yet_taken(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
) -> None:
    fake_model.respond("produce", turn(calls=[shots(1, 2)]))
    say("Draw the product shots.")
    assert len(steps.held) == 2

    api.post(f"/api/sessions/{session_id}/pause/")

    assert set(
        SceneStep.objects.filter(tool_call__tool=product_shots.SHOT_TOOL).values_list(
            "status", flat=True
        )
    ) == {SceneStep.Status.CANCELLED}


# --- A shot whose plan names the photo its real product comes from (#1656) ---------------------


@pytest.mark.usefixtures("six_scenes")
def test_one_shot_of_three_without_its_reason_refuses_the_whole_call_naming_that_scene(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    Scene.objects.filter(number=2).update(photo_showing_shot="1", draw_reason="")

    drawn(fake_model, say, steps, shots(1, 2, 3))

    (answer,) = results_of("draw_product_shots")
    assert answer.startswith(
        "Refused: Scene 2's plan puts the shop's real product in from library photo 1. Make it "
        "with use_shop_photo, library_item 1 and real_product_in_scene, or fill drawn_because "
        "with why this picture is drawn instead."
    )
    assert sizes(fake_model, product_shots.SHOT_PURPOSE) == []
    assert not ToolCall.objects.filter(tool=product_shots.SHOT_TOOL).exists()

    reason = "The shot sees the back of the mug."
    drawn(
        fake_model,
        say,
        steps,
        (
            "draw_product_shots",
            {
                "people_place_light": PEOPLE,
                "shots": [shot(1), shot(2, drawn_because=reason), shot(3)],
            },
        ),
    )

    assert set(starting_pictures()) == {1, 2, 3}


@pytest.mark.usefixtures("six_scenes")
def test_a_redo_of_a_shot_whose_plan_names_a_photo_needs_its_reason_too(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2, 3))
    before = starting_pictures()
    Scene.objects.filter(number=2).update(photo_showing_shot="1", draw_reason="")

    drawn(fake_model, say, steps, redo((2, "Turn the handle to the left.")))

    *_, refused = results_of("draw_product_shots")
    assert refused.startswith("Refused: Scene 2's plan puts the shop's real product in")
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 3

    drawn(
        fake_model,
        say,
        steps,
        (
            "draw_product_shots",
            {
                "people_place_light": PEOPLE,
                "redo": [
                    {
                        "scene": 2,
                        "change": "Turn the handle to the left.",
                        "drawn_because": "The handle side is not in any photo.",
                    }
                ],
            },
        ),
    )

    assert starting_pictures()[2].pk != before[2].pk


def test_the_shots_tool_tells_how_shots_stay_matched_and_asks_why_a_named_photo_is_drawn() -> None:
    tools = {tool.name: tool for tool in PRODUCER.tools}
    told = str(tools["draw_product_shots"].__doc__)
    assert f"{one_agent_scenes.MATCH_FACT} {one_agent_scenes.LOOK_FACT}" in told
    schema = product_shots.DrawProductShots.model_json_schema()["$defs"]
    for model in ("Shot", "Redo"):
        because = schema[model]["properties"]["drawn_because"]["description"]
        assert because == one_agent_scenes.DRAWN_BECAUSE_BOX
