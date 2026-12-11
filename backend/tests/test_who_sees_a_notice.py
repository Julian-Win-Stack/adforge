"""The shop owner's chat shows only what they can act on (spec #272, Parts 1 and 3).
Other failures and fallbacks are available via warnings_for_ad and sent to Sentry,
grouped by kind and marked with the work they relate to."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from chat.models import Message, Session
from jobs import notices
from jobs.models import Job
from jobs.notices import post_notice, warnings_for_ad
from jobs.work import NO_FIRECRAWL

from .conftest import chat, shop_owner

pytestmark = [pytest.mark.django_db(transaction=True)]

# The #272 owner table, plus #345's approved warning when an original real face
# can reach the ad and #550's exact-script change explanation.
# #621 adds the actionable refusal of an owner's presenter photo.
# #628 tells the owner to try another product after required work stays safety blocked.
# #664 shows drawn parts as information.
# #768 tells the owner that a plan card they answered was replaced, and #780 that no photo
# shows the product option they chose.
# #946 tells the owner when recovery needs another product photo.
# #964 tells the owner when their reference ad could not be used.
# An interrupted draw needs the owner to approve a new paid request.
# A scene replacement is shown so the owner can review the change to the whole ad.
# A delivered scene that plays substantially shorter than planned is shown as information.
# Check failures and outages remain developer-only.
FOR_THE_OWNER = {
    "page_unreadable",
    "no_product_photo",
    "recovery_needs_product_photo",
    "paste_refused",
    "paste_kept",
    "paste_wants_photos",
    "panel_closed",
    "part_drawn",
    "agent_asked",
    "tries_to_pick",
    "check_it_yourself",
    "owner_file_unusable",
    "owner_picture_failed",
    "scene_draw_interrupted",
    "scene_replaced_after_give_up",
    "scene_plays_short",
    "owner_line_changed",
    "owner_video_failure",
    "reference_ad_failed",
    "presenter_photo_refused",
    "reply",
    "producer_stopped",
    "chat_full",
    "summarizing_long_chat",
    "ad_blocked_by_filter",
    "ad_waiting_after_filter",
    "face_swap_failed",
    "no_presenter_to_swap",
    "plan_card_replaced",
    # The free ad limit stopped an ad the owner asked for (spec #1535).
    "ad_limit_reached",
    "product_option_without_photo",
    # How the app read the product, shown once with the first plan card to correct (#1558).
    "product_look_shown",
}


def test_only_the_kinds_the_owner_can_act_on_are_for_the_owner() -> None:
    names = [kind.name for kind in notices.KINDS]
    assert len(names) == len(set(names)), "each kind has a name of its own"
    assert {kind.name for kind in notices.KINDS if kind.for_owner} == FOR_THE_OWNER


@pytest.mark.parametrize("kind", notices.KINDS, ids=lambda kind: kind.name)
def test_each_kind_lands_in_the_chat_or_the_developer_record_never_both_never_neither(
    kind: notices.Kind, sentry_events: list[dict[str, Any]]
) -> None:
    session = Session.objects.create(owner=shop_owner(), name="R8 a mug")
    job = Job.start(session, product_url="https://shop.example/mug")

    post_notice(job, kind, "What happened.", Message.Level.PROBLEM)

    shown = list(session.messages.values_list("text", flat=True))
    job.refresh_from_db()
    assert [warning["kind"] for warning in warnings_for_ad(job)] == [kind.name]
    if kind.name in FOR_THE_OWNER:
        assert shown == ["What happened."]
    else:
        assert shown == []
    sent = [event["fingerprint"] for event in sentry_events]
    assert sent == ([["notice", kind.name]] if kind.failure else [])


def test_a_fallback_leaves_the_owners_chat_but_is_kept_and_sent_to_sentry_by_kind(
    sentry_events: list[dict[str, Any]],
    api: APIClient,
    session_id: str,
    page_read: str,
) -> None:
    # Tests read pages with the plain download, a fallback the developer is told of.
    shown = chat(api, session_id)
    assert all(NO_FIRECRAWL not in text for _, text in shown)
    assert [role for role, _ in shown] == ["user", "agent"]
    job = Job.objects.get()
    assert (notices.NO_FIRECRAWL.name, "problem", NO_FIRECRAWL) in [
        (warning["kind"], warning["level"], warning["text"]) for warning in warnings_for_ad(job)
    ]
    [event] = [e for e in sentry_events if e["fingerprint"] == ["notice", "no_firecrawl"]]
    assert event["level"] == "warning"
    assert event["extra"]["text"] == NO_FIRECRAWL
    assert event["tags"] == {
        "kind": "no_firecrawl",
        "session": session_id,
        "ad": Session.objects.get(pk=session_id).name,
        "job": str(job.pk),
        "step": "producer",
    }


def test_the_same_kind_in_other_words_is_one_group(
    sentry_events: list[dict[str, Any]],
) -> None:
    session = Session.objects.create(owner=shop_owner(), name="R8 a mug")
    job = Job.start(session, product_url="https://shop.example/mug")

    for scene in (1, 2, 3):
        post_notice(
            job,
            notices.RECOLOUR_FAILED,
            f"Picture {scene} couldn't be recoloured red, for scene {scene}.",
            Message.Level.PROBLEM,
            scene=scene,
        )

    assert [event["fingerprint"] for event in sentry_events] == [["notice", "recolour_failed"]] * 3
    assert [event["tags"]["scene"] for event in sentry_events] == ["1", "2", "3"]


def test_a_failure_in_a_traced_turn_links_its_langfuse_trace(
    page_read: str,
    sentry_events: list[dict[str, Any]],
    traces: Any,
) -> None:
    del page_read
    from adforge import tracing

    with tracing.message_work(
        "producer", session_id="s", ad=tracing.Ad(), message="m", trace_id="", woken_by=[]
    ):
        post_notice(Job.objects.get(), notices.CARD_PICTURE, "No card.", Message.Level.PROBLEM)

    [event] = [e for e in sentry_events if e["fingerprint"] == ["notice", "card_picture"]]
    assert event["tags"]["langfuse_trace"]
    assert event["contexts"]["langfuse"]["trace_id"] == event["tags"]["langfuse_trace"]


def test_sentry_starts_only_with_a_dsn_with_its_environment_and_no_personal_data() -> None:
    import sentry_sdk  # noqa: TID251 (checks how the app starts it)

    from adforge import monitoring

    monitoring.start("", "azure")
    assert not sentry_sdk.get_client().is_active()
    try:
        monitoring.start("https://public@sentry.invalid/1", "azure")
        client = sentry_sdk.get_client()
        assert client.is_active()
        assert client.options["environment"] == "azure"
        assert not client.options["send_default_pii"]
        assert client.options["traces_sample_rate"] == 0
        assert {"django", "celery"} <= set(client.integrations)
    finally:
        sentry_sdk.get_client().close()
        # Back to no client at all, as with no DSN.
        sentry_sdk.get_global_scope().set_client(None)
