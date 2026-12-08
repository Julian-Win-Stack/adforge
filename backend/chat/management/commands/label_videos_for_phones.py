"""Fix the H.264 label of every video the Producer made that says it needs more than a phone
decodes (#1406), in place, so it plays on iPhones. See jobs/phone_labels.py."""

from typing import Any

from django.core.management.base import BaseCommand

from adforge import file_store
from chat.models import Attachment, Message
from jobs import phone_labels


class Command(BaseCommand):
    help = "Relabel, in place and without encoding again, videos iPhones refuse to play."

    def handle(self, *args: Any, **options: Any) -> None:
        keys = list(
            Attachment.objects.filter(
                kind=Attachment.Kind.VIDEO,
                message__role=Message.Role.AGENT,
                file__endswith=".mp4",
            )
            .order_by("file")
            .values_list("file", flat=True)
            .distinct()
        )
        relabelled = failed = 0
        for key in keys:
            if not file_store.exists(key):
                continue
            try:
                changed = phone_labels.relabel_for_phones(file_store.path_of(key))
            except (phone_labels.RelabelFailed, OSError) as problem:
                failed += 1
                self.stderr.write(f"Couldn't relabel {key}: {problem}")
                continue
            if changed:
                relabelled += 1
                self.stdout.write(f"Relabelled {key}")
        self.stdout.write(
            f"Relabelled {relabelled} of {len(keys)} videos for phones; {failed} failed."
        )
