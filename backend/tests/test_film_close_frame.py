import pytest
from django.utils import timezone

from agents.loop import Refused
from agents.models import ToolCall
from agents.one_agent_filming import FilmScene, TinyFilmBlocked
from agents.scene_agent.close_frame import NO_CLOSE_FRAME_PREFIX, WHOLE_STARTING_PICTURE
from agents.scene_agent.picture_check import PICTURE_HEIGHT, PRODUCT_HEIGHT, REAL_PRODUCT
from agents.scene_prompts import PULL_BACK, PUSH_IN, PinnedMove
from chat.models import Session
from jobs.models import Job, ProducedItem, Product, Scene


@pytest.fixture
def starting_picture(session_id: str) -> ProducedItem:
    session = Session.objects.get(pk=session_id)
    product = Product.objects.create(session=session, product_name="Charm", longest_side_mm=9)
    job = Job.objects.create(session=session, product=product)
    scene = job.scenes.create(number=1, kind=Scene.Kind.SILENT)
    return ProducedItem.objects.create(
        job=job,
        scene=scene,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        file="starting.png",
        ruling={REAL_PRODUCT: True, PRODUCT_HEIGHT: 57, PICTURE_HEIGHT: 2048},
    )


def _film_call(
    picture: ProducedItem, move: PinnedMove, *, previewed: bool
) -> tuple[FilmScene, ToolCall]:
    job = picture.job
    session = job.session
    assert session is not None
    if previewed:
        ToolCall.objects.create(
            session=session,
            job=job,
            agent="producer",
            tool="show_close_frame",
            call_id="preview",
            arguments={"scene": 1, "closeness": 2},
            answer="made",
            result=f"{NO_CLOSE_FRAME_PREFIX} the crop keeps too few pixels.",
            finished_at=timezone.now(),
            pictures=[
                {"label": WHOLE_STARTING_PICTURE.format(number=picture.pk), "key": picture.file}
            ],
        )
    tool = FilmScene.model_validate(
        {"scene": 1, "description": "A slow camera move.", "sounds": "Room tone.", "move": move}
    )
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="film",
        call_id="film",
        arguments=tool.model_dump(),
    )

    return tool, call


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("move", "previewed"),
    [(PUSH_IN, False), (PULL_BACK, True)],
    ids=["before-preview", "pull-back"],
)
def test_a_move_still_requires_its_close_frame(
    starting_picture: ProducedItem, move: PinnedMove, previewed: bool
) -> None:
    tool, call = _film_call(starting_picture, move, previewed=previewed)

    with pytest.raises(Refused, match="Use show_close_frame"):
        tool.frames(call, starting_picture)


@pytest.mark.django_db
def test_a_small_unpinned_push_in_still_refuses_a_tiny_product(
    starting_picture: ProducedItem,
) -> None:
    tool, call = _film_call(starting_picture, PUSH_IN, previewed=True)
    first, last, _ = tool.frames(call, starting_picture)
    assert first == starting_picture.file and last is None
    scene = starting_picture.scene
    assert scene is not None

    with pytest.raises(TinyFilmBlocked, match="57 px"):
        tool._refuse_an_unpinned_clip(
            call, scene, starting_picture, has_last_frame=last is not None
        )
