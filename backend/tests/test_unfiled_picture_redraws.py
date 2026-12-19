from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.one_agent_changes import FileSceneChange
from agents.one_agent_scenes import DrawScenePicture
from agents.product_shots import DrawProductShots, Redo, Shot
from chat import messages
from chat.models import Attachment, Message, Session
from jobs.models import Job, ProducedItem, SceneStep

from .conftest import chat, recorded
from .library_photos import label, page_photo

KIND = "picture_redraw_without_filing"


def show_ad(session: Session, ad: Job) -> None:
    finished = ad.produced.create(kind=ProducedItem.Kind.FINISHED_AD, file="finished.mp4")
    messages.add(
        session,
        role=Message.Role.AGENT,
        text="Here's your ad.",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, finished.file)],
        ad=ad.number,
    )


@pytest.mark.django_db
@pytest.mark.parametrize("state", ["shown", "filed", "first build"])
def test_only_unfiled_redraws_of_shown_ads_are_recorded(
    api: APIClient, session_id: str, state: str, sentry_events: list[dict[str, Any]]
) -> None:
    session = Session.objects.get(pk=session_id)
    ad = Job.start(session)
    ad.scenes.create(number=1, shows="The product sits on a table.")
    ask = "Put the product on a white table."
    if state != "first build":
        show_ad(session, ad)
        messages.add(session, role=Message.Role.USER, text=ask)
    if state == "filed":
        file = FileSceneChange(
            scene=1, instruction=ask, quotes=[ask], new_asked_change=ask, product_looks_wrong=False
        )
        filing_call = ToolCall.objects.create(
            session=session,
            job=ad,
            agent="producer",
            tool=file.name,
            call_id="filing",
            arguments=file.model_dump(),
        )
        file.run(filing_call)
    tool = DrawScenePicture(
        scene=1,
        real_size="The product is 9 cm tall.",
        product_words="none in view",
        description="The product sits on a table in daylight.",
        one_step_because="The full product is visible.",
    )
    call = ToolCall.objects.create(
        session=session,
        job=ad,
        agent="producer",
        tool=tool.name,
        call_id="redraw",
        arguments=tool.model_dump(),
    )

    answer = "Started scene 1's starting picture. You'll see it when it's ready."
    assert tool.run(call) == answer
    # Restarting the saved call resumes the same work, so it must not count twice.
    assert tool.run(call) == answer
    expected = (
        [("info", "Ad 1 scene 1: draw_scene_picture requested a starting picture without filing.")]
        if state == "shown"
        else []
    )
    assert recorded(api, session_id, kind=KIND) == expected
    assert all("without filing" not in text for _, text in chat(api, session_id))
    assert sentry_events == []


@pytest.mark.django_db
def test_product_shot_redos_are_recorded_under_the_tool_the_producer_called(
    api: APIClient, session_id: str
) -> None:
    session = Session.objects.get(pk=session_id)
    ad = Job.start(session)
    photo = page_photo(ad, label("side", "front", "blue", "The product seen from the front."))
    scene = ad.scenes.create(
        number=1, shows="The product sits on a table.", photo_this_way=str(photo)
    )
    first = DrawProductShots(
        people_place_light="Daylight on a white table.",
        shots=[
            Shot(
                scene=1,
                description=scene.shows,
                real_size="The product is 9 cm tall.",
                product_words="none in view",
                photo_this_way=None,
                on_product="nothing",
            )
        ],
    )
    first_call = ToolCall.objects.create(
        session=session,
        job=ad,
        agent="producer",
        tool=first.name,
        call_id="first-product-shot",
        arguments=first.model_dump(),
    )
    answer = (
        "Started scenes 1. Each drawn starting picture uses one shop photo, is checked "
        "against it and arrives on its own."
    )
    assert first.run(first_call) == answer
    assert recorded(api, session_id, kind=KIND) == []
    scene.steps.update(status=SceneStep.Status.FINISHED)
    show_ad(session, ad)

    redo = DrawProductShots(redo=[Redo(scene=1, change="Light it from the other side.")])
    redo_call = ToolCall.objects.create(
        session=session,
        job=ad,
        agent="producer",
        tool=redo.name,
        call_id="redo-product-shot",
        arguments=redo.model_dump(),
    )
    assert redo.run(redo_call) == answer
    assert redo.run(redo_call) == answer
    assert recorded(api, session_id, kind=KIND) == [
        ("info", "Ad 1 scene 1: draw_product_shots requested a starting picture without filing.")
    ]
