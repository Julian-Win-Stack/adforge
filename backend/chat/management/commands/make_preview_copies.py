"""Make the preview copy of every finished ad that has none (spec #2083, #2086). Safe to
stop and run again: a copy already made is kept. See jobs/preview_copy.py."""

from typing import Any

from django.core.management.base import BaseCommand

from adforge import file_store
from jobs import preview_copy
from jobs.models import ProducedItem


class Command(BaseCommand):
    help = "Make the preview copy of every finished ad that has none, newest first."

    def handle(self, *args: Any, **options: Any) -> None:
        made = already = gone = failed = 0
        seen: set[str] = set()
        newest_first = ProducedItem.objects.filter(kind=ProducedItem.Kind.FINISHED_AD).exclude(
            file=""
        )
        for pk, key in list(newest_first.order_by("-pk").values_list("pk", "file")):
            if key in seen:
                continue
            seen.add(key)
            ad = ProducedItem.objects.filter(pk=pk).first()
            if ad is None:
                continue
            had = preview_copy.kept(ad) is not None
            if not had and not file_store.exists(key):
                gone += 1
                continue
            try:
                preview_copy.made(ad)
            except preview_copy.NotMade as problem:
                failed += 1
                self.stderr.write(f"Couldn't mark {key}: {problem}")
                continue
            if had:
                # Asked for all the same: it is now named on every version of this video.
                already += 1
                continue
            made += 1
            self.stdout.write(f"Marked {key}")
        self.stdout.write(
            f"Made {made} of {len(seen)} ads' preview copies; {already} had one, {gone} ads' "
            f"files are gone, {failed} failed."
        )
