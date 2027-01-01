"""On a wide moving shot of a clothes ad, fine texture going soft is not a product fault (spec
#2194, solution E). The product question's words, called directly."""

import hashlib
from typing import Any

import pytest

from agents.models import ToolCall
from chat.models import Session
from evals.clip_product import JUDGE, SOFT_TEXTURE_JUDGE, SOFT_TEXTURE_WORDING_VERSIONS, _judge
from jobs import clip_judge
from jobs.clothes_ad import CLOTHES_AD
from jobs.library import SentList
from jobs.models import Job, ProducedItem, Product, Scene, SceneStep

from .sent_lists import FIXTURE

CLOTHES = {"idea": {"title": "Out the door", "story_shape": CLOTHES_AD}}
GIFT = {"idea": {"title": "A gift", "story_shape": "story"}}


def _shot(distance: str, end_picture: str, plan: dict[str, Any] | None = CLOTHES) -> Scene:
    return Scene(
        job=Job(chosen_plan=plan),
        number=1,
        kind=Scene.Kind.BROLL,
        distance=distance,
        ends_on_end_picture=end_picture,
    )


@pytest.mark.parametrize("scene_agent", [True, False])
def test_a_wide_moving_clothes_shot_is_not_failed_for_soft_texture(scene_agent: bool) -> None:
    today = clip_judge.check_words(clip_judge.PRODUCT_CHECK, scene=scene_agent)
    asked = clip_judge.product_question(_shot("wide", "no"), scene_agent=scene_agent)
    bullet = f"- {clip_judge.SOFT_TEXTURE_NOT_A_FAULT}\n"
    assert asked.count(bullet) == 1
    assert asked.replace(bullet, "") == today
    # It joins the things listed as not a fault.
    assert f"- {clip_judge.SHINY_SURFACE_NOT_A_FAULT}\n{bullet}" in asked


@pytest.mark.parametrize(
    "shot",
    [
        _shot("wide", "yes"),
        _shot("close", "no"),
        _shot("detail", "no"),
        _shot("", ""),
        _shot("wide", ""),
        _shot("wide", "no", GIFT),
        _shot("wide", "no", None),
    ],
    ids=[
        "ends on an end picture",
        "close",
        "detail",
        "boxes not said",
        "a distance from before the box",
        "another ad",
        "no idea",
    ],
)
def test_every_other_shot_is_asked_todays_question(shot: Scene) -> None:
    for scene_agent in (True, False):
        assert clip_judge.product_question(shot, scene_agent=scene_agent) == (
            clip_judge.check_words(clip_judge.PRODUCT_CHECK, scene=scene_agent)
        )


def test_a_ruling_names_the_version_that_excused_soft_texture() -> None:
    asked = {
        clip_judge.wording_version(scene=scene, talking=talking, gender=gender, soft_texture=True)
        for scene in (False, True)
        for talking in (False, True)
        for gender in ("woman", "man")
    }
    assert asked == SOFT_TEXTURE_WORDING_VERSIONS
    assert {_judge(version) for version in asked} == {SOFT_TEXTURE_JUDGE}
    words = clip_judge.product_question(_shot("wide", "no"), scene_agent=False)
    assert SOFT_TEXTURE_JUDGE.endswith(hashlib.sha256(words.encode()).hexdigest()[:12])
    assert _judge(clip_judge.wording_version(scene=True)) == JUDGE


@pytest.mark.django_db
@pytest.mark.parametrize(("filmed_as", "now"), [("yes", "no"), ("no", "yes")])
def test_the_clip_check_goes_by_the_boxes_as_they_are_when_it_asks(
    filmed_as: str, now: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = Session.objects.create()
    job = Job.objects.create(product=Product.objects.create(), session=session, chosen_plan=CLOTHES)
    scene = Scene.objects.create(
        job=job, number=1, kind="broll", distance="wide", ends_on_end_picture=filmed_as
    )
    call = ToolCall.objects.create(
        session=session, job=job, agent="producer", tool="film", call_id="film", arguments={}
    )
    step = SceneStep.objects.create(scene=scene, kind=SceneStep.Kind.FILM_SCENE, tool_call=call)
    sent = SentList.model_validate_json(FIXTURE.read_text()).model_copy(update={"pieces": []})
    clip = ProducedItem.objects.create(
        job=job, scene=scene, step=step, kind="clip", sent=sent.model_dump(mode="json")
    )
    asked = {}

    def answer(_: SceneStep, ask: clip_judge._Ask) -> clip_judge._Answered:
        asked[ask.purpose] = ask.instructions
        return clip_judge._Answered(None, [])

    monkeypatch.setattr(clip_judge, "_answer", answer)
    monkeypatch.setattr(
        clip_judge, "judged_pictures", lambda *_: {"references": [], "frames": [], "sides": []}
    )
    Scene.objects.filter(pk=scene.pk).update(ends_on_end_picture=now)

    ruling = clip_judge.judge_clip(step, clip)

    assert "check_clip_product" in asked
    told = [
        purpose for purpose, words in asked.items() if clip_judge.SOFT_TEXTURE_NOT_A_FAULT in words
    ]
    assert told == (["check_clip_product"] if now == "no" else [])
    assert ruling["wording"] == clip_judge.wording_version(soft_texture=now == "no")
