"""The outreach records (ticket #2013): what a mailbox never shows, what staff see in the
admin, and the words the automatic reply starts with."""

import json
import logging
from typing import Any

import pytest
from django.core import serializers as django_serializers
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.forms.models import model_to_dict
from django.test import Client
from django.utils import timezone
from pytest_django import Settings as SettingsWrapper
from rest_framework import serializers

from outreach import writing
from outreach.models import (
    Draft,
    Mailbox,
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    ShopLink,
    WritingRules,
)
from outreach.writing import writing_rules

APP_PASSWORD = "abcd efgh ijkl mnop"


class EveryMailboxField(serializers.ModelSerializer[Mailbox]):
    class Meta:
        model = Mailbox
        fields = "__all__"


def gmail_account() -> Mailbox:
    mailbox = Mailbox(kind=Mailbox.Kind.GMAIL, address="sender@example.com")
    mailbox.set_app_password(APP_PASSWORD)
    mailbox.save()
    return Mailbox.objects.get(pk=mailbox.pk)


@pytest.mark.django_db
def test_the_app_password_is_stored_encrypted_and_reads_back() -> None:
    mailbox = gmail_account()

    with connection.cursor() as cursor:
        cursor.execute("SELECT m::text FROM outreach_mailbox m WHERE id = %s", [mailbox.pk])
        stored = cursor.fetchone()[0]
    assert "sender@example.com" in stored
    assert APP_PASSWORD not in stored
    assert mailbox.app_password() == APP_PASSWORD


@pytest.mark.django_db
def test_nothing_that_shows_a_mailbox_holds_its_app_password() -> None:
    mailbox = gmail_account()

    shown = [
        repr(mailbox),
        str(mailbox),
        json.dumps(EveryMailboxField(mailbox).data, default=str),
        django_serializers.serialize("json", [mailbox]),
        str(model_to_dict(mailbox)),
        str(vars(mailbox)),
        str(Mailbox.objects.values().get(pk=mailbox.pk)),
    ]
    for text in shown:
        assert APP_PASSWORD not in text


def test_an_app_password_that_cannot_be_read_counts_as_none(
    settings: SettingsWrapper, caplog: pytest.LogCaptureFixture
) -> None:
    """With the server's secret changed, the saved password can't be read: the mailbox reads as
    having none, so its owner is asked to connect again, and the log names no password."""
    mailbox = Mailbox(kind=Mailbox.Kind.GMAIL, address="sender@example.com")
    mailbox.set_app_password(APP_PASSWORD)
    settings.SECRET_KEY = "another secret"

    with caplog.at_level(logging.DEBUG):
        assert mailbox.app_password() == ""
    assert "can't be read" in caplog.text
    assert APP_PASSWORD not in caplog.text


@pytest.mark.django_db
def test_staff_see_every_record_in_the_admin_and_never_the_app_password(
    admin_client: Client,
) -> None:
    mailbox = gmail_account()
    now = timezone.now()
    thread = OutreachThread.objects.create(
        mailbox=mailbox, external_id="thread-1", shop_email="hi@shop.test", shop_name="Test Shop"
    )
    records = [
        mailbox,
        thread,
        OutreachMessage.objects.create(
            thread=thread,
            external_id="message-1",
            sender=OutreachMessage.Sender.SHOP,
            pile=OutreachThread.Pile.NOT_SORTED,
            text="Yes please",
            at=now,
        ),
        ShopLink.objects.create(thread=thread, shop_name="Test Shop", email="hi@shop.test"),
        Draft.objects.create(thread=thread, kind=Draft.Kind.VIDEO_READY, text="Here it is"),
        writing_rules(WritingRules.Kind.AUTOMATIC_REPLY),
        OutreachSettings.current(),
    ]

    for record in records:
        address = f"/admin/outreach/{record._meta.model_name}/"
        for page in (address, f"{address}{record.pk}/change/"):
            answer = admin_client.get(page)
            assert answer.status_code == 200, page
            shown = answer.content.decode()
            assert APP_PASSWORD not in shown
            assert mailbox.app_password_encrypted not in shown


@pytest.mark.django_db
def test_a_new_box_starts_with_its_boxes_and_the_approved_automatic_reply() -> None:
    """What the migration saved, with no box read through writing_rules() first."""
    assert dict(WritingRules.objects.values_list("kind", "text")) == {
        WritingRules.Kind.AUTOMATIC_REPLY: (
            "Hi,\n\n"
            "Thank you. I'll send your video here in this thread.\n\n"
            "If you don't want to wait, you can make one yourself right now, free: [their link]"
            "\n\n"
            "Your [product] is already filled in. One tap and it makes the ad for you.\n\n"
            "Julian"
        ),
        WritingRules.Kind.VIDEO_READY: writing.VIDEO_READY,
        WritingRules.Kind.FOLLOW_UP: writing.FOLLOW_UP,
        WritingRules.Kind.UNCLEAR_REPLY: writing.UNCLEAR_REPLY,
        WritingRules.Kind.ASKED_FOR: writing.ASKED_FOR,
    }


@pytest.mark.django_db
def test_the_automatic_reply_cannot_lose_the_shops_link_and_starts_switched_off() -> None:
    rules = writing_rules(WritingRules.Kind.AUTOMATIC_REPLY)
    rules.full_clean()
    rules.text = "Hi, thank you."
    with pytest.raises(ValidationError, match="link is missing"):
        rules.full_clean()

    assert OutreachSettings.current().automatic_reply_on_since is None


@pytest.mark.django_db
def test_the_database_refuses_what_would_write_to_a_shop_twice() -> None:
    mailbox = gmail_account()
    thread = OutreachThread.objects.create(
        mailbox=mailbox, external_id="thread-1", shop_email="hi@shop.test"
    )
    shop, julian = OutreachMessage.Sender.SHOP, OutreachMessage.Sender.JULIAN
    email: dict[str, Any] = {"thread": thread, "at": timezone.now()}
    yes = OutreachThread.Pile.YES
    OutreachMessage.objects.create(**email, external_id="m1", sender=shop, pile=yes)
    OutreachMessage.objects.create(**email, external_id="m2", sender=julian)
    ShopLink.objects.create(thread=thread, shop_name="Test Shop", email="hi@shop.test")
    # A sent draft leaves room for the next one of its kind.
    draft: dict[str, Any] = {"thread": thread, "kind": Draft.Kind.UNCLEAR_REPLY}
    Draft.objects.create(**draft, state=Draft.State.SENT)
    Draft.objects.create(**draft)
    Mailbox.objects.create(kind=Mailbox.Kind.INSTANTLY)

    refused = {
        "the same account in capitals": Mailbox(
            kind=Mailbox.Kind.GMAIL, address="Sender@Example.com"
        ),
        "a second Instantly": Mailbox(kind=Mailbox.Kind.INSTANTLY),
        "Gmail with no address": Mailbox(kind=Mailbox.Kind.GMAIL),
        "the same thread twice": OutreachThread(
            mailbox=mailbox, external_id="thread-1", shop_email="hi@shop.test"
        ),
        "the same email twice": OutreachMessage(**email, external_id="m1", sender=shop, pile=yes),
        "a shop's email with no pile": OutreachMessage(**email, external_id="m3", sender=shop),
        "Julian's email in a pile": OutreachMessage(
            **email, external_id="m4", sender=julian, pile=yes
        ),
        "a second link for the thread": ShopLink(
            thread=thread, shop_name="Test Shop", email="hi@shop.test"
        ),
        "a second waiting draft of the kind": Draft(**draft),
    }
    saved = []
    for what, record in refused.items():
        try:
            with transaction.atomic():
                record.save()
        except IntegrityError:
            continue
        saved.append(what)
    assert saved == []
