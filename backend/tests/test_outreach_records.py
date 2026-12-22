"""The outreach records (ticket #2013): what a mailbox never shows, what staff see in the
admin, and the words the automatic reply starts with."""

import json
import logging

import pytest
from django.core import serializers as django_serializers
from django.db import connection
from django.forms.models import model_to_dict
from django.test import Client
from django.utils import timezone
from pytest_django import Settings as SettingsWrapper
from rest_framework import serializers

from outreach.models import (
    Draft,
    Mailbox,
    OutreachMessage,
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


@pytest.mark.django_db
def test_an_app_password_that_cannot_be_read_counts_as_none(
    settings: SettingsWrapper, caplog: pytest.LogCaptureFixture
) -> None:
    """With the server's secret changed, the saved password can't be read: the mailbox reads as
    having none, so its owner is asked to connect again, and the log names no password."""
    mailbox = gmail_account()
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
def test_a_new_box_starts_with_the_four_boxes_and_the_approved_automatic_reply() -> None:
    assert {kind: writing_rules(kind).text for kind in WritingRules.Kind} == {
        WritingRules.Kind.AUTOMATIC_REPLY: (
            "Hi,\n\n"
            "Thank you. I'll send your video here in this thread.\n\n"
            "If you don't want to wait, you can make one yourself right now, free: [their link]"
            "\n\n"
            "Your [product] is already filled in. One tap and it makes the ad for you.\n\n"
            "Julian"
        ),
        WritingRules.Kind.VIDEO_READY: "",
        WritingRules.Kind.FOLLOW_UP: "",
        WritingRules.Kind.UNCLEAR_REPLY: "",
    }
