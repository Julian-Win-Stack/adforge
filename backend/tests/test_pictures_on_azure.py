"""Where a picture is drawn (ADR 0071): Azure's 2.6, then Azure's 2.5, then, for a shop owner's
account, OpenAI's own API. Everyone else's pictures wait for Azure, and go to OpenAI only when
Azure's safety filter refused them on both models."""

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat.models import Session
from gateway import gateway, service_limits
from gateway.fake import FakeModel
from gateway.models import ModelCall, ServicePace
from gateway.types import BlockedBySafetyFilter, Picture, RefusedForMoney
from jobs.checked_pictures import tried_before
from jobs.models import Job, ProducedItem

from .conftest import HeldSteps, chat, recorded, shop_owner
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling, run
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [pytest.mark.django_db]

OUT_OF_MONEY = RefusedForMoney(
    "Error code: 429 - You exceeded your current quota, please check your plan and billing "
    "details. (insufficient_quota)"
)
DOWN = OutsideServiceDown("Error code: 500 - Azure is down")
REFUSED = BlockedBySafetyFilter("content_policy_violation")

AZURE_2_6 = ("azure", "gpt-image-2.6-sunburst")
AZURE_2_5 = ("azure", "gpt-image-2.5-sunburst")
OPENAI = ("fake", "gpt-image-2.6-sunburst")


@pytest.fixture(autouse=True)
def azure_set_up(settings: Settings) -> None:
    settings.AZURE_PICTURES_KEY = "azure-key"
    settings.AZURE_PICTURES_BASE_URL = "https://ours.openai.azure.com/openai/v1/"
    settings.AZURE_PICTURES_PER_MINUTE = 100


@pytest.fixture
def users_ad() -> Job:
    return Job.start(Session.objects.create(owner=shop_owner()))


@pytest.fixture
def staff_ad() -> Job:
    staff = User.objects.create_user("julian", password="x", is_staff=True)
    return Job.start(Session.objects.create(owner=staff))


@pytest.fixture(params=["user", "staff"])
def any_ad(request: pytest.FixtureRequest) -> Job:
    ad: Job = request.getfixturevalue("users_ad" if request.param == "user" else "staff_ad")
    return ad


def staff_client(ad: Job) -> APIClient:
    client = APIClient()
    assert ad.session is not None
    client.force_authenticate(ad.session.owner)
    return client


def script_pictures(fake_model: FakeModel) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


def draw_one(job: Job | None) -> str:
    return gateway.draw_picture(job=job, purpose="draw_person", prompt="A potter.")


def asked() -> list[tuple[str, str]]:
    """Each picture call in turn: the service and the model it was asked of."""
    return list(ModelCall.objects.order_by("id").values_list("provider", "model"))


def fill(model: str, places: int) -> None:
    """Take `places` of the model's places on Azure for the next minute."""
    for _ in range(places):
        assert service_limits.azure_picture_model([model], wait=False) == model


def test_a_picture_is_drawn_on_azures_2_6_first(fake_model: FakeModel, any_ad: Job) -> None:
    draw_one(any_ad)

    assert asked() == [AZURE_2_6]


def test_a_full_model_passes_the_picture_to_the_next(
    fake_model: FakeModel, settings: Settings, users_ad: Job
) -> None:
    settings.AZURE_PICTURES_PER_MINUTE = 2

    for _ in range(5):
        draw_one(users_ad)

    assert asked() == [AZURE_2_6] * 2 + [AZURE_2_5] * 2 + [OPENAI]


@pytest.mark.parametrize("failure", [DOWN, OUT_OF_MONEY, REFUSED], ids=["down", "money", "filter"])
def test_a_users_picture_goes_down_the_whole_order(
    fake_model: FakeModel, users_ad: Job, failure: Exception
) -> None:
    fake_model.respond("draw_person", failure, failure)

    assert draw_one(users_ad)

    assert asked() == [AZURE_2_6, AZURE_2_5, OPENAI]


@pytest.mark.parametrize("failure", [DOWN, OUT_OF_MONEY], ids=["down", "money"])
def test_a_model_that_just_failed_rests_and_the_next_picture_skips_it(
    fake_model: FakeModel, settings: Settings, users_ad: Job, failure: Exception
) -> None:
    settings.AZURE_PICTURES_REST_SECONDS = 30.0
    fake_model.respond("draw_person", failure)

    draw_one(users_ad)
    draw_one(users_ad)

    assert asked() == [AZURE_2_6, AZURE_2_5, AZURE_2_5]


def test_azure_saying_how_long_to_wait_sets_the_rest(
    fake_model: FakeModel, settings: Settings, users_ad: Job
) -> None:
    settings.AZURE_PICTURES_REST_SECONDS = 1.0
    fake_model.respond("draw_person", OutsideServiceDown("429", retry_after=50))

    draw_one(users_ad)

    rest = ServicePace.objects.get(service="azure:gpt-image-2.6-sunburst:rest").next_start
    assert rest is not None
    assert 40 < (rest - timezone.now()).total_seconds() <= 50


def test_a_filter_refusal_does_not_rest_the_model(
    fake_model: FakeModel, settings: Settings, users_ad: Job
) -> None:
    settings.AZURE_PICTURES_REST_SECONDS = 30.0
    fake_model.respond("draw_person", REFUSED)

    draw_one(users_ad)
    draw_one(users_ad)

    assert asked() == [AZURE_2_6, AZURE_2_5, AZURE_2_6]


def test_a_staff_picture_azures_filter_refuses_twice_goes_to_openai(
    fake_model: FakeModel, staff_ad: Job
) -> None:
    fake_model.respond("draw_person", REFUSED, REFUSED)

    assert draw_one(staff_ad)

    assert asked() == [AZURE_2_6, AZURE_2_5, OPENAI]


def test_a_staff_picture_waits_for_a_place_on_azure(
    fake_model: FakeModel, settings: Settings, staff_ad: Job
) -> None:
    settings.AZURE_PICTURES_PER_MINUTE = 1
    fill("gpt-image-2.6-sunburst", 1)
    fill("gpt-image-2.5-sunburst", 1)
    # 2.5's place comes free first.
    ServicePace.objects.filter(service="azure:gpt-image-2.5-sunburst#1").update(
        next_start=timezone.now() + timedelta(seconds=0.3)
    )

    draw_one(staff_ad)

    assert asked() == [AZURE_2_5]


def test_a_staff_picture_tries_azure_again_when_both_models_were_down(
    fake_model: FakeModel, staff_ad: Job
) -> None:
    fake_model.respond("draw_person", DOWN, OUT_OF_MONEY)

    assert draw_one(staff_ad)

    assert asked() == [AZURE_2_6, AZURE_2_5, AZURE_2_6]


@pytest.mark.parametrize("failure", [DOWN, OUT_OF_MONEY], ids=["down", "money"])
def test_a_staff_picture_stops_with_a_staff_only_message_when_azure_stays_down(
    fake_model: FakeModel, staff_ad: Job, failure: Exception
) -> None:
    # The tests' two retry delays: three rounds over both models.
    fake_model.respond("draw_person", *[failure] * 6)

    with pytest.raises(type(failure)):
        draw_one(staff_ad)

    assert asked() == [AZURE_2_6, AZURE_2_5] * 3
    session = str(staff_ad.session_id)
    [(level, text)] = recorded(staff_client(staff_ad), session, kind="azure_pictures_stopped")
    assert level == "problem"
    assert "never drawn on OpenAI" in text
    assert not any("Azure" in text for _, text in chat(staff_client(staff_ad), session))


def test_a_staff_picture_refused_on_2_6_never_goes_to_openai_while_2_5_is_down(
    fake_model: FakeModel, staff_ad: Job
) -> None:
    fake_model.respond("draw_person", REFUSED, DOWN, DOWN, DOWN)

    with pytest.raises(OutsideServiceDown):
        draw_one(staff_ad)

    assert asked() == [AZURE_2_6] + [AZURE_2_5] * 3


def test_a_picture_for_no_chat_keeps_to_azure(fake_model: FakeModel) -> None:
    fake_model.respond("draw_person", DOWN, DOWN)

    draw_one(None)

    assert asked() == [AZURE_2_6, AZURE_2_5, AZURE_2_6]


def test_a_users_pictures_wait_for_azure_once_openai_is_out_of_money(
    fake_model: FakeModel, users_ad: Job, api: APIClient
) -> None:
    fake_model.respond("draw_person", DOWN, DOWN, OUT_OF_MONEY)

    assert draw_one(users_ad)

    assert asked() == [AZURE_2_6, AZURE_2_5, OPENAI, AZURE_2_6]
    assert recorded(api, str(users_ad.session_id), kind="pictures_on_azure")

    # The session's later pictures wait for Azure like staff's, without asking OpenAI again.
    fake_model.respond("draw_person", DOWN, DOWN)
    assert draw_one(users_ad)
    assert asked()[4:] == [AZURE_2_6, AZURE_2_5, AZURE_2_6]


def test_azure_out_of_money_is_told_to_staff(
    fake_model: FakeModel, users_ad: Job, api: APIClient
) -> None:
    fake_model.respond("draw_person", OUT_OF_MONEY)

    draw_one(users_ad)

    [(_, text)] = recorded(api, str(users_ad.session_id), kind="service_out_of_money")
    assert "Azure OpenAI" in text


def test_an_edit_asked_once_still_moves_down_the_order_but_asks_each_model_once(
    fake_model: FakeModel, staff_ad: Job
) -> None:
    start = file_store.save("start.png", fake_model.draw(model="x", prompt="x").data)
    fake_model.respond("make_starting_picture", DOWN, DOWN)

    with pytest.raises(OutsideServiceDown):
        gateway.edit_picture(
            job=staff_ad,
            purpose="make_starting_picture",
            prompt="Lighter.",
            pictures=[start],
            single_attempt=True,
        )

    assert asked() == [AZURE_2_6, AZURE_2_5]


def test_without_azure_set_up_everyones_pictures_go_to_openai(
    fake_model: FakeModel, settings: Settings, any_ad: Job
) -> None:
    settings.AZURE_PICTURES_KEY = ""

    draw_one(any_ad)

    assert asked() == [OPENAI]


@pytest.mark.django_db(transaction=True)
def test_pictures_asked_for_at_once_are_drawn_at_once_up_to_each_models_limit(
    fake_model: FakeModel, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.AZURE_PICTURES_PER_MINUTE = 2
    job = Job.start(Session.objects.create(owner=shop_owner()))
    # Every picture is being drawn before any one ends.
    together = threading.Barrier(5, timeout=20)
    drawing = fake_model.draw

    def slow_draw(**request: Any) -> Picture:
        together.wait()
        return drawing(**request)

    monkeypatch.setattr(fake_model, "draw", slow_draw)

    def draw_in_thread(_: int) -> None:
        try:
            draw_one(job)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(draw_in_thread, range(5)))

    assert sorted(asked()) == sorted([AZURE_2_6] * 2 + [AZURE_2_5] * 2 + [OPENAI])


@pytest.mark.django_db(transaction=True)
def test_a_shop_owners_scene_picture_reaches_openai_and_the_owner_hears_nothing(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    Session.objects.filter(pk=session_id).update(owner=shop_owner())
    script_pictures(fake_model)
    fake_model.respond("draw_scene_picture", REFUSED, DOWN)

    calling(fake_model, say, draw(description="Draw the planned action."))
    run(fake_model, steps)

    assert ProducedItem.objects.filter(kind="starting_picture").count() == 1
    calls = ModelCall.objects.filter(purpose="draw_scene_picture").order_by("id")
    assert list(calls.values_list("provider", "model")) == [AZURE_2_6, AZURE_2_5, OPENAI]
    assert not any("Azure" in text for _, text in chat(api, session_id))


def test_a_picture_azure_refused_and_another_model_drew_is_not_read_as_refused(
    fake_model: FakeModel, users_ad: Job
) -> None:
    start = file_store.save("start.png", fake_model.draw(model="x", prompt="x").data)

    def edit(prompt: str) -> str:
        return gateway.edit_picture(
            job=users_ad, purpose="make_starting_picture", prompt=prompt, pictures=[start]
        )

    fake_model.respond("make_starting_picture", REFUSED, REFUSED)
    made = edit("Lighter.")
    calls = ModelCall.objects.filter(purpose="make_starting_picture")
    assert not gateway.refused_everywhere(calls).exists()
    # A step run again gets the one picture back, not two refusals first.
    assert tried_before(users_ad, "make_starting_picture", "Lighter.", [start]) == [made]

    fake_model.respond("make_starting_picture", REFUSED, REFUSED, REFUSED)
    with pytest.raises(BlockedBySafetyFilter):
        edit("Darker.")
    [refused] = gateway.refused_everywhere(calls)
    assert (refused.provider, refused.model) == OPENAI
    assert len(tried_before(users_ad, "make_starting_picture", "Darker.", [start])) == 1
