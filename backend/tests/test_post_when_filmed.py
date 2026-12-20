"""A scene's starting picture shows in the owner's chat only once it is filmed (spec #1970):
the film call posts the picture it films, labelled with its scene and version, unless that
picture is already in the chat with its scene's label. Direct, no model calls."""

import pytest
from pytest_django import Settings

from agents import show_pictures
from agents.loop import Refused
from agents.one_agent_filming import STOPPED_BEFORE_FILMING, FilmScene
from chat.models import Attachment, Session
from jobs import work
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .conftest import HeldSteps
from .test_same_starting_picture import _film, _starting_picture

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("steps")]


@pytest.fixture
def scene(session_id: str) -> Scene:
    job = Job.start(Session.objects.get(pk=session_id))
    return job.scenes.create(number=1, kind=Scene.Kind.SILENT)


def film(scene: Scene, **extra: object) -> str:
    call = _film(scene, **extra)
    answer = FilmScene.model_validate(call.arguments).run(call)
    assert isinstance(answer, str)
    return answer


def scene_pictures(scene: Scene) -> list[Attachment]:
    return list(Attachment.objects.filter(message__session=scene.job.session, scene__isnull=False))


def test_filming_posts_the_starting_picture_once_with_its_scene_and_version(
    scene: Scene,
) -> None:
    picture = _starting_picture(scene)

    answer = film(scene)

    [posted] = scene_pictures(scene)
    assert (posted.file, posted.kind) == (picture.file, Attachment.Kind.PICTURE)
    assert (posted.scene, posted.ad) == (1, scene.job.number)
    assert posted.version == work.version_label(picture)
    assert f"Starting picture {picture.pk} is now in the chat (chat picture 1)." in answer


def test_a_film_call_run_again_posts_nothing_new(scene: Scene) -> None:
    _starting_picture(scene)
    call = _film(scene)
    first = FilmScene.model_validate(call.arguments).run(call)
    again = FilmScene.model_validate(call.arguments).run(call)
    assert again == first
    assert len(scene_pictures(scene)) == 1


def test_filming_again_from_a_picture_already_in_the_chat_posts_nothing_new(
    scene: Scene, steps: HeldSteps
) -> None:
    picture = _starting_picture(scene)
    film(scene)
    SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).update(
        status=SceneStep.Status.FINISHED
    )
    answer = film(scene, same_picture_reason="A slower take of the same picture.")
    assert answer.startswith("Started filming")
    assert "is now in the chat" not in answer
    assert [each.file for each in scene_pictures(scene)] == [picture.file]


def test_a_picture_show_pictures_posted_with_its_scene_is_not_posted_again(
    scene: Scene,
) -> None:
    picture = _starting_picture(scene)
    session = scene.job.session
    assert session is not None
    call = session.tool_calls.create(
        agent="producer", tool="show_pictures", call_id="show", arguments={}
    )
    show_pictures.ShowPictures(pictures=[picture.pk]).run(call)

    answer = film(scene)

    assert "is now in the chat" not in answer
    assert len(scene_pictures(scene)) == 1


def test_a_refused_film_call_posts_nothing(scene: Scene) -> None:
    _starting_picture(scene)
    with pytest.raises(Refused):
        film(scene, picture=999_999)
    assert not scene_pictures(scene)


def test_a_newer_picture_is_posted_when_it_is_filmed(scene: Scene) -> None:
    first = _starting_picture(scene)
    film(scene)
    SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).update(
        status=SceneStep.Status.FINISHED
    )
    newer = _starting_picture(scene, version=2)

    film(scene)

    assert [each.file for each in scene_pictures(scene)] == [first.file, newer.file]


def test_with_filming_switched_off_the_film_call_posts_the_picture_it_names(
    scene: Scene, settings: Settings
) -> None:
    settings.STOP_BEFORE_FILMING = True
    picture = _starting_picture(scene)

    assert film(scene) == STOPPED_BEFORE_FILMING
    assert film(scene) == STOPPED_BEFORE_FILMING

    [posted] = scene_pictures(scene)
    assert (posted.file, posted.scene) == (picture.file, 1)
    assert not SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).exists()
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP).count() == 0


def test_filming_an_older_picture_again_posts_it_again_as_the_cards_newest(
    scene: Scene,
) -> None:
    first = _starting_picture(scene)
    film(scene)
    SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).update(
        status=SceneStep.Status.FINISHED
    )
    newer = _starting_picture(scene, version=2)
    film(scene)
    SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).update(
        status=SceneStep.Status.FINISHED
    )

    film(scene, picture=first.pk, same_picture_reason="The first angle was better.")

    # The card takes the scene's last posted picture as the one its clip is filmed from.
    assert [each.file for each in scene_pictures(scene)] == [first.file, newer.file, first.file]


@pytest.mark.parametrize("named", ["no-picture", "a-wrong-number"])
def test_with_filming_switched_off_a_film_call_with_no_usable_picture_posts_nothing(
    scene: Scene, settings: Settings, named: str
) -> None:
    settings.STOP_BEFORE_FILMING = True
    if named == "a-wrong-number":
        _starting_picture(scene)
    extra = {"picture": 999_999} if named == "a-wrong-number" else {}
    assert film(scene, **extra) == STOPPED_BEFORE_FILMING
    assert not scene_pictures(scene)
