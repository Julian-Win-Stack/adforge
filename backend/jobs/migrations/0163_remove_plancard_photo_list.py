from django.db import migrations


class Migration(migrations.Migration):
    """The Ideas-card photo list (0162) came off main with spec #1688's paste by default."""

    dependencies = [
        ("jobs", "0162_plancard_photo_list"),
    ]

    operations = [
        migrations.RemoveField(model_name="plancard", name="photo_list"),
    ]
