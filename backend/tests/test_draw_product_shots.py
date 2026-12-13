"""draw_product_shots (#1559): an ad's product shots drawn first together in one wide guide
picture, then each at full size from the real photo first and its panel second, plus the look
line. A bad shot is redone alone from its same panel. Outside services faked."""

import io
from collections.abc import Callable
from typing import Any

import PIL.Image
import pytest
from django.db.models import F
from rest_framework.test import APIClient

from adforge import file_store
from agents import one_agent_scenes, product_shots
from agents.models import ToolCall
from agents.one_agent_scenes import NONE_IN_VIEW
from agents.producer import PRODUCER
from agents.replan_go import MAKING_A_REPLAN
from agents.scene_prompts import PRODUCT_DESIGN_LINE
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.types import BlockedBySafetyFilter, StepFinished, UnusableReply
from jobs import product_look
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
from jobs.plan_form import PHOTO_DETAIL_FACT

from .conftest import MUG_FRONT, MUG_SIDE, HeldSteps, handoffs, results_of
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


def shot(scene: int, **details: Any) -> dict[str, Any]:
    return {
        "scene": scene,
        "description": f"Shot {scene}: the mug alone on the sill, close, handle to the right.",
        "real_size": SIZE,
        "product_words": NONE_IN_VIEW,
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


def wide_of(width: int, height: int) -> Callable[[Any], bytes]:
    def drawing(_pictures: Any) -> bytes:
        made = io.BytesIO()
        PIL.Image.new("RGB", (width, height), (200, 10, 10)).save(made, format="PNG")
        return made.getvalue()

    return drawing


def size_of(key: str) -> tuple[int, int]:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as picture:
        return picture.size


# --- One call: one wide guide picture, then each shot at full size ----------------------------


@pytest.mark.usefixtures("six_scenes")
def test_four_shots_draw_one_wide_guide_then_four_checked_full_size_starting_pictures(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2, 3, 4))

    assert sizes(fake_model, product_shots.WIDE_PURPOSE) == ["3840x1712"]
    assert sizes(fake_model, product_shots.SHOT_PURPOSE) == ["1152x2048"] * 4
    pictures = starting_pictures()
    assert sorted(pictures) == [1, 2, 3, 4]
    assert len(handoffs("check_scene_picture")) == 4
    [wide] = handoffs(product_shots.WIDE_PURPOSE)
    wide_key = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).values_list(
        "sent__form__wide__key", flat=True
    )
    assert set(wide_key) == {
        product_shots.drawn_wide(wide["details"]["group"]),
    }
    assert all(item.file not in set(wide_key) for item in pictures.values())
    assert not LibraryItem.objects.filter(file__in=set(wide_key)).exists()
    assert wide["details"]["scenes"] == [1, 2, 3, 4]
    assert PEOPLE in wide["prompt"]


@pytest.mark.usefixtures("six_scenes")
def test_each_full_size_shot_sends_the_real_photo_first_and_its_uncut_panel_second(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.draws(product_shots.WIDE_PURPOSE, wide_of(400, 300))
    drawn(fake_model, say, steps, shots(1, 2, 3, 4))

    look = product_look.DRAWING_LINE.format(look=Product.objects.get().product_look)
    real = LibraryItem.objects.get(number=1).file
    for index, request in enumerate(handoffs(product_shots.SHOT_PURPOSE)):
        first, panel, *_ = request["pictures"]
        assert first == real
        width, height = size_of(panel)
        assert height == 300 and 90 <= width <= 100
        lines = request["prompt"].splitlines()
        assert lines[0].startswith("Image 1:") and PRODUCT_LINE in lines[0]
        assert lines[1] == product_shots.PANEL_LINE.format(number=2)
        assert request["prompt"].rstrip().endswith(f"{look}\n{PRODUCT_DESIGN_LINE}")
        assert request["details"]["panel_index"] == index
    pictures = starting_pictures()
    assert [form(pictures[n])["wide"]["index"] for n in (1, 2, 3, 4)] == [0, 1, 2, 3]
    assert {form(pictures[n])["wide"]["panels"] for n in (1, 2, 3, 4)} == {4}
    # The panel is kept in the picture's form, never among its sent photos.
    for picture in pictures.values():
        assert form(picture)["wide"]["panel_key"] not in {
            photo["file"] for photo in sent_record(picture)["photos"]
        }


@pytest.mark.parametrize(("count", "size"), [(2, "2304x2048"), (3, "3456x2048")])
@pytest.mark.usefixtures("six_scenes")
def test_two_and_three_shots_draw_a_wide_picture_of_their_own_size(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, count: int, size: str
) -> None:
    drawn(fake_model, say, steps, shots(*range(1, count + 1)))

    assert sizes(fake_model, product_shots.WIDE_PURPOSE) == [size]
    assert len(starting_pictures()) == count


@pytest.mark.usefixtures("six_scenes")
def test_six_shots_draw_two_wide_pictures_the_second_guided_by_the_first(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2, 3, 4, 5, 6))

    assert sizes(fake_model, product_shots.WIDE_PURPOSE) == ["3840x1712", "2304x2048"]
    first, second = handoffs(product_shots.WIDE_PURPOSE)
    first_key = product_shots.drawn_wide(first["details"]["group"])
    assert second["pictures"][-1] == first_key
    assert product_shots.GUIDE_LINE.format(number=len(second["pictures"])) in second["prompt"]
    assert first_key not in first["pictures"]
    assert sorted(starting_pictures()) == [1, 2, 3, 4, 5, 6]


# --- The Producer gets each shot as a drawn picture -------------------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_the_producer_sees_each_shot_with_its_findings_and_films_it(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    fake_model.respond("produce", turn(calls=[film(1)]))
    say("Film the first shot.")

    seen = [
        event
        for event in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(event, StepFinished) and "starting picture is ready" in event.text
    ]
    assert len(seen) == 2
    assert all("Starting picture" in event.text and event.pictures for event in seen)
    assert all(SIZE in event.text for event in seen)
    [answer] = results_of("film")
    assert answer.startswith("Started"), answer
    [call] = results_of("draw_product_shots")
    assert "Started scenes 1, 2" in call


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
def test_a_redo_draws_only_that_shot_again_from_its_same_panel_with_the_change(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2, 3))
    before = starting_pictures()
    [first_two, *_] = handoffs(product_shots.SHOT_PURPOSE)[1:]

    drawn(fake_model, say, steps, redo((2, "Turn the handle to the left.")))

    assert len(handoffs(product_shots.WIDE_PURPOSE)) == 1
    *_, again = handoffs(product_shots.SHOT_PURPOSE)
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 4
    assert again["details"]["scene"] == 2
    assert again["pictures"][1] == first_two["pictures"][1]
    assert "Turn the handle to the left." in again["prompt"]
    assert (
        product_shots.CHANGE_LINE.format(change="Turn the handle to the left.") in again["prompt"]
    )
    after = starting_pictures()
    assert after[2].pk != before[2].pk
    assert form(after[2])["wide"]["redo_change"] == "Turn the handle to the left."
    assert after[1].pk == before[1].pk and after[3].pk == before[3].pk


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
        ({"people_place_light": PEOPLE, "redo": [{"scene": 1, "change": "Lift it."}]}, "wide"),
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


@pytest.mark.usefixtures("six_scenes")
def test_a_blank_change_and_a_redo_before_the_wide_picture_is_drawn_are_refused(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.respond("produce", turn(calls=[shots(1, 2)]))
    say("Draw the product shots.")
    fake_model.respond("produce", turn(calls=[redo((1, " "))]), turn(calls=[redo((1, "Lift it."))]))
    say("Redo the first.")
    say("Redo the first.")

    blank, not_drawn = results_of("draw_product_shots")[1:]
    assert "change" in blank
    assert "isn't drawn yet" in not_drawn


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
    [wide] = handoffs(product_shots.WIDE_PURPOSE)
    assert side in wide["pictures"]
    assert "Panel 2 (from the left)" in wide["prompt"]
    assert product_shots.PIECE_LINE.format(what="panel", number=2) in wide["prompt"]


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
    requests = [*handoffs(product_shots.WIDE_PURPOSE), *handoffs(product_shots.SHOT_PURPOSE)]
    assert len(requests) == 3
    assert all(start not in each["prompt"] for each in requests)
    assert len(starting_pictures()) == 2


@pytest.mark.usefixtures("six_scenes")
def test_the_owners_photo_for_a_scene_goes_after_the_panel(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    Scene.objects.filter(number=1).update(scene_pictures=[{"number": 2, "for": "content"}])
    drawn(fake_model, say, steps, shots(1, 2))

    side = LibraryItem.objects.get(number=2).file
    first, second = handoffs(product_shots.SHOT_PURPOSE)
    assert first["pictures"][2] == side
    assert first["prompt"].splitlines()[2].startswith("Image 3:")
    assert side not in second["pictures"]
    assert starting_pictures()[1].sent is not None


@pytest.mark.usefixtures("six_scenes")
def test_a_wide_picture_the_safety_filter_refuses_is_asked_once_for_its_shots(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.respond(product_shots.WIDE_PURPOSE, BlockedBySafetyFilter("content_policy"))
    drawn(fake_model, say, steps, shots(1, 2, 3, 4))

    assert len(handoffs(product_shots.WIDE_PURPOSE)) == 1
    assert not handoffs(product_shots.SHOT_PURPOSE)
    failed = SceneStep.objects.filter(tool_call__tool=product_shots.SHOT_TOOL)
    assert failed.count() == 4
    assert all(product_shots.WIDE_REFUSED in step.result for step in failed)
    assert not starting_pictures()


# --- What the Producer is told ----------------------------------------------------------------


def test_the_producer_has_the_tool_and_is_told_the_facts_with_their_reasons() -> None:
    tools = {tool.name: tool for tool in PRODUCER.tools}
    told = " ".join(str(tools["draw_product_shots"].__doc__).split())

    assert "draw_product_shots" in MAKING_A_REPLAN
    for fact in (
        "keeps the people, clothes, room and light the same",
        "a panel filmed as it is comes out soft",
        "five or more",
        "different places",
        "draw_scene_picture",
        "redo",
    ):
        assert fact in told, fact


def test_the_api_gateway_asks_for_a_given_size(fake_model: FakeModel) -> None:
    from gateway.gateway import edit_picture

    key = file_store.save("x.png", MUG_FRONT)
    edit_picture(
        job=None, purpose=product_shots.WIDE_PURPOSE, prompt="p", pictures=[key], size="2304x2048"
    )

    assert sizes(fake_model, product_shots.WIDE_PURPOSE) == ["2304x2048"]
    [handoff] = handoffs(product_shots.WIDE_PURPOSE)
    assert handoff["size"] == "2304x2048"


def test_a_wide_picture_has_the_size_for_its_number_of_shots() -> None:
    assert [product_shots.wide_size(n) for n in (1, 2, 3, 4)] == [
        "1152x2048",
        "2304x2048",
        "3456x2048",
        "3840x1712",
    ]


def test_a_panel_is_cut_without_the_dividing_line_and_not_enlarged() -> None:
    made = io.BytesIO()
    PIL.Image.new("RGB", (400, 300), (1, 2, 3)).save(made, format="PNG")
    key = file_store.save("wide.png", made.getvalue())

    cut = [size_of(product_shots.cut_panel(key, 4, index)) for index in range(4)]

    assert all(height == 300 and 95 <= width < 100 for width, height in cut)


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
    assert sizes(fake_model, product_shots.WIDE_PURPOSE) == []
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
        assert because.endswith(PHOTO_DETAIL_FACT)
        assert because.startswith("Only when the scene's plan names a shop photo")
