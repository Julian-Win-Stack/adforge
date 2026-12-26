"""The producer, driven through the chat the way the browser uses it. Its model is faked at
the gateway with a scripted sequence of turns, so each test walks an exact path through the
tools and checks what the chat shows and what was stored."""

import io
import json
from collections.abc import Callable
from decimal import Decimal
from unittest.mock import ANY

import PIL.Image
import pytest
from django.utils import timezone
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents import playbooks
from agents.loop import SYSTEM_NOTE
from agents.models import ToolCall
from agents.page_for_producer import PAGE_HEADING
from agents.producer import PASTE_IN_THE_PANEL, PRODUCTION_AMOUNTS_RULE
from gateway.fake import DEFAULT_WHY, FakeModel, turn
from gateway.models import ModelCall
from gateway.openai_adapter import OpenAIProvider
from gateway.types import LoadedImage, Said, Shown, StepFinished, TurnHandoff, TurnRequest
from jobs.models import Job
from jobs.work import NO_FIRECRAWL

from .conftest import (
    KEEP_PAGE_TEXT,
    LABELLED,
    MISSING_SHOP_LOGO,
    MUG_FRONT,
    MUG_SIDE,
    NO_FACE,
    PLAN,
    READABLE,
    chat,
    checked_plan,
    given_to_the_producer,
    labelled_by_the_call,
    openai_answer,
    openai_turn,
    openai_turn_response,
    picture,
    recorded,
    without_passive_notes,
)
from .test_write_plan import free_plan_from

# Each request commits on its own, as on the real server, and so does the producer's work.
pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_the_producer_reads_the_page_its_given_and_tells_the_user_what_it_found(
    api: APIClient,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        turn(
            says="I'll read your product page first.",
            calls=[("read_page", {"link": product_page_url, "target_seconds": 15})],
        ),
        turn(says="Your mug's page has what the ad needs, and two photos of it."),
    )
    fake_model.respond("check_page", READABLE)

    say(f"Make me a 15 second ad for {product_page_url}")

    assert chat(api, session_id) == [
        ("user", f"Make me a 15 second ad for {product_page_url}"),
        ("agent", "I'll read your product page first."),
        ("agent", "Your mug's page has what the ad needs, and two photos of it."),
    ]
    # What fell back is the developer's to know, so it is recorded, not shown (spec #272).
    assert [
        text
        for _, text in recorded(api, session_id)
        if not text.startswith("The look line passed its test")
    ] == [
        NO_FIRECRAWL,
        labelled_by_the_call(2),
        MISSING_SHOP_LOGO[1],
    ]
    job = Job.objects.get(session_id=session_id)
    assert (job.product.product_url, job.target_seconds) == (product_page_url, 15)
    assert "Stoneware Mug" in job.product.page_text
    assert job.product.photos.count() == 2
    # The checkpoint: who called which tool, with what, what it produced, and what it cost.
    checkpoint = ToolCall.objects.get()
    assert checkpoint.agent == "producer"
    assert checkpoint.tool == "read_page"
    assert checkpoint.arguments == {"link": product_page_url, "target_seconds": 15}
    assert checkpoint.job == job
    assert checkpoint.finished
    assert "Kept 2 product photos" in checkpoint.result
    # Checking the page cost 1,000 tokens in and 100 out on gpt-5-mini, $0.00045, filtering
    # its text the same on gpt-6-luna, $0.00015, and noting each of its 2 photos' faces and
    # labelling each for the library the same on gpt-6.2-sol, $0.003 a call.
    assert checkpoint.cost_usd() == Decimal("0.0126")
    # The producer's second turn was given what the tool produced.
    assert without_passive_notes(given_to_the_producer(2))[-1] == {
        "kind": "tool_use",
        "call_id": checkpoint.call_id,
        "tool": "read_page",
        # As the producer made the call, its why too.
        "arguments": {"link": product_page_url, "target_seconds": 15, "why": DEFAULT_WHY},
        "result": checkpoint.result,
        # One sheet of product photos, labelled by library number (ADR 0018).
        "pictures": [
            {"label": "Library pictures 1 to 2 (each numbered and labelled under it)", "key": ANY}
        ],
    }


def test_the_producer_is_told_every_photo_the_page_had_that_was_skipped_and_why(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    session_id: str,
    say: Callable[..., None],
) -> None:
    gone_url = httpserver.url_for("/cdn/removed.png")
    heic_url = httpserver.url_for("/cdn/mug.heic")
    front_url = httpserver.url_for("/cdn/mug-front.png")
    httpserver.expect_request("/products/mug").respond_with_data(
        f'<html><head><meta property="og:image" content="{gone_url}">'
        f'<meta property="og:image" content="{heic_url}">'
        f'<meta property="og:image" content="{front_url}"></head>'
        "<body><h1>Stoneware Mug</h1><p>$24.00</p></body></html>",
        content_type="text/html",
    )
    httpserver.expect_request("/cdn/removed.png").respond_with_data("gone", status=404)
    httpserver.expect_request("/cdn/mug.heic").respond_with_data(
        b"not a format models read", content_type="image/heic"
    )
    httpserver.expect_request("/cdn/mug-front.png").respond_with_data(
        MUG_FRONT, content_type="image/png"
    )
    page_url = httpserver.url_for("/products/mug")
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": page_url, "target_seconds": None})]),
        turn(says="I kept one photo of your mug. Two others couldn't be used."),
    )
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {page_url}")

    result = without_passive_notes(given_to_the_producer(2))[-1]["result"]
    assert f"Skipped 2 photos:\n- {gone_url}: {gone_url} answered 404 NOT FOUND" in result
    assert f"- {heic_url}: It came back as image/heic, not a PNG, JPEG, WebP or GIF image." in (
        result
    )
    assert "Kept 1 product photo." in result
    assert chat(api, session_id)[-1] == (
        "agent",
        "I kept one photo of your mug. Two others couldn't be used.",
    )


def test_a_photo_in_a_format_models_cant_read_but_pillow_can_is_kept_as_a_png(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    # Shops serve AVIF; the models read only PNG, JPEG, WebP and GIF.
    avif_url = httpserver.url_for("/cdn/mug-open.avif")
    front_url = httpserver.url_for("/cdn/mug-front.png")
    httpserver.expect_request("/products/mug").respond_with_data(
        f'<html><head><meta property="og:image" content="{front_url}">'
        f'<meta property="og:image" content="{avif_url}"></head>'
        "<body><h1>Stoneware Mug</h1><p>$24.00</p></body></html>",
        content_type="text/html",
    )
    httpserver.expect_request("/cdn/mug-front.png").respond_with_data(
        MUG_FRONT, content_type="image/png"
    )
    httpserver.expect_request("/cdn/mug-open.avif").respond_with_data(
        picture(640, 480, (200, 60, 40), format="AVIF"), content_type="image/avif"
    )
    page_url = httpserver.url_for("/products/mug")
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": page_url, "target_seconds": None})]),
        turn(says="I kept both photos of your mug."),
    )
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {page_url}")

    assert "Kept 2 product photos." in without_passive_notes(given_to_the_producer(2))[-1]["result"]
    kept = Job.objects.get().product.photos.get(source_url=avif_url)
    assert kept.file.endswith(".png")
    content = file_store.read(kept.file)
    with PIL.Image.open(io.BytesIO(content)) as image:
        assert (image.format, image.size) == ("PNG", (640, 480))
    # So the models are shown it: its Face note was asked of one.
    (noted,) = [
        asked
        for asked in fake_model.asked
        if asked.purpose == "note_face" and asked.handoff.model_dump()["photo"] == avif_url
    ]
    assert [image.key for image in noted.images] == [kept.file]


def _serve_cookie_wall(httpserver: HTTPServer, fake_model: FakeModel) -> None:
    httpserver.expect_request("/products/mug").respond_with_data(
        "<html><body>Accept our cookies to continue</body></html>", content_type="text/html"
    )
    fake_model.respond(
        "check_page", {"decision": "unreadable", "reason": "The page is only a cookie banner."}
    )


def _serve_page_without_photos(httpserver: HTTPServer, fake_model: FakeModel) -> None:
    httpserver.expect_request("/products/mug").respond_with_data(
        "<html><body><h1>Stoneware Mug</h1><p>$24.00</p></body></html>",
        content_type="text/html",
    )
    fake_model.respond("check_page", READABLE)


# A link that can't be read at all: test_producer_page.py
# ::test_a_link_that_cant_be_read_says_why_and_pays_for_nothing.
@pytest.mark.parametrize(
    ("serve_page", "told"),
    [
        pytest.param(
            _serve_cookie_wall,
            "Failed: the page was read but can't be used: The page is only a cookie banner. "
            + PASTE_IN_THE_PANEL,
            id="the page isn't one product's",
        ),
        pytest.param(
            _serve_page_without_photos,
            "Kept 0 product photos.\nEvery scene is made from a product photo, so ask the "
            "shop owner to attach at least one.",
            id="the page has no photo to use",
        ),
    ],
)
def test_a_page_the_ad_cant_be_made_from_is_reported_to_the_producer_with_the_reason(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    say: Callable[..., None],
    serve_page: Callable[[HTTPServer, FakeModel], None],
    told: str,
) -> None:
    page_url = httpserver.url_for("/products/mug")
    serve_page(httpserver, fake_model)
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": page_url, "target_seconds": None})]),
        turn(says="I couldn't use that page. Could you send the link to the mug's own page?"),
    )

    say(f"Make an ad for {page_url}")

    given = given_to_the_producer(2)
    [read] = [item for item in given if item.get("tool") == "read_page"]
    assert told.format(url=page_url) in read["result"]
    # A page read without a photo still gives its words once, in a note after it (#1390).
    page_notes = [item for item in given if PAGE_HEADING in item.get("text", "")]
    assert len(page_notes) == (serve_page is _serve_page_without_photos)


def test_the_real_openai_code_gives_the_producer_its_tools_and_reads_back_what_it_calls(
    api: APIClient,
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    arguments = {"link": product_page_url, "target_seconds": 15}
    # The model writes its why with every call (spec #247 point 7).
    sent = {**arguments, "why": "Every fact in the ad comes from the shop owner's page."}
    openai_server(
        openai_turn("I'll read your product page first.", ("call_a1", "read_page", sent)),
        openai_answer(READABLE),
        openai_answer(KEEP_PAGE_TEXT),
        openai_answer(NO_FACE),
        openai_answer(NO_FACE),
        # Each declared photo is labelled for the library.
        openai_answer(LABELLED),
        openai_answer(LABELLED),
        openai_turn("Your mug's page has what the ad needs."),
    )

    say(f"Make me a 15 second ad for {product_page_url}")

    assert chat(api, session_id)[1:] == [
        ("agent", "I'll read your product page first."),
        ("agent", "Your mug's page has what the ad needs."),
    ]
    assert [
        text
        for _, text in recorded(api, session_id)
        if not text.startswith("The look line passed its test")
    ] == [
        NO_FIRECRAWL,
        labelled_by_the_call(2),
        MISSING_SHOP_LOGO[1],
    ]
    first, _check, _copy, _front, _side, _front_label, _side_label, second = [
        request.get_json() for request, _ in httpserver.log if request.path == "/v1/responses"
    ]
    assert first["model"] == "gpt-6.2-sol"
    assert PRODUCTION_AMOUNTS_RULE in first["instructions"]
    # The owner's message, then the changing facts told once (#1423); no status note (#1426).
    owner, *facts = first["input"]
    assert owner == {"role": "user", "content": f"Make me a 15 second ad for {product_page_url}"}
    assert facts
    assert all(
        each["role"] == "developer" and each["content"].startswith(SYSTEM_NOTE) for each in facts
    )
    today = timezone.localdate().isoformat()
    assert any(today in each["content"] for each in facts)
    tools = {tool["name"]: tool for tool in first["tools"]}
    assert {
        "read_page",
        "write_plan",
        "run_planning_checks",
        "draw_scene_picture",
        "film",
        "keep_clip",
        "assemble_ad",
        "read_ad",
        "read_earlier_call",
    } <= tools.keys()
    assert {"start_scene_agent", "pass_note"}.isdisjoint(tools)
    assert {(tool["type"], tool["strict"]) for tool in tools.values()} == {("function", True)}
    for tool in ("remake_person", "use_version"):
        properties = tools[tool]["parameters"]["properties"]
        assert not {"approval", "confirmation", "cost_quote"} & properties.keys()
    read_page = tools["read_page"]
    assert read_page["description"].startswith("Start a job for an ad")
    assert read_page["parameters"]["required"] == ["link", "target_seconds", "why", "not_asked"]
    # A strict tool's arguments, nested ones too, list every field and allow no others.
    checks = tools["run_planning_checks"]["parameters"]
    assert checks["required"] == ["ad", "words_page", "why", "not_asked"]
    assert checks["properties"]["ad"]["anyOf"] == [{"type": "integer"}, {"type": "null"}]
    assert checks["additionalProperties"] is False
    # An idea's length comes from its shots: the Producer sizes shots, never the whole ad.
    card_form = tools["show_plan_card"]["parameters"]
    assert card_form["required"][:7] == [
        "opening",
        "buy",
        "want",
        "special",
        "buyers",
        "buy_reasons",
        "ideas",
    ]
    assert "own_gift_box_photo" not in card_form["properties"]
    card_types = card_form["$defs"]
    assert "seconds" not in card_types["OneAgentIdea"]["properties"]
    idea_boxes = card_types["OneAgentIdea"]["required"]
    assert idea_boxes[:10] == [
        "buyer_moment",
        "built_on",
        "why_it_matters",
        "proof",
        "belief",
        "change",
        "sentence",
        "two_pictures_test",
        "story_shape",
        "story",
    ]
    assert "swap" not in idea_boxes
    assert idea_boxes.index("kind") < idea_boxes.index("title") < idea_boxes.index("opens")
    assert idea_boxes.index("opens") < idea_boxes.index("shots")
    assert "shows_gift_box" not in card_types["OneAgentIdea"]["properties"]
    assert card_types["Shot"]["required"] == [
        "does_for_story",
        "shows",
        "product_where",
        "done_because",
        "differs_from_before",
        "line_on_screen",
        "must_be_seen",
        "spoken_words",
        "seconds",
    ]
    # Its second turn is given its first: what it said, the tool it called, and the result.
    checkpoint = ToolCall.objects.get()
    assert (checkpoint.call_id, checkpoint.arguments) == ("call_a1", arguments)
    # Without the changing facts told once (#1423), which come as the app's notes.
    given = [each for each in second["input"][1:] if each.get("role") != "developer"]
    assert given == [
        {"role": "assistant", "content": "I'll read your product page first."},
        {
            "type": "function_call",
            "call_id": "call_a1",
            "name": "read_page",
            "arguments": json.dumps(sent),
        },
        {"type": "function_call_output", "call_id": "call_a1", "output": ANY},
    ]
    guidance = "\n".join(each.get("content", "") for each in second["input"])
    assert playbooks.read("planning") not in guidance
    # The tool's words, then its sheet of two product photos (ADR 0018).
    [output] = [each["output"] for each in second["input"] if "output" in each]
    assert output[0] == {"type": "input_text", "text": checkpoint.result}
    assert checkpoint.result.count(playbooks.read("planning")) == 1
    assert [part["type"] for part in output[1:]].count("input_image") == 1
    turns = ModelCall.objects.filter(purpose="produce")
    assert [(turn.provider, turn.outcome, turn.tool_call) for turn in turns] == [
        ("openai", "succeeded", None),
        ("openai", "succeeded", None),
    ]
    # gpt-6.2-sol: 1,200 x $2.00/M in + 300 x $10.00/M out = $0.0024 + $0.003.
    assert [turn.cost_usd for turn in turns] == [Decimal("0.0054"), Decimal("0.0054")]


def test_the_real_openai_code_tells_the_producer_a_step_finished_as_the_system_not_the_user(
    httpserver: HTTPServer, settings: Settings
) -> None:
    settings.OPENAI_API_KEY = "sk-test"
    settings.OPENAI_BASE_URL = httpserver.url_for("/v1")
    httpserver.expect_oneshot_request("/v1/responses", method="POST").respond_with_handler(
        openai_turn_response(openai_turn("Scene 1's picture is ready!"))
    )
    finished = "Background step finished: scene 1's starting picture is ready (version 1)."

    reply = OpenAIProvider().take_turn(
        TurnRequest(
            purpose="produce",
            model="gpt-6.2-sol",
            instructions="You are the producer.",
            handoff=TurnHandoff(
                conversation=[Said(by="user", text="Make it"), StepFinished(text=finished)],
                tools=[],
            ),
            tools=(),
        )
    )

    assert reply.turn.says == "Scene 1's picture is ready!"
    (request, _) = httpserver.log[0]
    assert request.get_json()["input"] == [
        {"role": "user", "content": "Make it"},
        {"role": "developer", "content": finished},
    ]


def test_the_pictures_of_a_finished_step_follow_the_system_words_from_the_user(
    httpserver: HTTPServer, settings: Settings
) -> None:
    # gpt-6.2-sol refuses a picture in a developer message ("Supported values are:
    # 'input_text' and 'encrypted_content'"), so the step's words stay with the system and its
    # pictures come next, from the user.
    settings.OPENAI_API_KEY = "sk-test"
    settings.OPENAI_BASE_URL = httpserver.url_for("/v1")
    httpserver.expect_oneshot_request("/v1/responses", method="POST").respond_with_handler(
        openai_turn_response(openai_turn("Scene 1's picture is ready!"))
    )
    finished = "Background step finished: scene 1's starting picture is ready (version 1)."
    picture = io.BytesIO()
    PIL.Image.new("RGB", (8, 8), "red").save(picture, "PNG")

    OpenAIProvider().take_turn(
        TurnRequest(
            purpose="produce",
            model="gpt-6.2-sol",
            instructions="You are the producer.",
            handoff=TurnHandoff(
                conversation=[
                    Said(by="user", text="Make it"),
                    StepFinished(
                        text=finished, pictures=[Shown(label="Scene 1, version 1", key="s1v1")]
                    ),
                ],
                tools=[],
            ),
            tools=(),
            images=(
                LoadedImage(
                    label="Scene 1, version 1",
                    key="s1v1",
                    media_type="image/png",
                    data=picture.getvalue(),
                ),
            ),
        )
    )

    (request, _) = httpserver.log[0]
    sent = request.get_json()["input"]
    assert sent[:2] == [
        {"role": "user", "content": "Make it"},
        {"role": "developer", "content": finished},
    ]
    assert sent[2]["role"] == "user"
    assert [part["type"] for part in sent[2]["content"]] == [
        "input_text",
        "input_text",
        "input_image",
    ]
    assert sent[2]["content"][1]["text"] == "Scene 1, version 1"
    assert len(sent) == 3


def attachments(api: APIClient, session_id: str) -> list[tuple[str, str, list[str]]]:
    """The conversation as the browser shows it, with the kind of each file a message carries."""
    messages = api.get(f"/api/sessions/{session_id}/messages/").json()
    return [
        (message["role"], message["text"], [each["kind"] for each in message["attachments"]])
        for message in messages
    ]


def test_the_producer_takes_a_brief_to_a_checked_plan_that_is_ready_to_render(
    api: APIClient,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    form = free_plan_from(checked_plan())
    name = form["cast"][0]["name"]
    fake_model.respond(
        "produce",
        turn(
            says="I'll read your product page first.",
            calls=[("read_page", {"link": product_page_url, "target_seconds": 18})],
        ),
        turn(says="Now I'll plan the ad.", calls=[("write_plan", form)]),
        turn(says="Next, the person who presents it.", calls=[("create_person", {"name": name})]),
        turn(calls=[("run_planning_checks", {})]),
        turn(says="Meet your presenter! The script is checked and ready to make."),
    )
    fake_model.respond("check_page", READABLE)

    say(f"Make me an 18 second ad for {product_page_url}")

    job = Job.objects.get(session_id=session_id)
    assert job.status == "ready_to_render"
    assert list(job.scenes.values_list("line", flat=True)) == [
        scene["line"] for scene in PLAN["plan"]["scenes"]
    ]
    # The person is shown in the chat as soon as it is made: a message with no words that
    # carries the portrait; the voice will be heard in scene clips.
    assert attachments(api, session_id) == [
        ("user", f"Make me an 18 second ad for {product_page_url}", []),
        ("agent", "I'll read your product page first.", []),
        ("agent", "Now I'll plan the ad.", []),
        ("agent", "Next, the person who presents it.", []),
        ("agent", "", ["picture"]),
        ("agent", "Meet your presenter! The script is checked and ready to make.", []),
    ]
    person = api.get(f"/api/sessions/{session_id}/messages/").json()[4]["attachments"]
    portrait = job.produced.get(kind="portrait")
    assert not job.produced.filter(kind="voice").exists()
    assert [(each["url"], each["scene"]) for each in person] == [
        (file_store.url(portrait.file), None),
    ]
    # The producer learns the person was shown from its tool, not from that message.
    [person_made] = [
        each for each in given_to_the_producer(4) if each.get("tool") == "create_person"
    ]
    assert (person_made["kind"], person_made.get("tool")) == ("tool_use", "create_person")
    assert f'Showed the portrait of "{name}" in the chat' in person_made["result"]
    # Each tool's model calls are recorded against its checkpoint.
    checkpoints = ToolCall.objects.all()
    assert [
        (each.tool, each.job_id, list(each.model_calls.values_list("purpose", flat=True)))
        for each in checkpoints
    ] == [
        (
            "read_page",
            job.pk,
            [
                "check_page",
                "filter_page_text",
                "note_face",
                "note_face",
                "label_photo",
                "label_photo",
            ],
        ),
        ("write_plan", job.pk, []),
        ("create_person", job.pk, ["draw_person"]),
        ("run_planning_checks", job.pk, []),
    ]
    assert "ready to render" in checkpoints[3].result
    assert all(request.purpose != "fact_check" for request in fake_model.asked)
    # Every model call knows the session it was for, the producer's own turns included, so
    # the session's whole cost adds up from them.
    assert {str(call.session_id) for call in ModelCall.objects.all()} == {session_id}
    assert ModelCall.objects.filter(session_id=session_id, purpose="produce").count() == 5


def test_the_users_photos_are_added_to_the_job_after_the_pages(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": product_page_url, "target_seconds": None})]),
        turn(says="I kept 2 photos of your mug."),
    )
    fake_model.respond("check_page", READABLE)
    say(f"Make an ad for {product_page_url}")
    own = picture(300, 400, (60, 90, 70))
    fake_model.respond(
        "produce",
        turn(calls=[("use_photos", {"photos": [{"photo": 1, "shows": "the product"}]})]),
        turn(says="I've added your photo to the page's two."),
    )

    say("Use my photo too", ("mine.png", own))

    job = Job.objects.get()
    photos = list(job.product.photos.all())
    assert [(photo.position, photo.source_url) for photo in photos] == [
        (1, product_page_url.replace("/products/mug", "/cdn/mug-front.png")),
        (2, product_page_url.replace("/products/mug", "/cdn/mug-side.png")),
        (3, ""),
    ]
    assert [file_store.read(photo.file) for photo in photos] == [MUG_FRONT, MUG_SIDE, own]
    assert "3 product photos" in ToolCall.objects.get(tool="use_photos").result
