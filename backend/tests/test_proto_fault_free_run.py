"""PROTOTYPE product-fault fix: the free run (try-it step 3.2), outside services faked.
Prints what each changed step sends or answers. Throwaway, never merged."""

from collections.abc import Callable

import pytest

from adforge import file_store
from agents import proto_fault
from gateway.fake import FakeModel, turn
from jobs.library import PagePhoto, PictureLabel, add_to_library
from jobs.models import Job, ProducedItem, Scene

from .conftest import MUG_SIDE, HeldSteps, handoffs, results_of
from .test_draw_product_shots import drawn, redo, shots, six_scenes  # noqa: F401
from .test_one_agent_film import film

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.usefixtures("six_scenes")
def test_free_run(fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps) -> None:
    job = Job.objects.get()
    file = file_store.save("mug-in-use.png", MUG_SIDE)
    job.product.photos.create(position=3, file=file)
    add_to_library(
        job,
        file,
        PictureLabel(
            kind="side",
            side="side",
            alone="no",
            colour="green",
            label="in-use: a hand holds the mug by its handle.",
        ),
        PagePhoto(photo=3),
    )
    Scene.objects.filter(job=job, number=1).update(photo_this_way="3")
    drawn(fake_model, say, steps, shots(1, 2))
    calls = handoffs("draw_product_shot")
    for call in calls:
        print("\n=== REQUEST\n", call["prompt"], "\nPICTURES:", call.get("pictures"))
    one = next(c for c in calls if "This shot: Shot 1" in c["prompt"])
    two = next(c for c in calls if "This shot: Shot 2" in c["prompt"])
    assert (
        one["prompt"].startswith(proto_fault.START_LINE[:40])
        or proto_fault.START_LINE in one["prompt"]
    )
    assert "bare and whole" not in one["prompt"]
    assert "bare and whole" in two["prompt"]
    pictures = {p.scene.number: p for p in ProducedItem.objects.filter(kind="starting_picture")}
    print("FORM 1", pictures[1].sent["form"])
    assert pictures[1].sent["form"]["start_from"] == 3

    # change 4c: while the ad is first being made, the same photo again is not asked
    fake_model.respond("produce", turn(calls=[redo((1, "closer"))]))
    say("Redo shot 1.")
    print("REDO 1:", results_of("draw_product_shots")[-1])
    assert "same_picture_reason" not in results_of("draw_product_shots")[-1]
    assert "starting from library photo 3" in results_of("draw_product_shots")[-1]

    # merged spec build: the film box is gone, a first film goes straight through
    fake_model.respond("produce", turn(calls=[film(1)]))
    say("Film it.")
    print("FILM:", results_of("film")[-1])
    steps.run_held()
