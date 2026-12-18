"""Spec #1809 Piece 1 free fake run (prototype only): one chat, product link only, every paid
service faked. Prints the last lines the Producer is handed at each of the four moments."""

import os
from collections.abc import Callable
from typing import Any

import pytest
from django.test import override_settings

from agents import plan_card
from agents.models import ToolCall
from agents.one_agent_scenes import with_before_film_fact
from agents.producer_common import ReadEarlierCall
from gateway.fake import FakeModel, turn
from jobs import draw_around
from jobs import picture_rules as rules
from jobs.models import Job

from .conftest import HeldSteps, results_of
from .test_product_videos import read
from .test_proto_draw_around import keeps_in_place
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, free_plan_from, plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]
OUT = os.environ.get("FAKE_RUN_OUT", "/tmp/natural-people-fake-run.txt")


def _ends(text: str) -> str:
    for name in (
        "PEOPLE_FILM_FACT",
        "PEOPLE_BEFORE_FILM",
        "BEFORE_FILM_FACT",
        "BEFORE_IDEAS",
        "PRODUCT_BEFORE_IDEAS",
    ):
        if text.endswith(getattr(rules, name)):
            return name
    return "none of the closings"


@override_settings(QUALITY_CHECKS=True)
def test_one_chat(
    fake_model: FakeModel,
    shampoo_page_url: str,
    say: Callable[..., None],
    steps: HeldSteps,
    api: Any,
    session_id: str,
) -> None:
    out: list[str] = []
    checks: list[tuple[str, bool]] = []
    read(fake_model, say, shampoo_page_url)
    job = Job.objects.get()

    page = ToolCall.objects.filter(tool="read_page").last()
    assert page is not None
    out.append("=== MOMENT 1: read_page answer ends with ===")
    out.append(page.result[-1600:])
    checks.append(
        ("moment 1: page answer ends with the people slice", _ends(page.result) == "BEFORE_IDEAS")
    )

    people_idea = {"face_on_screen": "face_in_view", "who_is_on_screen": "A woman."}
    no_one_idea = {"face_on_screen": "no_one", "who_is_on_screen": "No one."}
    with_people = plan_card._plan_guidance(
        job, people=plan_card._ideas_have_people([], people_idea)
    )
    without = plan_card._plan_guidance(job, people=plan_card._ideas_have_people([], no_one_idea))
    out.append("=== MOMENT 2: plan guidance, idea with people (tail) ===")
    out.append(with_people[-1400:])
    out.append("=== MOMENT 2: plan guidance, idea with no one (tail) ===")
    out.append(without[-500:])
    checks.append(
        ("moment 2: people idea gets slice 2 last", with_people.endswith(rules.PEOPLE_BEFORE_PLAN))
    )
    checks.append(("moment 2: no-one idea gets no slice", rules.PEOPLE_BEFORE_PLAN not in without))

    # Scene 1 talking, scene 2 product only, scene 3 hands on the mug (a people shot) from
    # real photo 2, scene 4 a person with the product not shown.
    walk = {
        "on_screen": "using",
        "starts_from": "drawn",
        "sound": "music",
        "seconds": 3,
        "shows": "A woman closes the window and sets down her keys.",
        "saved_person_in_shot": True,
        "line": None,
        "start_photo": None,
        "product_motion": "not shown",
    }
    scenes = [*MIXED_SCENES[:2], MIXED_SCENES[2] | {"start_photo": 1}, walk]
    arguments = free_plan_from(plan(scenes=scenes, product_photos=[1]))
    arguments["scenes"][2]["hands"] = "Her right hand wraps around the mug as she reads."
    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", arguments)]),
        turn(says="Plan."),
    )
    say("Go with your own pick.")
    planned = results_of("write_plan")[-1]
    out.append("=== MOMENT 3: write_plan answer (tail) ===")
    out.append(planned[-2600:])
    job.refresh_from_db()
    for scene in job.scenes.order_by("number"):
        out.append(
            f"scene {scene.number}: kind={scene.kind} on_screen={scene.on_screen} "
            f"person={scene.saved_person_in_shot} motion={scene.product_motion!r}"
        )
    tail = planned.rpartition(rules.BEFORE_PICTURES)[2]
    checks.append(
        ("moment 3: slice 3 given once", planned.count(rules.PEOPLE_BEFORE_PICTURES) == 1)
    )
    checks.append(("moment 3: names scenes 3 and 4 only", "Scenes 3, 4 show a person." in tail))

    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.draws(draw_around.PURPOSE, keeps_in_place)

    def use(**call: Any) -> str:
        fake_model.respond("produce", turn(calls=[("use_shop_photo", call)]))
        say("Make it.")
        answer = results_of("use_shop_photo")[-1]
        if answer.startswith("Started fitting"):
            steps.run_next()
        return answer

    use(scene=3, library_item=1, method="extend", photo_width=70)
    use(scene=3, library_item=1, method="extend", photo_width=70)
    calls = list(ToolCall.objects.filter(tool="use_shop_photo").order_by("pk"))
    out.append("=== MOMENT 4: use_shop_photo answers on scene 3 (first and redo) ===")
    for call in calls:
        out.append(f"[{call.pk}] ends with {_ends(call.result)}: ...{call.result[-300:]}")
    from jobs.models import SceneStep

    finished = [call for call in calls if call.finished_at is not None]
    made = list(SceneStep.objects.filter(finished_at__isnull=False).order_by("pk"))
    out.append("=== MOMENT 4: the fitted-picture results (first and redo) ===")
    for step in made:
        out.append(f"step {step.pk} {step.status} ends with {_ends(step.result)}")
        out.append(step.result[-2600:])
    checks.append(
        (
            "moment 4: people shot (first and redo) ends with the people film closing",
            len(made) >= 2 and all(_ends(step.result) == "PEOPLE_FILM_FACT" for step in made[:2]),
        )
    )
    out.append("=== MOMENT 4: with_before_film_fact per scene ===")
    for scene in job.scenes.order_by("number"):
        ended = _ends(with_before_film_fact(scene, "Picture ready."))
        out.append(f"scene {scene.number}: {ended}")
    with open(OUT, "w") as written:
        written.write("\n".join(map(str, out)))
    by = {s.number: _ends(with_before_film_fact(s, "x")) for s in job.scenes.all()}
    checks.append(("moment 4: talking scene 1 gets no people slice", by[1] == "BEFORE_FILM_FACT"))
    checks.append(
        ("moment 4: product-only scene 2 gets no people slice", by[2] == "BEFORE_FILM_FACT")
    )
    checks.append(("moment 4: people scene 3 gets slice 4", by[3] == "PEOPLE_FILM_FACT"))
    checks.append(
        ("moment 4: person without product gets slice 4 alone", by[4] == "PEOPLE_BEFORE_FILM")
    )

    earlier = ReadEarlierCall(call_id=finished[0].call_id).run(finished[-1])
    checks.append(
        ("read_earlier_call drops the film closing", rules.PEOPLE_BEFORE_FILM not in earlier.text)
    )
    split = rules.split_picture_answer(made[0].result)
    checks.append(("split keeps the closing as one block", split[1] == rules.PEOPLE_FILM_FACT))

    # Piece 3: with SAVE_FILM_REQUESTS on, film calls are kept as written and the Producer is
    # asked for every remaining scene's film request.
    from django.conf import settings as live

    from agents.one_agent_filming import saved_film_request

    from .test_one_agent_film import film

    live.SAVE_FILM_REQUESTS = True
    try:
        actions = "She turns the page with her free hand, eyes on the text, and sips."
        fake_model.respond(
            "produce",
            turn(calls=[film(3, actions=actions), film(4)]),
            turn(says="Film requests written."),
        )
        say("Film them.")
    finally:
        live.SAVE_FILM_REQUESTS = False
    filmed = results_of("film")
    out.append("=== PIECE 3: film answers with SAVE_FILM_REQUESTS ===")
    out.extend(filmed)
    kept = list(ToolCall.objects.filter(tool="film").order_by("pk"))
    out.append("kept film calls: " + str([call.arguments for call in kept]))
    checks.append(
        (
            "piece 3: film answers ask for the remaining film requests",
            filmed == [saved_film_request(3, None), saved_film_request(4, None)],
        )
    )
    checks.append(
        (
            "piece 3: film calls kept as written, nothing filmed",
            len(kept) == 2
            and kept[0].arguments.get("actions") == actions
            and fake_model.broll_clips_asked == []
            and not SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).exists(),
        )
    )
    # Piece 2: the old posing lines are gone from what the Producer reads.
    from pathlib import Path

    from agents import one_agent_filming

    root = Path(__file__).resolve().parents[2]
    guides = (root / "docs/playbooks/setting-the-scene.md").read_text() + (
        root / "docs/playbooks/people.md"
    ).read_text()
    form = Path(plan_card.__file__).read_text()
    for old_line in ("a small smile", "a glance down at the product", "point toward the product"):
        checks.append((f"piece 2: guides drop {old_line!r}", old_line not in guides))
    checks.append(("piece 2: people.md drops 'pose, grip'", "natural pose, grip" not in guides))
    checks.append(("piece 2: ideas form drops 'hold it,'", "hold it, give it" not in form))
    checks.append(
        (
            "piece 2: film form drops 'relaxed face'",
            "relaxed face" not in one_agent_filming.FILM_ACTIONS_HELP,
        )
    )

    out.append("=== CHECKS ===")
    out.extend(f"{'PASS' if ok else 'FAIL'}  {name}" for name, ok in checks)
    with open(OUT, "w") as written:
        written.write("\n".join(map(str, out)))
    assert all(ok for _, ok in checks), [name for name, ok in checks if not ok]
