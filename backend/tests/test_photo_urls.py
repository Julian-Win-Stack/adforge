import pytest

from jobs import photo_urls


@pytest.mark.parametrize(
    ("link", "original"),
    [
        (
            "https://i.etsystatic.com/123/r/il/abcd/il_794xN.987_xyz.jpg",
            "https://i.etsystatic.com/123/r/il/abcd/il_fullxfull.987_xyz.jpg",
        ),
        (
            "https://i.etsystatic.com/123/c/3/4/768/972/il/abcd/il_340x270.987_xyz.jpg",
            "https://i.etsystatic.com/123/r/il/abcd/il_fullxfull.987_xyz.jpg",
        ),
        (
            "https://example.com/il/abcd/il_340x270.987_xyz.jpg",
            "https://example.com/il/abcd/il_340x270.987_xyz.jpg",
        ),
        (
            "https://cdn.shopify.com/s/files/photo_200x200.jpg?v=1&width=400",
            "https://cdn.shopify.com/s/files/photo.jpg?v=1",
        ),
        (
            "https://m.media-amazon.com/images/I/photo._AC_SL200_.jpg",
            "https://m.media-amazon.com/images/I/photo.jpg",
        ),
        (
            "https://shop.example.com/images/stencil/500x500/products/photo.jpg",
            "https://shop.example.com/images/stencil/original/products/photo.jpg",
        ),
        (
            "https://shop.example.com/wp-content/uploads/photo-200x300.jpg",
            "https://shop.example.com/wp-content/uploads/photo.jpg",
        ),
    ],
)
def test_full_size_targets_only_the_shops_image_copies(link: str, original: str) -> None:
    assert photo_urls.full_size(link) == original


@pytest.mark.parametrize(
    "host",
    [
        "vitals.app",
        "cdn.judge.me",
        "judgeme.imgix.net",
        "cdn.loox.io",
        "cdn.stamped.io",
        "cdn.okendo.io",
        "cdn.yotpo.com",
        "cdn.reviews.io",
        "cdn.trustpilot.com",
        "cdn.junip.co",
        "cdn.opinew.com",
        "cdn.air-reviews.com",
        "cdn.ali-reviews.com",
        "cdn.rivyo.com",
    ],
)
def test_review_app_image_is_recognized_by_host(host: str) -> None:
    assert photo_urls.from_reviews(f"https://{host}/photo.jpg")


@pytest.mark.parametrize(
    ("url", "review"),
    [
        ("https://i.etsystatic.com/iap/abcd/123/il_340x270.987_xyz.jpg", True),
        ("https://cdn.airreviews.io/cdn/image/submitReview/one.webp", True),
        ("https://i.etsystatic.com/123/r/il/abcd/il_340x270.987_xyz.jpg", False),
        ("https://shop.example.com/products/iap/gallery.jpg", False),
        ("https://shop.example.com/products/loox.io-gallery.jpg", False),
        ("https://loox.io.example.com/photo.jpg", False),
    ],
)
def test_etsy_review_path_is_distinct_from_a_shop_photo(url: str, review: bool) -> None:
    assert photo_urls.from_reviews(url) is review


@pytest.mark.parametrize(
    ("link", "original"),
    [
        (
            "https://static.wixstatic.com/media/a1_b2~mv2.jpg/v1/fill/w_488,h_488/a1_b2~mv2.jpg?x=1",
            "https://static.wixstatic.com/media/a1_b2~mv2.jpg",
        ),
        (
            "https://static.wixstatic.com/media/a1_b2~mv2.jpg",
            "https://static.wixstatic.com/media/a1_b2~mv2.jpg",
        ),
        (
            "https://shop.example.com/media/a1_b2.jpg/v1/fill/w_488/a1_b2.jpg",
            "https://shop.example.com/media/a1_b2.jpg/v1/fill/w_488/a1_b2.jpg",
        ),
    ],
)
def test_a_wix_sized_link_gives_the_uploaded_photo(link: str, original: str) -> None:
    assert photo_urls.full_size(link) == original


@pytest.mark.parametrize(
    ("url", "full_size"),
    [
        (
            "https://cdn.loox.io/photo.jpg?width=160&height=100&quality=70&crop=center"
            "&image=full%20size&image=&keep#part",
            "https://cdn.loox.io/photo.jpg?image=full%20size&image=&keep#part",
        ),
        (
            "https://not-loox.io/photo.jpg?width=160&quality=70",
            "https://not-loox.io/photo.jpg?width=160&quality=70",
        ),
        (
            "https://cdn.loox.io/cdn/shop/photo_200x200.jpg?width=160&v=%20",
            "https://cdn.loox.io/cdn/shop/photo_200x200.jpg?v=%20",
        ),
        (
            "https://cdn.shopify.com/s/files/photo_200x200.jpg?v=1&width=400",
            "https://cdn.shopify.com/s/files/photo.jpg?v=1",
        ),
    ],
)
def test_customer_photo_full_size_uses_each_image_servers_rule(url: str, full_size: str) -> None:
    assert photo_urls.customer_full_size(url) == full_size
