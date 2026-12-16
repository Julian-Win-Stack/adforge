"""Staff copy share links to a chat's newest ads from its row (#1755)."""

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pytest_django import Settings

from chat import messages
from chat.ad_links import newest_ad_files
from chat.models import Attachment, Message, Session, SharedVideo
from jobs.models import Job, ProducedItem, Product

from .conftest import shop_owner, signed_in_client

pytestmark = pytest.mark.django_db


def ad(session: Session, number: int) -> Job:
    return Job.objects.create(
        session=session,
        number=number,
        product=Product.objects.create(product_url="https://shop.example/products/cuff"),
    )


def video(job: Job, version: int, key: str, kind: str = ProducedItem.Kind.FINISHED_AD) -> None:
    ProducedItem.objects.create(job=job, kind=kind, version=version, file=key)


def shown(session: Session, key: str) -> Attachment:
    """The Producer shows the finished video in the chat."""
    message = messages.add(
        session,
        role=Message.Role.AGENT,
        text="Here is your ad.",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, key)],
    )
    return message.attachments.get()


def staff() -> User:
    return User.objects.create_user(username="julian@adforge.test", is_staff=True)


def test_each_ads_newest_finished_video_in_ad_number_order() -> None:
    chat = Session.objects.create(name="Cuff")
    second, first = ad(chat, 2), ad(chat, 1)
    ad(chat, 3)  # no finished video yet: left out
    dropped = ad(chat, 4)
    dropped.dropped_at = timezone.now()
    dropped.save()
    video(dropped, 1, "ad_dropped.mp4")
    video(first, 1, "ad_old.mp4")
    video(first, 2, "ad_new.mp4")
    video(first, 3, "")  # a version still being made has no file
    video(first, 4, "clip_late.mp4", kind=ProducedItem.Kind.CLIP)
    video(second, 1, "ad_two.mp4")
    empty = Session.objects.create(name="Empty")
    ad(empty, 1)

    assert newest_ad_files([chat, empty]) == {chat.pk: ["ad_new.mp4", "ad_two.mp4"]}


def test_staff_get_one_share_link_per_ad_and_the_same_links_again(settings: Settings) -> None:
    settings.PUBLIC_APP_URL = "https://app.adforge.media"
    chat = Session.objects.create(name="Cuff", owner=shop_owner())
    first, second, unshown = ad(chat, 1), ad(chat, 2), ad(chat, 3)
    video(first, 1, "ad_old.mp4")
    shown(chat, "ad_old.mp4")
    video(first, 2, "ad_new.mp4")
    newest = shown(chat, "ad_new.mp4")
    video(second, 1, "ad_two.mp4")
    two = shown(chat, "ad_two.mp4")
    video(unshown, 1, "ad_never_shown.mp4")
    client = signed_in_client(staff())

    links = client.post(f"/api/sessions/{chat.pk}/ad-links/").json()["links"]

    made = {s.attachment_id: s.token for s in SharedVideo.objects.all()}
    assert set(made) == {newest.pk, two.pk}
    assert links == [
        f"https://app.adforge.media/watch/{made[newest.pk]}",
        f"https://app.adforge.media/watch/{made[two.pk]}",
    ]
    assert client.post(f"/api/sessions/{chat.pk}/ad-links/").json()["links"] == links
    assert SharedVideo.objects.count() == 2


def test_an_owner_cannot_copy_links() -> None:
    owner = shop_owner()
    chat = Session.objects.create(name="Cuff", owner=owner)
    video(ad(chat, 1), 1, "ad_one.mp4")
    shown(chat, "ad_one.mp4")

    answer = signed_in_client(owner).post(f"/api/sessions/{chat.pk}/ad-links/")

    assert answer.status_code == 403
    assert not SharedVideo.objects.exists()


def test_the_list_counts_copyable_ads_in_one_query() -> None:
    owner = shop_owner()
    julian = signed_in_client(staff())
    video(ad(Session.objects.create(name="C1", owner=owner), 1), 1, "ad_1.mp4")
    with CaptureQueriesContext(connection) as one:
        julian.get("/api/sessions/")
    for number in range(2, 5):
        video(ad(Session.objects.create(name=f"C{number}", owner=owner), 1), 1, f"ad_{number}.mp4")
    with CaptureQueriesContext(connection) as four:
        julian.get("/api/sessions/")

    assert len(four) == len(one)
