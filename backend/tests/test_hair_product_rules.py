"""Hair brushes and styling tools (Julian, Nov 10 2026 02:00, thread "Fix hair retest clip
problems"; root causes in round 13's hair retest): a one-sided brush works on her hair with
her face in the shot, bristles into the hair and its back to the camera, or films the result
when no photo shows its back; a tool the hair wraps around never films the wrapping and shows
the after hair instead. How-to photos supply written directions. Driven through the chat, with
outside services faked."""

from collections.abc import Callable

import pytest

from adforge import file_store
from gateway.fake import FakeModel
from jobs import cast, work
from jobs.library import PagePhoto, PictureLabel, add_to_library, library_of
from jobs.models import Job

from .archived_cards import saved_picture
from .conftest import LABELLED, HeldSteps, facts_ok, paid_for, photo, results_of
from .test_h3_planning import h3_plan, script_plan
from .test_make_picture import (  # noqa: F401 (fixtures)
    a_scene,
    asked,
    library,
    making,
)
from .test_picker_labels import labelled_page  # noqa: F401 (a fixture)
from .test_producer_broll import calling

pytestmark = [pytest.mark.django_db(transaction=True)]

Say = Callable[..., None]

BRUSHING = "her hand runs the brush down a lock of her hair, bristles in, its back to the lens"


def test_a_broll_hair_scene_can_keep_the_presenters_face(
    fake_model: FakeModel, product_page_url: str, say: Say
) -> None:
    plan = h3_plan()
    plan["plan"]["scenes"][1].update(shows=BRUSHING, person_shown="has face")
    script_plan(fake_model, product_page_url, plan, checks=True)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))

    say(product_page_url)

    assert results_of("run_planning_checks")[0].startswith("The checks passed.")
    scene = Job.objects.get().scenes.get(number=2)
    assert scene.shows == BRUSHING
    assert cast.visible(scene) == [cast.members(scene.job)[0].name]


def test_a_broll_scene_turned_from_talking_goes_without_her_face_unless_asked() -> None:
    assert work.person_shown_for("talking") == "has face"
    assert work.person_shown_for("broll") == "no face"
    assert work.person_shown_for("broll", "has face") == "has face"
    assert work.person_shown_for("talking", "no face") == "has face"


@pytest.fixture
def how_to(library: Job) -> int:  # noqa: F811
    """A how-to photo from the page in the ad's library, as the picker labels one: a guide
    with the presenter's hands posed on the product. Gives its library number."""
    file = file_store.save(f"jobs/{library.pk}/how-to.png", photo(71))
    library.product.photos.create(position=3, file=file)
    add_to_library(
        library,
        file,
        PictureLabel.model_validate(
            {
                **LABELLED,
                "kind": "how-to",
                "side": "none",
                "alone": "no",
                "label": "A guide: hair laid over the brush's front bristles, step 1 to 3.",
            }
        ),
        PagePhoto(photo=3),
    )
    return library_of(library)[-1].number


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_picture_once_made_from_a_how_to_photo_cannot_be_edited(
    fake_model: FakeModel,
    library: Job,  # noqa: F811
    how_to: int,
    say: Say,
    steps: HeldSteps,
) -> None:
    scene = a_scene(library, 1)
    guide = library_of(library)[how_to - 1]
    earlier = saved_picture(
        scene,
        sent={"photos": [{"file": guide.file, "library_number": how_to, "line": guide.label}]},
    )

    before = paid_for()
    calling(
        fake_model,
        say,
        (
            "edit_scene_picture",
            {"scene": 1, "picture": earlier.pk, "change": "Warm light", "keep": ["the pose"]},
        ),
    )

    refusal = results_of("edit_scene_picture")[-1]
    assert refusal.startswith("Refused:")
    assert f"Library item {how_to} is a how-to photo" in refusal
    assert "Follow its steps in words" in refusal
    assert paid_for() == before
    assert not steps.held


def test_the_producer_cant_make_a_picture_from_a_how_to_photo(
    fake_model: FakeModel,
    library: Job,  # noqa: F811
    how_to: int,
    say: Say,
) -> None:
    call = making(fake_model, say, references=[1, how_to])

    assert call.answer == "cant"
    assert call.result.startswith("Refused:")
    assert f"Library item {how_to} is a how-to photo" in call.result
    assert asked("make_picture") == []


def test_a_version_of_a_how_to_photo_is_refused_too(
    fake_model: FakeModel,
    library: Job,  # noqa: F811
    how_to: int,
    say: Say,
) -> None:
    from jobs.library import FaceSwapped

    file = file_store.save(f"jobs/{library.pk}/how-to-swapped.png", photo(72))
    original = library_of(library)[how_to - 1]
    add_to_library(
        library,
        file,
        PictureLabel.model_validate(original.model_dump(include=set(LABELLED))),
        FaceSwapped(of=how_to, portrait=file),
    )
    swapped = library_of(library)[-1].number

    call = making(fake_model, say, references=[1, swapped])

    assert call.answer == "cant"
    assert f"Library item {swapped} is a how-to photo" in call.result
    assert asked("make_picture") == []
