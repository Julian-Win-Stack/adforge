"""From the shop link to an unpinned clip holding the shop's real product (spec #1688)."""

from collections import Counter
from collections.abc import Sequence

import numpy as np
import pytest
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents.scene_agent import new_place_photo, real_product_again, small_in_frame
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import Said
from jobs import (
    hand_front,
    library,
    new_place,
    notices,
    photo_pieces,
    product_guides,
    scene_pictures,
)
from jobs.models import Job, ProducedItem

from .conftest import (
    LABELLED,
    READABLE,
    FakeFirecrawl,
    ScriptedProducer,
    photo,
    recorded,
    results_of,
    scripted_turns,
    shampoo_picked,
)
from .test_ideas_ads import OWNERS_15
from .test_on_the_pasted_product import SKIN, decoded, encoded, hand_fixed, names, seen
from .test_one_agent_film import film, product_plan
from .test_one_agent_scene_pictures import recent_results
from .test_paste_gateway_contract import REMOVED_PURPOSES
from .test_plan_card import CARD, _answer, _the_card
from .test_producer_append_only_chat import as_sent
from .test_producer_page_media import hidden_picture, mark, marks_of
from .test_real_product_in_scene import picture_of
from .test_real_product_later_pictures import (
    EDIT,
    SHIFT,
    detail,
    drawing,
    redrawn_copy,
)
from .test_scene_pictures import PICTURE_PASSES
from .test_use_shop_photo_new_place import PLACE, drawn_around, opened
from .test_use_shop_photo_pieces import BLOCK, RED, picture, thing
from .test_write_plan import free_plan_from

PROP = (840, 700, 960, 900)
HAND = (425, 900, 780, 1120)


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_shop_photos_plan_paste_edit_and_film_in_one_chat(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    httpserver: HTTPServer,
    shampoo_page_url: str,
    api: APIClient,
    session_id: str,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = True
    settings.FAL_KEY = "fal-test-key"
    settings.RELIGHT = False
    paths = [f"/cdn/shop/files/gallery-{n}.png" for n in (1, 2, 3)]
    photos = [
        picture((BLOCK, None)),
        picture((BLOCK, None), (PROP, RED)),
        picture((BLOCK, None), (HAND, SKIN)),
    ]
    firecrawl.shop_records["detox-shampoo"] = {"title": "Product", "images": paths}
    record = firecrawl.product["data"]["product"]
    record["images"] = []
    record["variants"] = []
    for path, content in zip(paths, photos, strict=True):
        httpserver.expect_request(path).respond_with_data(content, content_type="image/png")
    marks = marks_of(firecrawl)
    marks["imgs"].append(hidden_picture(firecrawl, 41, shown=True))
    mark(firecrawl, marks)
    httpserver.expect_request("/cdn/hidden/41.png").respond_with_data(
        photo(41), content_type="image/png"
    )
    picked = shampoo_picked({"gallery_images": [], "more_images": [41], "record_images": [1, 2, 3]})
    picked["pictures"][0].update(place="reviews", label="A buyer's photo.")
    labels = ["product alone", "product beside a prop", "product held in a hand"]
    listed = [
        [thing("jar", BLOCK)],
        [thing("jar", BLOCK), thing("prop", PROP, product=False)],
        [thing("jar", BLOCK), thing("hand", HAND, product=False)],
    ]
    fake_model.respond("pick_photos", picked)
    fake_model.respond("check_page", READABLE)
    labels_by_url = {
        f"{firecrawl.shop}{path}": {**LABELLED, "label": label, "alone": alone}
        for path, label, alone in zip(paths, labels, ("yes", "no", "no"), strict=True)
    }
    fake_model.answer_unscripted(
        "label_photo", lambda request: labels_by_url[request.handoff.model_dump()["photo"]]
    )
    fake_model.answer_unscripted(
        photo_pieces.LIST_PURPOSE,
        lambda request: {"things": listed[request.handoff.model_dump()["photo"] - 1]},
    )
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted(
        product_guides.PURPOSE, lambda _: {"box": thing("jar", BLOCK)["box"]}
    )
    fake_model.sees(seen)
    names(fake_model)
    fake_model.draws(hand_front.FIX_PURPOSE, hand_fixed)

    producer.told(
        shampoo_page_url,
        ("read_page", {"link": shampoo_page_url, "target_seconds": None}),
        turn(calls=[("show_plan_card", {**CARD, "why": "The page is read."})]),
    )
    before_go = fake_model.turns_taken[-1].handoff.conversation
    job = Job.objects.get()
    assert [photo.source_url for photo in job.product.photos.order_by("position")] == [
        f"{firecrawl.shop}{path}" for path in paths
    ]
    entries = library.library_of(job)
    assert [item.label for item in entries] == labels
    for entry, content in zip(entries, photos, strict=True):
        np.testing.assert_array_equal(opened(entry.file), decoded(content))
    assert {
        call.handoff["photo"]: call.images[0]["key"]
        for call in ModelCall.objects.filter(purpose="label_photo")
    } == {f"{firecrawl.shop}{path}": entry.file for path, entry in zip(paths, entries, strict=True)}

    planned = free_plan_from(
        product_plan()
        | {
            "cast": [
                {
                    "name": "Presenter",
                    "gender": "woman",
                    "looks": "Short hair",
                    "age": "adult",
                    "voice": "",
                }
            ]
        }
    )
    product_scene = planned["scenes"][1]
    planned["scenes"] = [
        {
            **planned["scenes"][0],
            "people": ["Presenter"],
            "photo_showing_shot": 3,
            "shows": "The presenter holds the jar in window light.",
        },
        {**product_scene, "photo_showing_shot": 2},
        {**product_scene, "shows": "A close view of the jar label."},
    ]
    del planned["scenes"][2]["photo_showing_shot"]
    before_answer = len(fake_model.turns_taken)
    fake_model.respond("produce", *scripted_turns(("write_plan", planned), "The plan is ready."))
    card = _the_card(api, session_id)["id"]
    response = _answer(api, session_id, card, ideas=[0], choices=OWNERS_15)
    assert response.status_code == 201, response.json()
    conversation = fake_model.turns_taken[before_answer].handoff.conversation
    prefix = as_sent(before_go)
    assert as_sent(conversation)[: len(prefix)] == prefix
    go = next(
        item.text for item in reversed(conversation) if isinstance(item, Said) and item.by == "user"
    )
    assert [line.split(";", 1)[0] for line in go.removesuffix("]").splitlines()[-3:]] == [
        f"Library photo {n}: usable" for n in (1, 2, 3)
    ]
    assert (
        "Scene 3: photo_showing_shot was blank, so code took it as" in results_of("write_plan")[-1]
    )
    assert list(job.scenes.order_by("number").values_list("photo_showing_shot", flat=True)) == [
        "3",
        "2",
        "",
    ]

    canvases: list[np.ndarray] = []

    def draw_held(pictures: Sequence[bytes]) -> bytes:
        canvas = decoded(pictures[0])
        canvases.append(canvas)
        drawn = decoded(drawn_around(pictures[:1])).copy()
        y, x = canvas.shape[0] // 2, round(0.35 * canvas.shape[1])
        product_row = np.abs(canvas[y].astype(np.int16) - new_place.GREY).max(axis=1) > 10
        left = int(np.flatnonzero(product_row).min())
        # The drawn fingers cross the product outline at the height of its middle.
        drawn[y - 55 : y + 55, left - 100 : left + 45] = SKIN
        # The model gets a small patch of the print wrong.
        drawn[y - 18 : y + 18, x - 18 : x + 18] = (50, 75, 95)
        return encoded(drawn)

    fake_model.draws(new_place.PURPOSE, draw_held)
    producer.told(
        "Use the photo where it is held.",
        (
            "use_shop_photo",
            {
                "scene": 1,
                "library_item": 3,
                "real_product_in_scene": True,
                "sharpen": False,
                "place_and_light": PLACE,
                "photo_across": 35,
                "photo_width": 45,
                "photo_turn": 12,
                "frame_shows_cm": 22,
            },
        ),
        "The picture is underway.",
    )
    told = results_of("use_shop_photo")[-1]
    assert "Started fitting" in told
    producer.woken("The held picture is ready.")
    answer = recent_results(fake_model)[-1].text
    held = picture_of()
    assert new_place_photo.holds_paste(held)
    [canvas] = canvases
    source_hand = np.abs(canvas.astype(np.int16) - SKIN).max(axis=2) < 8
    assert np.count_nonzero(source_hand) < 100
    kept = opened(held.file)
    y, x = canvas.shape[0] // 2, round(0.35 * canvas.shape[1])
    patch = (slice(y - 18, y + 18), slice(x - 18, x + 18))
    real_print = canvas[patch].astype(np.int16)
    result_print = kept[patch].astype(np.int16)
    assert np.abs(real_print - result_print).mean() < 20
    assert np.corrcoef(real_print.ravel(), result_print.ravel())[0, 1] > 0.8
    (fix,) = ModelCall.objects.filter(purpose="fix_hand_on_product")
    assert "the hand" in fix.handoff["prompt"].lower()
    product = np.abs(canvas.astype(np.int16) - new_place.GREY).max(axis=2) > 10
    _, axes = np.linalg.eigh(np.cov(np.nonzero(product)))
    angle = np.degrees(np.arctan2(axes[1, -1], axes[0, -1])) % 180
    assert min(angle, 180 - angle) == pytest.approx(12, abs=2)
    assert "library photo 3's own pixels, pasted by code" in answer
    assert small_in_frame.TURNING_FACT in answer
    check = ModelCall.objects.filter(purpose="check_scene_picture").latest("pk")
    assert check.system_prompt is not None
    assert "flat picture laid over the body or the scene" in check.system_prompt.instructions
    assert "already begun in this first frame" in check.system_prompt.instructions

    fake_model.draws(new_place.PURPOSE, lambda pictures: drawn_around(pictures[:1]))
    producer.told(
        "Use the second photo too.",
        (
            "use_shop_photo",
            {
                "scene": 2,
                "library_item": 2,
                "real_product_in_scene": True,
                "sharpen": False,
                "place_and_light": PLACE,
            },
        ),
        "The picture is underway.",
    )
    assert "Pasted piece a) jar of library photo 2." in results_of("use_shop_photo")[-1]
    producer.woken("The second picture is ready.")
    with_prop_removed = picture_of(2)
    assert new_place_photo.holds_paste(with_prop_removed)
    prop_colour = np.abs(opened(with_prop_removed.file).astype(np.int16) - RED).max(axis=2) < 8
    assert np.count_nonzero(prop_colour) < 100

    producer.told(
        "Use the shop photo itself for the close-up.",
        ("use_shop_photo", {"scene": 3, "library_item": 2, "method": "crop", "sharpen": False}),
        "The fit is underway.",
    )
    assert results_of("use_shop_photo")[-1].startswith("Started fitting")
    producer.woken("The fitted picture is ready.")
    fitted = picture_of(3)
    assert (fitted.sent or {})["form"]["how"] == "cropped"
    assert real_product_again.holds_own_photo(fitted)

    drawing(fake_model, redrawn_copy)
    producer.told("Warm the close-up.", (EDIT[0], EDIT[1] | {"scene": 3}), "On it.")
    producer.woken("The warmer picture is ready.")
    edited = picture_of(3)
    assert edited.pk != fitted.pk
    assert new_place_photo.holds_paste(edited)
    source = opened(fitted.file)
    copied = decoded(redrawn_copy([file_store.read(fitted.file)]))
    repasted = opened(edited.file)
    middle_y, middle_x = (source.shape[0] // 2, source.shape[1] // 2)
    original_print = source[middle_y - 80 : middle_y + 80, middle_x - 80 : middle_x + 80]
    x, y = middle_x + SHIFT[0], middle_y + SHIFT[1]
    patch = (slice(y - 80, y + 80), slice(x - 80, x + 80))
    assert detail(repasted[patch]) > 0.6 * detail(original_print)
    assert detail(repasted[patch]) > 3 * detail(copied[patch])
    assert "library photo 2's own pixels, pasted by code" in recent_results(fake_model)[-1].text

    producer.told(
        "Save the presenter's portrait.",
        ("create_person", {"name": "Presenter"}),
        "The portrait is ready.",
    )
    assert "made before this portrait: 1." in results_of("create_person")[-1]
    job.refresh_from_db()
    assert scene_pictures.current(job.scenes.get(number=1)) == held
    producer.told("Film the held shot.", film(move="action"), "The clip is underway.")
    assert results_of("film")[-1].startswith("Started filming")
    producer.woken("The clip is ready.")
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP, picture=held).exists()
    filmed = ModelCall.objects.get(purpose="make_broll_clip")
    assert filmed.handoff["starting_picture"] == held.file
    assert filmed.handoff.get("end_picture") is None
    assert not ModelCall.objects.filter(purpose__in=REMOVED_PURPOSES).exists()
    assert Counter(fake_model.cuts_sent) == Counter([BLOCK, BLOCK, BLOCK, PROP, HAND])
    assert sorted(
        ModelCall.objects.filter(purpose=photo_pieces.LIST_PURPOSE).values_list(
            "handoff__photo", flat=True
        )
    ) == [1, 2, 3]
    failure_kinds = {
        kind.name
        for kind in vars(notices).values()
        if isinstance(kind, notices.Kind) and kind.failure and not kind.for_owner
    }
    warnings = api.get(f"/api/sessions/{session_id}/warnings/").json()
    failures = {warning["kind"] for warning in warnings} & failure_kinds
    assert not failures, {kind: recorded(api, session_id, kind=kind) for kind in failures}
