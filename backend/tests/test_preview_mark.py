"""The preview mark's switch (spec #2083 rule 6, ticket #2088): while it is on, whoever may not
download a finished ad watches its preview copy, and is never sent the clean file."""

from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.contrib.auth.models import User
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import founding_offer
from accounts.models import Card, OfferSettings
from adforge import file_store
from chat.models import Attachment, Message, Session, SharedVideo
from jobs import preview_copy
from jobs.models import Job, ProducedItem, Product
from outreach.models import Mailbox, OutreachThread, ShopChat

from .conftest import shop_owner, signed_in_client

pytestmark = pytest.mark.django_db

SHOP = "hello@shop.test"
CLEAN = b"the clean ad"
MARKED = b"the marked ad"


@pytest.fixture(autouse=True)
def offer_on(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(days=90)).isoformat()
    settings.STRIPE_SECRET_KEY = "sk_test_fake"
    monkeypatch.setattr(preview_copy, "_mark", lambda clean, copy: copy.write_bytes(MARKED))


@pytest.fixture
def staff() -> User:
    return User.objects.create_user("julian@app.test", "julian@app.test", is_staff=True)


def switch(on: bool = True) -> None:
    founding_offer.save({"preview_mark": on}, shop_owner())


def card(**given: Any) -> Card:
    return Card.objects.create(
        stripe_customer_id="cus_kept",
        terms_version=founding_offer.current_terms(),
        price=20,
        ads_a_month=30,
        **given,
    )


def shown_ad(owner: User) -> Attachment:
    """The second version of an ad of `owner`'s, both shown in its chat with a scene's clip."""
    session = Session.objects.create(owner=owner)
    product = Product.objects.create(session=session, product_url="https://shop.test/p")
    job = Job.objects.create(session=session, product=product, number=1)
    message = Message.objects.create(session=session, seq=1, role=Message.Role.AGENT)
    clip = file_store.save("clip.mp4", b"a clip")
    Attachment.objects.create(
        message=message, position=1, kind=Attachment.Kind.VIDEO, file=clip, ad=1, scene=1
    )
    for version in (1, 2):
        made = ProducedItem.objects.create(
            job=job,
            kind=ProducedItem.Kind.FINISHED_AD,
            version=version,
            file=file_store.save("ad.mp4", CLEAN),
        )
        ad = Attachment.objects.create(
            message=message,
            position=version + 1,
            kind=Attachment.Kind.VIDEO,
            file=made.file,
            ad=1,
        )
    return ad


def addresses(ad: Attachment, viewer: User) -> list[str]:
    """The addresses the chat gives `viewer`: the clip's, then each version's of the ad."""
    api = signed_in_client(viewer)
    chat = f"/api/sessions/{ad.message.session_id}/"
    whole = api.get(chat).json()["messages"]
    newer = api.get(f"{chat}messages/?after=0").json()
    assert [one["attachments"] for one in newer] == [one["attachments"] for one in whole]
    return [file["url"] for file in whole[0]["attachments"]]


def check(viewer: User, address: str) -> int:
    """What Caddy is told when `viewer` asks for `address`."""
    status: int = (
        signed_in_client(viewer)
        .get("/api/auth/check/", headers={"X-Forwarded-Uri": address})
        .status_code
    )
    return status


# The switch.


def test_the_switch_is_off_at_first_and_saved_on_the_offer_page(staff: User) -> None:
    api = signed_in_client(staff)
    assert api.get("/api/auth/offer/").json()["settings"]["preview_mark"] is False

    saved = api.put("/api/auth/offer/", {"preview_mark": True}, format="json")

    assert saved.json()["settings"]["preview_mark"] is True
    assert OfferSettings.objects.get().preview_mark
    refused = api.put("/api/auth/offer/", {"preview_mark": "yes"}, format="json")
    assert (refused.status_code, refused.json()["field"]) == (400, "preview_mark")


# In the app.


def test_a_shop_with_no_card_is_given_the_preview_copy_of_every_version_and_the_flip_is_at_once(
    staff: User,
) -> None:
    ad = shown_ad(shop_owner())
    clean = [file_store.url(one.file) for one in ad.message.attachments.all()]
    assert addresses(ad, shop_owner()) == clean

    switch()
    clip, *versions = addresses(ad, shop_owner())

    assert clip == clean[0]
    assert len(set(versions)) == 2
    for address in versions:
        assert address.startswith("/media/previews/")
        assert check(shop_owner(), address) == 204
        assert file_store.read(address.removeprefix(django_settings.MEDIA_URL)) == MARKED
    assert addresses(ad, staff) == clean

    switch(on=False)
    assert addresses(ad, shop_owner()) == clean


def test_a_shop_with_a_card_is_given_the_clean_ad() -> None:
    ad = shown_ad(shop_owner())
    switch()
    card(user=shop_owner())

    clean = [file_store.url(one.file) for one in ad.message.attachments.all()]
    assert addresses(ad, shop_owner()) == clean
    assert check(shop_owner(), clean[-1]) == 204


def test_everyone_is_given_the_clean_ad_while_the_offer_is_off(settings: Settings) -> None:
    ad = shown_ad(shop_owner())
    switch()
    settings.STRIPE_SECRET_KEY = ""

    assert addresses(ad, shop_owner())[-1] == file_store.url(ad.file)
    assert check(shop_owner(), file_store.url(ad.file)) == 204


def test_the_clean_file_is_refused_to_a_shop_with_no_card_only_while_the_switch_is_on(
    staff: User,
) -> None:
    ad = shown_ad(shop_owner())
    picture = file_store.save("picture 1.png", b"a picture")
    clean = file_store.url(ad.file)
    assert check(shop_owner(), clean) == 204

    switch()

    for asked in (
        clean,
        f"{clean}?again=1",
        f"/media//x/../{ad.file}",
        f"//media/./{ad.file}",
        f"/media/x%2F..%2F{ad.file}",
        clean.replace("ad", "%61d"),
    ):
        assert check(shop_owner(), asked) == 403, asked
    assert check(staff, clean) == 204
    others = [file_store.url(picture), file_store.url(ad.message.attachments.all()[0].file)]
    assert [check(shop_owner(), other) for other in others] == [204, 204]
    assert signed_in_client(shop_owner()).get("/api/auth/check/").status_code == 204


def test_a_copy_that_cant_be_made_is_never_replaced_by_the_clean_ad(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: object) -> None:
        raise OSError("ffmpeg is gone")

    monkeypatch.setattr(preview_copy, "_mark", broken)
    ad = shown_ad(shop_owner())
    link = SharedVideo.objects.create(attachment=ad)
    switch()

    address = addresses(ad, shop_owner())[-1]

    assert address.startswith("/media/previews/")
    assert check(shop_owner(), address) == 503
    assert APIClient().get(f"/shared/{link.token}/video.mp4").status_code == 503


# On a shared link.


def sent_link(staff: User) -> SharedVideo:
    """A link to an ad staff made and sent to SHOP."""
    link = SharedVideo.objects.create(attachment=shown_ad(staff), made_by=staff)
    mailbox = Mailbox.objects.create(kind=Mailbox.Kind.INSTANTLY)
    thread = OutreachThread.objects.create(
        mailbox=mailbox, external_id="thread", shop_email=SHOP, shop_name="Shop"
    )
    ShopChat.objects.create(session=link.attachment.message.session, thread=thread)
    return link


def plays(link: SharedVideo, viewer: User | None = None) -> bytes:
    """What the link's page plays for this viewer, or for anyone signed out."""
    api = APIClient() if viewer is None else signed_in_client(viewer)
    address = api.get(f"/api/shared/{link.token}/").json()["video"]
    sent = b"".join(api.get(address).streaming_content)  # type: ignore[attr-defined]
    # Another address of the same video never gives another copy.
    bare = b"".join(api.get(address.split("?")[0]).streaming_content)  # type: ignore[attr-defined]
    assert sent == bare
    # So that no browser plays a copy it kept of the other one.
    assert ("?" in address) == (sent == MARKED)
    return sent


def test_an_ad_sent_to_a_shop_plays_marked_until_the_shop_has_a_card(staff: User) -> None:
    link = sent_link(staff)
    assert plays(link) == CLEAN

    switch()
    assert plays(link) == MARKED
    # Staff see what the shop would.
    assert plays(link, staff) == MARKED

    card(email=SHOP)
    assert plays(link) == plays(link, staff) == CLEAN


def test_a_link_plays_clean_when_the_shop_that_made_it_has_a_card() -> None:
    link = SharedVideo.objects.create(attachment=shown_ad(shop_owner()), made_by=shop_owner())
    switch()
    assert plays(link) == plays(link, shop_owner()) == MARKED

    card(user=shop_owner())
    assert plays(link) == CLEAN


def test_a_staff_link_that_fits_no_single_shop_plays_marked(staff: User) -> None:
    link = SharedVideo.objects.create(attachment=shown_ad(staff), made_by=staff)
    switch()
    assert plays(link) == MARKED


def test_a_shared_scene_clip_carries_no_mark() -> None:
    ad = shown_ad(shop_owner())
    link = SharedVideo.objects.create(attachment=ad.message.attachments.all()[0])
    switch()
    assert plays(link) == b"a clip"
