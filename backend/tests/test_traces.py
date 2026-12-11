"""What is sent to Langfuse: each message's work as a tree of the producer's turns, the
tools each asked for, and the model calls each made. A test keeps what would be sent in
memory instead of sending it, and reads it back as the tree Langfuse would show."""

import json
import re
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from textwrap import dedent
from typing import Any, cast

import pytest
from django.apps import apps
from django.conf import settings as django_settings
from django.db.models.signals import post_save, pre_save
from langfuse import Langfuse
from pydantic import BaseModel
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store, tracing
from agents.models import ToolCall
from agents.producer import PRODUCER
from agents.tasks import restart_dead_producers
from chat.models import Session
from evals import agent_page
from gateway.fake import DEFAULT_WHY, FakeModel, turn
from gateway.gateway import (
    PASSING_VERDICTS,
    VERDICT_SCORES,
    call_model,
    submit_broll_clip,
)
from gateway.models import ModelCall, SystemPrompt
from gateway.types import Handoff, Judgement
from jobs.clip_judge import (
    ProductVerdict,
    ReferencesVerdict,
)
from jobs.cut_out import CutOutVerdict, MadePictureVerdict
from jobs.models import Product, SceneStep
from jobs.owner_parts import PartPictureVerdict
from jobs.picture_check import StartingPictureVerdict
from jobs.product_videos import PieceWanted, cut_pieces

from .conftest import (
    CLIP_PRODUCT_OK,
    PICTURE_OK,
    READABLE,
    REFERENCES_ENOUGH,
    FakeFirecrawl,
    HeldSteps,
    ScriptedProducer,
    a_video,
    chat,
    openai_turn,
    picture,
    results_of,
    without_fact_notes,
)

# The fixture for a chat with a clip made, and those it is built on, for pytest to find.
from .test_end_to_end import first_ad_from_one_link
from .test_producer_clip import clipped, pictured, ready, spoken  # noqa: F401
from .test_producer_music import make_music
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops
from .test_product_videos import picks_videos, player  # noqa: F401
from .test_round_results import AD, exported
from .test_scene_pictures import PICTURE_PASSES
from .test_video_watcher import DEMO, serve
from .traced import Score, Traces

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_a_messages_work_is_one_trace_of_turns_the_tools_they_asked_for_and_model_calls(
    traces: Traces, page_read: str, session_id: str
) -> None:
    (trace,) = traces.all()

    assert [part.name for part in trace.find(name="write_product_card", kind="generation")] == [
        "write_product_card"
    ]
    outline = "\n".join(
        line
        for line in trace.outline().splitlines()
        if line.strip() != "write_product_card (generation)"
        # The look test's two test pictures are drawn and compared at once, in either order.
        and line.strip()
        not in {
            "draw_look_test (generation)",
            "find_drawn_product (generation)",
            "compare_product_look (generation)",
        }
    )
    assert outline == dedent(
        """\
        producer (agent)
          producer turn (agent)
            produce (generation)
            read_page (tool)
              check_page (generation)
              filter_page_text (generation)
              note_face (generation)
              note_face (generation)
              label_photo (generation)
              label_photo (generation)
              pick_measuring_photo (generation)
              write_product_look (generation)
          producer turn (agent)
            produce (generation)"""
    )
    assert trace.attributes["session.id"] == session_id
    # The trace can finish before or after the parallel Product card supplies its name.
    assert trace.attributes["langfuse.trace.name"] in {
        f"Make an ad for {page_read} · localhost",
        f"Make an ad for {page_read} · Stoneware Mug",
    }
    assert list(trace.attributes["langfuse.trace.tags"]) == ["localhost"]
    # Only the part at its top names the trace: the parts inside it, made before the page
    # was read, would otherwise name it after the link, and Langfuse could keep that name.
    assert [part.name for part in trace.find() if "langfuse.trace.name" in part.attributes] == [
        "producer"
    ]
    assert trace.value("input") == {"message": f"Make an ad for {page_read}"}
    assert trace.value("output") == {"said": ["I read your mug's page."]}
    (read_page,) = trace.find(name="read_page")
    # Each side is named, so Langfuse doesn't show them as a chat's "User" and "Assistant".
    assert read_page.value("input") == {
        "arguments": {"link": page_read, "target_seconds": None},
        "why": DEFAULT_WHY,
    }
    assert read_page.value("output") == {"result": ToolCall.objects.get(tool="read_page").result}
    (check_page,) = trace.find(name="check_page")
    recorded = ModelCall.objects.get(purpose="check_page")
    assert check_page.attributes["langfuse.observation.model.name"] == "gpt-5-mini"
    # With no files shown or made, neither is listed. A call given no tools lists none.
    assert recorded.system_prompt is not None
    assert check_page.value("input") == {
        "instructions": recorded.system_prompt.instructions,
        "handoff": recorded.handoff,
    }
    assert check_page.value("output") == {
        "output": {
            "decision": "readable",
            "reason": "The page names the mug, its price and its size.",
        }
    }
    # The fake bills 1,000 tokens in and 100 out for every call.
    assert check_page.value("usage_details") == {"input": 1_000, "output": 100}
    assert recorded.cost_usd is not None
    assert check_page.value("cost_details") == {"total": float(recorded.cost_usd)}


def test_an_agents_turn_is_shown_with_its_system_prompt_and_the_tools_it_was_offered(
    traces: Traces, page_read: str
) -> None:
    (trace,) = traces.all()
    first, _second = trace.find(name="produce", kind="generation")

    given = first.value("input")
    assert given["instructions"] == PRODUCER.instructions
    offered = {tool["name"]: tool for tool in given["tools"]}
    assert list(offered) == [tool.name for tool in PRODUCER.tools]
    read_page = offered["read_page"]
    assert read_page["description"].startswith("Start a job for an ad")
    assert set(read_page["parameters"]["properties"]) == {
        "link",
        "target_seconds",
        "why",
        "not_asked",
    }
    assert without_fact_notes(given["handoff"]["conversation"]) == [
        {"kind": "said", "by": "user", "text": f"Make an ad for {page_read}"}
    ]


def test_an_agents_turn_is_shown_with_the_summary_of_its_reasoning_its_tokens_and_cost(
    traces: Traces,
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    say: Callable[..., None],
) -> None:
    openai_server(
        openai_turn(
            "Send me your product page.",
            reasoning=["The owner said hello.", "I need their product page first."],
        )
    )

    say("Hi")

    (asked,) = [request.get_json() for request, _ in httpserver.log]
    assert asked["reasoning"] == {"summary": "auto"}
    assert asked["store"] is False
    assert asked["include"] == ["reasoning.encrypted_content"]
    (trace,) = traces.all()
    (produce,) = trace.find(name="produce", kind="generation")
    assert produce.value("output") == {
        "output": {
            "says": "Send me your product page.",
            "calls": [],
            "reasoning": "The owner said hello.\n\nI need their product page first.",
        }
    }
    # The stand-in OpenAI bills 1,200 tokens in and 300 out.
    assert produce.value("usage_details") == {"input": 1_200, "output": 300}
    (recorded,) = ModelCall.objects.filter(purpose="produce")
    assert recorded.cost_usd is not None
    assert produce.value("cost_details") == {"total": float(recorded.cost_usd)}


def test_encrypted_reasoning_is_kept_in_the_model_record_and_left_out_of_the_trace(
    traces: Traces, openai_server: Callable[..., None], say: Callable[..., None]
) -> None:
    ciphertext = "opaque-test-ciphertext"
    openai_server(
        openai_turn(
            "",
            ("call_1", "unused_tool", {}),
            reasoning=["A summary."],
            encrypted_content=ciphertext,
        ),
        openai_turn("Done."),
    )

    say("Hi")

    first, second = ModelCall.objects.filter(purpose="produce").order_by("pk")
    assert first.output is not None
    assert first.output["reasoning_items"][0]["encrypted_content"] == ciphertext
    assert all("reasoning" not in item for item in second.handoff["conversation"])
    (trace,) = traces.all()
    for generation in trace.find(name="produce", kind="generation"):
        assert ciphertext not in str(generation.value("output"))
        assert ciphertext not in str(generation.value("input"))
    assert trace.find(name="produce", kind="generation")[0].value("output")["output"][
        "reasoning"
    ] == ("A summary.")


def test_an_ads_system_prompt_is_stored_once_and_again_only_when_its_text_changes(
    fake_model: FakeModel,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_model.respond("produce", turn(says="Send me your product page."), turn(says="Thanks!"))
    say("Hi")
    say("Here it comes")
    told_again = replace(PRODUCER, instructions=PRODUCER.instructions + "\n\nBe brief.")
    monkeypatch.setattr("agents.tasks.PRODUCER", told_again)
    fake_model.respond("produce", turn(says="OK."))
    say("And now?")

    turns = ModelCall.objects.filter(purpose="produce").select_related("system_prompt")
    stored = [turn.system_prompt for turn in turns]
    assert all(prompt is not None for prompt in stored)
    first, second, third = stored
    assert first == second != third
    assert SystemPrompt.objects.filter(session_id=session_id, purpose="produce").count() == 2
    assert [prompt.instructions for prompt in (first, third) if prompt] == [
        PRODUCER.instructions,
        told_again.instructions,
    ]
    assert first is not None
    assert [tool["name"] for tool in first.tools] == [tool.name for tool in PRODUCER.tools]


def test_every_part_of_a_trace_is_sent_in_the_environment_settings_name(
    traces: Traces, page_read: str
) -> None:
    (trace,) = traces.all()

    environment = django_settings.LANGFUSE_ENVIRONMENT
    # Langfuse's own when none is set.
    assert environment not in ("", "default")
    assert {part.attributes["langfuse.environment"] for part in trace.find()} == {environment}


@pytest.mark.parametrize(
    ("public_key", "secret_key", "missing"),
    [
        ("", "", "LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are"),
        ("pk-lf-test", "", "LANGFUSE_SECRET_KEY is"),
        ("", "sk-lf-test", "LANGFUSE_PUBLIC_KEY is"),
    ],
)
def test_the_app_warns_as_it_starts_when_tracing_is_off_for_a_missing_key(
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
    public_key: str,
    secret_key: str,
    missing: str,
) -> None:
    settings.LANGFUSE_PUBLIC_KEY = public_key
    settings.LANGFUSE_SECRET_KEY = secret_key

    apps.get_app_config("gateway").ready()

    assert f"Langfuse tracing is off: {missing} not set, so nothing is traced" in [
        record.getMessage() for record in caplog.records if record.levelname == "WARNING"
    ]


def test_the_app_says_nothing_of_tracing_as_it_starts_when_both_keys_are_set(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    settings.LANGFUSE_PUBLIC_KEY = "pk-lf-test"
    settings.LANGFUSE_SECRET_KEY = "sk-lf-test"

    apps.get_app_config("gateway").ready()

    assert not [record for record in caplog.records if "Langfuse" in record.getMessage()]


def test_each_message_starts_a_new_trace_named_after_its_ad_grouped_with_its_chat_session(
    traces: Traces, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="Send me your product page."), turn(says="Thanks!"))

    say("Hi")
    say("Here it comes")

    first, second = traces.all()
    assert first.trace_id != second.trace_id
    # With no product yet, the ad is only its session's name: the message is its input.
    assert [each.attributes["langfuse.trace.name"] for each in (first, second)] == ["Hi"] * 2
    assert [list(each.attributes["langfuse.trace.tags"]) for each in (first, second)] == [
        ["Hi"]
    ] * 2
    assert [each.value("input") for each in (first, second)] == [
        {"message": "Hi"},
        {"message": "Here it comes"},
    ]
    # Both are the session's, so Langfuse shows the chat's work together.
    assert [each.attributes["session.id"] for each in (first, second)] == [session_id] * 2


def test_a_renamed_sessions_next_trace_takes_its_new_name_and_tag(
    traces: Traces,
    fake_model: FakeModel,
    planned: None,
    session_id: str,
    api: APIClient,
    say: Callable[..., None],
) -> None:
    # As the run scripts rename a session "<run name> <key>".
    renamed = api.patch(f"/api/sessions/{session_id}/", {"name": "round-7 n13"}, format="json")
    assert renamed.status_code == 200
    fake_model.respond("produce", turn(says="Ready."))

    say("Carry on")

    *_, before, after = traces.all()
    assert before.trace_id != after.trace_id
    assert after.attributes["langfuse.trace.name"] == "round-7 n13 · Stoneware Mug"
    assert set(after.attributes["langfuse.trace.tags"]) == {"round-7 n13", "localhost"}


@pytest.mark.parametrize(
    "first",
    [
        "glowserum.com",
        "Make an ad for glowserum.com please",
        # Cut by the session name's 80 characters to "… htt…".
        "Please could you make me a lovely short video advert for my shop's mugssss: "
        "https://shop.example/mug",
    ],
)
def test_a_session_still_named_after_a_first_message_with_a_link_or_site_is_no_tag(
    traces: Traces, fake_model: FakeModel, say: Callable[..., None], first: str
) -> None:
    fake_model.respond("produce", turn(says="Send me your product page."))

    say(first)

    (trace,) = traces.all()
    assert trace.attributes["langfuse.trace.name"] == Session.objects.get().name
    assert "langfuse.trace.tags" not in trace.attributes


def test_a_session_named_after_the_words_sent_after_photos_alone_judges_those_words(
    traces: Traces, fake_model: FakeModel, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="Nice photo."), turn(says="Thanks."))
    say("", ("mug.png", picture(64, 64, (200, 200, 200))))

    say("glowserum.com")

    *_, last = traces.all()
    assert Session.objects.get().name == "glowserum.com"
    assert "langfuse.trace.tags" not in last.attributes


def test_an_ads_site_is_the_host_of_its_pages_final_address_without_www(
    traces: Traces, fake_model: FakeModel, page_read: str, say: Callable[..., None]
) -> None:
    Product.objects.update(
        product_url="https://go.example/mug", page_final_url="https://www.shop.example/mug"
    )
    fake_model.respond("produce", turn(says="Ready."))

    say("Carry on")

    *_, last = traces.all()
    assert list(last.attributes["langfuse.trace.tags"]) == ["shop.example"]


@pytest.mark.parametrize("run", ["a.", "a-"])
def test_an_ads_tags_are_found_at_once_in_a_long_first_message_of_dots_or_hyphens(
    run: str,
) -> None:
    said = run * 100_000 + "zz"
    started = time.monotonic()

    tags = tracing.Ad(said[:80], first_said=said).tags()

    assert tags == [said[:80]]
    assert time.monotonic() - started < 1


@pytest.mark.parametrize(
    ("ad", "name", "tags"),
    [
        (tracing.Ad(), "ad s-1", []),
        (
            tracing.Ad("  round-7 n13 ", " ", "shop.example"),
            "round-7 n13 · shop.example",
            ["round-7 n13", "shop.example"],
        ),
        (tracing.Ad("Mug", "Mug", "shop.example"), "Mug", ["Mug", "shop.example"]),
        (tracing.Ad("", "Stoneware Mug", "shop.example"), "Stoneware Mug", ["shop.example"]),
        (
            tracing.Ad("Make an ad for https://shop.example/mug", "", "shop.example"),
            "Make an ad for https://shop.example/mug · shop.example",
            ["shop.example"],
        ),
        (tracing.Ad("www.shop.example/mug", "Mug", ""), "www.shop.example/mug · Mug", []),
        # A link with no scheme, or one cut short by the session name's length, is a link.
        (tracing.Ad("glowserum.example/products/serum"), "glowserum.example/products/serum", []),
        (tracing.Ad("Make my mugs' ad: http…"), "Make my mugs' ad: http…", []),
        (tracing.Ad("Make my mug's ad: HTTPS…"), "Make my mug's ad: HTTPS…", []),
        (tracing.Ad("Make my mug's ad: https:/…"), "Make my mug's ad: https:/…", []),
        # A name that only looks a little like one is still a tag.
        (tracing.Ad("Awww. mug v2.0"), "Awww. mug v2.0", ["Awww. mug v2.0"]),
        (tracing.Ad("round-8 v1.final"), "round-8 v1.final", ["round-8 v1.final"]),
        (
            tracing.Ad("Glow Serum for Mrs.Smith"),
            "Glow Serum for Mrs.Smith",
            ["Glow Serum for Mrs.Smith"],
        ),
        # A site alone is a link only on a known top-level domain, wherever the name came
        # from: renamed, or taken from the first message, which is judged whole.
        (tracing.Ad("ad for shop.example.com"), "ad for shop.example.com", []),
        (tracing.Ad("Glow ad", first_said="Make an ad for glow.co.uk please"), "Glow ad", []),
        (
            tracing.Ad(
                "Make an ad for my Node.js course", first_said="Make an ad for my Node.js course"
            ),
            "Make an ad for my Node.js course",
            ["Make an ad for my Node.js course"],
        ),
        # A capital after a dot starts a sentence: a site is written in lower case.
        (tracing.Ad("Thanks.No rush"), "Thanks.No rush", ["Thanks.No rush"]),
        # A site written all in capitals is still one.
        (tracing.Ad("Make an ad for GLOWSERUM.COM"), "Make an ad for GLOWSERUM.COM", []),
        # In capitals, only a shop's common endings are a site: a shouted sentence isn't.
        (tracing.Ad("THANKS.NO RUSH"), "THANKS.NO RUSH", ["THANKS.NO RUSH"]),
        (tracing.Ad("BUY NOW.ME TOO"), "BUY NOW.ME TOO", ["BUY NOW.ME TOO"]),
        (tracing.Ad("SALE.SHOP NOW"), "SALE.SHOP NOW", ["SALE.SHOP NOW"]),
        (tracing.Ad("My mug.It is blue"), "My mug.It is blue", ["My mug.It is blue"]),
        # A site on a domain not listed is still a link when it is the product's own.
        (
            tracing.Ad(
                "Make an ad for GlowSerum.beauty please",
                "",
                "glowserum.beauty",
                first_said="Make an ad for GlowSerum.beauty please",
            ),
            "Make an ad for GlowSerum.beauty please · glowserum.beauty",
            ["glowserum.beauty"],
        ),
        (
            tracing.Ad("I love my mugs.Thanks", first_said="I love my mugs.Thanks"),
            "I love my mugs.Thanks",
            ["I love my mugs.Thanks"],
        ),
        (
            tracing.Ad("round-8 v1.final", first_said="round-8 v1.final"),
            "round-8 v1.final",
            ["round-8 v1.final"],
        ),
    ],
)
def test_an_ads_trace_name_drops_blanks_and_repeats_and_a_name_with_a_link_is_no_tag(
    ad: tracing.Ad, name: str, tags: list[str]
) -> None:
    assert ad.trace_name("s-1") == name
    assert ad.tags() == tags


SCENE_REQUEST = {
    "scene": 1,
    "real_size": "The whole mug, about a palm high.",
    "product_words": "none in view",
    "description": "Hold it by the handle.",
}


def test_a_scene_step_lands_under_the_tool_call_that_started_it_with_what_it_was_asked_and_made(
    traces: Traces,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("draw_scene_picture", SCENE_REQUEST)]),
        turn(says="I've started scene 1's picture."),
    )
    say("Make scene 1's starting picture")
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(says="Scene 1's starting picture is ready!"))

    # Once the producer's work on the message is over, as a step run by another worker is.
    steps.run_held()

    (tool,) = [
        found
        for trace in traces.all()
        for found in trace.find(name="draw_scene_picture", kind="tool")
    ]
    assert tool.name == "draw_scene_picture"
    assert [part.name for part in tool.inside] == ["scene 1 · draw scene picture"]
    assert len(tool.find(name="draw_scene_picture", kind="generation")) == 1
    assert len(tool.find(name="check_scene_picture", kind="generation")) == 1
    # Named after its scene and kind, which its metadata also keeps.
    (step,) = tool.inside
    assert step.metadata() == {"scene": 1, "step": SceneStep.Kind.DRAW_SCENE_PICTURE}
    made = SceneStep.objects.get(kind=SceneStep.Kind.DRAW_SCENE_PICTURE)
    assert step.value("input") == {
        "kind": SceneStep.Kind.DRAW_SCENE_PICTURE,
        "scene": 1,
        "line": made.line,
        "note": "Hold it by the handle.",
        "prompt": ModelCall.objects.get(purpose="draw_scene_picture").handoff["prompt"],
    }
    assert step.value("output") == {"result": made.result}


def test_a_scene_step_that_fails_still_shows_what_it_was_asked(
    traces: Traces,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("draw_scene_picture", SCENE_REQUEST)]),
        turn(says="I've started scene 1's picture."),
    )
    say("Make scene 1's starting picture")
    fake_model.respond("draw_scene_picture", ValueError("The picture model broke."))
    fake_model.respond("produce", turn(says="Scene 1's starting picture failed."))

    steps.run_held()

    (step,) = [
        found
        for trace in traces.all()
        for found in trace.find(name="scene 1 · draw scene picture", kind="chain")
    ]
    assert step.attributes["langfuse.observation.level"] == "ERROR"
    assert step.value("input") == {
        "kind": SceneStep.Kind.DRAW_SCENE_PICTURE,
        "scene": 1,
        "line": SceneStep.objects.get(kind=SceneStep.Kind.DRAW_SCENE_PICTURE).line,
        "note": "Hold it by the handle.",
    }


def test_a_messages_work_woken_again_by_a_scene_step_stays_in_the_messages_trace(
    traces: Traces,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("draw_scene_picture", SCENE_REQUEST)]),
        turn(says="I've started scene 1's picture."),
    )
    say("Make scene 1's starting picture")
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(says="Scene 1's starting picture is ready!"))

    steps.run_held()

    # After those of the messages that made the plan and the person.
    *_, first, woken = traces.all()
    assert woken.trace_id == first.trace_id
    # The part keeps the agent's name: what woke it is in its metadata.
    assert (first.name, woken.name) == ("producer", "producer")
    # Both name the trace after the ad and its product, with the product's site as a tag.
    named = f"{Session.objects.get().name} · Stoneware Mug"
    assert [each.attributes["langfuse.trace.name"] for each in (first, woken)] == [named] * 2
    assert "localhost" in woken.attributes["langfuse.trace.tags"]
    assert woken.metadata() == {"woken_by": ["scene 1's starting picture"]}
    assert woken.value("input") == {
        "message": "Make scene 1's starting picture",
        "woken_by": ["scene 1's starting picture"],
    }
    assert woken.value("output") == {"said": ["Scene 1's starting picture is ready!"]}
    assert woken.outline() == dedent(
        """\
        producer (agent)
          producer turn (agent)
            produce (generation)"""
    )


def test_a_scene_step_lands_under_its_tool_call_run_again_after_the_worker_stopped(
    traces: Traces,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond("produce", turn(calls=[("draw_scene_picture", SCENE_REQUEST)]))
    # The step is started, then the worker stops before the tool's checkpoint is finished.
    tool_finishing = the_worker_stops(
        pre_save,
        ToolCall,
        when=lambda call: call.tool == "draw_scene_picture" and call.finished_at is not None,
    )
    with tool_finishing, pytest.raises(WorkerStopped):
        say("Make scene 1's starting picture")
    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="I've started scene 1's picture."))
    restart_dead_producers()
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(says="Scene 1's starting picture is ready!"))

    steps.run_held()

    first, again = [
        found
        for trace in traces.all()
        for found in trace.find(name="draw_scene_picture", kind="tool")
    ]
    assert first.inside == []
    assert [step.name for step in again.inside] == ["scene 1 · draw scene picture"]


def kinds_of_file(sent: list[str]) -> list[str]:
    """What kind of file each of the files sent is, from the reference Langfuse shows it by."""
    kinds = []
    for reference in sent:
        found = re.fullmatch(r"@@@langfuseMedia:type=([^|]+)\|id=[^|]+\|source=bytes@@@", reference)
        assert found, f"{reference!r} isn't a file Langfuse shows"
        kinds.append(found.group(1))
    return kinds


def test_pictures_and_audio_given_to_or_made_by_a_model_are_shown_in_the_trace(
    traces: Traces,
    clipped: None,  # noqa: F811
) -> None:
    calls = {found.name: found for trace in traces.all() for found in trace.find(kind="generation")}
    assert kinds_of_file(calls["draw_person"].value("output")["made"]) == ["image/png"]
    drawn = calls["draw_scene_picture"]
    sent = ModelCall.objects.get(purpose="draw_scene_picture").handoff["pictures"]
    assert sent
    assert kinds_of_file(drawn.value("input")["shown"]) == ["image/png"] * len(sent)
    assert kinds_of_file(drawn.value("output")["made"]) == ["image/png"]
    checked = ModelCall.objects.get(purpose="check_scene_picture").images
    assert checked
    assert kinds_of_file(calls["check_scene_picture"].value("input")["shown"]) == [
        "image/png"
    ] * len(checked)
    assert kinds_of_file(calls["transcribe_line"].value("input")["shown"]) == ["audio/wav"]
    assert "measure_voice" not in calls


def test_a_turn_answered_from_its_record_shows_as_such_with_no_cost(
    traces: Traces,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    read_page = ("read_page", {"link": product_page_url, "target_seconds": None})
    fake_model.respond("produce", turn(says="I'll read your mug's page.", calls=[read_page]))
    turn_recorded = the_worker_stops(
        post_save, ModelCall, when=lambda call: call.purpose == "produce"
    )
    with turn_recorded, pytest.raises(WorkerStopped):
        say(f"Make an ad for {product_page_url}")
    the_producer_died(session_id)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("produce", turn(says="I read your mug's page."))

    restart_dead_producers()

    stopped, again = traces.all()
    assert (again.name, again.trace_id) == ("producer", stopped.trace_id)
    assert again.metadata() == {"started_again": True}
    assert [call.name for call in stopped.find(kind="generation")] == ["produce"]
    (read_span,) = again.find(name="read_page", kind="tool")
    # The Product card runs alongside the rest of the page read.
    (card,) = read_span.find(name="write_product_card", kind="generation")
    # So does the look line (jobs.product_look), started once the page is kept.
    look = (
        "pick_measuring_photo",
        "write_product_look",
        "draw_look_test",
        "find_drawn_product",
        "compare_product_look",
    )
    answered, checked_after, copied_after, *noted, paid = [
        call for call in again.find(kind="generation") if call is not card and call.name not in look
    ]
    assert (answered.name, checked_after.name, copied_after.name, paid.name) == (
        "produce (answered from its record)",
        "check_page",
        "filter_page_text",
        "produce",
    )
    assert [call.name for call in noted] == [
        "note_face",
        "note_face",
        "label_photo",
        "label_photo",
    ]
    assert answered.value("cost_details") == {"total": 0}
    paid_before = ModelCall.objects.filter(purpose="produce").first()
    assert paid_before is not None
    assert answered.value("output") == {"output": paid_before.output}


class Broken:
    """A Langfuse client whose every use fails."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError("Langfuse is broken")


def test_a_part_tagged_once_it_has_ended_tags_nothing_and_says_so(
    traces: Traces, caplog: pytest.LogCaptureFixture
) -> None:
    with tracing.model_call("check_clip_product", model="m", told={}, handoff={}) as traced:
        pass

    traced.tag_trace(["clip-fail"])

    (call,) = traces.all()
    assert "langfuse.trace.tags" not in call.attributes
    assert "Couldn't name or tag a trace: its part isn't the one running" in caplog.text


def test_tracing_that_fails_never_fails_a_tool_a_turn_or_a_scene_step(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("draw_scene_picture", SCENE_REQUEST)]),
        turn(says="I've started scene 1's picture."),
    )
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(says="Scene 1's starting picture is ready!"))

    with tracing.use_client(cast(Langfuse, Broken())):
        say("Make scene 1's starting picture")
        steps.run_held()

    assert results_of("draw_scene_picture")[0].startswith("Started scene 1's starting picture")
    assert SceneStep.objects.get(kind=SceneStep.Kind.DRAW_SCENE_PICTURE).status == "finished"
    assert chat(api, session_id)[-1] == ("agent", "Scene 1's starting picture is ready!")


def a_message_with_a_tool(fake_model: FakeModel, product_page_url: str) -> None:
    """Script the producer to read the page, then reply."""
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": product_page_url, "target_seconds": None})]),
        turn(says="I read your mug's page."),
    )
    fake_model.respond("check_page", READABLE)


def test_langfuse_refusing_the_keys_never_fails_the_work(
    api: APIClient,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
    httpserver: HTTPServer,
    settings: Settings,
) -> None:
    settings.LANGFUSE_PUBLIC_KEY = f"pk-lf-wrong-{uuid.uuid4()}"
    settings.LANGFUSE_SECRET_KEY = "sk-lf-wrong"
    settings.LANGFUSE_BASE_URL = httpserver.url_for("/langfuse")
    httpserver.expect_request(re.compile("^/langfuse/")).respond_with_data("Unauthorized", 401)
    a_message_with_a_tool(fake_model, product_page_url)

    say(f"Make an ad for {product_page_url}")

    # It was sent, and refused.
    assert any(request.path.startswith("/langfuse/") for request, _ in httpserver.log)
    assert chat(api, session_id)[-1] == ("agent", "I read your mug's page.")


def test_with_no_langfuse_keys_nothing_is_sent(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    httpserver: HTTPServer,
    settings: Settings,
) -> None:
    settings.LANGFUSE_BASE_URL = httpserver.url_for("/langfuse")
    a_message_with_a_tool(fake_model, product_page_url)

    say(f"Make an ad for {product_page_url}")

    assert not [request for request, _ in httpserver.log if request.path.startswith("/langfuse")]


def test_a_clip_and_the_music_made_are_shown_in_the_trace(
    traces: Traces,
    fake_model: FakeModel,
    clipped: None,  # noqa: F811
    say: Callable[..., None],
) -> None:
    make_music(fake_model, say, "Light upbeat lo-fi.")

    calls = {found.name: found for trace in traces.all() for found in trace.find(kind="generation")}
    # H3 receives its checked starting picture; Scribe receives audio from the made clip.
    assert kinds_of_file(calls["make_broll_clip"].value("input")["shown"]) == ["image/png"]
    assert kinds_of_file(calls["collect_broll_clip"].value("output")["made"]) == ["video/mp4"]
    assert kinds_of_file(calls["transcribe_line"].value("input")["shown"]) == ["audio/wav"]
    assert kinds_of_file(calls["make_music"].value("output")["made"]) == ["audio/wav"]


def test_a_piece_of_video_a_b_roll_clip_is_sent_is_shown_in_the_trace(
    traces: Traces, fake_model: FakeModel, tmp_path: Path
) -> None:
    made = tmp_path / "page.mp4"
    subprocess.run(
        [django_settings.FFMPEG, "-loglevel", "error", "-f", "lavfi"]
        + ["-i", "testsrc=size=32x48:rate=5"]
        + ["-t", "4", "-pix_fmt", "yuv420p", str(made)],
        check=True,
    )
    page_video = file_store.save("page.mp4", made.read_bytes())

    submit_broll_clip(
        job=None,
        purpose="make_broll_clip",
        starting_picture_key=None,
        example_picture_keys=[file_store.save("photo.png", picture(72, 128, (1, 2, 3)))],
        reference_videos=cut_pieces([PieceWanted(video=page_video, start=1, end=3)]).sent,
        seconds=5,
        prompt="Tea is poured into the mug.",
        prompt_enhancement=False,
    )

    calls = {found.name: found for trace in traces.all() for found in trace.find(kind="generation")}
    assert kinds_of_file(calls["make_broll_clip"].value("input")["shown"]) == [
        "image/png",
        "video/mp4",
    ]


def test_reading_a_product_link_traces_its_video_transcript_and_frame_sheets(
    traces: Traces,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
) -> None:
    path = "/cdn/videos/demo.mp4"
    serve(httpserver, path, a_video(64, 96, sound=True, seconds=2), "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}{path}"))
    fake_model.respond("check_page", READABLE)
    fake_model.respond("transcribe_product_video", {"text": "Twist the lid."})
    fake_model.respond("watch_video", DEMO)
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": shampoo_page_url, "target_seconds": None})]),
        turn(says="Done."),
    )

    say(shampoo_page_url)

    (call,) = [found for trace in traces.all() for found in trace.find(name="watch_video")]
    assert call.kind == "generation"
    assert call.value("input")["handoff"]["transcript"] == "Twist the lid."
    assert kinds_of_file(call.value("input")["shown"]) == ["image/jpeg"] * 3
    assert call.value("output")["output"]["moments"] == DEMO["moments"]


class Asked(Handoff):
    ask: int


@pytest.mark.parametrize(
    ("purpose", "output", "answer", "scored"),
    [
        (
            "check_starting_picture",
            StartingPictureVerdict,
            {**PICTURE_OK, "verdict": "fail", "problem": "The handle is inside the mug."},
            [Score("starting_picture_real", "fail", "The handle is inside the mug.")],
        ),
        (
            "check_clip_references",
            ReferencesVerdict,
            {
                **REFERENCES_ENOUGH,
                "verdict": "product not shown",
                "asked_for": True,
                "references_never_show": "the references never show its base",
            },
            [Score("references_enough", "product not shown", "the references never show its base")],
        ),
        (
            "check_clip_product",
            ProductVerdict,
            {**CLIP_PRODUCT_OK, "verdict": "unsure"},
            [Score("clip_matches_product", "unsure", None)],
        ),
    ],
)
def test_a_judges_verdict_is_a_score_on_its_call_named_after_what_it_measures(
    traces: Traces,
    fake_model: FakeModel,
    purpose: str,
    output: type[BaseModel],
    answer: dict[str, Any],
    scored: list[Score],
) -> None:
    fake_model.respond(purpose, answer)

    call_model(
        job=None, purpose=purpose, instructions="Judge it.", handoff=Asked(ask=1), output=output
    )

    (call,) = [found for trace in traces.all() for found in trace.find(kind="generation")]
    assert traces.scores(call) == scored


class Verdict(BaseModel):
    """A judge's answer of only its verdict, any verdict, as a judge yet to come might give."""

    verdict: str


@pytest.mark.parametrize(
    ("purpose", "verdict", "tags"),
    [
        ("check_clip_product", "fail", ["clip-fail"]),
        ("check_clip_product", "unsure", ["clip-unsure"]),
        ("check_clip_product", "pass", []),
        ("check_clip_references", "product not shown", ["clip-fail"]),
        ("check_clip_references", "enough", []),
        ("check_starting_picture", "fail", ["picture-fail"]),
        ("check_starting_picture", "unsure", ["picture-unsure"]),
        ("check_starting_picture", "pass", []),
        ("check_cut_out", "fail", ["picture-fail"]),
        ("check_made_picture", "unsure", ["picture-unsure"]),
        ("check_part_picture", "fail", ["picture-fail"]),
        ("check_part_picture", "not_checked", []),
    ],
)
def test_a_failing_or_unsure_verdict_tags_the_trace_and_a_passing_one_does_not(
    traces: Traces, fake_model: FakeModel, purpose: str, verdict: str, tags: list[str]
) -> None:
    fake_model.respond(purpose, {"verdict": verdict})

    with tracing.message_work(
        "producer",
        session_id="s-1",
        ad=tracing.Ad("round-7 n13"),
        message="Judge it",
        trace_id="",
        woken_by=[],
    ):
        call_model(
            job=None,
            purpose=purpose,
            instructions="Judge it.",
            handoff=Asked(ask=1),
            output=Verdict,
        )

    (call,) = [found for trace in traces.all() for found in trace.find(kind="generation")]
    # The call tags the trace with the verdict's tag beside the ad's, at the trace's top:
    # Langfuse adds a trace's tags up from its parts.
    (top,) = traces.all()
    assert list(top.attributes["langfuse.trace.tags"]) == ["round-7 n13"]
    assert list(call.attributes.get("langfuse.trace.tags", [])) == tags
    # The verdict is still its call's score, and its answer as it was.
    assert [score.value for score in traces.scores(call)] == [verdict]
    assert call.value("output") == {"output": {"verdict": verdict}}


# Every judge's answer forms, by the purpose its calls are made for.
JUDGES_ANSWERS: dict[str, list[type[BaseModel]]] = {
    "check_starting_picture": [StartingPictureVerdict],
    "check_cut_out": [CutOutVerdict],
    "check_made_picture": [MadePictureVerdict],
    "check_part_picture": [PartPictureVerdict],
    "check_clip_product": [ProductVerdict],
    "check_clip_references": [ReferencesVerdict],
}


def test_every_scored_verdict_is_where_each_judges_answer_form_puts_it() -> None:
    """A verdict renamed or moved in an answer form would lose its score without a word."""
    assert set(VERDICT_SCORES) == set(JUDGES_ANSWERS)
    for purpose, scores in VERDICT_SCORES.items():
        for path in scores.values():
            # Each path must be in at least one of the judge's forms.
            found = []
            for form in JUDGES_ANSWERS[purpose]:
                schema = form.model_json_schema()
                part: dict[str, Any] | None = schema
                for key in path:
                    field = (part or {}).get("properties", {}).get(key)
                    ref = (field or {}).get("$ref", "")
                    part = schema["$defs"].get(ref.removeprefix("#/$defs/")) if ref else field
                found.append(part is not None and "verdict" in part.get("properties", {}))
            assert any(found), f"{purpose}'s {path} names no verdict"


# Every verdict a judge can give that finds something wrong, and tags its trace a failure.
FAILING_VERDICTS = {"fail", "unsure", "product not shown", "detail not shown"}


def verdicts_in(schema: dict[str, Any], part: Any) -> set[str]:
    """Every verdict word an answer form's part, and every part inside it, can give."""
    found: set[str] = set()
    if isinstance(part, dict):
        ref = part.get("$ref", "")
        if ref:
            return verdicts_in(schema, schema["$defs"][ref.removeprefix("#/$defs/")])
        found |= set(part.get("properties", {}).get("verdict", {}).get("enum", []))
        for each in part.values():
            found |= verdicts_in(schema, each)
    elif isinstance(part, list):
        for each in part:
            found |= verdicts_in(schema, each)
    return found


def test_every_verdict_a_judge_can_give_passes_or_tags_its_trace_a_failure() -> None:
    """A judge's new verdict word is sorted by hand: one that passes, left out of the passing
    words, would tag every trace it is given in as a failure."""
    given = {
        verdict
        for forms in JUDGES_ANSWERS.values()
        for form in forms
        for schema in [form.model_json_schema()]
        for verdict in verdicts_in(schema, schema)
    }
    assert given - PASSING_VERDICTS == FAILING_VERDICTS
    assert given & PASSING_VERDICTS == {"pass", "enough"}


def test_a_call_that_judges_nothing_is_not_scored(traces: Traces, fake_model: FakeModel) -> None:
    fake_model.respond("check_page", READABLE)

    call_model(
        job=None,
        purpose="check_page",
        instructions="Is it readable?",
        handoff=Asked(ask=1),
        output=Judgement,
    )

    (call,) = [found for trace in traces.all() for found in trace.find(kind="generation")]
    assert traces.scores(call) == []


# --- Spec #247: a whole ad's traces and record -------------------------------------------------

SEE_WHY = "The shop owner asks about scene 2, so I look at its clip before I answer."
REASONING = "The shop owner sent a link and nothing else, so I make the whole ad."


def test_a_whole_ad_keeps_every_calls_why_lists_them_after_the_first_clip_and_traces_them(
    traces: Traces,
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
) -> None:
    fake_model.reasoning = REASONING
    first_ad_from_one_link(producer, fake_model, product_page_url)
    producer.told(
        "Is scene 2 right?",
        (
            "see",
            {
                "scene": 2,
                "what": "clip",
                "number": None,
                "why": SEE_WHY,
            },
        ),
        "Scene 2 shows the mug as planned.",
    )

    # Every tool call the producer's turns made keeps its row and its why.
    calls = ToolCall.objects.filter(agent="producer")
    taken = ModelCall.objects.filter(purpose="produce")
    made = [len((each.output or {})["calls"]) for each in taken]
    assert calls.count() == sum(made)
    assert calls.count() > 0
    follow_up = calls.get(tool="see", arguments__what="clip")
    assert follow_up.why == SEE_WHY
    assert calls.get(tool="see", arguments__what="finished_ad").why == DEFAULT_WHY
    assert set(calls.exclude(pk=follow_up.pk).values_list("why", flat=True)) == {DEFAULT_WHY}

    # The ad's page lists the calls after the first clip, each with its why, cost and time.
    run = exported(tmp_path)
    listed = json.loads((run / AD / "tool_calls.json").read_text())
    tools = [each["tool"] for each in listed if each["agent"] == "producer"]
    assert "read_page" not in tools and "plan_ad" not in tools
    assert tools[-3:] == ["assemble_ad", "see", "see"]
    (seen,) = [each for each in listed if each["tool"] == "see" and each["why"] == SEE_WHY]
    assert seen["why"] == SEE_WHY
    assert Decimal(seen["cost_usd"]) == 0
    assert not seen["model_calls"]
    assert seen["pictures"]
    assert seen["created_at"] and seen["finished_at"]
    shown = agent_page.page(run, AD)
    assert SEE_WHY in shown
    assert f"${seen['cost_usd']} · started" in shown

    everything = traces.all()
    # Once the product is known, the parts of its traces are named after the ad and it, and
    # tagged with its site; every part is in the settings' environment.
    ad = f"{Session.objects.get().name} · Stoneware Mug"
    steps = [part for each in everything for part in each.find(kind="chain")]
    assert steps
    for part in [*steps, everything[-1]]:
        assert part.attributes["langfuse.trace.name"] == ad
        assert "localhost" in part.attributes["langfuse.trace.tags"]
    environment = django_settings.LANGFUSE_ENVIRONMENT
    assert {
        part.attributes["langfuse.environment"] for each in everything for part in each.find()
    } == {environment}
    # Each producer turn is shown with its system prompt and the summary of its reasoning.
    turns = [part for each in everything for part in each.find(name="produce")]
    assert len(turns) == ModelCall.objects.filter(purpose="produce").count()
    assert {part.value("input")["instructions"] for part in turns} == {PRODUCER.instructions}
    assert {part.value("output")["output"]["reasoning"] for part in turns} == {REASONING}
    # Each first clip's judge calls are traced; none is described (#673).
    assert not [part for each in everything for part in each.find(name="check_clip_motion")]
    crossings = [part for each in everything for part in each.find(name="check_clip_pass_through")]
    assert len(crossings) == 3
    # Scene 2's direct draw and film each own their background work and paid checkpoint.
    for tool, kind, generation in (
        ("draw_scene_picture", SceneStep.Kind.DRAW_SCENE_PICTURE, "draw_scene_picture"),
        ("film", SceneStep.Kind.FILM_SCENE, "make_broll_clip"),
    ):
        (asked,) = [
            part
            for each in everything
            for part in each.find(name=tool, kind="tool")
            if part.value("input")["arguments"].get("scene") == 2
        ]
        (scene_work,) = asked.inside
        saved = SceneStep.objects.get(kind=kind, scene__number=2)
        assert scene_work.value("input")["kind"] == kind
        assert scene_work.value("input")["scene"] == 2
        assert scene_work.value("output") == {"result": saved.result}
        assert len(scene_work.find(name=generation, kind="generation")) == 1
    (kept,) = [
        part
        for each in everything
        for part in each.find(name="keep_clip", kind="tool")
        if part.value("input")["arguments"].get("scene") == 2
    ]
    assert "Kept try 1" in kept.value("output")["result"]
