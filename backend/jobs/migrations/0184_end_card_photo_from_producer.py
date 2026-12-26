from django.db import migrations

# How change_end_card recorded a photo it saved with no owner's words, before the photo was the
# Producer's to choose.
_CHANGED = "end_card_changed"
_PHOTO_SET = "photo set to “{}”"
_NOT_THE_OWNERS = "A picture for a card without one."


def move_producer_photos(apps, schema_editor):
    """A photo the Producer filled in by itself is its own choice, not one the owner asked for."""
    jobs = apps.get_model("jobs", "Job")._base_manager.filter(end_card_changes__has_key="photo")
    for job in jobs.only("ad_warnings", "end_card_changes", "end_card_photo").iterator():
        photo = job.end_card_changes["photo"]
        said = [
            warning.get("text", "")
            for warning in job.ad_warnings
            if warning.get("kind") == _CHANGED
            and _PHOTO_SET.format(photo) in warning.get("text", "")
        ]
        if said and said[-1].endswith(_NOT_THE_OWNERS):
            del job.end_card_changes["photo"]
            job.end_card_photo = photo
            job.save(update_fields=["end_card_changes", "end_card_photo"])


class Migration(migrations.Migration):
    dependencies = [
        ("jobs", "0183_end_card_photo"),
    ]

    operations = [
        migrations.RunPython(move_producer_photos, migrations.RunPython.noop),
    ]
