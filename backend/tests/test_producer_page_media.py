"""The photo picker shown what the screenshot can't draw, driven through the chat: pictures a
scroll box or carousel slide hides, every photo in the shop's record of the product, and the
page's video players, each in labelled grids beside the screenshot."""

import io
import json
from collections.abc import Callable
from typing import Any

import PIL.Image
import PIL.ImageChops
import PIL.ImageStat
import pytest
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, ModelRequest, UnusableReply
from jobs import page, picker_grids, work
from jobs.library import library_of
from jobs.models import Job

from .conftest import (
    LABELLED,
    READABLE,
    SHAMPOO_PHOTO_PATH,
    FakeFirecrawl,
    paid_for,
    photo,
    recorded,
    relabelled,
    shampoo_picked,
)
from .test_photo_matching import png, product_photo
from .test_producer_page import (
    interrupt_first_page_save,  # noqa: F401 (fixture)
    notices,
    read_page_result,
    reading,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read", "no_shop_list"),
]


@pytest.fixture
def no_shop_list(firecrawl: FakeFirecrawl) -> None:
    """The shop gives no gallery list of its own, so the official photos are those of
    Firecrawl's record, which these tests are about."""
    firecrawl.gives_no_shop_list()


SCREENSHOT_PARTS = [
    "Part 1 of 3 (from 0 px down the page):",
    "Part 2 of 3 (from 1200 px down the page):",
    "Part 3 of 3 (from 2400 px down the page):",
]
# The file name of the shampoo's front photo, I8.
FRONT = SHAMPOO_PHOTO_PATH.rsplit("/", 1)[-1]
OFFICIAL_R1 = "Official photos: R1 (each labelled in its black bar)"
# The gallery's box on the marked page: its big photo I8 is drawn, its other slides aren't.
GALLERY_BOX = {
    "id": 2,
    "x": 260,
    "y": 167,
    "w": 1534,
    "h": 942,
    "tag": "div",
    "cls": "slider",
    "aria": "",
}


def marks_of(firecrawl: FakeFirecrawl) -> dict[str, Any]:
    returns = firecrawl.marked["data"]["actions"]["javascriptReturns"]
    marks: dict[str, Any] = json.loads(returns[3]["value"])
    return marks


def mark(firecrawl: FakeFirecrawl, marks: dict[str, Any]) -> None:
    returns = firecrawl.marked["data"]["actions"]["javascriptReturns"]
    returns[3]["value"] = json.dumps(marks)


def hidden_picture(firecrawl: FakeFirecrawl, n: int, **more: Any) -> dict[str, Any]:
    """A picture the page script numbered but couldn't draw: a slide the gallery's box cuts
    off, served from the local shop."""
    return {
        "n": n,
        "src": f"{firecrawl.shop}/cdn/hidden/{n}.png",
        "srcset": "",
        "alt": f"Slide {n}",
        "href": "",
        "x": 1800,
        "y": 167,
        "nw": 1500,
        "nh": 2000,
        "w": 763,
        "h": 942,
        "vis": 0,
        "shown": False,
        "box": 2,
        **more,
    }


def serve_hidden(httpserver: HTTPServer, *numbers: int) -> None:
    for n in numbers:
        httpserver.expect_request(f"/cdn/hidden/{n}.png").respond_with_data(
            photo(100 + n, 300, 400), content_type="image/png"
        )


def with_hidden_gallery(firecrawl: FakeFirecrawl, httpserver: HTTPServer) -> None:
    """The shampoo's gallery as a carousel: I8 drawn in box 2, and two hidden slides, I40 and
    I41, in the same box."""
    marks = marks_of(firecrawl)
    for picture in marks["imgs"]:
        if picture["n"] == 8:
            picture.update(vis=1, shown=True, box=2)
    marks["imgs"] += [hidden_picture(firecrawl, 40), hidden_picture(firecrawl, 41, x=2600)]
    marks["boxes"] = [GALLERY_BOX]
    mark(firecrawl, marks)
    serve_hidden(httpserver, 40, 41)


def picker_call() -> ModelCall:
    (picker,) = ModelCall.objects.filter(purpose="pick_photos")
    return picker


def test_hidden_gallery_pictures_reach_the_picker_in_a_grid_and_a_picked_one_is_kept(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    with_hidden_gallery(firecrawl, httpserver)
    # Two more hidden pictures: an icon too small to show, and one in a closed menu.
    marks = marks_of(firecrawl)
    marks["imgs"] += [
        hidden_picture(firecrawl, 42, w=60, h=400),
        hidden_picture(firecrawl, 44, w=400, h=60),
        # Its picture is gone from the shop.
        hidden_picture(firecrawl, 45),
        hidden_picture(firecrawl, 43, y=5000, w=400, h=300, box=0),
        # In the gallery's box, but in a tab the page doesn't display.
        hidden_picture(firecrawl, 46, disp=False),
    ]
    mark(firecrawl, marks)
    serve_hidden(httpserver, 42, 43, 44, 46)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", shampoo_picked({"gallery_images": [8, 40]}))

    say(f"Make an ad for {shampoo_page_url}")

    picker = picker_call()
    assert [image["label"] for image in picker.images] == [
        *SCREENSHOT_PARTS,
        OFFICIAL_R1,
        "Hidden pictures: I40 (hidden), I41 (hidden), I43 (hidden), I46 (hidden) (each "
        "labelled in its black bar)",
    ]
    assert picker.handoff["hidden_pictures"] == (
        "I40 (hidden): 0% visible, 763x942 px at 167 px down the page, cut off by box 2, box "
        "shared with drawn pictures I8\n"
        "I41 (hidden): 0% visible, 763x942 px at 167 px down the page, cut off by box 2, box "
        "shared with drawn pictures I8\n"
        "I43 (hidden): 0% visible, 400x300 px at 5000 px down the page, not displayed at all "
        "(a collapsed menu, popup or inactive tab), no drawn picture shares its box\n"
        "I46 (hidden): 0% visible, 763x942 px at 167 px down the page, not displayed at all "
        "(a collapsed menu, popup or inactive tab), box shared with drawn pictures I8"
    )
    assert read_page_result().endswith("Kept 2 product photos.")
    shop = firecrawl.shop
    assert [photo.source_url for photo in Job.objects.get().product.photos.all()] == [
        f"{shop}{SHAMPOO_PHOTO_PATH}?v=1783623478",
        f"{shop}/cdn/hidden/40.png",
    ]
    kept = Job.objects.get().product.photos.last()
    assert kept is not None and file_store.read(kept.file) == photo(140, 300, 400)
    assert paid_for().count("pick_photos") == 1
    # Nothing was refused, so no picture is said to be left out.
    assert not [text for _, text in recorded(api, session_id) if "safety filter" in text]


def record_with_photos(firecrawl: FakeFirecrawl, httpserver: HTTPServer, count: int) -> None:
    """The shop's record of the shampoo with `count` official photos, R1 the photo the page
    shows as I8, the rest photos of their own, each served from the local shop."""
    record = firecrawl.product["data"]["product"]
    first = record["variants"][0]["images"][0]["url"]
    others = [f"{firecrawl.shop}/cdn/record/{k}.png" for k in range(2, count + 1)]
    for variant in record["variants"]:
        variant["images"] = [{"url": first}, *({"url": url} for url in others)]
    for k in range(2, count + 1):
        httpserver.expect_request(f"/cdn/record/{k}.png").respond_with_data(
            photo(200 + k, 300, 400), content_type="image/png"
        )


def test_the_page_picker_keeps_selling_photos_and_names_the_choices_it_sees(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    record_with_photos(firecrawl, httpserver, 2)
    record = firecrawl.product["data"]["product"]
    record["description"] = "A description from the shop record only."
    marks = marks_of(firecrawl)
    marks["boxes"] = [GALLERY_BOX]
    gallery = next(picture for picture in marks["imgs"] if picture["n"] == 8)
    gallery.update(shown=True, box=2)
    marks["imgs"] = [
        hidden_picture(firecrawl, 40, shown=True, box=0, y=15, alt="Hero photo"),
        gallery,
        hidden_picture(firecrawl, 41, shown=True, box=0, y=1400, alt="Travel Tin"),
        hidden_picture(
            firecrawl,
            42,
            shown=True,
            box=0,
            y=2600,
            alt="Soap",
            href=f"{firecrawl.shop}/products/soap",
        ),
        hidden_picture(firecrawl, 43, shown=True, box=0, y=0, alt="Shop logo"),
    ]
    marks["secs"] += [
        {"i": 100, "heading": "Choose a container", "text": "Pump Bottle / Travel Tin"},
        {"i": 101, "heading": "Choose a scent", "text": "Coast / Grove"},
        {"i": 102, "heading": "Customers also bought", "text": "Soap"},
    ]
    mark(firecrawl, marks)
    serve_hidden(httpserver, 40, 41, 42, 43)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    options = ["Pump Bottle", "Travel Tin", "Coast", "Grove"]
    picked = shampoo_picked(
        {
            "gallery_images": [8],
            "more_images": [40, 41],
            "record_images": [2],
            "options": options,
            "colours": ["Amber", "Silver"],
        }
    )
    for picture in picked["pictures"]:
        if picture["picture"] == "I40":
            picture.update(option="Pump Bottle", label="The big photo at the top of the page.")
        if picture["picture"] == "I41":
            picture.update(option="Travel Tin", colour="silver", label="The silver travel tin.")
    fake_model.respond("pick_photos", picked)

    say(f"Make an ad for {shampoo_page_url}")

    request = next(request for request in fake_model.asked if request.purpose == "pick_photos")
    assert "product_sections" not in request.output.model_fields
    picker = picker_call()
    assert "official_record" not in picker.handoff
    assert "A description from the shop record only." not in str(picker.handoff)
    assert "Travel Tin" in picker.handoff["numbered_text_pieces"]
    assert "Grove" in picker.handoff["numbered_text_pieces"]
    assert 'I42: alt="Soap" links to /products/soap' in picker.handoff["numbered_pictures"]
    assert any("Official photos: R1, R2" in image["label"] for image in picker.images)
    result = read_page_result()
    assert "Kept 4 product photos." in result
    assert "The page sells these product options: Pump Bottle; Travel Tin; Coast; Grove." in result
    job = Job.objects.get()
    assert job.product.product_options == options
    assert job.product.colours == ["amber", "silver"]
    shop = firecrawl.shop
    assert [photo.source_url for photo in job.product.photos.all()] == [
        f"{shop}{SHAMPOO_PHOTO_PATH}?v=1783623478",
        f"{shop}/cdn/hidden/40.png",
        f"{shop}/cdn/hidden/41.png",
        f"{shop}/cdn/record/2.png",
    ]
    assert [(item.label, item.option, item.colour) for item in library_of(job)] == [
        ("The product, in picture I8.", "", "amber"),
        ("The big photo at the top of the page.", "Pump Bottle", "amber"),
        ("The silver travel tin.", "Travel Tin", "silver"),
        ("The product, in picture R2.", "", "amber"),
    ]


def test_every_record_photo_is_offered_and_a_picked_one_is_kept_once(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    # The record's fifth photo comes back as a web page: it isn't shown.
    httpserver.expect_request("/cdn/record/5.png").respond_with_data(
        "<html>Gone</html>", content_type="text/html"
    )
    record_with_photos(firecrawl, httpserver, 9)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    # R1 is the same photo as I8, in its copy group. Every other official photo is kept,
    # whatever the picker answered (#1689), but R5, which can't be read.
    fake_model.respond(
        "pick_photos",
        # R0 and R10 aren't in the record.
        shampoo_picked(
            {"gallery_images": [8], "record_images": [0, 1, 7, 10]}, copies=[["I8", "R1"]]
        ),
    )

    say(f"Make an ad for {shampoo_page_url}")

    picker = picker_call()
    assert [image["label"] for image in picker.images][3:] == [
        "Official photos: R1, R2, R3, R4 (each labelled in its black bar)",
        "Official photos: R6, R7, R8, R9 (each labelled in its black bar)",
    ]
    assert picker.handoff["official_photos"].splitlines()[3:] == [
        f"R4: {firecrawl.shop}/cdn/record/4.png",
        f"R6: {firecrawl.shop}/cdn/record/6.png",
        f"R7: {firecrawl.shop}/cdn/record/7.png",
        f"R8: {firecrawl.shop}/cdn/record/8.png",
        f"R9: {firecrawl.shop}/cdn/record/9.png",
    ]
    shop = firecrawl.shop
    assert [photo.source_url for photo in Job.objects.get().product.photos.all()] == [
        f"{shop}{SHAMPOO_PHOTO_PATH}?v=1783623478",
        *(f"{shop}/cdn/record/{k}.png" for k in (2, 3, 4, 6, 7, 8, 9)),
    ]
    # The picker notes faces only on the page's pictures: each record photo gets its own call.
    assert paid_for().count("note_face") == 7


@pytest.mark.parametrize("also_in_gallery", [False, True])
def test_a_review_pick_is_left_out_even_when_listed_in_the_gallery(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    also_in_gallery: bool,
) -> None:
    with_hidden_gallery(firecrawl, httpserver)
    if also_in_gallery:
        marks = marks_of(firecrawl)
        gallery = next(pic for pic in marks["imgs"] if pic["n"] == 8)
        review = next(pic for pic in marks["imgs"] if pic["n"] == 40)
        review.update(src=gallery["src"], srcset=gallery["srcset"])
        mark(firecrawl, marks)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    answer = shampoo_picked({"gallery_images": [8, 40]})
    answer["pictures"][0]["place"] = "gallery"
    answer["pictures"][1]["place"] = "reviews"
    fake_model.respond("pick_photos", answer)

    say(f"Make an ad for {shampoo_page_url}")

    job = Job.objects.get()
    assert list(job.product.photos.values_list("source_url", flat=True)) == [
        f"{firecrawl.shop}{SHAMPOO_PHOTO_PATH}?v=1783623478"
    ]
    # It is labelled from its own file (#1689), so the review's fields never reach it.
    assert len(library_of(job)) == 1
    assert library_of(job)[0].label == LABELLED["label"]


def test_review_redirect_leaves_the_declared_shop_photo_available(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    session_id: str,
    shampoo_page_url: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picked = f"{firecrawl.shop}/photo/unknown.png"
    declared = f"{firecrawl.shop}/photo/declared.png"
    review = "https://cdn.airreviews.io/cdn/image/submitReview/one.webp"
    marks = marks_of(firecrawl)
    marks["imgs"].append(hidden_picture(firecrawl, 40, src=picked, shown=True))
    mark(firecrawl, marks)
    product = {"@type": "Product", "name": "Shampoo", "image": [declared]}
    del firecrawl.product["data"]["product"]
    firecrawl.page_read["data"]["rawHtml"] = (
        "<html><body>Shampoo</body>"
        f'<script type="application/ld+json">{json.dumps(product)}</script>'
        "</html>"
    )
    download = page.download

    def download_pictures(url: str, **options: Any) -> page.Download:
        if url == picked:
            return page.Download(review, photo(240), "image/png", None)
        if url == declared:
            return page.Download(declared, photo(241), "image/png", None)
        return download(url, **options)

    monkeypatch.setattr(page, "download", download_pictures)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", shampoo_picked({"gallery_images": [40]}))
    say(f"Make an ad for {shampoo_page_url}")

    [kept] = Job.objects.get().product.photos.all()
    assert kept.source_url == declared
    assert any(
        "redirects to a customer review photo" in notice for _, notice in recorded(api, session_id)
    )


def test_picked_etsy_photo_keeps_the_biggest_available_page_copy(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = "https://i.etsystatic.com/123/r/il/abcd/"
    original = base + "il_fullxfull.987_xyz.jpg"
    large = base + "il_794xN.987_xyz.jpg"
    small = base + "il_340x270.987_xyz.jpg"
    marks = marks_of(firecrawl)
    marks["imgs"] += [
        hidden_picture(firecrawl, 40, src=large, shown=True),
        hidden_picture(firecrawl, 41, src=small, shown=True),
    ]
    mark(firecrawl, marks)
    download = page.download
    requests = []

    def download_etsy(url: str, **options: Any) -> page.Download:
        if not url.startswith(base):
            return download(url, **options)
        requests.append(url)
        if url == original:
            raise page.PageUnreadable("Etsy has no full-size copy")
        size = 720 if url == large else 300
        content = png(product_photo(1).resize((size, size)))
        return page.Download(url, content, "image/png", None)

    monkeypatch.setattr(page, "download", download_etsy)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", shampoo_picked({"gallery_images": [40, 41]}))
    say(f"Make an ad for {shampoo_page_url}")

    # Kept beside the record's official photo, which code keeps whatever is picked (#1689).
    [kept] = Job.objects.get().product.photos.filter(source_url__startswith=base)
    assert requests.count(original) == 1
    assert kept.source_url == large
    assert small in kept.copy_links
    with PIL.Image.open(io.BytesIO(file_store.read(kept.file))) as image:
        assert image.size == (720, 720)


@pytest.mark.parametrize("full_available", [True, False])
def test_declared_etsy_photo_uses_the_original_and_leaves_out_reviews(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    full_available: bool,
) -> None:
    base = "https://i.etsystatic.com/123/r/il/abcd/"
    original = base + "il_fullxfull.987_xyz.jpg"
    thumbnail = base + "il_340x270.987_xyz.jpg"
    review = "https://i.etsystatic.com/iap/abcd/123/il_340x270.988_xyz.jpg"
    product = {"@type": "Product", "name": "Shampoo", "image": [thumbnail, review]}
    del firecrawl.product["data"]["product"]
    firecrawl.page_read["data"]["rawHtml"] = (
        "<html><body>Shampoo</body>"
        f'<script type="application/ld+json">{json.dumps(product)}</script>'
        "</html>"
    )
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", shampoo_picked({"gallery_images": []}))
    requests: list[str] = []
    download = page.download

    def download_etsy(url: str, **options: Any) -> page.Download:
        if not url.startswith("https://i.etsystatic.com/"):
            return download(url, **options)
        requests.append(url)
        if url == original and not full_available:
            raise page.PageUnreadable("Etsy has no full-size copy")
        size = 720 if url == original else 300
        content = png(product_photo(1).resize((size, size)))
        return page.Download(url, content, "image/png", None)

    monkeypatch.setattr(page, "download", download_etsy)
    say(f"Make an ad for {shampoo_page_url}")

    # The photos the page declares are the shop's own list (#1689): the picker is shown them
    # all, and the review photo among them is still never kept.
    assert original in requests and (full_available or thumbnail in requests)
    job = Job.objects.get()
    [stored] = job.product.photos.all()
    assert "/iap/" not in stored.source_url
    assert len(library_of(job)) == 1
    expected = 720 if full_available else 300
    with PIL.Image.open(io.BytesIO(file_store.read(stored.file))) as image:
        assert image.size == (expected, expected)


@pytest.mark.parametrize(
    ("same_read", "same_picture"), [(True, True), (False, True), (True, False)]
)
def test_page_reads_keep_one_photo_and_only_replace_a_copy_from_the_same_read(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    same_read: bool,
    same_picture: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with_hidden_gallery(firecrawl, httpserver)
    # No official photos, which are kept whatever the picker picks (#1689).
    del firecrawl.product["data"]["product"]
    small_url = f"{firecrawl.shop}/copies/small.png"
    full_url = f"{firecrawl.shop}/copies/full.png"
    marks = marks_of(firecrawl)
    for picture in marks["imgs"]:
        if picture["n"] == 40:
            picture.update(src=small_url, shown=True, nw=280, nh=280)
        elif picture["n"] == 41:
            picture.update(src=full_url, shown=True, nw=480, nh=480)
    mark(firecrawl, marks)
    full = product_photo(1)
    small = (full if same_picture else product_photo(2)).resize((280, 280))
    small_content = png(small)
    full_content = png(full)
    httpserver.expect_request("/copies/small.png").respond_with_data(
        small_content, content_type="image/png"
    )
    httpserver.expect_request("/copies/full.png").respond_with_data(
        full_content, content_type="image/png"
    )
    if same_read and same_picture:
        monkeypatch.setattr(page, "MAX_PHOTOS", 1)
    stored_copies = []
    save = file_store.save

    def save_copy(key: str, content: bytes) -> str:
        if "/photos/" in key and content in (small_content, full_content):
            stored_copies.append(content)
        return save(key, content)

    monkeypatch.setattr(file_store, "save", save_copy)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    picks = [40, 41] if same_read else [40]
    answer = shampoo_picked({"gallery_images": picks})
    for picture in answer["pictures"]:
        picture["copy_group"] = 1
    fake_model.respond("pick_photos", answer)
    say(f"Make an ad for {shampoo_page_url}")

    job = Job.objects.get()
    if not same_picture:
        assert list(job.product.photos.values_list("source_url", flat=True)) == [
            small_url,
            full_url,
        ]
        assert stored_copies == [small_content, full_content]
        return
    if not same_read:
        [before] = job.product.photos.all()
        work.save_photos(job, [full_url], faces=frozenset())
    [stored] = job.product.photos.all()
    if same_read:
        assert stored.source_url == full_url
        assert small_url in stored.copy_links
        assert stored_copies == [full_content]
    else:
        assert stored.pk == before.pk
        assert stored.source_url == before.source_url == small_url
        assert stored.file == before.file
        assert stored.copy_links == before.copy_links
    assert len(library_of(job)) == 1
    with PIL.Image.open(io.BytesIO(file_store.read(stored.file))) as image:
        assert image.size == (full.size if same_read else small.size)


TINY_MP4_PATH = "/cdn/videos/demo.mp4"


def tiny_mp4(colour: str = "0x3366cc") -> bytes:
    """A one-second video, all one colour."""
    import subprocess
    import tempfile
    from pathlib import Path

    from django.conf import settings

    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "demo.mp4"
        subprocess.run(
            [settings.FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i"]
            + [f"color=c={colour}:size=96x96:rate=10", "-t", "1", "-pix_fmt", "yuv420p", str(file)],
            check=True,
            timeout=60,
        )
        return file.read_bytes()


def player(n: int, kind: str, src: str, **more: Any) -> dict[str, Any]:
    return {
        "n": n,
        "kind": kind,
        "src": src,
        "poster": "",
        "x": 260,
        "y": 167,
        "w": 763,
        "h": 942,
        "vis": 1,
        "shown": True,
        "box": 2,
        "href": "",
        "aria": "",
        "autoplay": False,
        "loop": False,
        "muted": False,
        "controls": True,
        **more,
    }


def test_video_players_reach_the_picker_by_their_first_frames_and_picked_ones_are_kept(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shop = firecrawl.shop
    monkeypatch.setattr(
        "jobs.picker_grids.YOUTUBE_THUMBNAIL", f"{shop}/youtube/{{id}}/hqdefault.jpg"
    )
    httpserver.expect_request("/cdn/videos/poster.jpg").respond_with_data(
        photo(301, 300, 400), content_type="image/png"
    )
    httpserver.expect_request("/youtube/abcDEF123/hqdefault.jpg").respond_with_data(
        photo(302, 300, 400), content_type="image/png"
    )
    httpserver.expect_request(TINY_MP4_PATH).respond_with_data(tiny_mp4(), content_type="video/mp4")
    marks = marks_of(firecrawl)
    for picture in marks["imgs"]:
        if picture["n"] == 8:
            picture.update(vis=1, shown=True, box=2)
    marks["boxes"] = [GALLERY_BOX]
    marks["vids"] = [
        player(1, "video", f"{shop}/cdn/videos/promo.mp4", poster=f"{shop}/cdn/videos/poster.jpg"),
        player(2, "youtube", "https://www.youtube.com/embed/abcDEF123", box=0, y=3000, shown=False),
        player(3, "video", f"{shop}{TINY_MP4_PATH}", muted=True, shown=False, vis=0),
        player(4, "vimeo", "https://player.vimeo.com/video/123", box=0),
        # The same video again in a drawn player: listed once, as the drawn one.
        player(5, "video", f"{shop}{TINY_MP4_PATH}", box=0),
    ]
    mark(firecrawl, marks)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "pick_photos",
        shampoo_picked(
            {
                "gallery_videos": [1, 3, 9],
                "customer_videos": [5],
                "video_notes": "V2 is in a row leading to other products.",
            }
        ),
    )

    say(f"Make an ad for {shampoo_page_url}")

    picker = picker_call()
    assert [image["label"] for image in picker.images][3:] == [
        OFFICIAL_R1,
        "Video players: V1, V2, V5 (each labelled in its black bar)",
    ]
    assert picker.handoff["video_players"] == (
        "V1: video, 763x942 px at 167 px down the page, drawn, box 2 shared with pictures I8; "
        "controls; picture: poster\n"
        "V2: youtube, 763x942 px at 3000 px down the page, hidden, box 0 (no drawn picture "
        "shares it); controls; picture: youtube thumbnail\n"
        "V4: vimeo, 763x942 px at 167 px down the page, drawn, box 0 (no drawn picture shares "
        "it); controls; NO PICTURE (embedded player)\n"
        "V5: video, 763x942 px at 167 px down the page, drawn, box 0 (no drawn picture shares "
        "it); controls; picture: first frame"
    )
    # The picked players are kept as the job's product videos. V3, a copy of V5 it wasn't
    # shown, and V9, which isn't on the page, are dropped.
    job = Job.objects.get()
    assert list(job.product.videos.values_list("source_url", "place").order_by("position")) == [
        (f"{shop}/cdn/videos/promo.mp4", "gallery"),
        (f"{shop}{TINY_MP4_PATH}", "customer"),
    ]


def test_a_page_with_many_hidden_pictures_record_photos_and_videos_stays_under_50_images(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    shop = firecrawl.shop
    record_with_photos(firecrawl, httpserver, 30)
    marks = marks_of(firecrawl)
    # 60 hidden pictures, the first 20 smaller than the rest, and 25 video players.
    marks["imgs"] += [
        hidden_picture(firecrawl, n, w=300 if n < 120 else 600, h=400) for n in range(100, 160)
    ]
    # 10 drawn pictures share the hidden pictures' box: their lines name the first 8.
    marks["imgs"] += [
        hidden_picture(firecrawl, n, vis=1, shown=True, w=150, h=150) for n in range(200, 210)
    ]
    marks["vids"] = [
        player(n, "video", f"{shop}/cdn/v/{n}.mp4", poster=f"{shop}/cdn/p/{n}.png")
        for n in range(1, 26)
    ]
    mark(firecrawl, marks)
    serve_hidden(httpserver, *range(100, 160))
    for n in range(1, 26):
        httpserver.expect_request(f"/cdn/p/{n}.png").respond_with_data(
            photo(400 + n, 300, 400), content_type="image/png"
        )
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", shampoo_picked({"gallery_images": [8, 159]}))

    say(f"Make an ad for {shampoo_page_url}")

    labels = [image["label"] for image in picker_call().images]
    assert len(labels) <= 50
    assert sum(label.startswith("Official photos") for label in labels) == 6
    assert sum(label.startswith("Video players") for label in labels) == 5
    assert labels[-1] == "Video players: V17, V18, V19, V20 (each labelled in its black bar)"
    # The 40 biggest hidden pictures, in page order: the 20 smaller ones are left out.
    hidden = [label for label in labels if label.startswith("Hidden pictures")]
    assert len(hidden) == 5
    assert hidden[0].startswith("Hidden pictures: I120 (hidden), I121 (hidden),")
    assert (
        picker_call()
        .handoff["hidden_pictures"]
        .splitlines()[0]
        .endswith("box shared with drawn pictures I200, I201, I202, I203, I204, I205, I206, I207")
    )
    # Every official photo is kept whatever the picker picks (#1689): the record's 24 that are
    # shown (R1 a copy of I8), and I159.
    assert read_page_result().endswith("Kept 25 product photos.")


def test_a_page_read_again_shows_the_picker_the_same_grids_and_pays_once(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    interrupt_first_page_save: None,  # noqa: F811
) -> None:
    with_hidden_gallery(firecrawl, httpserver)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", shampoo_picked({"gallery_images": [8, 40]}))
    say(f"Make an ad for {shampoo_page_url}")
    asked = len(httpserver.log)

    reading(fake_model, shampoo_page_url)
    say("Try again")

    assert paid_for().count("pick_photos") == 1
    assert read_page_result_of_last().endswith("Kept 2 product photos.")
    # The hidden pictures were fetched for the grid once; again only to be kept.
    fetched = [request.path for request, _ in httpserver.log[asked:]]
    assert fetched.count("/cdn/hidden/41.png") == 0


def test_a_page_read_before_the_grids_had_lines_is_shown_the_grids_afresh(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    interrupt_first_page_save: None,  # noqa: F811
) -> None:
    with_hidden_gallery(firecrawl, httpserver)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", shampoo_picked({"gallery_images": [8, 40]}))
    say(f"Make an ad for {shampoo_page_url}")
    # As a job read before the picker's lines were kept with its pictures.
    job = Job.objects.get()
    del job.product.firecrawl["picker_lines"]
    job.product.save(update_fields=["firecrawl"])
    # The grids are drawn and stored again, so the picker is asked again.
    fake_model.respond("pick_photos", shampoo_picked({"gallery_images": [8, 40]}))

    reading(fake_model, shampoo_page_url)
    say("Try again")

    first, again = ModelCall.objects.filter(purpose="pick_photos").order_by("created_at")
    assert [image["label"] for image in again.images] == [image["label"] for image in first.images]
    assert again.handoff["hidden_pictures"] == first.handoff["hidden_pictures"]
    assert "I40 (hidden)" in again.handoff["hidden_pictures"]
    assert read_page_result_of_last().endswith("Kept 2 product photos.")


def read_page_result_of_last() -> str:
    from .conftest import results_of

    return results_of("read_page")[-1]


def test_a_video_whose_frame_takes_too_long_is_listed_without_a_picture(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("jobs.picker_grids.FRAME_SECONDS", 0.000_001)
    # A video of its own, so no earlier test's ffmpeg run is replayed for it.
    httpserver.expect_request(TINY_MP4_PATH).respond_with_data(
        tiny_mp4("0xcc6633"), content_type="video/mp4"
    )
    marks = marks_of(firecrawl)
    marks["vids"] = [player(1, "video", f"{firecrawl.shop}{TINY_MP4_PATH}", box=0)]
    mark(firecrawl, marks)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {shampoo_page_url}")

    assert (
        picker_call().handoff["video_players"].endswith("NO PICTURE (its frame couldn't be read)")
    )
    assert "Kept 1 product photo." in read_page_result()


def shown_tiles(request: ModelRequest[Any]) -> list[str]:
    """The tiles of the grids the picker is shown."""
    return [tile for image in request.images for tile in picker_grids.tiles_of(image.label)]


def test_a_grid_the_models_safety_filter_blocks_is_left_out_and_the_rest_are_picked_from(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    with_hidden_gallery(firecrawl, httpserver)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    hidden_grid = "Hidden pictures: I40 (hidden), I41 (hidden) (each labelled in its black bar)"

    def blocked_by_the_hidden_grid(request: ModelRequest[Any]) -> dict[str, Any]:
        if {"I40 (hidden)", "I41 (hidden)"} & {*shown_tiles(request)}:
            raise BlockedBySafetyFilter("content_policy_violation")
        return shampoo_picked({"gallery_images": [8], "record_images": [1]}, copies=[["I8", "R1"]])

    fake_model.answer_unscripted("pick_photos", blocked_by_the_hidden_grid)

    say(f"Make an ad for {shampoo_page_url}")

    # Shown everything, then without the last grid, which the filter lets through; each of
    # its pictures refused alone too, it is picked from without them.
    first, second, *_ = ModelCall.objects.filter(purpose="pick_photos").order_by("created_at")
    assert [image["label"] for image in first.images] == [
        *SCREENSHOT_PARTS,
        OFFICIAL_R1,
        hidden_grid,
    ]
    assert [image["label"] for image in second.images] == [*SCREENSHOT_PARTS, OFFICIAL_R1]
    # Nor is the picker told of the pictures it isn't shown, only how many weren't.
    assert second.handoff["hidden_pictures"] == "(2 hidden pictures couldn't be shown)"
    assert second.handoff["official_photos"] == first.handoff["official_photos"]
    assert (first.outcome, second.outcome) == ("failed", "succeeded")
    assert ModelCall.objects.filter(purpose="pick_photos", outcome="succeeded").count() == 1
    assert "Kept 1 product photo." in read_page_result()
    # Red, as every refusal is, though the photos were picked.
    assert (
        "problem",
        "The AI model's safety filter refused to look at some of the pictures beside the "
        "page's screenshot (hidden pictures I40 and I41), so this product's photos were "
        "picked without them.",
    ) in recorded(api, session_id)
    # Only recorded for the developer: the shop owner's chat doesn't show it.
    assert notices(api, session_id) == []


def looks_alike(one: bytes, other: bytes) -> bool:
    """Whether two pictures are the same size and differ by little more than JPEG noise."""
    with PIL.Image.open(io.BytesIO(one)) as a, PIL.Image.open(io.BytesIO(other)) as b:
        if a.size != b.size:
            return False
        difference = PIL.ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
        return max(PIL.ImageStat.Stat(difference).mean) < 7


def nine_hidden(firecrawl: FakeFirecrawl, httpserver: HTTPServer) -> None:
    """The gallery as nine hidden pictures, I40 to I48: one grid."""
    with_hidden_gallery(firecrawl, httpserver)
    marks = marks_of(firecrawl)
    marks["imgs"] += [hidden_picture(firecrawl, n) for n in range(42, 49)]
    mark(firecrawl, marks)
    serve_hidden(httpserver, *range(42, 49))


def test_only_the_pictures_the_filter_refuses_are_left_out_of_a_refused_grid(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    # A gallery of nine hidden pictures, one grid, the filter objecting to one of them.
    nine_hidden(firecrawl, httpserver)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)

    def refusing_i45(request: ModelRequest[Any]) -> dict[str, Any]:
        if "I45 (hidden)" in shown_tiles(request):
            raise BlockedBySafetyFilter("content_policy_violation")
        return shampoo_picked({"gallery_images": [8, 44]})

    fake_model.answer_unscripted("pick_photos", refusing_i45)

    say(f"Make an ad for {shampoo_page_url}")

    asked = list(ModelCall.objects.filter(purpose="pick_photos").order_by("created_at"))
    last = asked[-1]
    # Picked once from every hidden picture but the refused one.
    assert [image["label"] for image in last.images] == [
        *SCREENSHOT_PARTS,
        OFFICIAL_R1,
        "Hidden pictures: I40 (hidden), I41 (hidden), I42 (hidden), I43 (hidden), I44 "
        "(hidden), I46 (hidden), I47 (hidden), I48 (hidden) (each labelled in its black bar)",
    ]
    assert "I45 (hidden)" not in last.handoff["hidden_pictures"]
    # The grid drawn again shows those pictures, each under its own label.
    kept = [n for n in range(40, 49) if n != 45]
    drawn = picker_grids.grid(
        [(f"I{n} (hidden)", photo(100 + n, 300, 400)) for n in kept],
        *picker_grids.HIDDEN_GRID,
    )
    assert looks_alike(file_store.read(last.images[-1]["key"]), drawn)
    assert "I44 (hidden)" in last.handoff["hidden_pictures"]
    assert "Kept 2 product photos." in read_page_result()
    assert (
        "problem",
        "The AI model's safety filter refused to look at some of the pictures beside the "
        "page's screenshot (hidden pictures I45), so this product's photos were picked "
        "without them.",
    ) in recorded(api, session_id)


def test_a_refusal_that_isnt_made_again_leaves_nothing_out(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    nine_hidden(firecrawl, httpserver)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    refusals = [BlockedBySafetyFilter("content_policy_violation")]

    def refusing_once(request: ModelRequest[Any]) -> dict[str, Any]:
        if refusals:
            raise refusals.pop()
        return shampoo_picked({"gallery_images": [8, 45]})

    fake_model.answer_unscripted("pick_photos", refusing_once)

    say(f"Make an ad for {shampoo_page_url}")

    # Asked once more as it was, before any picture is looked for, and answered.
    first, *_, last = ModelCall.objects.filter(purpose="pick_photos").order_by("created_at")
    assert last.outcome == "succeeded"
    assert last.images == first.images
    assert "Kept 2 product photos." in read_page_result()
    assert not [text for _, text in recorded(api, session_id) if "safety filter" in text]


def test_a_probe_that_fails_otherwise_keeps_the_pick_made_without_the_grid(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    nine_hidden(firecrawl, httpserver)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)

    def refusing_i45_and_unusable_on_a_probe(request: ModelRequest[Any]) -> dict[str, Any]:
        hidden = [tile for tile in shown_tiles(request) if tile.startswith("I")]
        if "I45 (hidden)" in hidden:
            raise BlockedBySafetyFilter("content_policy_violation")
        if 0 < len(hidden) < 9:
            raise UnusableReply("cut off", input_tokens=900, output_tokens=10)
        return shampoo_picked({"gallery_images": [8]})

    fake_model.answer_unscripted("pick_photos", refusing_i45_and_unusable_on_a_probe)

    say(f"Make an ad for {shampoo_page_url}")

    # The photos picked without the grid stand, and the grid is said to be left out.
    assert "Kept 1 product photo." in read_page_result()
    said = [text for _, text in recorded(api, session_id)]
    assert not [text for text in said if "Picking this product's photos" in text]
    assert (
        "The AI model's safety filter refused to look at some of the pictures beside the "
        "page's screenshot (hidden pictures I40, I41, I42, I43, I44, I45, I46, I47 and I48), "
        "so this product's photos were picked without them."
    ) in said


def test_pictures_refused_only_together_keep_the_answer_that_saw_the_most_of_them(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    # Wet Brush, Nov 10: the filter refused the gallery's back photo only beside others, so
    # the last ask was refused and the whole grid, back photo too, was left out.
    nine_hidden(firecrawl, httpserver)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)

    def refusing_i44_with_i45(request: ModelRequest[Any]) -> dict[str, Any]:
        shown = {*shown_tiles(request)}
        if {"I44 (hidden)", "I45 (hidden)"} <= shown:
            raise BlockedBySafetyFilter("content_policy_violation")
        return shampoo_picked({"gallery_images": [8, 44] if "I44 (hidden)" in shown else [8]})

    fake_model.answer_unscripted("pick_photos", refusing_i44_with_i45)

    say(f"Make an ad for {shampoo_page_url}")

    # No half alone holds both, so halving names the wrong one and the ask without it is
    # refused too: the answer that got through shown the most of the grid (I40 to I44, the
    # first half probed) stands, with the photo it picked from them.
    last = ModelCall.objects.filter(purpose="pick_photos").order_by("created_at").last()
    assert last is not None and last.outcome == "failed"
    assert "Kept 2 product photos." in read_page_result()
    assert (
        "problem",
        "The AI model's safety filter refused to look at some of the pictures beside the "
        "page's screenshot (hidden pictures I45, I46, I47 and I48), so this product's photos "
        "were picked without them.",
    ) in recorded(api, session_id)


def test_when_no_probe_gets_through_the_pick_made_without_the_grid_stands(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    nine_hidden(firecrawl, httpserver)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    answered: list[bool] = []

    def refusing_all_but_the_ask_without_the_grid(request: ModelRequest[Any]) -> dict[str, Any]:
        # Only the ask without the hidden grid gets through, once: every probe and the
        # last ask are refused.
        if answered or any(tile.startswith("I") for tile in shown_tiles(request)):
            raise BlockedBySafetyFilter("content_policy_violation")
        answered.append(True)
        return shampoo_picked({"gallery_images": [8]})

    fake_model.answer_unscripted("pick_photos", refusing_all_but_the_ask_without_the_grid)

    say(f"Make an ad for {shampoo_page_url}")

    [succeeded] = ModelCall.objects.filter(purpose="pick_photos", outcome="succeeded")
    assert succeeded.handoff["hidden_pictures"] == "(9 hidden pictures couldn't be shown)"
    assert "Kept 1 product photo." in read_page_result()
    assert (
        "problem",
        "The AI model's safety filter refused to look at some of the pictures beside the "
        "page's screenshot (hidden pictures I40, I41, I42, I43, I44, I45, I46, I47 and I48), "
        "so this product's photos were picked without them.",
    ) in recorded(api, session_id)


def test_a_refused_official_photo_is_left_out_and_the_others_keep_their_place(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    with_hidden_gallery(firecrawl, httpserver)
    record_with_photos(firecrawl, httpserver, 3)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)

    def refusing_r2(request: ModelRequest[Any]) -> dict[str, Any]:
        if "R2" in shown_tiles(request):
            raise BlockedBySafetyFilter("content_policy_violation")
        return shampoo_picked({"gallery_images": [8], "record_images": [3]})

    fake_model.answer_unscripted("pick_photos", refusing_r2)

    say(f"Make an ad for {shampoo_page_url}")

    last = ModelCall.objects.filter(purpose="pick_photos").order_by("created_at").last()
    assert last is not None and last.outcome == "succeeded"
    # The official photos still before the hidden pictures, as the picker is always shown them.
    assert [image["label"] for image in last.images] == [
        *SCREENSHOT_PARTS,
        "Official photos: R1, R3 (each labelled in its black bar)",
        "Hidden pictures: I40 (hidden), I41 (hidden) (each labelled in its black bar)",
    ]
    assert "R2" not in last.handoff["official_photos"]
    assert "R3" in last.handoff["official_photos"]
    assert (
        "problem",
        "The AI model's safety filter refused to look at some of the pictures beside the "
        "page's screenshot (official photos R2), so this product's photos were picked "
        "without them.",
    ) in recorded(api, session_id)


def test_pictures_refused_in_two_grids_are_both_found(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    with_hidden_gallery(firecrawl, httpserver)
    record_with_photos(firecrawl, httpserver, 2)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)

    def refusing_r2_and_i41(request: ModelRequest[Any]) -> dict[str, Any]:
        if {"R2", "I41 (hidden)"} & {*shown_tiles(request)}:
            raise BlockedBySafetyFilter("content_policy_violation")
        return shampoo_picked({"gallery_images": [8, 40]})

    fake_model.answer_unscripted("pick_photos", refusing_r2_and_i41)

    say(f"Make an ad for {shampoo_page_url}")

    last = ModelCall.objects.filter(purpose="pick_photos").order_by("created_at").last()
    assert last is not None and last.outcome == "succeeded"
    assert [image["label"] for image in last.images] == [
        *SCREENSHOT_PARTS,
        OFFICIAL_R1,
        "Hidden pictures: I40 (hidden) (each labelled in its black bar)",
    ]
    assert (
        "problem",
        "The AI model's safety filter refused to look at some of the pictures beside the "
        "page's screenshot (official photos R2; hidden pictures I41), so this product's "
        "photos were picked without them.",
    ) in recorded(api, session_id)


def test_when_every_grid_alone_is_blocked_the_photos_are_picked_off_the_screenshot_alone(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    with_hidden_gallery(firecrawl, httpserver)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)

    def blocked_by_any_grid(request: ModelRequest[Any]) -> dict[str, Any]:
        if len(request.images) > len(SCREENSHOT_PARTS):
            raise BlockedBySafetyFilter("content_policy_violation")
        return shampoo_picked({"gallery_images": [8]})

    fake_model.answer_unscripted("pick_photos", blocked_by_any_grid)

    say(f"Make an ad for {shampoo_page_url}")

    # Everything, without the hidden grid, without the official photos' grid, then neither;
    # every picture of theirs refused alone too, it is picked from neither.
    asked = ModelCall.objects.filter(purpose="pick_photos").order_by("created_at")
    assert [len(call.images) for call in asked[:4]] == [5, 4, 4, 3]
    [answered] = [call for call in asked if call.outcome == "succeeded"]
    assert answered.handoff["official_photos"] == "(1 official photo couldn't be shown)"
    assert "Kept 1 product photo." in read_page_result()


def test_a_picked_picture_whose_biggest_size_cant_be_had_is_kept_at_its_link_as_given(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    shop = firecrawl.shop
    with_hidden_gallery(firecrawl, httpserver)
    # A shop's own file name that reads like a size: "candle.png" doesn't exist.
    marks = marks_of(firecrawl)
    marks["imgs"].append(
        hidden_picture(firecrawl, 42, src=f"{shop}/cdn/shop/files/candle_small.png")
    )
    mark(firecrawl, marks)
    httpserver.expect_request("/cdn/shop/files/candle_small.png").respond_with_data(
        photo(242, 300, 400), content_type="image/png"
    )
    httpserver.expect_request("/cdn/shop/files/candle.png").respond_with_data("", status=404)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", shampoo_picked({"gallery_images": [8, 42]}))

    say(f"Make an ad for {shampoo_page_url}")

    assert "I42 (hidden)" in picker_call().images[-1]["label"]
    assert read_page_result().endswith("Kept 2 product photos.")
    kept = Job.objects.get().product.photos.last()
    assert kept is not None and file_store.read(kept.file) == photo(242, 300, 400)


def labelled_from_its_file(request: ModelRequest[Any]) -> dict[str, Any]:
    """The labelling call's answer, naming the photo it was handed by its link."""
    name = str(request.handoff.model_dump()["photo"]).rsplit("/", 1)[-1]
    return {
        "kind": "in-use",
        "side": "none",
        "alone": "no",
        "colour": "amber",
        "target": "",
        "label": f"The product in use, as file {name} shows.",
    }


def gallery_behind_a_refused_grid(
    fake_model: FakeModel, firecrawl: FakeFirecrawl, httpserver: HTTPServer, page_url: str
) -> None:
    """The gallery as hidden slides I40 to I42 whose grid the safety filter always refuses,
    I42 a copy of I40's photo; the picker picks I8 and the three slides off the screenshot
    alone, guessing I40 and I41 are copies and I42 a photo of its own."""
    with_hidden_gallery(firecrawl, httpserver)
    marks = marks_of(firecrawl)
    marks["imgs"].append(hidden_picture(firecrawl, 42))
    mark(firecrawl, marks)
    httpserver.expect_request("/cdn/hidden/42.png").respond_with_data(
        photo(140, 300, 400), content_type="image/png"
    )
    reading(fake_model, page_url)
    fake_model.respond("check_page", READABLE)

    def refusing_the_slides(request: ModelRequest[Any]) -> dict[str, Any]:
        if any(tile.startswith("I4") for tile in shown_tiles(request)):
            raise BlockedBySafetyFilter("content_policy_violation")
        return shampoo_picked({"gallery_images": [8, 40, 41, 42]}, copies=[["I40", "I41"]])

    fake_model.answer_unscripted("pick_photos", refusing_the_slides)
    fake_model.answer_unscripted("label_photo", labelled_from_its_file)


def test_photos_behind_a_refused_grid_are_labelled_from_their_files_and_kept_by_copy_group(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    gallery_behind_a_refused_grid(fake_model, firecrawl, httpserver, shampoo_page_url)

    say(f"Make an ad for {shampoo_page_url}")

    # The picker went without the slides' grid, and isn't told it had none.
    answered = ModelCall.objects.get(purpose="pick_photos", outcome="succeeded")
    assert answered.handoff["hidden_pictures"] == "(3 hidden pictures couldn't be shown)"
    # I41 is kept though the picker took it for a copy of I40, as its file isn't; I42 is kept
    # though its file is I40's photo, as the picker put the two in different copy groups
    # (#1689).
    job = Job.objects.get()
    assert [
        photo.source_url.split("?")[0].rsplit("/", 1)[-1]
        for photo in job.product.photos.order_by("position")
    ] == [FRONT, "40.png", "41.png", "42.png"]
    # Each kept photo's library label is the labelling call's, from its own file (#1689).
    assert [item.label for item in library_of(job)] == [
        f"The product in use, as file {FRONT}?v=1783623478 shows.",
        "The product in use, as file 40.png shows.",
        "The product in use, as file 41.png shows.",
        "The product in use, as file 42.png shows.",
    ]
    labelled = ModelCall.objects.filter(purpose="label_photo")
    assert sorted(call.handoff["photo"].split("?")[0].rsplit("/", 1)[-1] for call in labelled) == [
        "40.png",
        "41.png",
        "42.png",
        FRONT,
    ]
    assert relabelled(1, 2, 3, 4) in recorded(api, session_id)


def test_a_photo_that_cant_be_labelled_from_its_file_keeps_the_pickers_label(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    gallery_behind_a_refused_grid(fake_model, firecrawl, httpserver, shampoo_page_url)

    def refusing_41(request: ModelRequest[Any]) -> dict[str, Any]:
        if str(request.handoff.model_dump()["photo"]).endswith("/41.png"):
            raise BlockedBySafetyFilter("content_policy_violation")
        return labelled_from_its_file(request)

    fake_model.answer_unscripted("label_photo", refusing_41)

    say(f"Make an ad for {shampoo_page_url}")

    assert [item.label for item in library_of(Job.objects.get())] == [
        f"The product in use, as file {FRONT}?v=1783623478 shows.",
        "The product in use, as file 40.png shows.",
        "The product, in picture I41.",
        "The product in use, as file 42.png shows.",
    ]
    said = recorded(api, session_id)
    assert (
        "problem",
        f"The photo picker saw the page's photo at {httpserver.url_for('/cdn/hidden/41.png')} "
        "only small, but labelling it again from its own file failed (the AI model's safety "
        "filter refused the photo), so the picker's guess at what it shows is kept in the ad's "
        "picture library.",
    ) in said
    # Only the photos labelled from their files are said to be.
    assert relabelled(1, 2, 4) in said
    assert notices(api, session_id) == []


def test_a_thumbnail_drawn_small_is_labelled_from_its_file_and_kept_though_grouped_as_a_copy(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    # A thumbnail in the gallery's strip, drawn 55 px a side, of a photo of its own; the
    # picker, which could hardly see it, takes it for a copy of the big photo I8.
    marks = marks_of(firecrawl)
    marks["imgs"].append(
        {
            "n": 50,
            "src": f"{firecrawl.shop}/cdn/thumbs/50.png",
            "srcset": "",
            "alt": "",
            "href": "",
            "x": 260,
            "y": 1120,
            "nw": 600,
            "nh": 600,
            "w": 55,
            "h": 55,
            "vis": 1,
            "shown": True,
            "box": 0,
        }
    )
    mark(firecrawl, marks)
    httpserver.expect_request("/cdn/thumbs/50.png").respond_with_data(
        photo(150, 300, 400), content_type="image/png"
    )
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.answer_unscripted(
        "pick_photos",
        lambda _: shampoo_picked({"gallery_images": [8, 50]}, copies=[["I8", "I50"]]),
    )
    fake_model.answer_unscripted("label_photo", labelled_from_its_file)

    say(f"Make an ad for {shampoo_page_url}")

    assert [item.label for item in library_of(Job.objects.get())] == [
        f"The product in use, as file {FRONT}?v=1783623478 shows.",
        "The product in use, as file 50.png shows.",
    ]
