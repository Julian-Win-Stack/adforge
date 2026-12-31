"""The command that puts "nothing is charged for at least 14 days" on a machine's saved offer box,
Terms and How I write to shops."""

import importlib
from io import StringIO
from typing import Any

import pytest
from django.apps import apps
from django.contrib.auth.models import User
from django.core.management import call_command

from accounts import founding_offer
from accounts.models import OfferSettings, TermsVersion
from outreach import drafts, writing
from outreach.management.commands.say_fourteen_days import TERMS
from outreach.models import WritingRules

pytestmark = pytest.mark.django_db

# The words in use on Dec 31 2026, with the price typed in one place and a placeholder in others.
BOX = {
    "before_founder_note": "Hi, I'm Julian.",
    "before_lines": "Free until we launch in a few weeks\nNothing is charged today\n"
    "Then $20 for one month of unlimited videos, no auto renewal | Is {price} a problem? Email"
    " hello@adforge.media for a discount.\nMoney back for 14 days",
    "before_button_note": "Changed your mind before launch? Email us and you are not charged. ",
    "before_small_print": ".",
}
OLD_TERMS = "\n\n".join(["# Terms", "5.1 Mine.", *(old for old, _ in TERMS.values()), "5.8 Mine."])
EMAILS = {
    "video_ready": "- they can do the same for any of their products and can make their first ad"
    " for free, with their link.\nYou can make your first ad for free: [their link]\n\nJulian",
    "unclear_reply": "Mine\n- If they ask about downloading a video: downloading needs a card on"
    " file. Adding it costs $0 today. The card is charged $20 once, on the day AdForge launches,"
    " for one month of unlimited videos, and it doesn't renew.\nBye",
}


def machine(terms: str = OLD_TERMS, **more: str) -> None:
    pk = founding_offer.current().pk
    OfferSettings.objects.filter(pk=pk).update(**(BOX | more))
    TermsVersion.objects.create(number=founding_offer.current_terms().number + 1, text=terms)
    for kind, text in EMAILS.items():
        WritingRules.objects.update_or_create(kind=kind, defaults={"text": text})


def run(*flags: str) -> str:
    out = StringIO()
    call_command("say_fourteen_days", *flags, stdout=out)
    return out.getvalue()


def everything() -> list[list[Any]]:
    return [list(model.objects.values()) for model in (OfferSettings, TermsVersion, WritingRules)]


def test_a_dry_run_shows_the_new_words_and_saves_nothing() -> None:
    machine()
    before = everything()

    said = run()

    assert everything() == before
    assert "Nothing was saved" in said and "Left alone" not in said
    assert "Nothing is charged for at least 14 days | I email you before any charge." in said


def test_apply_changes_only_the_named_words_and_a_second_run_changes_nothing() -> None:
    machine()

    run("--apply")

    offer, fresh = founding_offer.current(), OfferSettings()
    assert offer.before_founder_note == "Hi, I'm Julian."
    headline, _, rows = offer.before_lines.partition("\n")
    assert headline == "Free until we launch in a few weeks"
    assert rows == fresh.before_lines.partition("\n")[2]
    assert offer.before_button_note == fresh.before_button_note
    assert offer.before_small_print == fresh.before_small_print
    assert founding_offer.current_terms().text.split("\n\n") == [
        "# Terms",
        "5.1 Mine.",
        *(new for _, new in TERMS.values()),
        "5.8 Mine.",
    ]
    boxes = dict(WritingRules.objects.values_list("kind", "text"))
    assert boxes["video_ready"].endswith(
        "Making your first ad is free: [their link]\n\nTo download it, you add a card. Nothing is"
        " charged for at least 14 days.\n\nJulian"
    )
    [downloading] = [row for row in writing.ASKED_FOR.split("\n") if "downloading" in row]
    assert boxes["unclear_reply"] == f"Mine\n{downloading}\nBye"
    saved = everything()

    assert "Nothing to change" in run("--apply")
    assert everything() == saved


def test_words_julian_wrote_since_are_left_alone_and_named() -> None:
    lines = "Free for now\nMy own row"
    terms = OLD_TERMS.replace("5.7 Changing", "5.7 My way of changing")
    machine(terms, before_lines=lines)

    named = run("--apply").partition("Left alone")[2]

    assert "Lines before launch" in named and "Terms" in named
    assert founding_offer.current().before_lines == lines
    # Not half of them: the Terms would say two things.
    assert founding_offer.current_terms().text == terms
    assert founding_offer.current().before_small_print == OfferSettings().before_small_print


def test_an_email_box_still_telling_the_old_charge_is_named_however_much_of_it_changed() -> None:
    machine()
    rows = {
        # Only its example has the known words.
        "video_ready": "- say my own thing\nYou can make your first ad for free: [their link]",
        "asked_for": "Money back for 14 days. The card is charged on the day AdForge launches.",
        "unclear_reply": writing.UNCLEAR_REPLY,
    }
    for kind, text in rows.items():
        WritingRules.objects.update_or_create(kind=kind, defaults={"text": text})

    named = run("--apply").partition("Left alone")[2]

    labels = dict(WritingRules.Kind.choices)
    assert labels["video_ready"] in named and labels["asked_for"] in named
    assert labels["unclear_reply"] not in named


def test_a_waiting_email_of_a_changed_box_is_written_again(monkeypatch: pytest.MonkeyPatch) -> None:
    machine()
    again: list[set[str]] = []

    def write_again(kinds: dict[str, str]) -> tuple[int, int]:
        again.append(set(kinds))
        return 2, 1

    monkeypatch.setattr(drafts, "write_kinds_again", write_again)

    said = run("--apply")

    assert again == [set(EMAILS)]
    assert "written again: 2" in said and "edited them: 1" in said


def test_a_new_machine_already_has_the_words() -> None:
    before = everything()

    said = run("--apply")

    assert "Nothing to change" in said and "Left alone" not in said
    assert everything() == before


@pytest.mark.parametrize("in_use", [True, False])
def test_the_migrations_move_only_a_machine_with_no_account(in_use: bool) -> None:
    machine()
    if in_use:
        User.objects.create_user("owner@shop.test")
    before = everything()

    for name in ("accounts.migrations.0021", "outreach.migrations.0023"):
        module = importlib.import_module(f"{name}_fourteen_days_words")
        module.new_machine_starts_with_them(apps, None)

    if in_use:
        assert everything() == before
    else:
        assert founding_offer.current().before_lines == OfferSettings().before_lines
        assert "Making your first ad" in WritingRules.objects.get(kind="video_ready").text
