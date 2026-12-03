"""The Producer names and follows the one scene the ad is about."""

import pytest
from pytest_django import Settings

from gateway.fake import FakeModel
from jobs.models import Job

from .conftest import READABLE, ScriptedProducer, results_of
from .test_free_scene_plan import free_plan, free_scene

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.ONE_AGENT = True


def test_the_plan_requires_a_key_moment_from_its_own_scenes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    incomplete = free_plan(free_scene())
    incomplete.pop("key_moment", None)
    fake_model.respond("check_page", READABLE)
    producer.told(
        f"Plan an ad for {product_page_url}.",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("write_plan", incomplete),
        ("write_plan", {**incomplete, "key_moment": 2}),
        "The plan needs a key moment.",
    )

    missing, unknown = results_of("write_plan")
    assert missing.startswith("Refused:") and "choose the key moment" in missing.lower()
    assert unknown.startswith("Refused:") and "choose scene 1" in unknown.lower()
    assert not Job.objects.get().scenes.exists()
