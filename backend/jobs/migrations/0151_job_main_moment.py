import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("jobs", "0150_library_item_on_screen"),
    ]

    operations = [
        migrations.AddField(
            model_name="job",
            name="main_moment",
            field=models.ForeignKey(
                blank=True,
                editable=False,
                help_text="The scene where the act the ad is about visibly happens.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="jobs.scene",
            ),
        ),
    ]
