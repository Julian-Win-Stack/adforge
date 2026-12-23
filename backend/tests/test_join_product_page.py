"""Joining a second product page to the chat's product: one product with two pieces.
Outside services are faked."""

from typing import Any

import pytest
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents import product_shots, tasks
from agents.join_product_page import JoinProductPage
from agents.loop import Failed, Refused, ToolResult
from agents.models import ToolCall
from agents.one_agent_scenes import DrawScenePicture
from agents.page_for_producer import page_view
from agents.producer_page import PhotoShows, UsePhotos
from agents.scene_agent.film import judge_picture_references
from agents.scene_agent.photos import check_photos, edit_photos, evidence_photos, one_photo
from chat import messages
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import AnswerTookTooLong, ModelRequest, UnusableReply
from jobs import (
    as_the_product,
    clip_judge,
    joined_pages,
    product_card,
    product_look,
    work,
)
from jobs.library import OwnerPhoto, PictureLabel, SentList, StartingPicture, add_to_library
from jobs.models import Job, LibraryItem, ProducedItem, Product, Scene, SceneStep
from jobs.plan_form import CastMember

from .conftest import (
    CLIP_PRODUCT_OK,
    NOTHING_FOUND,
    FakeFirecrawl,
    drawn_product_found,
    handoffs,
    paid_for,
    photo,
    recorded,
)
from .test_compare_product_pages import _product_answer
from .test_draw_product_shots import (
    shot,
    shots,
    six_scenes,  # noqa: F401
    start_shots,
    starting_pictures,
)

pytestmark = pytest.mark.django_db(transaction=True)

SHIRT, SKIRT = "Linen Shirt", "Wool Skirt"
BOTH: dict[str, object] = {
    "name": f"{SHIRT} and {SKIRT}",
    "brand": "Two Shop",
    "real_size": "the shirt is 70 cm long, the skirt 60 cm",
    "estimated": False,
    "behaviour": "The skirt swings.",
}


@pytest.fixture
def own_product(six_scenes: None) -> Job:  # noqa: F811
    """A one-product ad with photos 1 and 2 of its own page, its card and look line written."""
    job = Job.objects.get()
    Product.objects.filter(pk=job.product_id).update(
        product_url="https://shop.example/products/shirt",
        product_name=SHIRT,
        brand="Two Shop",
        page_text="A linen shirt.",
        page_text_full="A linen shirt.",
        page_html_key="page.html",
        product_card_status=product_card.READY,
        product_look="A shirt.",
        product_look_status=product_look.READY,
        longest_side_status=product_look.SIZE_DONE,
    )
    LibraryItem.objects.update(colour="blue", label="The shirt")
    job.product.photos.update(source_url="https://shop.example/shirt.png")
    job.refresh_from_db()
    return job


@pytest.fixture
def skirt_link(firecrawl: FakeFirecrawl, httpserver: HTTPServer) -> str:
    link = httpserver.url_for("/products/skirt")
    pictures = []
    for number in range(1, 4):
        path = f"/skirt-{number}.png"
        httpserver.expect_request(path).respond_with_data(photo(number), content_type="image/png")
        pictures.append(httpserver.url_for(path))
    firecrawl.page_reads[link] = _product_answer(link, SKIRT, "A wool skirt.", pictures)
    return link


def join(link: str, *photos: int, **more: str) -> ToolResult:
    session = Session.objects.get()
    arguments = {
        "link": link,
        "photos": [{"photo": n, "shows": "the front"} for n in photos],
        **more,
    }
    call = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="join_product_page",
        call_id=f"join-{ToolCall.objects.count()}",
        arguments=arguments,
    )
    answer = JoinProductPage.model_validate(arguments).run(call)
    ToolCall.objects.filter(pk=call.pk).update(answer="made", result=answer.text)
    return answer


def skirt_joined(job: Job, *, worn_by: str = "") -> int:
    """The skirt's page joined to `job`'s product with one photo, as the tool leaves it; the
    photo's library number."""
    file = file_store.save("skirt.png", photo(9))
    label = PictureLabel(
        kind="side", side="front", alone="yes", colour="none", label="The Wool Skirt: its front."
    )
    item = add_to_library(job, file, label, OwnerPhoto(original=file))
    work.keep_attached_photo(job, file, has_face=False)
    joined_pages.keep(
        job.product,
        "https://shop.example/products/skirt",
        SKIRT,
        lambda _: joined_pages.JoinedPage(
            link="https://shop.example/products/skirt",
            name=SKIRT,
            joined_to=SHIRT,
            page_text="A wool skirt.",
            photos=[item.number],
        ),
    )
    if worn_by:
        wearer(job, worn_by)
    job.product.product_name = f"{SHIRT} and {SKIRT}"
    job.product.save(update_fields=["product_name"])
    return item.number


def wearer(job: Job, name: str) -> None:
    job.cast = [
        CastMember(
            name=name,
            looks="Short hair.",
            age="thirties",
            gender="woman",
            voice="",
            wears_product=True,
        ).model_dump()
    ]
    job.save(update_fields=["cast"])
    job.scenes.update(people=[name], speaker="")
    job.produced.create(
        kind=ProducedItem.Kind.PORTRAIT,
        cast_name=name,
        version=1,
        file=file_store.save("wearer.png", photo(30)),
    )


# --- The tool ----------------------------------------------------------------------------------


@pytest.mark.usefixtures("own_product")
def test_the_link_alone_shows_the_page_and_keeps_nothing(skirt_link: str) -> None:
    seen = join(skirt_link)

    assert "A wool skirt." in seen.text and "Nothing is kept yet." in seen.text
    assert [picture.label for picture in seen.pictures if "1.1" in picture.label]
    product = Product.objects.get()
    assert product.joined_pages == [] and product.photos.count() == 2
    assert product.product_look == "A shirt."


def test_joining_keeps_the_photos_and_describes_both_pieces_once(
    own_product: Job, skirt_link: str, fake_model: FakeModel, firecrawl: FakeFirecrawl
) -> None:
    Product.objects.update(product_card_corrected_lines=["brand"], brand="The owner's brand")
    fake_model.answer_unscripted(product_card.PURPOSE, lambda _: BOTH)
    join(skirt_link)

    told = join(skirt_link, 1, 3, 9).text

    assert len(firecrawl.asked("page")) == 1
    product = Product.objects.get()
    [joined] = joined_pages.pages_of(product)
    assert (joined.name, joined.joined_to, joined.photos) == (SKIRT, SHIRT, [3, 4])
    kept = LibraryItem.objects.filter(number__in=joined.photos)
    assert {(item.colour, item.option, item.states_measurement) for item in kept} == {
        ("none", "", False)
    }
    assert all(item.label.startswith(f"The {SKIRT}: ") for item in kept)
    assert {item.file for item in kept} <= set(product.photos.values_list("file", flat=True))
    assert {3, 4} <= {item.number for item in as_the_product.real_photos(own_product)}
    assert {3, 4} <= {item.number for item in product_look.real_photos(own_product)}

    assert product.product_name == BOTH["name"] and product.brand == "The owner's brand"
    [card] = handoffs(product_card.PURPOSE)
    assert "A linen shirt." in card["page_text"] and "A wool skirt." in card["page_text"]
    [look] = ModelCall.objects.filter(purpose=product_look.PURPOSE)
    assert [image["label"] for image in look.images][:4] == [
        f"Library photo {number}" for number in (1, 3, 2, 4)
    ]
    assert "A wool skirt." in look.handoff["page_text"]
    assert product.product_look != "A shirt."
    words = page_view(own_product)[0]
    assert "A linen shirt." in words and f"Rating of {SKIRT}:\n4.5; 12 reviews" in words
    assert f"{SHIRT} and {SKIRT}" in told and "3 and 4" in told
    assert "photo 9 is not on its sheet" in told

    # Run again, as after a restart: nothing is added or paid for twice.
    before = paid_for()
    join(skirt_link, 1, 3)
    assert paid_for() == before
    assert Product.objects.get().photos.count() == 4 and LibraryItem.objects.count() == 4


@pytest.mark.usefixtures("own_product")
def test_photos_named_before_the_page_was_seen_are_not_kept(skirt_link: str) -> None:
    told = join(skirt_link, 1)

    assert "none was kept" in told.text and told.pictures
    assert Product.objects.get().joined_pages == []


def test_a_failed_card_and_look_line_leave_the_saved_ones_and_the_answer_says_so(
    own_product: Job, skirt_link: str, fake_model: FakeModel
) -> None:
    def fails(_: Any) -> dict[str, Any]:
        raise UnusableReply("not readable", input_tokens=1, output_tokens=1)

    fake_model.answer_unscripted(product_card.PURPOSE, fails)
    fake_model.answer_unscripted(product_look.PURPOSE, fails)
    join(skirt_link)

    told = join(skirt_link, 1).text

    product = Product.objects.get()
    assert product.product_name == f"{SHIRT} and {SKIRT}"
    assert product.product_look == "A shirt."
    assert product.product_look_status == product_look.READY
    assert "neither the look line nor the Product card could be written again" in told


@pytest.mark.usefixtures("own_product")
def test_the_chats_own_page_and_an_unreadable_one_are_not_joined(
    skirt_link: str, firecrawl: FakeFirecrawl
) -> None:
    with pytest.raises(Refused, match="own product page"):
        join("https://shop.example/products/shirt/")
    answer = _product_answer(skirt_link, "", "", [])
    answer["data"]["metadata"]["statusCode"] = 404
    firecrawl.page_reads[skirt_link] = answer
    with pytest.raises(Failed, match="nothing was joined"):
        join(skirt_link)


def test_owner_photos_join_as_a_page_does_and_take_over_what_use_photos_added(
    own_product: Job, fake_model: FakeModel
) -> None:
    session = Session.objects.get()
    message = messages.add(session, role=Message.Role.USER, text="Pair it with this skirt.")
    files = [file_store.save(f"sent-{n}.png", photo(n)) for n in (5, 6)]
    for position, file in enumerate(files, 1):
        message.attachments.create(position=position, kind=Attachment.Kind.PICTURE, file=file)
    call = ToolCall.objects.create(
        session=session, agent="producer", tool="use_photos", call_id="use", arguments={}
    )
    UsePhotos(photos=[PhotoShows(photo=1, shows="the product")]).run(call)
    own_product.product.refresh_from_db()
    assert own_product.product.joined_pages == []
    assert joined_pages.added_words(own_product.product) == ""
    fake_model.answer_unscripted(product_card.PURPOSE, lambda _: BOTH)

    with pytest.raises(Refused, match="item_name"):
        join("", 1)
    with pytest.raises(Refused, match="not 7"):
        join("", 7, item_name=SKIRT)
    told = join("", 1, 2, item_name=SKIRT, owner_words="A wool skirt I sew myself.").text

    product = Product.objects.get()
    [joined] = joined_pages.pages_of(product)
    assert (joined.link, joined.name, joined.joined_to, joined.photos) == ("", SKIRT, SHIRT, [3, 4])
    items = LibraryItem.objects.filter(number__in=joined.photos)
    assert [item.file for item in items.order_by("number")] == files
    assert {(item.colour, item.option) for item in items} == {("none", "")}
    assert all(item.label.startswith(f"The {SKIRT}: ") for item in items)
    assert product.photos.count() == 4 and LibraryItem.objects.count() == 4
    assert product.product_name == BOTH["name"] and product.product_look != "A shirt."
    [card] = handoffs(product_card.PURPOSE)
    assert "A wool skirt I sew myself." in card["page_text"]
    assert "A wool skirt I sew myself." in page_view(own_product)[0]
    assert "Owner photo 1: 3." in told

    pieces = as_the_product.piece_photos(Job.objects.get(), [1])
    assert [(each.name, each.item.number) for each in pieces] == [(SHIRT, 1), (SKIRT, 3)]


def test_a_link_given_later_joins_the_item_its_photos_started(
    own_product: Job,
) -> None:
    def kept(link: str, name: str) -> None:
        joined_pages.keep(
            own_product.product,
            link,
            name,
            lambda had: joined_pages.JoinedPage(link=link, name=name, joined_to=SHIRT),
        )

    kept("", "wool skirt")
    kept("https://shop.example/a", SKIRT)
    kept("https://shop.example/b", SKIRT)

    assert [each.link for each in joined_pages.pages_of(own_product.product)] == [
        "https://shop.example/a",
        "https://shop.example/b",
    ]


def test_the_owners_photos_of_an_item_joined_by_link_add_to_its_page(
    own_product: Job, skirt_link: str, firecrawl: FakeFirecrawl
) -> None:
    join(skirt_link)
    join(skirt_link, 1)
    [before] = joined_pages.pages_of(Product.objects.get())
    message = messages.add(Session.objects.get(), role=Message.Role.USER, text="Its back.")
    file = file_store.save("back.png", photo(7))
    message.attachments.create(position=1, kind=Attachment.Kind.PICTURE, file=file)

    join("", 1, item_name=SKIRT, owner_words="Here is the back.")

    [after] = joined_pages.pages_of(Product.objects.get())
    assert after.page_text == f"{before.page_text}\n\nHere is the back."
    assert (after.name, after.stock, after.rating) == (SKIRT, before.stock, before.rating)
    assert len(after.photos) == 2
    # The same page at a link that only tracks where the visitor came from is no third item.
    tracked = f"{skirt_link}?utm_source=mail"
    firecrawl.page_reads[tracked] = firecrawl.page_reads[skirt_link]
    join(tracked)
    join(tracked, 2)
    [after] = joined_pages.pages_of(Product.objects.get())
    assert len(after.photos) == 3


def test_an_item_named_like_another_gets_a_name_of_its_own(own_product: Job) -> None:
    product, link = own_product.product, "https://shop.example/a"

    assert joined_pages.free_name(product, link, SKIRT) == SKIRT
    assert joined_pages.free_name(product, link, SHIRT.upper()) == f"{SHIRT.upper()} (2)"
    skirt_joined(own_product)
    [kept] = joined_pages.pages_of(product)
    assert joined_pages.free_name(product, link, SKIRT) == f"{SKIRT} (2)"
    assert joined_pages.free_name(product, kept.link, SKIRT) == SKIRT


# --- Drawing and checking ----------------------------------------------------------------------


def shows_only(fake_model: FakeModel, *pieces: str) -> None:
    """The finder sees these pieces of a joined product in every picture, and no other."""

    def look(request: ModelRequest[Any]) -> dict[str, Any]:
        piece = request.handoff.model_dump().get("product_to_find", "")
        return drawn_product_found(request) if piece in ("", *pieces) else NOTHING_FOUND

    fake_model.answer_unscripted(product_look.BOX_PURPOSE, look)


def drawn_shot(**details: Any) -> tuple[dict[str, Any], list[ModelCall]]:
    Scene.objects.filter(number=1).update(photo_this_way="1")
    start_shots(shots(shots=[shot(1, **details)])[1])
    tasks.run_scene_step(SceneStep.objects.get().pk)
    [draw] = handoffs(product_shots.SHOT_PURPOSE)
    checks = ModelCall.objects.filter(purpose="check_scene_picture")
    return draw, sorted(checks, key=lambda call: call.handoff["product_name"])


def test_a_wearers_shot_is_drawn_from_and_checked_against_every_piece(own_product: Job) -> None:
    skirt = skirt_joined(own_product, worn_by="Ada")
    files = {item.number: item.file for item in LibraryItem.objects.all()}

    draw, checks = drawn_shot()

    assert draw["pictures"][:2] == [files[1], files[skirt]]
    assert SHIRT in draw["prompt"] and SKIRT in draw["prompt"]
    assert product_shots.ONE_PHOTO_PRODUCT not in draw["prompt"]
    # Each piece gets the check a product gets, about it alone.
    for asked, name, number, words in zip(
        checks, (SHIRT, SKIRT), (1, skirt), ("A linen shirt.", "A wool skirt."), strict=True
    ):
        assert asked.handoff["product_name"] == name
        assert [image["key"] for image in asked.images][1:] == [files[number]]
        assert name in asked.handoff["photos"][0]
        assert asked.handoff["page_text"].endswith(words)

    # An edit of the picture, its check and its end picture keep both pieces too.
    picture = starting_pictures()[1]
    assert [each.library_number for each in check_photos(picture)] == [1, skirt]
    sent = edit_photos(
        picture, evidence_photos(picture), making="edited picture", shot=one_photo(picture)
    )
    assert [each.library_number for each in sent][:2] == [1, skirt]


@pytest.mark.parametrize("joined", [True, False], ids=["one piece named", "no page joined"])
def test_a_shot_of_one_piece_or_one_product_sends_todays_request(
    own_product: Job, fake_model: FakeModel, joined: bool
) -> None:
    shows_only(fake_model, SHIRT)
    if joined:
        skirt_joined(own_product, worn_by="Ada")
    else:
        wearer(own_product, "Ada")
    shirt = LibraryItem.objects.get(number=1).file

    draw, [checked] = drawn_shot(**({"product_photo": 1} if joined else {}))

    portrait = own_product.produced.get(kind=ProducedItem.Kind.PORTRAIT).file
    assert draw["pictures"] == [shirt, portrait]
    assert draw["prompt"].splitlines()[-3:] == [
        product_shots.ONE_PHOTO_PRODUCT,
        product_shots.ONE_PHOTO_SCENE,
        product_shots.ONE_PHOTO_END,
    ]
    assert [image["key"] for image in checked.images][1:] == [shirt]
    if not joined:
        assert checked.handoff["photos"] == [
            f"{product_shots.ONE_PHOTO_LINE} (The page photo shows: The shirt, side: front.)"
        ]
        assert checked.handoff["page_text"] == "A linen shirt."


@pytest.mark.parametrize(
    ("joined", "skirt_answer", "verdict"),
    [(True, "pass", "pass"), (True, "fail", "fail"), (True, "", "unsure"), (False, "", "pass")],
    ids=["both pass", "one fails", "one not answered", "no page joined"],
)
def test_the_clip_judge_is_asked_about_each_piece_by_itself(
    own_product: Job,
    api: APIClient,
    fake_model: FakeModel,
    joined: bool,
    skirt_answer: str,
    verdict: str,
) -> None:
    def judge(request: ModelRequest[Any]) -> dict[str, Any]:
        if request.handoff.model_dump()["product"] != SKIRT or skirt_answer == "pass":
            return CLIP_PRODUCT_OK
        if not skirt_answer:
            raise AnswerTookTooLong("no answer")
        fault = {"verdict": "fail", "fault": "the hem is wrong", "fault_frame_times": [0.0]}
        return {**CLIP_PRODUCT_OK, **fault}

    fake_model.answer_unscripted("check_clip_product", judge)
    wearer(own_product, "Ada")
    skirt = skirt_joined(own_product) if joined else None
    files = {item.number: item.file for item in LibraryItem.objects.all()}
    drawn_shot()
    [picture] = [each for each in starting_pictures().values() if each.file]
    step = SceneStep.objects.get()
    step.scene.job.product.refresh_from_db()
    sent = SentList(
        colour="blue",
        pictures=[],
        pieces=[],
        left_out=[],
        recolours=[],
        prompt="She turns.",
        starting_picture=StartingPicture(file=picture.file),
        picture_photos=judge_picture_references(step.scene, picture, "blue"),
    )
    frame = {"key": files[1], "times": [0.0]}
    clip = step.produced.create(
        job=own_product, scene=step.scene, kind=ProducedItem.Kind.CLIP, version=1, file="clip.mp4"
    )
    clip.sent = sent.model_dump(mode="json")
    clip.ruling = {
        "pictures": {
            "references": clip_judge.sent_references(sent),
            "frames": [frame],
            "sides": [frame],
        }
    }

    ruling = clip_judge.judge_clip(step, clip)

    assert ruling["verdict"] == verdict
    if verdict == "fail":
        assert ruling["failures"][0]["problems"] == [f"The {SKIRT}: the hem is wrong"]
    if verdict == "unsure":
        warnings = recorded(api, str(own_product.session_id))
        assert any(f"I couldn't check the {SKIRT}" in text for _, text in warnings)
    assert ModelCall.objects.filter(purpose="check_clip_pass_through").count() == 1
    [enough] = ModelCall.objects.filter(purpose="check_clip_references")
    asks = {
        call.handoff["product"]: call
        for call in ModelCall.objects.filter(purpose="check_clip_product")
    }
    if joined:
        assert enough.handoff["product"] == f"the {SHIRT} and the {SKIRT}"
        assert [each["key"] for each in enough.images[1:3]] == [files[1], files[skirt or 0]]
        assert list(sorted(asks)) == [SHIRT, SKIRT]
        for name, number in ((SHIRT, 1), (SKIRT, skirt or 0)):
            _, its, *frames = asks[name].images
            assert its["key"] == files[number]
            assert name in its["label"]
            assert len(frames) == 1 and len(asks[name].handoff["references"]) == 2
    else:
        assert list(asks) == [SHIRT] and enough.handoff["product"] == SHIRT
        for asked in (enough, asks[SHIRT]):
            _, *photos = asked.images[: len(sent.picture_photos) + 1]
            assert [each["label"] for each in photos] == [
                "Real product photo 1, sent to the picture model, not the video model: The page "
                "photo shows: The shirt (side: front). What the agent asked for: "
                + product_shots.ONE_PHOTO_LINE.removeprefix("Image 1: ")
            ]


def test_every_piece_goes_to_a_scene_picture_and_the_wearers_own_picture(own_product: Job) -> None:
    """The plan names only the shirt's photo, so code adds the skirt's to both."""
    member = CastMember(
        name="Ada",
        looks="Short hair.",
        age="thirties",
        gender="woman",
        voice="",
        wears_product=True,
    )
    scene = own_product.scenes.get(number=2)
    tool = DrawScenePicture(
        scene=2, description="The outfit on a chair.", real_size="", product_words=[], picks=[]
    )
    files = {1: LibraryItem.objects.get(number=1).file}

    picks, _, _ = tool.references(scene)
    assert [(pick.item, pick.take) for pick in picks] == [(1, as_the_product.LINE)]
    work._draw_worn_cast(own_product, member, "a woman", "")
    [before] = handoffs("draw_person")
    assert before["pictures"] == [files[1]]
    assert before["prompt"].startswith(work.WORN_CAST_PROMPT) and SHIRT not in before["prompt"]

    skirt = skirt_joined(own_product)
    scene = own_product.scenes.get(number=2)
    files[skirt] = LibraryItem.objects.get(number=skirt).file
    picks, _, _ = tool.references(scene)
    assert [pick.item for pick in picks] == [1, skirt]
    assert SKIRT in picks[1].take
    work._draw_worn_cast(own_product, member, "a woman", "")
    after = handoffs("draw_person")[-1]
    assert after["pictures"] == [files[1], files[skirt]]
    assert SHIRT in after["prompt"] and SKIRT in after["prompt"]


def test_a_piece_whose_photos_show_a_face_is_not_dropped_for_the_other(own_product: Job) -> None:
    skirt = skirt_joined(own_product)
    own_product.product.photos.filter(position=3).update(has_face=True)

    chosen = as_the_product.chosen(own_product, [1, skirt], colour="blue")

    assert [item.number for item in chosen.photos] == [1, skirt]
    assert chosen.draw_in == ""


def test_photos_of_different_pieces_never_replace_each_other(own_product: Job) -> None:
    assert joined_pages.same_piece(own_product.product, 1, 2)
    skirt = skirt_joined(own_product)

    assert joined_pages.same_piece(own_product.product, 1, 2)
    assert not joined_pages.same_piece(own_product.product, 1, skirt)
