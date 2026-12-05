from argparse import ArgumentParser
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email

from accounts.api import invite_link
from accounts.models import Invite


class Command(BaseCommand):
    help = "Print an invite link for an email. It is how the first staff account is made."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("email")
        parser.add_argument("--staff", action="store_true", help="The account made is staff.")
        parser.add_argument(
            "--site",
            default="",
            help="The site's address, such as https://example.com. "
            "Default: https:// and DJANGO_ALLOWED_HOSTS' first entry.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        email = options["email"].strip().lower()
        try:
            validate_email(email)
        except ValidationError as refused:
            raise CommandError(f"{email} isn't an email address.") from refused
        site = options["site"] or f"https://{settings.ALLOWED_HOSTS[0]}"
        invite = Invite.objects.create(email=email, staff=options["staff"])
        self.stdout.write(invite_link(site, invite))
