"""Each piece of a joined product (ADR 0059) is found, redrawn and checked by itself."""

from typing import Any

import pytest

from adforge import file_store
from agents import look_check, tasks
from agents.models import ToolCall
from agents.one_agent_pictures import EditScenePicture
from agents.one_agent_scenes import NONE_IN_VIEW, DrawScenePicture
from agents.producer_common import AdTool
from agents.scene_agent import part_fix, pieces, product_redraw
from agents.scene_agent.photos import MOST_EDIT_PHOTOS, SelectedPhoto, edit_photos
from agents.scene_agent.picture_check import check, told
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import AnswerTookTooLong, ModelRequest
from jobs import joined_pages, part_photos, product_look, tiny_product
from jobs.library import OwnerPhoto, PictureLabel, add_to_library
from jobs.models import Job, LibraryItem, ProducedItem, Scene, SceneStep

from .conftest import NOTHING_FOUND, handoffs, picture, recorded
from .test_draw_product_shots import six_scenes, starting_pictures  # noqa: F401
from .test_join_product_page import (
    SHIRT,
    SKIRT,
    drawn_shot,
    own_product,  # noqa: F401
    skirt_joined,
    wearer,
)

pytestmark = pytest.mark.django_db(transaction=True)

BELT = "Leather Belt"
SMALL = {"left": 0.1, "top": 0.1, "right": 0.2, "bottom": 0.2}
WIDE = {"left": 0.0, "top": 0.1, "right": 0.9, "bottom": 0.6}
ZOOM, PUT_BACK = "zoom_small_product", "zoom_small_put_back"


@pytest.fixture
def joined(own_product: Job) -> Job:  # noqa: F811
    skirt_joined(own_product)
    own_product.product.refresh_from_db()
    return own_product


@pytest.fixture
def drawn() -> str:
    return file_store.save("drawn.png", picture(1152, 2048, (180, 130, 80)))


def sees(fake_model: FakeModel, **boxes: dict[str, float]) -> None:
    """Where the finder sees each piece, by the first word of its name; the others nowhere."""

    def look(request: ModelRequest[Any]) -> dict[str, Any]:
        piece = request.handoff.model_dump().get("product_to_find", "")
        box = boxes.get(piece.split()[-1].lower())
        return {"box": box} if box else NOTHING_FOUND

    fake_model.answer_unscripted(product_look.BOX_PURPOSE, look)


def answers(fake_model: FakeModel, **faults: str) -> None:
    """The picture check: a piece named here (by the last word of its name) fails with it."""

    def answer(request: ModelRequest[Any]) -> dict[str, Any]:
        name = request.handoff.model_dump()["product_name"].split()[-1].lower()
        same = {"passes": name not in faults, "says": faults.get(name, "It matches.")}
        good = {"passes": True, "says": "Good."}
        return {
            field: same if field == "product_same" else good
            for field in request.output.model_fields
        }

    fake_model.answer_unscripted("check_scene_picture", answer)


def scene_of(job: Job) -> Scene:
    return job.scenes.get(number=1)


def shirt_photo() -> SelectedPhoto:
    item = LibraryItem.objects.get(number=1)
    return SelectedPhoto(file=item.file, line="Image 1: the shirt.", library_number=1)


def of_skirt() -> str:
    return LibraryItem.objects.order_by("number").last().file  # type: ignore[union-attr]


def checked(job: Job, key: str, redrawn_from: str = "") -> dict[str, Any]:
    scene = scene_of(job)
    step = SceneStep(scene=scene)
    return dict(
        check(
            job,
            key,
            [shirt_photo()],
            scene_step=step,
            starting=scene,
            drawn=True,
            redrawn_from=redrawn_from,
        )
    )


# --- Finding -----------------------------------------------------------------------------------


def test_a_piece_not_in_the_picture_is_not_checked_and_the_developers_are_told(
    joined: Job, drawn: str, fake_model: FakeModel, api: Any
) -> None:
    sees(fake_model, skirt=SMALL)
    answers(fake_model)

    ruling = checked(joined, drawn)

    looked = handoffs(product_look.BOX_PURPOSE)
    assert sorted(each["product_to_find"] for each in looked) == [SHIRT, SKIRT]
    assert [each["name"] for each in ruling["pieces"]] == [SKIRT]
    [asked] = ModelCall.objects.filter(purpose="check_scene_picture")
    # The skirt is checked against its own real photo though the drawing named only the shirt.
    assert asked.handoff["product_name"] == SKIRT
    assert [image["key"] for image in asked.images][1:] == [of_skirt()]
    [notice] = recorded(api, str(joined.session_id), kind="piece_not_in_picture")
    assert SHIRT in str(notice)


def test_a_picture_that_shows_no_piece_is_asked_about_whole(
    joined: Job, drawn: str, fake_model: FakeModel
) -> None:
    sees(fake_model)
    answers(fake_model)

    assert "pieces" not in checked(joined, drawn)
    assert ModelCall.objects.filter(purpose="check_scene_picture").count() == 1


# --- The small-product redraw --------------------------------------------------------------------


def test_each_small_piece_is_redrawn_in_turn_from_its_own_photo(
    joined: Job, drawn: str, fake_model: FakeModel
) -> None:
    sees(fake_model, shirt=SMALL, skirt=SMALL)
    fake_model.draws(PUT_BACK, lambda _: picture(1152, 2048, (80, 100, 120)))

    made = pieces.redraw_small(scene_of(joined), drawn, [shirt_photo()], source=None)

    assert made is not None and [each["kept"] for each in made.record["pieces"]] == [True, True]
    assert [each["piece"] for each in made.record["pieces"]] == [SHIRT, SKIRT]
    first, second = handoffs(ZOOM)
    assert [first["pictures"][1], second["pictures"][1]] == [shirt_photo().file, of_skirt()]
    for asked, name, other in ((first, SHIRT, SKIRT), (second, SKIRT, SHIRT)):
        assert joined_pages.Alone(name, (other,)).kept in asked["prompt"]
    # The skirt is redrawn on the picture the shirt's redraw left.
    assert made.record["pieces"][1]["first_file"] != drawn


def test_a_scene_picture_of_a_plain_product_gets_no_small_redraw(
    own_product: Job,  # noqa: F811
    drawn: str,
    fake_model: FakeModel,
) -> None:
    assert pieces.redraw_small(scene_of(own_product), drawn, [shirt_photo()], source=None) is None
    assert not handoffs(product_look.BOX_PURPOSE)


def run_tool(job: Job, tool: type[AdTool], **arguments: Any) -> ProducedItem:
    """One Producer picture tool and its background step; the picture it leaves."""
    assert job.session is not None
    call = ToolCall.objects.create(
        session=job.session,
        job=job,
        agent="producer",
        tool=tool.name,
        call_id=f"picture-{ToolCall.objects.count()}",
        arguments=arguments,
    )
    tool.model_validate(arguments).run(call)
    tasks.run_scene_step(SceneStep.objects.latest("pk").pk)
    return ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).latest("pk")


@pytest.mark.parametrize("two", [True, False], ids=["joined", "no page joined"])
def test_scene_pictures_send_every_pieces_photo_and_redraw_the_small_ones(
    own_product: Job,  # noqa: F811
    fake_model: FakeModel,
    two: bool,
) -> None:
    """The picks name only a drawn picture, in a new drawing and in an edit of it."""
    real = [LibraryItem.objects.get(number=1).file]
    if two:
        skirt_joined(own_product)
        real.append(of_skirt())
    names = [SHIRT, SKIRT][: len(real)]
    sees(fake_model, shirt=SMALL, skirt=SMALL)
    answers(fake_model)
    drawn = ProducedItem.objects.create(
        job=own_product,
        scene=own_product.scenes.get(number=3),
        kind=ProducedItem.Kind.STARTING_PICTURE,
        version=1,
        file=file_store.save("earlier.png", picture(1152, 2048, (180, 130, 80))),
    )

    first = run_tool(
        own_product,
        DrawScenePicture,
        scene=2,
        description="The outfit on a chair.",
        real_size="life size",
        product_words=NONE_IN_VIEW,
        one_step_because="two in one room",
        picks=[{"picture": drawn.pk, "take": "the outfit"}],
    )
    edited = run_tool(own_product, EditScenePicture, scene=2, change="Turn the chair.", keep=[])

    assert edited.pk != first.pk
    for sent in handoffs("draw_scene_picture"):
        assert [key for key in sent["pictures"] if key in real] == real
    checks = ModelCall.objects.filter(purpose="check_scene_picture")
    assert [call.handoff["product_name"] for call in checks].count(names[-1]) == 2
    for call in checks:
        shown = [image["key"] for image in call.images if image["key"] in real]
        assert shown == [real[names.index(call.handoff["product_name"])]]
    redrawn = [each["pictures"][1] for each in handoffs(ZOOM)]
    assert redrawn == (real * 2 if two else [])


# --- The picture check ---------------------------------------------------------------------------


def test_one_failed_piece_fails_the_picture_and_is_named_first(
    joined: Job, drawn: str, fake_model: FakeModel
) -> None:
    sees(fake_model, shirt=WIDE, skirt=WIDE)
    answers(fake_model, skirt="The hem is wrong.")

    ruling = checked(joined, drawn)

    assert ruling["status"] == "failed"
    assert product_redraw.failed_pieces(ruling) == [SKIRT]
    says = ruling["answers"]["product_same"]["says"]
    assert says == f"The {SKIRT}: The hem is wrong. The {SHIRT}: It matches."
    assert "pieces" not in told(ruling)
    # What is not about the product is asked once.
    outputs = [
        set(call.output or {}) for call in ModelCall.objects.filter(purpose="check_scene_picture")
    ]
    assert sorted(len(each) for each in outputs) == [1, 3]


@pytest.mark.parametrize(
    ("shirt_fault", "status"), [("", "unchecked"), ("Wrong collar.", "failed")]
)
def test_a_piece_that_could_not_be_checked_never_passes(
    joined: Job, drawn: str, fake_model: FakeModel, shirt_fault: str, status: str
) -> None:
    sees(fake_model, shirt=WIDE, skirt=WIDE)

    def answer(request: ModelRequest[Any]) -> dict[str, Any]:
        if request.handoff.model_dump()["product_name"] == SKIRT:
            raise AnswerTookTooLong("no answer")
        good = {"passes": True, "says": "Good."}
        same = {"passes": not shirt_fault, "says": shirt_fault}
        return {"product_same": same, "physics": good, "product_ready": good}

    fake_model.answer_unscripted("check_scene_picture", answer)

    ruling = checked(joined, drawn)

    assert ruling["status"] == status
    if shirt_fault:
        assert f"The {SKIRT} could not be checked." in str(ruling["answers"])
        # Its clip is still judged on the piece that got no answer.
        assert [(each["name"], each["passes"]) for each in ruling["pieces"]] == [
            (SHIRT, False),
            (SKIRT, None),
        ]
        shows = ProducedItem(job=joined, scene=scene_of(joined), ruling=ruling, file=drawn)
        assert [each.name for each in pieces.shown_in(shows, [shirt_photo()])] == [SHIRT, SKIRT]


# --- The redraw after a failed check -------------------------------------------------------------


def test_only_the_failed_piece_of_a_tiny_product_is_redrawn_and_both_are_checked_again(
    joined: Job, drawn: str, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tiny_product, "job_is_tiny", lambda _: True)
    sees(fake_model, shirt=SMALL, skirt=SMALL)
    answers(fake_model, skirt="The hem is wrong.")
    first = checked(joined, drawn)
    answers(fake_model)

    made = pieces.redraw_flagged(
        scene_of(joined),
        drawn,
        first,
        [shirt_photo()],
        recheck=lambda key: checked(joined, key),
        colour="",
        source=None,
    )

    drawings = handoffs(product_redraw.PURPOSE)
    assert {tuple(each["pictures"][1:]) for each in drawings} == {(of_skirt(),)}
    assert joined_pages.Alone(SKIRT, (SHIRT,)).kept in drawings[0]["prompt"]
    assert made.ruling["status"] == "passed"
    assert [each["name"] for each in made.ruling["pieces"]] == [SHIRT, SKIRT]
    assert [each["piece"] for each in (made.record or {})["pieces"]] == [SKIRT]
    assert f"redrew the {SKIRT} once" in made.line


DRESS = f"{SHIRT} Dress"


@pytest.mark.parametrize(
    ("words", "failed", "named"),
    [
        ("Make the hem straight", [SKIRT], [SKIRT]),
        (f"The pocket sits clear of the {SKIRT}", [SHIRT, SKIRT], [SKIRT]),
        (f"The {SHIRT} hangs over the {SKIRT}", [SHIRT], [SHIRT]),
        (f"the {SKIRT.lower()}'s hem", [SHIRT], [SKIRT]),
        ("the hem", [SHIRT, SKIRT], [SHIRT, SKIRT]),
        ("the hem", [], []),
        # A name inside another's.
        (f"the {SHIRT}", [], [SHIRT]),
        (f"the {DRESS}", [], [DRESS]),
        (f"the {SHIRT}", [DRESS], [SHIRT]),
    ],
)
def test_a_fix_is_about_the_piece_that_failed_or_is_named_in_full(
    joined: Job, words: str, failed: list[str], named: list[str]
) -> None:
    page = joined_pages.JoinedPage(name=DRESS, joined_to=SHIRT)
    joined_pages.keep(joined.product, "", DRESS, lambda _: page)
    ruling = {"pieces": [{"name": n, "passes": n not in failed} for n in (SHIRT, SKIRT, DRESS)]}

    assert [each.name for each in pieces.meant(scene_of(joined), words, ruling)] == named


def test_a_redraw_that_loses_the_other_piece_fails(
    joined: Job, drawn: str, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tiny_product, "job_is_tiny", lambda _: True)
    sees(fake_model, shirt=SMALL, skirt=SMALL)
    answers(fake_model, skirt="The hem is wrong.")
    first = checked(joined, drawn)

    def recheck(key: str) -> dict[str, Any]:
        sees(fake_model, skirt=SMALL)
        answers(fake_model, shirt="It is not there.")
        return checked(joined, key, redrawn_from=drawn)

    made = pieces.redraw_flagged(
        scene_of(joined), drawn, first, [shirt_photo()], recheck=recheck, colour="", source=None
    )

    assert made.file != drawn and made.ruling["status"] == "failed"
    assert product_redraw.failed_pieces(made.ruling) == [SHIRT]


def test_fix_only_the_product_asks_which_then_redraws_that_piece(
    joined: Job, drawn: str, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    sees(fake_model, shirt=SMALL, skirt=SMALL)
    answers(fake_model)
    old = run_tool(
        joined,
        DrawScenePicture,
        scene=2,
        description="The outfit on a chair.",
        real_size="life size",
        product_words=NONE_IN_VIEW,
        one_step_because="two in one room",
        picks=[],
    )
    scene = old.scene
    assert scene is not None
    before = len(handoffs(product_redraw.PURPOSE))
    unclear = look_check.CheckProductLook(
        scene=2, look_line="right", picture_change="straighter", fix=look_check.PRODUCT_ONLY
    )
    fixing = unclear.model_copy(update={"picture_change": f"the {SKIRT}'s hem is straight"})

    assert pieces.meant(scene, unclear._words({}), old.ruling) == []
    fixed = fixing._fix_product(scene, old, {})

    assert isinstance(fixed, look_check.Fixed) and fixed.shown
    redrawn = handoffs(product_redraw.PURPOSE)[before:]
    assert redrawn and all(each["pictures"][1:] == [of_skirt()] for each in redrawn)


# --- The part fix --------------------------------------------------------------------------------


def test_the_part_fix_takes_the_failed_pieces_own_photo(joined: Job, fake_model: FakeModel) -> None:
    wearer(joined, "Ada")
    sees(fake_model, shirt=WIDE, skirt=WIDE)
    drawn_shot()
    [old] = starting_pictures().values()
    skirt = joined_pages.pieces_of(joined.product)[1]

    photo, source = look_check._repair_reference(
        joined, old, "hem", None, None, retry_call=1, piece=skirt
    )
    assert photo is not None and photo.file == of_skirt() and source == look_check.SHOT_SOURCE


def test_the_part_photo_picker_is_offered_only_the_pieces_photos(
    joined: Job, drawn: str, fake_model: FakeModel
) -> None:
    skirt = joined_pages.pieces_of(joined.product)[1]
    assert skirt.photos is not None
    [number] = skirt.photos
    fake_model.respond(part_photos.PURPOSE, {"number": number})

    picked = part_photos.pick_or_raise(joined, drawn, "hem", retry_call=1, piece=skirt)

    [asked] = handoffs(part_photos.PURPOSE)
    assert picked is not None and picked.number == number
    assert asked["numbers"] == [number] and asked["part"] == f"the {SKIRT}: hem"


def test_the_part_fix_finds_and_names_its_piece(
    joined: Job, drawn: str, fake_model: FakeModel
) -> None:
    sees(fake_model, skirt=WIDE)
    every = joined_pages.pieces_of(joined.product)

    made = part_fix.fix_part(
        joined,
        drawn,
        photo=of_skirt(),
        part="hem",
        what="straight",
        alone=joined_pages.alone(every, every[1]),
    )

    assert made.record["piece"] == SKIRT
    assert {each["product_to_find"] for each in handoffs(product_look.BOX_PURPOSE)} == {SKIRT}
    [edit] = handoffs(part_fix.WHOLE_PURPOSE)
    assert joined_pages.Alone(SKIRT, (SHIRT,)).kept in edit["prompt"]


# --- Three pieces and the request's limit --------------------------------------------------------


def join_belt(job: Job) -> int:
    file = file_store.save("belt.png", picture(72, 128, (10, 10, 10)))
    label = PictureLabel(kind="side", side="front", alone="yes", colour="none", label="Belt.")
    item = add_to_library(job, file, label, OwnerPhoto(original=file))
    job.product.photos.create(file=file, position=9, has_face=False)
    joined_pages.keep(
        job.product,
        "",
        BELT,
        lambda _: joined_pages.JoinedPage(name=BELT, joined_to=SHIRT, photos=[item.number]),
    )
    return item.number


def test_three_pieces_are_each_checked(joined: Job, drawn: str, fake_model: FakeModel) -> None:
    join_belt(joined)
    sees(fake_model, shirt=WIDE, skirt=WIDE, belt=SMALL)
    answers(fake_model, belt="The buckle is wrong.")

    ruling = checked(joined, drawn)

    assert [each["name"] for each in ruling["pieces"]] == [SHIRT, SKIRT, BELT]
    assert product_redraw.failed_pieces(ruling) == [BELT]


def test_a_full_edit_keeps_each_pieces_photo(joined: Job) -> None:
    scene = scene_of(joined)
    numbers = [item.number for item in LibraryItem.objects.order_by("number")]
    skirt = numbers[-1]
    old = ProducedItem.objects.create(
        job=joined, scene=scene, kind=ProducedItem.Kind.STARTING_PICTURE, version=1, file="a.png"
    )
    real = [
        SelectedPhoto(file=f"{n}.png", line=f"Image {n}: a photo.", library_number=n)
        for n in (skirt, 1)
    ]
    others = [
        SelectedPhoto(file=f"o{n}.png", line="Image 1: a prop.", library_number=100 + n)
        for n in range(MOST_EDIT_PHOTOS)
    ]

    sent = edit_photos(old, [*real, *others], making="edited picture")

    assert len(sent) == MOST_EDIT_PHOTOS
    assert {skirt, 1} <= {photo.library_number for photo in sent}


def test_a_replacement_photo_of_one_piece_brings_the_others(joined: Job) -> None:
    [added] = pieces.missing(scene_of(joined), [shirt_photo()], 2)

    assert added.file == of_skirt() and added.piece == SKIRT
    assert added.line.startswith("Image 2: ") and SKIRT in added.line
