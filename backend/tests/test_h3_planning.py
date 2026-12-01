"""H3 plans and length checks through the producer's chat, with paid services scripted."""

from collections.abc import Callable
from typing import Any

import pytest
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from jobs.models import QUALITY_FIELDS, Job
from jobs.plan_rules import AT_LEAST_ONE_BROLL, MIDDLE_IS_BROLL, STYLE_AND_STATE
from jobs.planning import BRAND_RULE

from .conftest import (
    NO_CHOICES,
    PRODUCT_PAGE,
    READABLE,
    a_plan_with,
    broll,
    facts_ok,
    handoffs,
    paid_for,
    plan_for_scenes,
    recorded,
    results_of,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("historical_planning_tools"),
]


def h3_plan(count: int = 3) -> dict[str, Any]:
    """The mug's H3 plan of `count` scenes, meeting spec #401's plan rules: talking first and
    last, B-roll in the middle but for scene 3 of a longer plan, which she talks in while
    she drinks from the mug, and each talking scene's style and product state different from
    the talking scene before it."""
    middle = [
        {
            "line": "Enjoy the Stoneware Mug at home with your favourite drink, and get "
            "yours today for just $24.00 from the shop.",
            "kind": "talking",
            "shows": f"the presenter sips tea from the mug in scene {number}",
            "talking_style": "talking while doing it",
            "product_state": "in use",
            "shows_to_lens": False,
        }
        if number == 3
        else broll(
            {
                "line": "Enjoy the Stoneware Mug at home with your favourite drink, and get "
                "yours today for just $24.00 from the shop.",
                "shows": f"a hand sets the mug down on the table in scene {number}",
                "kind_why": "The mug on the table cannot be shown at arm's length.",
            }
        )
        for number in range(3, count)
    ]
    last_in_use = count == 3
    scenes = [
        {
            "line": "Meet the Stoneware Mug, made for your morning tea and easy evenings "
            "with a drink you can enjoy at home.",
            "kind": "talking",
            "shows": "the presenter shows the mug to the lens",
            "talking_style": "selfie",
            "product_state": "out of the box",
            "shows_to_lens": True,
        },
        broll(
            {
                "line": "It holds 350 ml of your favourite hot tea, with a hand thrown finish "
                "that makes each drink feel special.",
                "shows": "tea pours into the mug",
                "kind": "broll",
                "kind_why": "The close view inside the mug cannot be shown at arm's length.",
            }
        ),
        *middle,
        {
            "line": "Enjoy the Stoneware Mug at home with your favourite drink, and get "
            "yours today for $24.00 from Kiln & Co.",
            "kind": "talking",
            "shows": "the presenter drinks from the mug"
            if last_in_use
            else f"the presenter displays the mug in scene {count}",
            "talking_style": "propped",
            # Scene 3 of a longer plan is already in use.
            "product_state": "in use" if last_in_use else "out of the box",
            "shows_to_lens": not last_in_use,
        },
    ]
    return a_plan_with(scenes=scenes)


def script_plan(
    fake_model: FakeModel,
    link: str,
    plan: dict[str, Any],
    *,
    target: int | None = None,
    checks: bool = False,
) -> None:
    """Read the page and save the dialogue and scenes through the checked plan."""
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": link, "target_seconds": target})]),
        turn(calls=[("write_plan", plan_for_scenes(plan))]),
        *([turn(calls=[("run_planning_checks", NO_CHOICES)])] if checks else []),
        turn(says="Here is your ad's plan."),
    )
    fake_model.respond("check_page", READABLE)


def script_historical_plan(
    fake_model: FakeModel,
    link: str,
    *plans: dict[str, Any],
    target: int | None = None,
    checks: bool = False,
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": link, "target_seconds": target})]),
        turn(calls=[("plan_ad", {})]),
        *([turn(calls=[("run_planning_checks", NO_CHOICES)])] if checks else []),
        turn(says="Here is your ad's plan."),
    )
    fake_model.respond("check_page", READABLE)
    fake_model.respond("plan_ad", *plans)


@pytest.mark.usefixtures("historical_planning_tools")
def test_a_new_plan_keeps_the_kind_and_why_of_every_scene(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], settings: Settings
) -> None:
    script_historical_plan(fake_model, product_page_url, h3_plan())

    say(product_page_url)

    job = Job.objects.get()
    assert list(job.scenes.values_list("kind", "kind_why")) == [
        ("talking", ""),
        ("broll", "The close view inside the mug cannot be shown at arm's length."),
        ("talking", ""),
    ]
    assert results_of("plan_ad")[0].startswith("Planned 3 scenes.")


@pytest.mark.usefixtures("historical_planning_tools")
def test_repeated_claims_go_straight_from_planning_to_the_planning_checks(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    settings: Settings,
    api: APIClient,
) -> None:
    settings.QUALITY_CHECKS = True
    plan = h3_plan()
    lines = [
        "Meet the Stoneware Mug. It holds 350 ml of your favourite tea at home.",
        "It holds 350 ml of hot tea, with a hand thrown finish for every drink.",
        "It holds 350 ml. Get your Stoneware Mug for $24.00 from Kiln & Co.",
    ]
    for scene, line in zip(plan["plan"]["scenes"], lines, strict=True):
        scene["line"] = line
    script_historical_plan(fake_model, product_page_url, plan, checks=True)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))

    say(product_page_url)

    assert results_of("plan_ad")[0].startswith("Planned 3 scenes.")
    assert results_of("run_planning_checks")[0].startswith("The checks passed.")
    job = Job.objects.get()
    shown = api.get(f"/api/jobs/{job.pk}/").json()
    assert [scene["line"] for scene in shown["scenes"]] == lines
    assert paid_for(including_card=False) == [
        "check_page",
        "copy_page_text",
        "note_face",
        "note_face",
        "label_photo",
        "label_photo",
        "plan_ad",
        "fact_check",
    ]


@pytest.mark.usefixtures("historical_planning_tools")
def test_a_talking_lines_own_opinion_needs_no_source_at_the_fact_check(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    from jobs.planning import NOT_A_CLAIM, SPOKEN_LINE_RULE

    line = "Okay, I'm obsessed with this Stoneware Mug. My mornings feel better already."
    plan = h3_plan()
    plan["plan"]["scenes"][0]["line"] = line
    script_historical_plan(fake_model, product_page_url, plan, checks=True)

    def check(request: Any) -> dict[str, Any]:
        assert NOT_A_CLAIM in request.instructions
        assert request.handoff.lines[0].line == line
        return facts_ok(1, 2, 3)

    fake_model.answer_unscripted("fact_check", check)

    say(product_page_url)

    planner = next(asked for asked in fake_model.asked if asked.purpose == "plan_ad")
    assert SPOKEN_LINE_RULE in planner.instructions
    assert results_of("run_planning_checks")[0].startswith("The checks passed.")
    assert not any(asked.purpose == "rewrite_line" for asked in fake_model.asked)


@pytest.mark.usefixtures("historical_planning_tools")
def test_a_casual_recommendation_keeps_the_price_and_brand_through_planning_checks(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    plan = h3_plan()
    closer = (
        "Honestly, I love this Stoneware Mug. Grab yours for twenty four dollars from Kiln & Co."
    )
    plan["plan"]["scenes"][-1]["line"] = closer
    script_historical_plan(fake_model, product_page_url, plan, checks=True)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))

    say(product_page_url)

    assert len([asked for asked in fake_model.asked if asked.purpose == "plan_ad"]) == 1
    assert results_of("run_planning_checks")[0].startswith("The checks passed.")
    assert Job.objects.get().scenes.get(number=3).line == closer


@pytest.mark.usefixtures("historical_planning_tools")
def test_a_new_plan_keeps_its_quality_fields_on_the_scenes_and_the_job(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], settings: Settings
) -> None:
    plan = h3_plan(4)
    plan["plan"]["scenes"][3].update(product_state="beside its box", packaging_photo=2)
    script_historical_plan(fake_model, product_page_url, plan)

    say(product_page_url)

    job = Job.objects.get()
    assert list(
        job.scenes.values_list("talking_style", "product_state", "shows_to_lens", "packaging_photo")
    ) == [
        ("selfie", "out of the box", True, None),
        ("", "", False, None),
        ("talking while doing it", "in use", False, None),
        ("propped", "beside its box", True, 2),
    ]
    assert (job.brand, job.end_card_line, job.end_card_price) == (
        "Kiln & Co",
        "Hand-thrown, holds 350 ml, dishwasher safe.",
        "$24.00",
    )


@pytest.mark.usefixtures("historical_planning_tools")
def test_a_plan_without_talking_styles_is_kept_with_a_developer_notice(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    # Ticket #403: a talking scene names its style and product state. It never sent a plan
    # back in round 12, so the planner is only told it (Julian, Nov 9 2026, rules review).
    bare = h3_plan()
    bare["plan"]["scenes"] = [
        {key: value for key, value in scene.items() if key not in QUALITY_FIELDS}
        for scene in bare["plan"]["scenes"]
    ]
    script_historical_plan(fake_model, product_page_url, bare)

    say(product_page_url)

    job = Job.objects.get()
    assert [asked.purpose for asked in fake_model.asked].count("plan_ad") == 1
    assert results_of("plan_ad")[0].startswith("Planned 3 scenes.")
    assert list(job.scenes.values_list("talking_style", "product_state")) == [
        ("", ""),
        ("", ""),
        ("", ""),
    ]
    assert any(
        "The plan was kept though it breaks a rule the planner is told" in text
        and STYLE_AND_STATE in " ".join(text.split())
        for _, text in recorded(api, session_id)
    )


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (
            {"brand": "Acme Pottery"},
            'The brand "Acme Pottery" isn\'t in the page text. ' + BRAND_RULE,
        ),
        (
            {"last_line": "Enjoy the Stoneware Mug at home, and get yours today for $24.00."},
            'The last scene\'s line must say the brand, "Kiln & Co"',
        ),
        (
            {"end_card_line": "The only mug you will ever need."},
            "The end card line \"The only mug you will ever need.\" isn't the page's own words",
        ),
        ({"end_card_price": "$19.99"}, 'The end card price "$19.99" isn\'t on the page'),
        # The page says "350 ml", a number but never a price.
        ({"end_card_price": "$350"}, 'The end card price "$350" isn\'t on the page'),
    ],
)
@pytest.mark.usefixtures("historical_planning_tools")
def test_a_brand_or_end_card_not_from_the_page_is_kept_with_a_developer_notice(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    change: dict[str, str],
    why: str,
) -> None:
    # Spec #401's brand and end card rules never sent a plan back in round 12: the planner
    # is only told them (Julian, Nov 9 2026, rules review).
    broken = h3_plan()
    if "last_line" in change:
        broken["plan"]["scenes"][-1]["line"] = change["last_line"]
    else:
        broken["plan"].update(change)
    script_historical_plan(fake_model, product_page_url, broken)

    say(product_page_url)

    assert [asked.purpose for asked in fake_model.asked].count("plan_ad") == 1
    assert results_of("plan_ad")[0].startswith("Planned 3 scenes.")
    assert any(why in text for _, text in recorded(api, session_id))


def a_page_that_never_writes_its_brand(httpserver: HTTPServer) -> str:
    """The mug's page with its brand only in its link, as Krave Beauty's cleanser page writes
    "KraveBeauty" (#423): no brand in its title, its words or its product data."""
    page = PRODUCT_PAGE.replace("Stoneware Mug | Kiln & Co", "Stoneware Mug").replace(
        '"brand": {{"@type": "Brand", "name": "Kiln & Co"}},', ""
    )
    assert "Kiln" not in page
    side = httpserver.url_for("/cdn/mug-side.png")
    httpserver.expect_request("/products/kilnandco-stoneware-mug").respond_with_data(
        page.format(side=side), content_type="text/html; charset=utf-8"
    )
    return httpserver.url_for("/products/kilnandco-stoneware-mug")


def a_plan_with_no_brand() -> dict[str, Any]:
    """The mug's plan for a page that never writes its brand: no brand, and no brand in any
    line. The page's photos are the mug's own, served by product_page_url."""
    plan = h3_plan()
    plan["plan"]["brand"] = ""
    plan["plan"]["scenes"][-1]["line"] = (
        "Enjoy the Stoneware Mug at home with your favourite drink, and get yours today "
        "for $24.00 from the shop."
    )
    return plan


@pytest.mark.usefixtures("historical_planning_tools")
def test_a_page_that_never_writes_its_brand_plans_with_no_brand_in_the_last_line(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    link = a_page_that_never_writes_its_brand(httpserver)
    script_historical_plan(fake_model, link, a_plan_with_no_brand())

    say(link)

    job = Job.objects.get()
    assert results_of("plan_ad")[0].startswith("Planned 3 scenes.")
    assert [asked.purpose for asked in fake_model.asked].count("plan_ad") == 1
    assert (job.brand, job.end_card_line, job.end_card_price) == (
        "",
        "Hand-thrown, holds 350 ml, dishwasher safe.",
        "$24.00",
    )
    planner = next(asked for asked in fake_model.asked if asked.purpose == "plan_ad")
    assert BRAND_RULE in " ".join(planner.instructions.split())


@pytest.mark.usefixtures("historical_planning_tools")
def test_a_brand_the_page_text_never_writes_is_noticed_even_when_the_link_has_it(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    product_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    link = a_page_that_never_writes_its_brand(httpserver)
    guessed = h3_plan()
    guessed["plan"]["brand"] = "KilnandCo"
    script_historical_plan(fake_model, link, guessed)

    say(link)

    assert [asked.purpose for asked in fake_model.asked].count("plan_ad") == 1
    assert any(
        f'The brand "KilnandCo" isn\'t in the page text. {BRAND_RULE}' in text
        for _, text in recorded(api, session_id)
    )


@pytest.mark.usefixtures("historical_planning_tools")
def test_the_page_words_of_the_brand_and_end_card_are_matched_however_they_are_written(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    plan = h3_plan()
    # The page writes the price "24.00 USD" in its product data and "$24.00" in its text.
    plan["plan"].update(
        brand="kiln & co", end_card_line="Hand thrown, holds 350 ml", end_card_price="$24"
    )
    script_historical_plan(fake_model, product_page_url, plan)

    say(product_page_url)

    job = Job.objects.get()
    assert (job.brand, job.end_card_line, job.end_card_price) == (
        "Kiln & Co",
        "Hand thrown, holds 350 ml",
        "$24",
    )


@pytest.mark.usefixtures("historical_planning_tools")
def test_a_plan_with_five_scenes_is_refused_and_the_planner_fixes_it(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], settings: Settings
) -> None:
    script_historical_plan(fake_model, product_page_url, h3_plan(5), h3_plan(4))

    say(product_page_url)

    assert Job.objects.get().scenes.count() == 4
    requests = [asked for asked in fake_model.asked if asked.purpose == "plan_ad"]
    assert (
        "With no target length, plan 3 or 4 scenes: the hook, 1 or 2 body scenes and the call "
        "to action." in requests[1].instructions
    )


@pytest.mark.parametrize(
    ("scene", "change", "why"),
    [
        (1, {"kind": None}, "Input should be 'talking' or 'broll'"),
        (1, {"shows": None}, "needs an action with the product"),
        (2, {"kind_why": ""}, "needs why it cannot be shown at arm's length"),
        (1, {"packaging_photo": 0}, "a picture's library number, from 1"),
        (
            1,
            {
                "kind": "broll",
                "kind_why": "Needs a close view",
                "person_shown": "no face",
                "broll_kind": "showcase",
            },
            "The first scene is the person talking to camera",
        ),
    ],
)
@pytest.mark.usefixtures("historical_planning_tools")
def test_a_kind_that_cannot_be_filmed_is_refused_before_the_plan_is_kept(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    settings: Settings,
    scene: int,
    change: dict[str, Any],
    why: str,
) -> None:
    bad = h3_plan()
    bad["plan"]["scenes"][scene - 1].update(change)
    script_historical_plan(fake_model, product_page_url, bad, h3_plan())

    say(product_page_url)

    requests = [asked for asked in fake_model.asked if asked.purpose == "plan_ad"]
    assert why in requests[1].instructions
    assert Job.objects.get().scenes.count() == 3


@pytest.mark.usefixtures("historical_planning_tools")
def test_an_owners_long_target_allows_more_than_four_scenes_and_needs_no_measured_voice(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], settings: Settings
) -> None:
    script_historical_plan(fake_model, product_page_url, h3_plan(7), target=70, checks=True)
    fake_model.respond("fact_check", facts_ok(*range(1, 8)))

    say(f"Make a 70 second ad for {product_page_url}")

    job = Job.objects.get()
    assert job.scenes.count() == 7
    assert results_of("run_planning_checks")[0].startswith("The checks passed.")
    assert not {"design_voice", "measure_voice"} & set(paid_for())


def test_a_no_face_scene_may_show_her_feet(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    plan = h3_plan()
    action = "Her feet walk across the kitchen floor beside the mug on a low stool."
    plan["plan"]["scenes"][1]["shows"] = action
    script_plan(fake_model, product_page_url, plan, checks=True)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))

    say(product_page_url)

    assert results_of("run_planning_checks")[0].startswith("The checks passed.")
    scene = Job.objects.get().scenes.get(number=2)
    assert (scene.on_screen, scene.saved_person_in_shot, scene.shows) == ("using", False, action)
    assert handoffs("fact_check")[0]["lines"][1]["shows"] == action


@pytest.mark.parametrize("target", [None, 50], ids=["no target", "owner target"])
def test_a_43_second_ad_keeps_its_plan_with_an_optional_target(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], target: int | None
) -> None:
    plan = h3_plan(4)
    for scene in plan["plan"]["scenes"]:
        scene["line"] = "Stoneware Mug " + " ".join(["tea"] * 23)
    plan["plan"]["scenes"][-1]["line"] = "Kiln & Co " + " ".join(["tea"] * 22)
    script_plan(fake_model, product_page_url, plan, target=target, checks=True)
    fake_model.respond("fact_check", facts_ok(1, 2, 3, 4))

    say(product_page_url)

    result = results_of("run_planning_checks")[-1]
    assert result.startswith("The checks passed.")
    assert "Planned length with the end card: 43 seconds" in result
    assert list(Job.objects.get().scenes.values_list("line", flat=True)) == [
        scene["line"] for scene in plan["plan"]["scenes"]
    ]
    assert "shorten_script" not in {request.purpose for request in fake_model.asked}


@pytest.mark.usefixtures("historical_planning_tools")
def test_a_plan_with_no_broll_and_two_selfies_is_kept_and_noticed_in_the_rules_words(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    # Ticket #403, through the chat from the product link alone: every scene talking, the
    # middle one a selfie like the opening. The rules never sent a plan back in round 12, so
    # the plan goes ahead and a developer notice names each rule it breaks, in its words
    # (Julian, Nov 9 2026, rules review).
    bad = h3_plan()
    bad["plan"]["scenes"][1] = {
        **bad["plan"]["scenes"][0],
        "line": bad["plan"]["scenes"][1]["line"],
        "shows": "the presenter lifts the mug beside her face",
        "product_state": "in use",
        "shows_to_lens": False,
    }
    script_historical_plan(fake_model, product_page_url, bad)

    say(product_page_url)

    assert [asked.purpose for asked in fake_model.asked].count("plan_ad") == 1
    job = Job.objects.get()
    assert list(job.scenes.order_by("number").values_list("kind", "talking_style")) == [
        ("talking", "selfie"),
        ("talking", "selfie"),
        ("talking", "propped"),
    ]
    said = [" ".join(text.split()) for _, text in recorded(api, session_id)]
    assert any(
        "The plan has no B-roll scene." in text and AT_LEAST_ONE_BROLL in text for text in said
    )
    assert any(MIDDLE_IS_BROLL in text for text in said)
