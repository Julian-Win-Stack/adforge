"""The Producer sends page views and selected photos to the image model and picture check.

When the side picker fails, the drawing tools use the page's fallback views (#516, #525).
The tests run through the chat and fake outside services.
"""

from collections.abc import Callable
from typing import Any

import pytest

from agents.scene_agent import page_views, picture_check
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import cut_and_send
from jobs.library import LibraryEntry
from jobs.models import Job, ProducedItem, Scene

from .conftest import HeldSteps, handoffs, paid_for, recorded, results_of
from .library_photos import label, page_photo
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling, checked, instructed  # noqa: F401 (fixtures)
from .test_recolour import RECOLOUR_OK
from .test_scene_pictures import picture_checked  # noqa: F401 (a fixture)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("side_picker_refused"),
]

BACK_WORDS = "The mug from the back, a maker's stamp under the handle."
FRONT = {"library_item": 1, "take": "Copy the shape and glaze."}


@pytest.fixture
def ready(checked: None, picture_checked: None, fake_model: FakeModel) -> None:  # noqa: F811
    fake_model.answer_unscripted("produce", lambda _: turn())


def _draw(picks: list[dict[str, Any]] | None = None) -> tuple[str, dict[str, Any]]:
    return draw(
        2,
        description="Show the mug halfway through the pour, held by hands at a desk.",
        picks=[FRONT] if picks is None else picks,
    )


def _make(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    *calls: tuple[str, dict[str, Any]],
) -> None:
    for call in calls:
        calling(fake_model, say, call)
        assert results_of(call[0])[-1].startswith("Started"), results_of(call[0])
        steps.run_held()


def _checks() -> list[ModelCall]:
    return list(
        ModelCall.objects.filter(purpose="check_scene_picture").order_by("created_at", "pk")
    )


def test_a_back_view_the_agent_never_picked_reaches_the_image_model_and_the_check(
    fake_model: FakeModel,
    ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    job = Job.objects.get()
    colour = cut_and_send.planned_colour(job.scenes.get(number=2))
    back = page_photo(job, label("side", "back", colour, BACK_WORDS))
    _make(fake_model, steps, say, _draw())

    back_file = job.product.library.get(number=back).file
    [draw] = handoffs("draw_scene_picture")
    assert back_file in draw["pictures"]
    assert (
        f"an extra view of the product from its page: {BACK_WORDS[:-1]} (side: back). Take only "
        "its shape, parts and sides from it, never its colour."
    ) in draw["prompt"]
    [check] = _checks()
    assert back_file in [image["key"] for image in check.images]
    assert (
        f"Extra view, page photo {back}: {BACK_WORDS[:-1]} (side: back)."
        in (check.handoff["photos"])
    )


def test_a_view_in_another_colour_goes_as_shape_only_and_the_pick_gets_the_page_label(
    fake_model: FakeModel,
    ready: None,
    instructed: dict[str, list[str]],  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    job = Job.objects.get()
    back = page_photo(job, label("side", "back", "red", BACK_WORDS))
    ad = cut_and_send.planned_colour(Scene.objects.get(number=2))
    shape_only = (
        f"This photo shows the product in red; it shows the shape only. The ad's product is {ad}."
    )
    _make(fake_model, steps, say, _draw())

    [draw] = handoffs("draw_scene_picture")
    assert job.product.library.get(number=back).file in draw["pictures"]
    assert (
        "(side: back). Take only its shape, parts and sides from it, never its colour. "
        f"{shape_only}" in draw["prompt"]
    )
    assert "recolour_picture" not in paid_for()
    [check] = _checks()
    pick, *rest = check.handoff["photos"]
    assert f"Extra view, page photo {back}: {BACK_WORDS[:-1]} (side: back). {shape_only}" in rest
    first = job.product.library.get(number=1)
    assert pick == (
        f"Image 1: Copy the shape and glaze. (The page photo shows: {first.label.rstrip('.')}, "
        f"side: {first.side}.)"
    )
    [told] = instructed["check_scene_picture"]
    assert page_views.CHECK_COLOUR_RULE in told


EDIT = (
    "edit_scene_picture",
    {"scene": 2, "keep": ["The mug, room and hand"], "change": "Turn the mug towards the camera"},
)
END_FRAME = (
    "make_end_picture",
    {"scene": 2, "keep": ["The hand, room and lighting"], "change": "Fill the mug with tea"},
)


def test_an_edit_and_the_end_picture_each_get_the_views_once(
    fake_model: FakeModel,
    ready: None,
    instructed: dict[str, list[str]],  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    job = Job.objects.get()
    colour = cut_and_send.planned_colour(job.scenes.get(number=2))
    back = page_photo(job, label("side", "back", colour, BACK_WORDS))
    back_file = job.product.library.get(number=back).file
    view_line = f"Extra view, page photo {back}: {BACK_WORDS[:-1]} (side: back)."
    _make(fake_model, steps, say, _draw(), EDIT, EDIT, END_FRAME)

    _, first_edit, second_edit = handoffs("draw_scene_picture")
    for edit in (first_edit, second_edit):
        assert edit["pictures"].count(back_file) == 1
        assert edit["prompt"].count("an extra view of the product from its page") == 2
    [end] = handoffs("make_end_picture")
    assert end["pictures"].count(back_file) == 1
    assert "an extra view of the product from its page: " + BACK_WORDS[:-1] in end["prompt"]
    checks = _checks()
    assert len(checks) == 4
    for check in checks:
        assert [image["key"] for image in check.images].count(back_file) == 1
        assert check.handoff["photos"].count(view_line) == 1
    assert all(page_views.CHECK_COLOUR_RULE in told for told in instructed["check_scene_picture"])


def test_a_view_the_owner_excludes_never_goes_again_even_through_an_edit(
    fake_model: FakeModel,
    ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    job = Job.objects.get()
    back = page_photo(job, label("side", "back", "sage-green", BACK_WORDS))
    back_file = job.product.library.get(number=back).file
    _make(fake_model, steps, say, _draw())
    assert back_file in handoffs("draw_scene_picture")[0]["pictures"]

    calling(fake_model, say, ("set_references", {"scene": 2, "exclude": [back]}))
    assert job.scenes.get(number=2).excluded == [back]
    before = paid_for()
    for call in (EDIT, END_FRAME):
        calling(fake_model, say, call)
        refused = results_of(call[0])[-1]
        assert refused.startswith("Refused:")
        assert "owner excluded a photo used to make that picture" in refused
        assert not steps.held
    assert paid_for() == before

    _make(fake_model, steps, say, _draw(), EDIT, END_FRAME)

    _, replacement, edit = handoffs("draw_scene_picture")
    [end] = handoffs("make_end_picture")
    assert back_file not in replacement["pictures"] + edit["pictures"] + end["pictures"]
    checks = _checks()
    assert len(checks) == 4
    assert all(back_file not in [image["key"] for image in check.images] for check in checks[1:])


def test_a_view_that_changes_on_the_page_never_makes_the_picture_out_of_date(
    fake_model: FakeModel,
    ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    job = Job.objects.get()
    back = page_photo(job, label("side", "back", "sage-green", BACK_WORDS))
    _make(fake_model, steps, say, _draw())
    picture = ProducedItem.objects.get(kind="starting_picture", scene__number=2)
    assert picture.sent is not None
    assert back in [p.get("library_number") for p in picture.sent["photos"]]
    # The page's back photo is taken again: the view no longer matches the picture's copy.
    job.product.photos.filter(position=job.product.library.get(number=back).source["photo"]).update(
        file="jobs/retaken-back.png"
    )

    _make(fake_model, steps, say, film(2))

    assert ProducedItem.objects.filter(kind="clip", picture=picture).exists()


IN_USE = label("in-use", "none", "sage-green", "A hand holding the mug.", alone="no")


def test_views_past_the_image_models_room_are_left_out_with_a_notice(
    fake_model: FakeModel,
    ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    job = Job.objects.get()
    in_use = [page_photo(job, IN_USE) for _ in range(14)]
    back = page_photo(job, label("side", "back", "sage-green", BACK_WORDS))
    side = page_photo(job, label("side", "side", "sage-green", "The mug from its side."))
    picks = [FRONT] + [{"library_item": number, "take": "Copy the grip."} for number in in_use]
    _make(fake_model, steps, say, _draw(picks))

    # Fifteen picks leave room for one page view. The back adds a side the picks lack.
    [draw] = handoffs("draw_scene_picture")
    assert len(draw["pictures"]) == 16
    assert draw["pictures"][-1] == job.product.library.get(number=back).file
    left_out = [text for _, text in recorded(api, session_id) if "left out" in text]
    assert left_out == [
        f"Scene 2's starting picture: the page's views 2, {side} were left out, as the image "
        "model takes 16 pictures at most."
    ]


def test_a_view_whose_file_is_gone_is_left_out_with_a_notice(
    fake_model: FakeModel,
    ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    job = Job.objects.get()
    back = page_photo(job, label("side", "back", "sage-green", BACK_WORDS))
    job.product.library.filter(number=back).update(file="jobs/never-saved.png")
    _make(fake_model, steps, say, _draw())

    [draw] = handoffs("draw_scene_picture")
    assert "jobs/never-saved.png" not in draw["pictures"]
    assert (
        f"Scene 2's starting picture: the page's view {back} was left out, as its file could "
        "not be found."
    ) in [text for _, text in recorded(api, session_id)]


def test_a_view_with_no_side_and_a_pick_removed_during_end_work_are_told_in_notices(
    fake_model: FakeModel,
    ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    job = Job.objects.get()
    colour = cut_and_send.planned_colour(job.scenes.get(number=2))
    sideless = page_photo(job, label("side", "none", colour, "The mug, its side unclear."))
    grip = page_photo(job, IN_USE)
    _make(fake_model, steps, say, _draw([FRONT, {"library_item": grip, "take": "Copy the grip."}]))
    [check] = _checks()
    assert (
        f"Extra view, page photo {sideless}: The mug, its side unclear (side: not given)."
        in check.handoff["photos"]
    )
    calling(fake_model, say, END_FRAME)
    assert results_of("make_end_picture")[-1].startswith("Started")
    job.product.library.filter(number=grip).delete()
    steps.run_held()

    # The end picture's check is told only the agent's words for the gone pick.
    assert "Image 2: Copy the grip." in _checks()[1].handoff["photos"]
    texts = [text for _, text in recorded(api, session_id)]
    assert (
        f"Scene 2's starting picture: the page's view {sideless} was sent with no side, as the "
        "library gives none."
    ) in texts
    assert (
        f"Scene 2's end picture: library item {grip} is no longer in the library, so the "
        "picture check was told only the agent's words for it, not what the page photo shows."
    ) in texts


def test_a_pick_recoloured_to_the_ads_colour_says_so_in_its_label(
    fake_model: FakeModel,
    ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    job = Job.objects.get()
    fake_model.answer_unscripted("check_recolour", lambda _: RECOLOUR_OK)
    page_photo(
        job, label("side", "front", "sage-green", "The mug in its colour."), colour_photo=True
    )
    red = page_photo(job, label("side", "back", "red", BACK_WORDS))
    _make(fake_model, steps, say, _draw([FRONT, {"library_item": red, "take": "Copy the stamp."}]))

    assert "recolour_picture" in paid_for()
    ad = cut_and_send.planned_colour(Scene.objects.get(number=2))
    [check] = _checks()
    assert (
        f"Image 2: Copy the stamp. (The page photo shows: {BACK_WORDS[:-1]}, side: back; sent "
        f"recoloured to {ad}.)"
    ) in check.handoff["photos"]


def test_without_views_the_checks_instructions_stay_as_they_were(
    fake_model: FakeModel,
    ready: None,
    instructed: dict[str, list[str]],  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    _make(fake_model, steps, say, _draw([FRONT, {"library_item": 2, "take": "Copy the handle."}]))

    [told] = instructed["check_scene_picture"]
    assert told == picture_check.instructions(True)
    assert not any("Extra view" in line for line in _checks()[0].handoff["photos"])


def _view(number: int, side: str, colour: str) -> LibraryEntry:
    return LibraryEntry.model_validate(
        {
            "number": number,
            "file": f"photo-{number}.png",
            "source": {"came_from": "page_photo", "photo": number},
            "kind": "side",
            "side": side,
            "alone": "yes",
            "colour": colour,
            "label": f"Photo {number}.",
        }
    )


def test_short_of_room_views_are_kept_by_the_sides_the_picks_dont_show() -> None:
    views = [
        _view(2, "front", "green"),
        _view(3, "back", "red"),
        _view(4, "side", "red"),
        _view(5, "back", "green"),
        _view(6, "top", "red"),
    ]
    kept = page_views.in_kept_order(views, shown={"front"}, colour="green")
    # The back in the picture's colour, then any colour for the side and top still unshown,
    # then the rest in library order.
    assert [view.number for view in kept] == [5, 4, 6, 2, 3]


def test_short_of_room_a_view_with_no_side_never_takes_an_unshown_sides_place() -> None:
    views = [_view(2, "none", "green"), _view(3, "back", "red")]
    kept = page_views.in_kept_order(views, shown={"front"}, colour="green")
    assert [view.number for view in kept] == [3, 2]
