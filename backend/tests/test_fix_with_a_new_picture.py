"""The Producer can change a failed clip's frames while keeping the plan (#408)."""

import pytest

from agents import tasks
from agents.loop import SHOWN_EARLIER
from gateway.fake import FakeModel, turn
from jobs.models import AgentFixTry, Job, ProducedItem
from jobs.notices import warnings_for_ad

from .conftest import ScriptedProducer, WorkerStopped, handoffs
from .test_clip_judge import product
from .test_one_agent_film import film, product_plan, write_through_chat
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_auto_fix import FLOATS, failing
from .test_scene_end_pictures import end_picture
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_filming_again_with_the_same_picture_posts_a_developer_notice(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("check_clip_product", failing(FLOATS))
    producer.told("Draw the start for the second scene.", draw(2), turn())
    producer.woken(turn())
    producer.told("Film it.", film(2), turn())
    producer.woken(turn())
    *earlier, failed = recent_results(fake_model)
    fake_model.respond("collect_clip", WorkerStopped())
    producer.told(
        "Try a camera move with the same picture.",
        film(2, description="The phone tracks the hand."),
        turn(),
    )
    with pytest.raises(WorkerStopped):
        producer.steps.run_next()
    tasks.carry_on_after_the_worker_starts()
    producer.woken(turn())

    assert "It fails." in failed.text and FLOATS in failed.text
    assert "It passes." in recent_results(fake_model)[-1].text
    first, second = AgentFixTry.objects.order_by("number")
    picture = first.picture
    assert picture is not None and first.picture_id == second.picture_id
    assert [clip["starting_picture"] for clip in handoffs("make_broll_clip")] == [
        picture.file,
        picture.file,
    ]
    # The failed try's frames name the starting picture already shown during drawing.
    assert [
        frame.label for event in earlier for frame in event.pictures if frame.key == picture.file
    ] == [f"Starting picture {picture.pk} (chat picture 1)"]
    assert all(frame.key != picture.file for frame in failed.pictures)
    assert f"starting picture {picture.pk} (chat picture 1) {SHOWN_EARLIER}" in failed.text
    [again] = [
        warning
        for warning in warnings_for_ad(Job.objects.get())
        if warning.get("kind") == "same_picture_filmed_again"
    ]
    assert f"Scene 2: starting picture {first.picture_id} is filmed again" in again["text"]
    assert "(try 1)" in again["text"]


def test_an_end_picture_on_the_same_start_is_filmed_after_a_judge_fail(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.respond("check_scene_picture", PICTURE_PASSES, PICTURE_PASSES)
    fake_model.respond("check_clip_product", product("fail", "The mug stays empty."))
    producer.told("Draw the start for the second scene.", draw(2), turn())
    producer.woken(turn())
    producer.told("Film the pour.", film(2), turn())
    producer.woken(turn())
    assert "It fails." in recent_results(fake_model)[-1].text

    producer.told("Make the ending show the full cup.", end_picture(2), turn())
    producer.woken(turn())
    start = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    assert end.made_from == start
    producer.told(
        "Film again, with that ending.",
        film(2, end_picture=end.pk, end_picture_reason="Match the finished result."),
        turn(),
    )
    producer.woken(turn())

    assert "It passes." in recent_results(fake_model)[-1].text
    first, second = handoffs("make_broll_clip")
    assert first["starting_picture"] == second["starting_picture"] == start.file
    assert first.get("end_picture") is None and second["end_picture"] == end.file
    assert len(handoffs("draw_scene_picture")) == len(handoffs("make_end_picture")) == 1
    assert not any(
        warning.get("kind") == "same_picture_filmed_again"
        for warning in warnings_for_ad(Job.objects.get())
    )
